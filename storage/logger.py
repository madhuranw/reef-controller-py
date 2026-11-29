"""SQLite data logger for reef controller sensor readings."""

import logging
import sqlite3
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)


class DatabaseError(Exception):
    """Raised when a database operation fails."""
    pass


class DataLogger:
    """Persistent SQLite logger for sensor readings."""

    SCHEMA = """
        CREATE TABLE IF NOT EXISTS readings (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            timestamp TEXT NOT NULL,
            location TEXT NOT NULL,
            metric TEXT NOT NULL,
            value REAL NOT NULL,
            unit TEXT NOT NULL
        );

        CREATE INDEX IF NOT EXISTS idx_readings_time
            ON readings (timestamp);

        CREATE INDEX IF NOT EXISTS idx_readings_loc_metric
            ON readings (location, metric);
    """

    def __init__(self, db_path: str = "data/reef.db",
                 log_interval: int = 10, retention_days: int = 90):
        self._db_path = Path(db_path)
        self._log_interval = log_interval
        self._retention_days = retention_days
        self._conn: Optional[sqlite3.Connection] = None
        self._lock = threading.Lock()
        self._last_log_time = 0

    @property
    def db_path(self) -> str:
        return str(self._db_path)

    def connect(self) -> None:
        """Create database connection and initialize schema."""
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self._db_path), check_same_thread=False)
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA synchronous=NORMAL")
        self._conn.executescript(self.SCHEMA)
        self._conn.commit()
        logger.info(f"Data logger connected: {self._db_path}")

    def close(self) -> None:
        """Close database connection."""
        if self._conn:
            self._conn.close()
            self._conn = None
            logger.info("Data logger disconnected")

    def log(self, location: str, metric: str, value: float,
            unit: str = "") -> None:
        """Store a sensor reading.

        Args:
            location: Where the reading was taken (e.g., 'tank', 'enclosure')
            metric: What was measured (e.g., 'temperature', 'humidity')
            value: The numeric reading
            unit: Unit of measurement (e.g., 'C', '%')
        """
        if not self._conn:
            logger.warning("Data logger not connected — skipping log")
            return

        now = time.time()
        if now - self._last_log_time < self._log_interval:
            return  # Throttle writes

        self._last_log_time = now
        ts = datetime.now(timezone.utc).isoformat()

        with self._lock:
            try:
                self._conn.execute(
                    "INSERT INTO readings (timestamp, location, metric, value, unit) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (ts, location, metric, round(value, 2), unit)
                )
                self._conn.commit()
            except sqlite3.Error as e:
                logger.error(f"Failed to log reading: {e}")
                raise DatabaseError(f"Database write error: {e}")

    def log_batch(self, readings: List[Dict[str, Any]]) -> int:
        """Log multiple readings at once.

        Args:
            readings: List of dicts with keys: location, metric, value, unit

        Returns:
            Number of readings successfully logged
        """
        if not self._conn:
            return 0

        now = time.time()
        if now - self._last_log_time < self._log_interval:
            return 0
        self._last_log_time = now

        ts = datetime.now(timezone.utc).isoformat()
        rows = [
            (ts, r["location"], r["metric"], round(r["value"], 2), r.get("unit", ""))
            for r in readings
        ]

        with self._lock:
            try:
                self._conn.executemany(
                    "INSERT INTO readings (timestamp, location, metric, value, unit) "
                    "VALUES (?, ?, ?, ?, ?)",
                    rows
                )
                self._conn.commit()
                logger.debug(f"Logged {len(rows)} readings")
                return len(rows)
            except sqlite3.Error as e:
                logger.error(f"Batch log failed: {e}")
                raise DatabaseError(f"Database batch write error: {e}")

    def get_readings(self, location: Optional[str] = None,
                     metric: Optional[str] = None,
                     limit: int = 100) -> List[Dict[str, Any]]:
        """Query recent readings.

        Args:
            location: Filter by location (optional)
            metric: Filter by metric (optional)
            limit: Max rows to return

        Returns:
            List of reading dicts
        """
        if not self._conn:
            return []

        query = "SELECT * FROM readings WHERE 1=1"
        params: list = []

        if location:
            query += " AND location = ?"
            params.append(location)
        if metric:
            query += " AND metric = ?"
            params.append(metric)

        query += " ORDER BY timestamp DESC LIMIT ?"
        params.append(limit)

        with self._lock:
            cursor = self._conn.execute(query, params)
            columns = [desc[0] for desc in cursor.description]
            return [dict(zip(columns, row)) for row in cursor.fetchall()]

    def get_latest(self, location: Optional[str] = None,
                   metric: str = "") -> Optional[Dict[str, Any]]:
        """Get the most recent reading for a given location + metric."""
        readings = self.get_readings(location=location, metric=metric, limit=1)
        return readings[0] if readings else None

    def get_stats(self, location: Optional[str] = None) -> Dict[str, Any]:
        """Get aggregate stats (min, max, avg, count) for each metric.

        Args:
            location: Filter by location (optional)

        Returns:
            Dict of {metric: {min, max, avg, count, latest}}
        """
        if not self._conn:
            return {}

        query = """
            SELECT metric,
                   MIN(value) as min_val,
                   MAX(value) as max_val,
                   AVG(value) as avg_val,
                   COUNT(*) as cnt
            FROM readings
            WHERE 1=1
        """
        params: list = []
        if location:
            query += " AND location = ?"
            params.append(location)

        query += " GROUP BY metric"

        with self._lock:
            cursor = self._conn.execute(query, params)
            columns = [desc[0] for desc in cursor.description]
            stats: Dict[str, Any] = {}
            for row in cursor.fetchall():
                d = dict(zip(columns, row))
                metric = d.pop("metric")
                stats[metric] = d

        # Add latest reading to each metric
        if stats:
            for metric in stats:
                latest = self.get_latest(location=location or None, metric=metric)
                if latest:
                    stats[metric]["latest"] = latest["value"]
                    stats[metric]["latest_time"] = latest["timestamp"]

        return stats

    def cleanup_old(self) -> int:
        """Remove readings older than retention period.

        Returns:
            Number of rows deleted
        """
        if not self._conn:
            return 0

        cutoff = (datetime.now(timezone.utc).timestamp() -
                  self._retention_days * 86400)
        cutoff_ts = datetime.fromtimestamp(cutoff, tz=timezone.utc).isoformat()

        with self._lock:
            cursor = self._conn.execute(
                "DELETE FROM readings WHERE timestamp < ?", (cutoff_ts,)
            )
            self._conn.commit()
            deleted = cursor.rowcount
            if deleted:
                logger.info(f"Cleaned up {deleted} old readings")
            return deleted

    def __enter__(self):
        self.connect()
        return self

    def __exit__(self, *args):
        self.close()

    def __repr__(self) -> str:
        status = "connected" if self._conn else "disconnected"
        return f"DataLogger(path={self._db_path}, status={status})"
