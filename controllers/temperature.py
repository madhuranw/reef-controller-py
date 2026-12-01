"""Temperature controller — auto-adjusts fan speed based on tank temperature.

Runs as a background thread. Supports manual override mode so the user
can set the fan speed directly from the dashboard without the controller
fighting it.

Control strategy:
  - Temp < MIN_TEMP (23°C)  → fan OFF
  - MIN_TEMP ≤ Temp < TARGET (27°C) → fan at MIN_SPEED (20%)
  - TARGET ≤ Temp ≤ MAX_TEMP (30°C) → proportional ramp 20%→100%
  - Temp > MAX_TEMP (30°C)  → fan FULL (100%)
"""

import logging
import threading
import time
from datetime import datetime, timezone
from typing import Optional

logger = logging.getLogger(__name__)

# Temperature thresholds (°C)
DEFAULT_MIN_TEMP = 23.0    # Below this: fan off
DEFAULT_TARGET_TEMP = 27.0 # Above this: fan at minimum speed
DEFAULT_MAX_TEMP = 30.0    # Above this: fan full blast

# Fan speed limits (%)
DEFAULT_MIN_SPEED = 20
DEFAULT_MAX_SPEED = 100


class TemperatureControllerError(Exception):
    """Raised when temperature controller operation fails."""
    pass


