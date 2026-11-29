"""Software PWM fan driver — controls a 12V cooling fan via GPIO18.

Uses gpiod (libgpiod) with a background thread for software PWM generation.
Works on all Raspberry Pi OS versions including kernel 6.18+ where sysfs
PWM is removed.

Hardware:
  - GPIO18 (physical pin 12 on 40-pin header)
  - Frequency: 50 Hz PWM
  - Duty cycle: 0-100%
"""

import logging
import threading
import time

import gpiod

from actuators.base import ActuatorError

logger = logging.getLogger(__name__)

# GPIO configuration
GPIOCHIP = "gpiochip0"
GPIO_LINE = 18  # BCM numbering — GPIO18 = pin 12
PWM_FREQ_HZ = 50
MIN_DUTY_CYCLE = 0.0
MAX_DUTY_CYCLE = 100.0
MIN_DUTY = 20.0  # Minimum speed to keep fan spinning


class SoftwarePWM:
    """Software PWM using gpiod and a background thread."""

    def __init__(self, chip_path: str = GPIOCHIP, line: int = GPIO_LINE,
                 frequency_hz: int = PWM_FREQ_HZ):
        self._chip_path = chip_path
        self._line = line
        self._frequency_hz = frequency_hz
        self._period_ns = int(1_000_000_000 / frequency_hz)
        self._duty_percent = 0.0
        self._running = False
        self._thread = None
        self._chip = None
        self._line_req = None

    @property
    def duty_cycle(self) -> float:
        return self._duty_percent

    @property
    def is_on(self) -> bool:
        return self._duty_percent > 0

    def initialize(self) -> bool:
        """Initialize GPIO and start PWM thread."""
        try:
            self._chip = gpiod.Chip(self._chip_path)
            line_settings = gpiod.LineSettings()
            line_settings.direction = gpiod.LINE_REQ_DIR_OUT
            line_settings.output_value = 0
            self._line_req = self._chip.get_lines([self._line])
            self._line_req.request(
                consumer="pwm-fan",
                type=gpiod.LINE_REQ_DIR_OUT,
                settings=line_settings,
            )
            self._start_pwm()
            self._running = True
            logger.info(
                f"Software PWM initialized: GPIO{self._line}, "
                f"freq={self._frequency_hz}Hz"
            )
            return True
        except Exception as e:
            logger.error(f"Failed to initialize Software PWM: {e}")
            return False

    def _start_pwm(self):
        """Start the PWM background thread."""
        self._thread = threading.Thread(
            target=self._pwm_loop, daemon=True, name="pwm-fan"
        )
        self._thread.start()

    def _pwm_loop(self):
        """Background thread that toggles GPIO for PWM."""
        while self._running:
            high_ns = int(self._period_ns * self._duty_percent / 100.0)
            low_ns = self._period_ns - high_ns
            high_us = max(high_ns / 1000.0, 5.0)
            low_us = max(low_ns / 1000.0, 5.0)

            try:
                self._line_req.set_value(self._line, 1)
                time.sleep(high_us / 1_000_000.0)
                self._line_req.set_value(self._line, 0)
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
        if self._line_req:
            try:
                self._line_req.set_value(self._line, 0)
                self._line_req.release()
            except Exception:
                pass
        if self._chip:
            self._chip.close()


class PwmFan:
    """Controls a 12V cooling fan via software PWM on GPIO18."""

    def __init__(self, frequency_hz: int = PWM_FREQ_HZ,
                 min_duty: float = MIN_DUTY,
                 max_duty: float = MAX_DUTY_CYCLE):
        self._frequency_hz = frequency_hz
        self._min_duty = min_duty
        self._max_duty = max_duty
        self._pwm = SoftwarePWM(
            frequency_hz=frequency_hz,
            line=GPIO_LINE,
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
                    f"Fan initialized: GPIO{GPIO_LINE}, "
                    f"freq={self._frequency_hz}Hz, "
                    f"min={self._min_duty}%, max={self._max_duty}%"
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
            f"PwmFan(pin={GPIO_LINE}, duty={self._duty_cycle}%, "
            f"mode=software)"
        )
