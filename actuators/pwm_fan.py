"""PWM fan driver — controls a 12V cooling fan via hardware PWM on GPIO18.

Uses the Linux sysfs PWM interface (/sys/class/pwm).
Falls back to mock mode on non-Pi platforms (Windows, Docker).

Hardware PWM on Raspberry Pi:
  - GPIO18 is the primary hardware PWM channel (pwm0)
  - Frequency: 50-500 Hz recommended for fans
  - Duty cycle: 0-100%
"""

import logging
import os
import time
from pathlib import Path

from actuators.base import ActuatorError

logger = logging.getLogger(__name__)

# Sysfs PWM path (standard on Raspberry Pi OS)
PWM_SYSFS_BASE = Path("/sys/class/pwm")
PWM_CHANNEL_PATH = PWM_SYSFS_BASE / "pwm0"
GPIO_PIN = 18
DEFAULT_FREQ_HZ = 50  # 50 Hz PWM — good for cooling fans
MIN_DUTY_CYCLE = 0
MAX_DUTY_CYCLE = 100


class PwmFan:
    """Controls a 12V cooling fan via hardware PWM on GPIO18.

    Uses the Linux sysfs PWM interface. Requires root privileges
    to access /sys/class/pwm on the Raspberry Pi.

    Args:
        channel: PWM channel index (0 for GPIO18).
        frequency_hz: PWM frequency in Hz (default 50).
        min_duty: Minimum duty cycle percentage (fan needs minimum speed).
        max_duty: Maximum duty cycle percentage.
        use_mock: If True, simulate PWM without hardware (for local testing).
    """

    def __init__(
        self,
        channel: int = 0,
        frequency_hz: int = DEFAULT_FREQ_HZ,
        min_duty: float = 20.0,
        max_duty: float = 100.0,
        use_mock: bool = False,
    ):
        self._channel = channel
        self._frequency_hz = frequency_hz
        self._min_duty = min_duty
        self._max_duty = max_duty
        self._use_mock = use_mock
        self._duty_cycle = 0.0
        self._pwm_path = PWM_CHANNEL_PATH
        self._initialized = False

    @property
    def duty_cycle(self) -> float:
        """Current duty cycle percentage."""
        return self._duty_cycle

    @property
    def is_on(self) -> bool:
        """Whether the fan is running."""
        return self._duty_cycle > 0

    def initialize(self) -> bool:
        """Initialize the PWM hardware or mock mode.

        Returns:
            True if initialization succeeded.
        """
        if self._use_mock:
            logger.info(f"PWM fan mock mode (pin={GPIO_PIN}, freq={self._frequency_hz}Hz)")
            self._initialized = True
            return True

        # Check if running on Raspberry Pi (has sysfs PWM)
        if not PWM_SYSFS_BASE.exists():
            logger.warning(
                f"sysfs PWM not available at {PWM_SYSFS_BASE} — "
                "falling back to mock mode. "
                "Ensure the kernel has PWM support enabled."
            )
            self._use_mock = True
            self._initialized = True
            return True

        try:
            self._setup_pwm()
            self._set_frequency(self._frequency_hz)
            self._initialized = True
            logger.info(
                f"PWM fan initialized: GPIO{GPIO_PIN}, "
                f"ch={self._channel}, freq={self._frequency_hz}Hz, "
                f"min={self._min_duty}%, max={self._max_duty}%"
            )
            return True
        except ActuatorError as e:
            logger.error(f"Failed to initialize PWM hardware: {e}")
            logger.info("Falling back to mock mode.")
            self._use_mock = True
            self._initialized = True
            return True

    def set_duty_cycle(self, duty: float) -> bool:
        """Set the fan speed as a duty cycle percentage.

        Args:
            duty: Duty cycle 0-100. Clamped to [min_duty, max_duty].

        Returns:
            True if successful.

        Raises:
            ActuatorError: If the hardware fails or not initialized.
        """
        if not self._initialized:
            raise ActuatorError("PWM fan not initialized. Call initialize() first.")

        duty = self._clamp_duty(duty)

        if self._use_mock:
            logger.debug(f"[MOCK] PWM fan duty cycle set to {duty}%")
            self._duty_cycle = duty
            return True

        try:
            self._write_duty(duty)
            self._duty_cycle = duty
            return True
        except ActuatorError as e:
            logger.error(f"Failed to set duty cycle: {e}")
            raise

    def turn_on(self, duty: float = None) -> bool:
        """Start the fan at the given duty cycle, or max_duty if unspecified.

        Args:
            duty: Duty cycle to use (optional, defaults to max_duty).

        Returns:
            True if successful.
        """
        target = duty if duty is not None else self._max_duty
        return self.set_duty_cycle(target)

    def turn_off(self) -> bool:
        """Stop the fan."""
        return self.set_duty_cycle(0.0)

    def pulse(self, duty: float, duration_seconds: float) -> bool:
        """Pulse the fan on for a duration, then off.

        Args:
            duty: Duty cycle for the pulse.
            duration_seconds: How long to run the pulse.

        Returns:
            True if successful.
        """
        if not self.turn_on(duty):
            return False
        time.sleep(duration_seconds)
        return self.turn_off()

    # ------------------------------------------------------------------ #
    # Internal helpers
    # ------------------------------------------------------------------ #

    def _clamp_duty(self, duty: float) -> float:
        """Clamp duty cycle to configured range."""
        duty = float(duty)
        if duty < 0:
            duty = 0.0
        elif duty > 100.0:
            duty = 100.0
        # Enforce minimum speed if the fan is meant to run
        if duty > 0 and duty < self._min_duty:
            duty = self._min_duty
        return round(duty, 1)

    def _setup_pwm(self):
        """Enable the PWM channel via sysfs."""
        # Export the PWM channel if not already exported
        export_path = PWM_SYSFS_BASE / "export"
        if not self._pwm_path.exists():
            try:
                with open(str(export_path), "w") as f:
                    f.write(str(self._channel))
            except PermissionError:
                raise ActuatorError(
                    f"Permission denied writing to {export_path}. "
                    "Run as root or add udev rule for PWM access."
                )
            except OSError as e:
                raise ActuatorError(f"Failed to export PWM channel {self._channel}: {e}")

            # Wait for sysfs to register
            retries = 10
            for _ in range(retries):
                if self._pwm_path.exists():
                    break
                time.sleep(0.1)
            else:
                raise ActuatorError(
                    f"Timed out waiting for PWM channel {self._channel} to appear"
                )

        # Enable the channel
        try:
            with open(str(self._pwm_path / "enable"), "w") as f:
                f.write("1")
        except OSError as e:
            raise ActuatorError(f"Failed to enable PWM channel: {e}")

    def _set_frequency(self, freq_hz: int):
        """Set the PWM frequency in Hz.

        Sysfs uses nanoseconds for the period, so:
            period_ns = 1_000_000_000 / freq_hz
        """
        period_ns = int(1_000_000_000 / freq_hz)
        try:
            with open(str(self._pwm_path / "period"), "w") as f:
                f.write(str(period_ns))
        except OSError as e:
            raise ActuatorError(f"Failed to set PWM period to {period_ns}ns: {e}")

    def _write_duty(self, duty: float):
        """Write the duty cycle in nanoseconds to sysfs.

        duty_ns = (duty / 100) * period_ns
        """
        if not self._pwm_path.exists():
            raise ActuatorError("PWM channel not available")

        # Read current period to compute duty_ns
        try:
            with open(str(self._pwm_path / "period"), "r") as f:
                period_ns = int(f.read().strip())
        except OSError as e:
            raise ActuatorError(f"Failed to read PWM period: {e}")

        duty_ns = int(period_ns * duty / 100.0)

        try:
            with open(str(self._pwm_path / "duty_cycle"), "w") as f:
                f.write(str(duty_ns))
        except OSError as e:
            raise ActuatorError(f"Failed to set PWM duty cycle: {e}")

    def __repr__(self) -> str:
        mode = "mock" if self._use_mock else "hardware"
        return (
            f"PwmFan(pin={GPIO_PIN}, ch={self._channel}, "
            f"duty={self._duty_cycle}%, mode={mode})"
        )