class TemperatureController:
    """Auto-controls a PWM cooling fan based on tank temperature.

    Args:
        fan: PWM fan actuator with set_duty_cycle() and turn_off().
        temp_sensor: Temperature sensor with read() returning °C.
        min_temp: Temperature below which fan is off (default 23).
        target_temp: Temperature at which min fan speed starts (default 27).
        max_temp: Temperature above which fan is at max speed (default 30).
        min_speed: Minimum fan duty cycle (%) when cooling (default 20).
        max_speed: Maximum fan duty cycle (%) (default 100).
        interval: Read interval in seconds (default 10).
        manual_override: Start in manual mode (fan controlled by user).
        data_logger: Optional DataLogger for storing readings.
    """

    def __init__(
        self,
        fan,
        temp_sensor,
        min_temp: float = DEFAULT_MIN_TEMP,
        target_temp: float = DEFAULT_TARGET_TEMP,
        max_temp: float = DEFAULT_MAX_TEMP,
        min_speed: float = DEFAULT_MIN_SPEED,
        max_speed: float = DEFAULT_MAX_SPEED,
        interval: int = 10,
        manual_override: bool = False,
        data_logger=None,
    ):
        self._fan = fan
        self._temp_sensor = temp_sensor
        self._min_temp = min_temp
        self._target_temp = target_temp
        self._max_temp = max_temp
        self._min_speed = min_speed
        self._max_speed = max_speed
        self._interval = interval
        self._manual_override = manual_override
        self._data_logger = data_logger

        self._running = False
        self._thread: Optional[threading.Thread] = None
        self._lock = threading.Lock()
        self._last_temp = None
        self._last_duty = None
        self._last_control_time = None
        self._read_count = 0
        self._error_count = 0

    @property
    def running(self) -> bool:
        return self._running

    @property
    def manual_override(self) -> bool:
        return self._manual_override

    @property
    def current_temp(self) -> Optional[float]:
        return self._last_temp

    @property
    def current_duty(self) -> Optional[float]:
        return self._last_duty

    @property
    def mode(self) -> str:
        return "manual" if self._manual_override else "auto"

    def set_manual_override(self, enabled: bool) -> bool:
        """Enable or disable manual override.

        Args:
            enabled: True to enter manual mode (controller stops),
                     False to return to automatic control.

        Returns:
            True if the mode was changed.
        """
        with self._lock:
            if self._manual_override == enabled:
                return False
            self._manual_override = enabled
            if enabled:
                logger.info("Temperature controller: MANUAL OVERRIDE enabled")
                logger.info("Controller paused — fan controlled via dashboard")
            else:
                logger.info("Temperature controller: MANUAL OVERRIDE disabled — resuming auto")
                # Force immediate control cycle
                self._last_control_time = 0
            return True

    def start(self) -> bool:
        """Start the temperature control loop in a background thread."""
        if self._running:
            logger.warning("Temperature controller already running")
            return False

        self._running = True
        self._thread = threading.Thread(
            target=self._control_loop,
            name="temp-controller",
            daemon=True,
        )
        self._thread.start()
        logger.info(
            f"Temperature controller started: "
            f"temp={self._min_temp}-{self._target_temp}-{self._max_temp}°C, "
            f"fan={self._min_speed}-{self._max_speed}%, "
            f"interval={self._interval}s, "
            f"mode={self.mode}"
        )
        return True

    def stop(self) -> bool:
        """Stop the temperature control loop and turn off the fan."""
        if not self._running:
            return False

        self._running = False
        if self._thread:
            self._thread.join(timeout=5)
        self._thread = None
        self._fan.turn_off()
        logger.info("Temperature controller stopped — fan off")
        return True

    def _control_loop(self):
        """Background loop: read temp → compute duty → set fan."""
        while self._running:
            try:
                self._control_cycle()
            except Exception as e:
                self._error_count += 1
                logger.error(f"Temperature controller error: {e}")

            # Sleep for the interval, but check _running frequently
            for _ in range(self._interval * 10):  # 100ms increments
                if not self._running:
                    break
                time.sleep(0.1)

    def _control_cycle(self):
        """Execute one control cycle."""
        # Read temperature
        try:
            temp = self._temp_sensor.read()
        except Exception as e:
            logger.warning(f"Failed to read temperature: {e}")
            return

        self._last_temp = round(temp, 2)
        self._read_count += 1

        # Log the reading
        if self._data_logger:
            try:
                self._data_logger.log(
                    location=self._temp_sensor.location if hasattr(self._temp_sensor, "location") else "tank",
                    metric="temperature",
                    value=temp,
                    unit="C",
                )
            except Exception as e:
                logger.warning(f"Failed to log temperature: {e}")

        # If manual override, skip control
        if self._manual_override:
            return

        # Compute duty cycle
        duty = self._compute_duty(temp)
        self._last_duty = duty

        # Set fan speed
        if duty <= 0:
            self._fan.turn_off()
            logger.debug(f"Fan OFF (temp={temp}°C)")
        else:
            try:
                self._fan.set_duty_cycle(duty)
                logger.debug(f"Fan set to {duty}% (temp={temp}°C)")
            except Exception as e:
                logger.error(f"Failed to set fan duty: {e}")

        self._last_control_time = datetime.now(timezone.utc).isoformat()

    def _compute_duty(self, temp: float) -> float:
        """Calculate fan duty cycle based on temperature.

        Strategy:
          - Below MIN_TEMP: OFF (0%)
          - MIN_TEMP to TARGET: constant MIN_SPEED
          - TARGET to MAX_TEMP: linear ramp MIN_SPEED → MAX_SPEED
          - Above MAX_TEMP: MAX_SPEED (100%)
        """
        if temp < self._min_temp:
            return 0.0

        if temp < self._target_temp:
            return self._min_speed

        if temp <= self._max_temp:
            # Linear ramp from MIN_SPEED to MAX_SPEED
            range_min = self._target_temp
            range_max = self._max_temp
            ratio = (temp - range_min) / (range_max - range_min)
            return self._min_speed + ratio * (self._max_speed - self._min_speed)

        return float(self._max_speed)

    def update_thresholds(self, min_temp=None, target_temp=None, max_temp=None,
                          min_speed=None, max_speed=None) -> dict:
        """Update temperature thresholds at runtime.

        Args:
            min_temp: New fan-off temperature.
            target_temp: New min-speed temperature.
            max_temp: New full-speed temperature.
            min_speed: New minimum duty cycle (%).
            max_speed: New maximum duty cycle (%).

        Returns:
            Dict with current thresholds after update.
        """
        with self._lock:
            effective_target = target_temp if target_temp is not None else self._target_temp
            effective_max = max_temp if max_temp is not None else self._max_temp

            # Validate min_temp against target
            if min_temp is not None and min_temp >= effective_target:
                raise TemperatureControllerError(
                    "min_temp must be less than target_temp"
                )

            # Validate target_temp against max
            if target_temp is not None and target_temp >= effective_max:
                raise TemperatureControllerError(
                    "target_temp must be less than max_temp"
                )

            # Validate existing target against new max
            if max_temp is not None and effective_target >= max_temp:
                raise TemperatureControllerError(
                    "target_temp must be less than max_temp"
                )

            # Validate existing min against new target
            if target_temp is not None and self._min_temp >= target_temp:
                raise TemperatureControllerError(
                    "min_temp must be less than target_temp"
                )
            if min_speed is not None:
                if min_speed < 0 or min_speed > 100:
                    raise TemperatureControllerError("min_speed must be 0-100")
                self._min_speed = min_speed
            if max_speed is not None:
                if max_speed < 0 or max_speed > 100:
                    raise TemperatureControllerError("max_speed must be 0-100")
                self._max_speed = max_speed

            # Apply validated values
            if min_temp is not None:
                self._min_temp = min_temp
            if target_temp is not None:
                self._target_temp = target_temp
            if max_temp is not None:
                self._max_temp = max_temp
            logger.info(
                f"Thresholds updated: {self._min_temp}-{self._target_temp}-{self._max_temp}°C, "
                f"fan={self._min_speed}-{self._max_speed}%"
            )
            return self.get_thresholds()

    def get_thresholds(self) -> dict:
        """Return current temperature thresholds."""
        return {
            "min_temp": self._min_temp,
            "target_temp": self._target_temp,
            "max_temp": self._max_temp,
            "min_speed": self._min_speed,
            "max_speed": self._max_speed,
        }

    def __repr__(self) -> str:
        return (
            f"TempController(temp={self._last_temp}°C, duty={self._last_duty}%, "
            f"mode={self.mode}, errors={self._error_count})"
        )
