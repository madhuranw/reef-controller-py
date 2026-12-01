"""FastAPI web server — dashboard + REST API."""

import logging
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, Body
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from controllers.temperature import TemperatureControllerError

logger = logging.getLogger(__name__)

app = FastAPI(title="Reef Controller", version="0.1.0")

TEMPLATES_DIR = Path(__file__).parent / "templates"
if TEMPLATES_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(TEMPLATES_DIR)), name="static")


# ------------------------------------------------------------------ #
# Controller integration
# ------------------------------------------------------------------ #
_controller_state = {
    "sensors": {},
    "actuators": {},
    "logger": None,
    "temp_controller": None,
}


def configure(controller_state: dict) -> None:
    """Inject controller objects into the API.

    Args:
        controller_state: Dict with keys 'sensors', 'actuators', 'logger'.
    """
    global _controller_state
    _controller_state.update(controller_state)
    logger.info("API configured with controller state")


@app.get("/", response_class=HTMLResponse)
async def dashboard():
    """Serve the main dashboard page."""
    index = TEMPLATES_DIR / "dashboard.html"
    if index.exists():
        return HTMLResponse(content=index.read_text(encoding="utf-8"))
    return HTMLResponse(content="<h1>Reef Controller</h1><p>Dashboard template not deployed</p>")


@app.get("/api/health")
async def health():
    """Health check endpoint."""
    return {"status": "healthy", "message": "Reef Controller is running"}


@app.get("/api/status")
async def status():
    """System health: CPU temp, uptime, process info."""
    import platform
    import psutil

    cpu_temp = None
    try:
        with open("/sys/class/thermal/thermal_zone0/temp") as f:
            cpu_temp = float(f.read().strip()) / 1000.0
    except Exception:
        pass

    return {
        "platform": platform.node(),
        "cpu_temp_c": round(cpu_temp, 1) if cpu_temp is not None else None,
        "memory_percent": psutil.virtual_memory().percent,
        "disk_percent": psutil.disk_usage("/").percent,
    }


# ------------------------------------------------------------------ #
# Sensor / Actuator helpers
# ------------------------------------------------------------------ #

def _get_current_temperatures() -> dict:
    """Read current temperature sensor values."""
    sensors = _controller_state.get("sensors", {})
    temps = {}
    for name, sensor in sensors.items():
        if hasattr(sensor, "read"):
            try:
                val = sensor.read()
                loc = getattr(sensor, "location", "unknown")
                temps[f"{name}_{loc}"] = round(val, 2)
            except Exception as e:
                logger.warning(f"Failed to read sensor {name}: {e}")
    return temps


def _get_current_humidity() -> Optional[dict]:
    """Read current humidity sensor values."""
    sensors = _controller_state.get("sensors", {})
    if "humidity" in sensors:
        h_sensor = sensors["humidity"]
        if hasattr(h_sensor, "read"):
            try:
                return h_sensor.read()
            except Exception as e:
                logger.warning(f"Failed to read humidity: {e}")
    return None


def _get_fan_state() -> dict:
    """Get current fan duty cycle and on/off state."""
    actuators = _controller_state.get("actuators", {})
    fan = actuators.get("fan")
    if fan is None:
        return {"duty_cycle": 0, "on": False}
    duty = getattr(fan, "duty_cycle", 0)
    return {"duty_cycle": round(duty, 1), "on": fan.is_on if hasattr(fan, "is_on") else duty > 0}


# ------------------------------------------------------------------ #
# Sensor / Control / Data endpoints
# ------------------------------------------------------------------ #

@app.get("/api/sensors")
async def sensors():
    """Current sensor readings."""
    result = {}
    temps = _get_current_temperatures()
    if temps:
        result["temperature"] = list(temps.values())[0]
    hum = _get_current_humidity()
    if hum:
        result["humidity"] = hum
    sensor_list = []
    for name, sensor in _controller_state.get("sensors", {}).items():
        sensor_list.append({
            "name": name,
            "online": getattr(sensor, "online", None),
            "last_value": getattr(sensor, "last_value", None),
            "error_count": getattr(sensor, "error_count", 0),
        })
    result["sensor_list"] = sensor_list
    return result


@app.post("/api/control/fan/duty")
async def set_fan_duty(body: dict = Body(default=None)):
    """Set the cooling fan duty cycle (0-100%)."""
    duty = body.get("duty", 0) if body else 0
    actuators = _controller_state.get("actuators", {})
    fan = actuators.get("fan")
    if fan is None:
        return JSONResponse(status_code=503, content={"error": "Fan not initialized"})
    if duty < 0 or duty > 100:
        return JSONResponse(status_code=400, content={"error": "Duty cycle must be 0-100"})
    try:
        fan.set_duty_cycle(float(duty))
        return {"duty_cycle": duty, "on": fan.is_on}
    except Exception as e:
        logger.error(f"Fan duty control failed: {e}")
        return JSONResponse(status_code=500, content={"error": str(e)})


