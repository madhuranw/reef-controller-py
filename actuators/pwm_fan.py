"""Hardware PWM fan driver — controls a 12V cooling fan via GPIO18.

Uses the Linux sysfs PWM interface (/sys/class/pwm/pwmchip0/pwm0)
which maps GPIO18 (physical pin 12) on Raspberry Pi 4.

Requires root/sudo access to /sys/class/pwm.

Hardware:
  - GPIO18 (physical pin 12 on 40-pin header)
  - Hardware PWM via pwmchip0/pwm0
  - Frequency: 50 Hz PWM
  - Duty cycle: 0-100%
"""

import logging
import os
import time

from actuators.base import ActuatorError

logger = logging.getLogger(__name__)

# GPIO/PWM configuration
GPIO_PIN = 18  # BCM numbering — GPIO18 = pin 12
PWM_CHIP = "/sys/class/pwm/pwmchip0"
PWM_CHANNEL = 0  # pwm0 maps to GPIO18
PWM_FREQ_HZ = 50
MIN_DUTY_CYCLE = 0.0
MAX_DUTY_CYCLE = 100.0
MIN_DUTY = 20.0  # Minimum speed to keep fan spinning


class HardwarePWM:
    """PWM via Linux sysfs /sys/class/pwm interface."""

    def __init__(self, chip_path: str = PWM_CHIP, channel: int = PWM_CHANNEL,
                 frequency_hz: int = PWM_FREQ_HZ):
        self._chip_path = chip_path
        self._channel = channel
        self._freq_hz = frequency_hz
        self._period_ns = int(1_000_000_000 / frequency_hz)  # period in ns
        self._duty_percent = 0.0
        self._exported = False

    @property
    def duty_cycle(self) -> float:
        return self._duty_percent

    @property
    def is_on(self) -> bool:
        return self._duty_percent > 0

    def initialize(self) -> bool:
        """Export PWM channel and configure GPIO18 for PWM."""
        try:
            # Check if channel is already exported
            pwm_path = f"{self._chip_path}/pwm{self._channel}"
            if not os.path.exists(pwm_path):
                # Export the channel
                export_path = f"{self._chip_path}/export"
                if os.path.exists(export_path):
                    with open(export_path, "w") as f:
                        f.write(str(self._channel))
                    # Wait for channel to appear
                    for _ in range(50):
                        if os.path.exists(pwm_path):
                            break
                        time.sleep(0.02)

            if not os.path.exists(pwm_path):
                logger.error(f"PWM channel {self._channel} not found at {pwm_path}")
                return False

            # Channel exists (either newly exported or already present)
            self._exported = True

            # Configure period (50Hz = 20000000ns)
            try:
                with open(f"{pwm_path}/period", "w") as f:
                    f.write(str(self._period_ns))
            except Exception:
                pass  # Period may already be set

            # Set initial duty cycle to 0
            try:
                with open(f"{pwm_path}/duty_cycle", "w") as f:
                    f.write("0")
            except Exception:
                pass

            # Enable the channel
            with open(f"{pwm_path}/enable", "w") as f:
                f.write("1")

            logger.info(
                f"Hardware PWM initialized: GPIO{GPIO_PIN}, "
                f"chip=pwmchip{self._channel}, freq={self._freq_hz}Hz"
            )
            return True
        except Exception as e:
            logger.error(f"Failed to initialize hardware PWM: {e}")
            return False

    def set_duty_cycle(self, duty: float) -> bool:
        """Set the fan duty cycle percentage (0-100)."""
        if not self._exported:
            raise ActuatorError("PWM not initialized")

        duty = float(duty)
        if duty < 0:
            duty = 0.0
        elif duty > 100.0:
            duty = 100.0

        # Enforce minimum speed if fan should run
        if duty > 0 and duty < MIN_DUTY:
            duty = MIN_DUTY

        # Convert percentage to nanoseconds
        duty_ns = int(self._period_ns * duty / 100.0)
        pwm_path = f"{self._chip_path}/pwm{self._channel}"
        try:
            with open(f"{pwm_path}/duty_cycle", "w") as f:
                f.write(str(duty_ns))
        except Exception as e:
            raise ActuatorError(f"Failed to set duty cycle: {e}")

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
        """Disable PWM and optionally unexport."""
        if self._exported:
            pwm_path = f"{self._chip_path}/pwm{self._channel}"
            try:
                with open(f"{pwm_path}/enable", "w") as f:
                    f.write("0")
            except Exception:
                pass


class MockPWM:
    """Mock PWM for non-Pi platforms (no real hardware)."""

    def __init__(self):
        self._duty_percent = 0.0

    @property
    def duty_cycle(self) -> float:
        return self._duty_percent

    @property
    def is_on(self) -> bool:
        return self._duty_percent > 0

    def initialize(self) -> bool:
        logger.info("Mock PWM initialized (no hardware)")
        return True

    def set_duty_cycle(self, duty: float) -> bool:
        duty = float(duty)
        duty = max(0.0, min(100.0, duty))
        if duty > 0 and duty < MIN_DUTY:
            duty = MIN_DUTY
        self._duty_percent = duty
        return True

    def turn_on(self, duty: float = None) -> bool:
        target = duty if duty is not None else MAX_DUTY_CYCLE
        return self.set_duty_cycle(target)

    def turn_off(self) -> bool:
        return self.set_duty_cycle(0.0)

    def close(self):
        pass


class PwmFan:
    """Controls a 12V cooling fan via hardware PWM on GPIO18."""

    def __init__(self, frequency_hz: int = PWM_FREQ_HZ,
                 min_duty: float = MIN_DUTY,
                 max_duty: float = MAX_DUTY_CYCLE,
                 use_mock: bool = False):
        self._frequency_hz = frequency_hz
        self._min_duty = min_duty
        self._max_duty = max_duty
        self._use_mock = use_mock
        if use_mock:
            self._pwm = MockPWM()
        else:
            self._pwm = HardwarePWM(
                channel=PWM_CHANNEL,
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
        """Initialize the PWM (hardware or mock)."""
        try:
            ok = self._pwm.initialize()
            if ok:
                self._initialized = True
                mode = "mock" if self._use_mock else "hardware"
                logger.info(
                    f"Fan initialized: GPIO{GPIO_PIN}, "
                    f"freq={self._frequency_hz}Hz, "
                    f"min={self._min_duty}%, max={self._max_duty}%, "
                    f"mode={mode}"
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
            f"mode=hardware)"
        )
