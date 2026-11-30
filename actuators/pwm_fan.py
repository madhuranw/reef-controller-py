"""Software PWM fan driver — controls a 12V cooling fan via GPIO18.

Uses pigpio library for hardware-accelerated software PWM generation.
pigpio runs as a background daemon and handles PWM timing precisely.

Hardware:
  - GPIO18 (physical pin 12 on 40-pin header)
  - Frequency: 50 Hz PWM
  - Duty cycle: 0-100%
"""

import logging
import time

try:
    import pigpio
except ImportError:
    pigpio = None

from actuators.base import ActuatorError

logger = logging.getLogger(__name__)

# GPIO configuration
GPIO_PIN = 18  # BCM numbering — GPIO18 = pin 12
PWM_FREQ_HZ = 50
MIN_DUTY_CYCLE = 0.0
MAX_DUTY_CYCLE = 100.0
MIN_DUTY = 20.0  # Minimum speed to keep fan spinning


class SoftwarePWM:
    """Software PWM using pigpio daemon."""

    def __init__(self, pin: int = GPIO_PIN, frequency_hz: int = PWM_FREQ_HZ):
        self._pin = pin
        self._frequency_hz = frequency_hz
        self._pigpio_range = 1024  # pigpio duty range (0-1024)
        self._duty_percent = 0.0
        self._pi = None

    @property
    def duty_cycle(self) -> float:
        return self._duty_percent

    @property
    def is_on(self) -> bool:
        return self._duty_percent > 0

    def initialize(self) -> bool:
        """Connect to pigpio daemon and configure GPIO."""
        if pigpio is None:
            logger.error("pigpio library not installed")
            return False
        try:
            self._pi = pigpio.pi()
            if not self._pi.connected:
                logger.error("Failed to connect to pigpio daemon")
                return False
            # Configure GPIO18 as PWM output
            self._pi.set_PWM_frequency(self._pin, self._frequency_hz)
            self._pi.set_PWM_range(self._pin, self._pigpio_range)
            self._pi.set_PWM_dutycycle(self._pin, 0)  # Start off
            logger.info(
                f"pigpio PWM initialized: GPIO{self._pin}, "
                f"freq={self._frequency_hz}Hz, range={self._pigpio_range}"
            )
            return True
        except Exception as e:
            logger.error(f"Failed to initialize pigpio PWM: {e}")
            return False

    def set_duty_cycle(self, duty: float) -> bool:
        """Set the fan duty cycle percentage (0-100)."""
        if self._pi is None or not self._pi.connected:
            raise ActuatorError("pigpio not connected")

        duty = float(duty)
        if duty < 0:
            duty = 0.0
        elif duty > 100.0:
            duty = 100.0

        # Enforce minimum speed if fan should run
        if duty > 0 and duty < MIN_DUTY:
            duty = MIN_DUTY

        # Convert percentage to pigpio range (0-1024)
        pigpio_duty = int(duty / 100.0 * self._pigpio_range)
        self._pi.set_PWM_dutycycle(self._pin, pigpio_duty)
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
        """Stop PWM and disconnect."""
        if self._pi and self._pi.connected:
            try:
                self._pi.set_PWM_dutycycle(self._pin, 0)
                self._pi.stop()
            except Exception:
                pass


class PwmFan:
    """Controls a 12V cooling fan via pigpio software PWM on GPIO18."""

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
        """Initialize the pigpio PWM."""
        try:
            ok = self._pwm.initialize()
            if ok:
                self._initialized = True
                logger.info(
                    f"Fan initialized: GPIO{GPIO_PIN}, "
                    f"freq={self._frequency_hz}Hz, "
                    f"min={self._min_duty}%, max={self._max_duty}%, mode=pigpio"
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
            f"mode=pigpio)"
        )