@app.post("/api/control/fan/on")
async def fan_on():
    """Turn the fan on at max configured duty."""
    actuators = _controller_state.get("actuators", {})
    fan = actuators.get("fan")
    if fan is None:
        return JSONResponse(status_code=503, content={"error": "Fan not initialized"})
    try:
        fan.turn_on()
        return {"on": True}
    except Exception as e:
        return JSONResponse(status_code=500, content={"error": str(e)})


@app.post("/api/control/fan/off")
async def fan_off():
    """Turn the fan off."""
    actuators = _controller_state.get("actuators", {})
    fan = actuators.get("fan")
    if fan is None:
        return JSONResponse(status_code=503, content={"error": "Fan not initialized"})
    try:
        fan.turn_off()
        return {"off": True}
    except Exception as e:
        return JSONResponse(status_code=500, content={"error": str(e)})


@app.get("/api/control/actuators")
async def list_actuators():
    """List all actuators and their current state."""
    actuators = _controller_state.get("actuators", {})
    result = []
    for name, act in actuators.items():
        result.append({
            "name": name,
            "type": type(act).__name__,
            "online": getattr(act, "online", None),
            "state": getattr(act, "state", None),
        })
    return result


@app.get("/api/data/readings")
async def get_readings(limit: int = 50, metric: str = ""):
    """Get recent logged readings."""
    logger_obj = _controller_state.get("logger")
    if logger_obj is None:
        return JSONResponse(status_code=503, content={"error": "Logger not initialized"})
    readings = logger_obj.get_readings(limit=limit, metric=metric)
    return {"count": len(readings), "readings": readings}


@app.get("/api/data/stats")
async def get_stats(location: str = ""):
    """Get aggregate sensor statistics."""
    logger_obj = _controller_state.get("logger")
    if logger_obj is None:
        return JSONResponse(status_code=503, content={"error": "Logger not initialized"})
    loc = location if location else None
    stats = logger_obj.get_stats(location=loc)
    return stats


@app.get("/api/control/temperature")
async def get_temperature_control():
    """Get temperature controller status (mode, current temp, target)."""
    tc = _controller_state.get("temp_controller")
    if tc is None:
        return JSONResponse(status_code=503, content={"error": "Temp controller not initialized"})
    return {
        "mode": tc.mode,
        "current_temp_c": tc.current_temp,
        "current_duty": tc.current_duty,
        "manual_override": tc.manual_override,
    }


@app.post("/api/control/temperature/manual")
async def toggle_temperature_manual():
    """Toggle temperature controller between auto and manual mode."""
    tc = _controller_state.get("temp_controller")
    if tc is None:
        return JSONResponse(status_code=503, content={"error": "Temp controller not initialized"})
    # Toggle: if currently auto → manual, if manual → auto
    new_mode = not tc.manual_override
    tc.set_manual_override(new_mode)
    return {"mode": "manual" if new_mode else "auto", "manual_override": new_mode}


@app.get("/api/control/fan/duty")
async def get_fan_duty():
    """Get current fan duty cycle (GET request for dashboard polling)."""
    return _get_fan_state()


@app.get("/api/control/temperature/thresholds")
async def get_thresholds():
    """Get current temperature control thresholds."""
    tc = _controller_state.get("temp_controller")
    if tc is None:
        return JSONResponse(status_code=503, content={"error": "Temp controller not initialized"})
    return tc.get_thresholds()


@app.post("/api/control/temperature/thresholds")
async def update_thresholds(body: dict = Body(default=None)):
    """Update temperature control thresholds at runtime."""
    tc = _controller_state.get("temp_controller")
    if tc is None:
        return JSONResponse(status_code=503, content={"error": "Temp controller not initialized"})
    try:
        result = tc.update_thresholds(
            min_temp=body.get("min_temp") if body else None,
            target_temp=body.get("target_temp") if body else None,
            max_temp=body.get("max_temp") if body else None,
            min_speed=body.get("min_speed") if body else None,
            max_speed=body.get("max_speed") if body else None,
        )
        return result
    except TemperatureControllerError as e:
        return JSONResponse(status_code=400, content={"error": str(e)})
    except Exception as e:
        logger.error(f"Threshold update failed: {e}")
        return JSONResponse(status_code=500, content={"error": str(e)})
