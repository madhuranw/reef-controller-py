#!/usr/bin/env python3
"""Reef Controller — main entry point.

Usage:
    python main.py              # Start the controller
    python main.py --validate   # Validate config only
    python main.py --version    # Show version
"""

import argparse
import logging
import sys
from pathlib import Path

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
    handlers=[logging.StreamHandler(sys.stdout)],
)
logger = logging.getLogger(__name__)

VERSION = "0.1.0"


def main():
    parser = argparse.ArgumentParser(description="Reef Tank Controller")
    parser.add_argument("--validate", action="store_true", help="Validate config and exit")
    parser.add_argument("--version", action="store_true", help="Show version and exit")
    parser.add_argument("--no-dashboard", action="store_true", help="Start without web server")
    parser.add_argument("--no-control", action="store_true", help="Skip temperature control loop")
    parser.add_argument("--mock", action="store_true", help="Use mock sensors/actuators (local testing)")
    args = parser.parse_args()

    if args.version:
        print(f"Reef Controller v{VERSION}")
        return 0

    from config.loader import Config, ConfigError

    config = Config()
    try:
        config.load()
    except ConfigError as e:
        logger.error(f"Config error: {e}")
        return 1

    valid, errors = config.validate()
    if not valid:
        logger.error(f"Config validation failed ({len(errors)} errors):")
        for err in errors:
            logger.error(f"  - {err}")
        return 1

    logger.info(f"Config valid: {config}")

    if args.validate:
        logger.info("Configuration is valid. Exiting.")
        return 0

    # ── Determine platform (Pi vs local) ─────────────────────────
    use_mock = args.mock or (not Path("/sys/class/pwm").exists())

    # ── Initialize sensors ───────────────────────────────────────
    sensors = {}

    temp_conf = config.get_section("sensor").get("temperature", {})
    if temp_conf.get("enabled", False):
        from sensors.ds18b20 import Ds18b20Sensor

        temp_sensor = Ds18b20Sensor(location=temp_conf.get("location", "tank"))
        if temp_sensor.initialize():
            sensors["temperature"] = temp_sensor
            logger.info(f"DS18B20 ready: {temp_sensor.sensor_id} at {temp_sensor.location}")
        else:
            logger.warning("DS18B20 not detected — will retry on first read")
            sensors["temperature"] = temp_sensor

    hum_conf = config.get_section("sensor").get("humidity", {})
    if hum_conf.get("enabled", False):
        from sensors.dht11 import Dht11Sensor

        hum_sensor = Dht11Sensor(
            pin=hum_conf.get("pin", "gpio17"),
            location=hum_conf.get("location", "enclosure"),
            use_mock=use_mock,
        )
        if hum_sensor.initialize():
            sensors["humidity"] = hum_sensor
            logger.info(f"DHT11 ready: {hum_sensor.location} ({'mock' if use_mock else 'hardware'})")
        else:
            logger.warning("DHT11 failed to initialize")

    # ── Initialize logger ────────────────────────────────────────
    from storage.logger import DataLogger

    log_conf = config.get_section("logging")
    db_path = log_conf.get("database", "data/reef.db")
    log_interval = log_conf.get("log_interval_seconds", 10)
    retention_days = log_conf.get("retention_days", 90)

    data_logger = DataLogger(
        db_path=db_path,
        log_interval=log_interval,
        retention_days=retention_days,
    )
    data_logger.connect()

    # ── Initialize actuators ─────────────────────────────────────
    actuators = {}

    fan_conf = config.get_section("actuator").get("fan", {})
    if fan_conf.get("enabled", False):
        from actuators.pwm_fan import PwmFan

        min_speed = fan_conf.get("min_speed", 20)
        max_speed = fan_conf.get("max_speed", 100)
        fan = PwmFan(min_duty=min_speed, max_duty=max_speed, use_mock=use_mock)
        fan.initialize()
        actuators["fan"] = fan
        logger.info(f"Fan initialized: {fan}")
    else:
        logger.info("Fan disabled in config")

    # ── Initialize temperature controller ────────────────────────
    temp_controller = None
    temp_conf = config.get_section("sensor").get("temperature", {})
    control_conf = config.get_section("temperature_control")
    if not args.no_control and temp_conf.get("enabled", False) and "fan" in actuators:
        from controllers.temperature import TemperatureController

        temp_sensor = sensors.get("temperature")
        if temp_sensor is not None:
            temp_controller = TemperatureController(
                fan=actuators["fan"],
                temp_sensor=temp_sensor,
                min_temp=control_conf.get("min_temp", temp_conf.get("min_temp", 23.0)),
                target_temp=control_conf.get("target_temp", temp_conf.get("target_temp", 27.0)),
                max_temp=control_conf.get("max_temp", temp_conf.get("max_temp", 30.0)),
                min_speed=fan_conf.get("min_speed", 20),
                max_speed=fan_conf.get("max_speed", 100),
                interval=control_conf.get("interval_seconds", 10),
                data_logger=data_logger,
            )
            temp_controller.start()
            logger.info(
                f"Temp controller started: "
                f"min_temp={control_conf.get('min_temp', 23.0)}, "
                f"target_temp={control_conf.get('target_temp', 27.0)}, "
                f"max_temp={control_conf.get('max_temp', 30.0)}°C"
            )
        else:
            logger.warning("No temperature sensor available for controller")
    elif args.no_control:
        logger.info("Temperature control skipped (--no-control)")
    else:
        logger.info("Temp controller skipped: no temperature sensor or fan")

    # ── Start dashboard / API ────────────────────────────────────
    if not args.no_dashboard:
        port = config.get("dashboard.port", 8080)
        host = config.get("dashboard.host", "0.0.0.0")

        from web.app import app, configure
        configure({
            "sensors": sensors,
            "actuators": actuators,
            "logger": data_logger,
            "temp_controller": temp_controller,
        })

        logger.info(f"Dashboard will be available at http://<Pi_IP>:{port}")
        logger.info(f"API: http://<Pi_IP>:{port}/api/health, /api/sensors, /api/control/fan/duty")

        import uvicorn

        # Graceful shutdown: stop temp controller on exit
        import atexit

        if temp_controller:
            atexit.register(temp_controller.stop)

        uvicorn.run(app, host=host, port=port, log_level="info")
    else:
        logger.info("Dashboard disabled — running headless")

    return 0


if __name__ == "__main__":
    sys.exit(main())
