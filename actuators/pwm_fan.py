"""Software PWM fan driver — controls a 12V cooling fan via GPIO18.

Uses a background thread that toggles GPIO18 via sysfs for software PWM.
No external daemon required.

Hardware:
  - GPIO18 (physical pin 12 on 40-pin header)
  - Frequency: 50 Hz PWM
  - Duty cycle: 0-100%
"""

import logging
import os
import threading
import time

from actuators.base import ActuatorError

logger = logging.getLogger(__name__)

# GPIO configuration
GPIO_PIN = 18  # BCM numbering — GPIO18 = pin 12
GPIO_PATH = f"/sys/class/gpio/gpio{GPIO_PIN}"
PWM_FREQ_HZ = 50
MIN_DUTY_CYCLE = 0.0
MAX_DUTY_CYCLE = 100.0
MIN_DUTY = 20.0  # Minimum speed to keep fan spinning


def _export_gpio(pin: int) -> bool:
    """Export a GPIO pin via sysfs."""
    try:
        with open("/sys/class/gpio/export", "w") as f:
            f.write(str(pin))
        # Wait for the sysfs entry to appear
        for _ in range(50):
            if os.path.exists(f"/sys/class/gpio/gpio{pin}"):
                return True
            time.sleep(0.02)
    except Exception as e:
        logger.debug(f"GPIO {pin} export failed: {e}")
    return False


def _unexport_gpio(pin: int):
    """Unexport a GPIO pin via sysfs."""
    try:
        with open("/sys/class/gpio/unexport", "w") as f:
            f.write(str(pin))
    except Exception:
        pass


class SoftwarePWM:
    """Software PWM using a background thread and sysfs GPIO."""

    def __init__(self, pin: int = GPIO_PIN, frequency_hz: int = PWM_FREQ_HZ):
        self._pin = pin
        self._frequency_hz = frequency_hz
        self._period_us = int(1_000_000 / frequency_hz)  # period in microseconds
        self._duty_percent = 0.0
        self._running = False
        self._thread = None

    @property
    def duty_cycle(self) -> float:
        return self._duty_percent

    @property
    def is_on(self) -> bool:
        return self._duty_percent > 0

    def initialize(self) -> bool:
        """Export GPIO18 as output and start PWM thread."""
        if not _export_gpio(self._pin):
            logger.error(f"Failed to export GPIO{self._pin}")
            return False
        try:
            # Set direction to output
            with open(f"{GPIO_PATH}/direction", "w") as f:
                f.write("out")
            # Set initial value to low
            with open(f"{GPIO_PATH}/value", "w") as f:
                f.write("0")
            self._running = True
            self._thread = threading.Thread(
                target=self._pwm_loop, daemon=True, name="pwm-fan"
            )
            self._thread.start()
            logger.info(
                f"Software PWM initialized: GPIO{self._pin}, "
                f"freq={self._frequency_hz}Hz"
            )
            return True
        except Exception as e:
            self._running = False
            logger.error(f"Failed to initialize software PWM: {e}")
            _unexport_gpio(self._pin)
            return False

    def _pwm_loop(self):
        """Background thread that toggles GPIO for PWM."""
        while self._running:
            # Calculate high time in microseconds
            high_us = max(int(self._period_us * self._duty_percent / 100.0), 5)
            low_us = max(self._period_us - high_us, 5)

            try:
                # Set HIGH
                with open(f"{GPIO_PATH}/value", "w") as f:
                    f.write("1")
                time.sleep(high_us / 1_000_000.0)
                # Set LOW
                with open(f"{GPIO_PATH}/value", "w") as f:
                    f.write("0")
                time.sleep(low_us / 1_000_000.0)
            except Exception:
                break

    def set_duty_cycle(self, duty: float) -> bool:
        """Set the fan duty cycle percentage (0-100)."""
        if not self._running:
            raise ActuatorError("PWM not initialized")

        duty = float(duty)
        if duty < 0:
            duty = 0.0
        elif duty > 100.0:
            duty = 100.0

        # Enforce minimum speed if fan should run
        if duty > 0 and duty < MIN_DUTY:
            duty = MIN_DUTY

        self._duty_percent = duty
        return True

    def turn_on(self, duty: float = None) -> bool:
        """Start the fan."""
        target = duty if duty is not None else MAX_DUTY_CYCLE
        return self.set_duty_cycle(target)

    def turn_off(self) -> bool:
        """Stop the fan."""
        return self.set_duty_cycle(0.0)

    def close(self):
        """Stop PWM and release GPIO."""
        self._running = False
        if self._thread:
            self._thread.join(timeout=1.0)
        # Ensure GPIO is low
        try:
            with open(f"{GPIO_PATH}/value", "w") as f:
                f.write("0")
            _unexport_gpio(self._pin)
        except Exception:
            pass


class PwmFan:
    """Controls a 12V cooling fan via software PWM on GPIO18."""

    def __init__(self, frequency_hz: int = PWM_FREQ_HZ,
                 min_duty: float = MIN_DUTY,
                 max_duty: float = MAX_DUTY_CYCLE):
        self._frequency_hz = frequency_hz
        self._min_duty = min_duty
        self._max_duty = max_duty
        self._pwm = SoftwarePWM(
            pin=GPIO_PIN,
            frequency_hz=frequency_hz,
        )
        self._duty_cycle = 0.0
        self._initialized = False

    @property
    def duty_cycle(self) -> float:
        return self._duty_cycle

    @property
    def is_on(self) -> bool:
        return self._duty_cycle > 0

    def initialize(self) -> bool:
        """Initialize the software PWM."""
        try:
            ok = self._pwm.initialize()
            if ok:
                self._initialized = True
                logger.info(
                    f"Fan initialized: GPIO{GPIO_PIN}, "
                    f"freq={self._frequency_hz}Hz, "
                    f"min={self._min_duty}%, max={self._max_duty}%, mode=software"
                )
            return ok
        except ActuatorError as e:
            logger.error(f"Failed to initialize PWM fan: {e}")
            return False

    def set_duty_cycle(self, duty: float) -> bool:
        """Set the fan speed as a duty cycle percentage."""
        if not self._initialized:
            raise ActuatorError("Fan not initialized")

        duty = float(duty)
        if duty < 0:
            duty = 0.0
        elif duty > 100.0:
            duty = 100.0
        if duty > 0 and duty < self._min_duty:
            duty = self._min_duty

        self._pwm.set_duty_cycle(duty)
        self._duty_cycle = duty
        logger.debug(f"Fan duty cycle set to {duty}%")
        return True

    def turn_on(self, duty: float = None) -> bool:
        """Start the fan."""
        target = duty if duty is not None else self._max_duty
        return self.set_duty_cycle(target)

    def turn_off(self) -> bool:
        """Stop the fan."""
        return self.set_duty_cycle(0.0)

    def pulse(self, duty: float, duration_seconds: float) -> bool:
        """Run the fan at duty for duration, then off."""
        if not self.turn_on(duty):
            return False
        time.sleep(duration_seconds)
        return self.turn_off()

    def close(self):
        """Clean up."""
        self._pwm.close()

    def __repr__(self) -> str:
        return (
            f"PwmFan(pin={GPIO_PIN}, duty={self._duty_cycle}%, "
            f"mode=software)"
        )
