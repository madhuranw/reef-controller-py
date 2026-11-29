"""DHT11 humidity + temperature sensor driver.

DHT11 uses a proprietary single-bus protocol.
- Humidity range: 20-90% RH
- Temperature range: 0-50 C
- Update rate: 1 sample / 1-2 seconds
- Accuracy: +/-5% RH (hum), +/-2 C (temp)

Uses gpiod (libgpiod) for GPIO access on modern Raspberry Pi kernels (6.x+).
"""

import logging
import time
from datetime import datetime, timezone

import gpiod
import gpiod.line as line

from sensors.base import BaseSensor, SensorError

logger = logging.getLogger(__name__)

HUM_MIN = 20.0
HUM_MAX = 90.0
TEMP_MIN = 0.0
TEMP_MAX = 50.0
MIN_READ_INTERVAL_S = 2
GPIOCHIP = '/dev/gpiochip0'


class Dht11Sensor(BaseSensor):
    """Driver for DHT11 humidity + temperature sensor using gpiod."""

    def __init__(self, pin: str = "gpio17", location: str = "unknown",
                 use_mock: bool = False):
        super().__init__(name="humidity", pin=pin, enabled=True)
        self.location = location
        self.use_mock = use_mock
        self._humidity = None
        self._temperature = None
        self._last_read_time = 0

    def initialize(self) -> bool:
        """Initialize the sensor."""
        if self.use_mock:
            logger.info(f"DHT11 mock mode (pin={self.pin}, loc={self.location})")
            self._online = True
            return True

        try:
            chip = gpiod.Chip(GPIOCHIP)
            info = chip.get_info()
            logger.info(
                f"DHT11 initialized: {self.location} on {self.pin} "
                f"(gpiod chip={info.name}, {info.num_lines} lines)"
            )
            chip.close()
            self._online = True
            return True
        except Exception as e:
            logger.error(f"gpiod chip {GPIOCHIP} not accessible: {e}")
            logger.info("Falling back to mock mode.")
            self.use_mock = True
            self._online = True
            return True

    def read(self) -> dict:
        """Read humidity and temperature from DHT11."""
        now = time.time()
        if now - self._last_read_time < MIN_READ_INTERVAL_S:
            wait = MIN_READ_INTERVAL_S - (now - self._last_read_time)
            logger.debug(f"DHT11 too soon, waiting {wait:.1f}s")
            time.sleep(wait)

        if self.use_mock:
            return self._read_mock()

        return self._read_real()

    def _read_mock(self) -> dict:
        """Return mock sensor data."""
        import random
        humidity = round(random.uniform(40.0, 65.0), 1)
        temperature = round(random.uniform(20.0, 28.0), 1)
        self._humidity = humidity
        self._temperature = temperature
        self._last_read_time = time.time()
        return {"humidity": humidity, "temperature": temperature}

    def _read_real(self) -> dict:
        """Read from DHT11 using gpiod (libgpiod)."""
        _, line_num = self._gpio_mapping()

        chip = gpiod.Chip(GPIOCHIP)

        try:
            # Phase 1: Configure as output, start HIGH
            config = gpiod.LineSettings()
            config.direction = line.Direction.OUTPUT
            config.output_value = line.Value.ACTIVE
            req = chip.request_lines({line_num: config}, "dht11")

            # Start signal: LOW 18ms
            req.set_value(line_num, line.Value.INACTIVE)
            time.sleep(0.018)

            # HIGH 40us
            req.set_value(line_num, line.Value.ACTIVE)
            time.sleep(0.000040)

            # Phase 2: Switch to input with pull-down
            config.direction = line.Direction.INPUT
            config.bias = line.Bias.PULL_DOWN
            req.reconfigure_lines({line_num: config})

            # Phase 3: Read 40 bits
            data_bits = []
            for _ in range(40):
                # Wait for LOW (bit start)
                for _ in range(200):
                    if req.get_value(line_num) == line.Value.INACTIVE:
                        break
                    time.sleep(0.000001)

                # Measure HIGH duration
                start = time.monotonic()
                for _ in range(200):
                    if req.get_value(line_num) == line.Value.ACTIVE:
                        break
                    time.sleep(0.000001)
                duration = time.monotonic() - start

                # ~28us = bit 0, ~70us = bit 1 (threshold ~50us)
                data_bits.append(1 if duration > 0.000050 else 0)

            # Phase 4: Convert and validate
            data = []
            for i in range(0, 40, 8):
                byte = 0
                for j in range(8):
                    byte = (byte << 1) | data_bits[i + j]
                data.append(byte)

            if len(data) != 5:
                raise SensorError("DHT11 returned invalid data length")

            h_int, h_dec, t_int, t_dec, chk = data
            expected = (h_int + h_dec + t_int + t_dec) & 0xFF
            if chk != expected:
                raise SensorError(
                    f"DHT11 checksum mismatch: got {chk}, expected {expected}"
                )

            humidity = h_int + h_dec / 10.0
            temperature = t_int + t_dec / 10.0

            self._humidity = humidity
            self._temperature = temperature
            self._last_read_time = time.time()

            if not self.validate_reading(humidity, HUM_MIN, HUM_MAX):
                logger.warning(f"DHT11 humidity {humidity}% out of spec")
            if not self.validate_reading(temperature, TEMP_MIN, TEMP_MAX):
                logger.warning(f"DHT11 temperature {temperature}C out of spec")

            return {"humidity": humidity, "temperature": temperature}

        finally:
            try:
                req.release()
            except Exception:
                pass
            chip.close()

    def _gpio_mapping(self):
        """Map GPIO name to line number."""
        pin_map = {
            "gpio4": 4, "gpio17": 17, "gpio18": 18,
            "gpio19": 19, "gpio20": 20, "gpio21": 21,
            "gpio22": 22, "gpio23": 23, "gpio24": 24,
            "gpio25": 25, "gpio26": 26, "gpio27": 27,
        }
        return GPIOCHIP, pin_map.get(self.pin, 17)

    @property
    def online(self) -> bool:
        return self._online

    def get_humidity(self) -> float | None:
        return self._humidity

    def get_temperature(self) -> float | None:
        return self._temperature

    def __repr__(self) -> str:
        hum = f"{self._humidity}%" if self._humidity is not None else "--"
        temp = f"{self._temperature}C" if self._temperature is not None else "--"
        mode = "mock" if self.use_mock else "gpiod"
        return f"DHT11(loc={self.location}, hum={hum}, temp={temp}, mode={mode})"
