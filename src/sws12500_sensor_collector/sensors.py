"""Per-sensor readings built from station uploads and their output lines."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime
from typing import Callable, Mapping

from .config import (
    CHANNEL_SENSOR_IDS,
    INDOOR_SENSOR_ID,
    OUTDOOR_SENSOR_ID,
    SENSOR_IDS,
    Settings,
)
from .protocol import SensorPayload


LOGGER = logging.getLogger("sws12500-sensors")


DEFAULT_SENSOR_NAMES: Mapping[str, str] = {
    OUTDOOR_SENSOR_ID: "Outdoor",
    INDOOR_SENSOR_ID: "Indoor",
    **{
        sensor_id: f"Channel {channel}"
        for channel, sensor_id in enumerate(CHANNEL_SENSOR_IDS, start=1)
    },
}

# Every field a reading can carry, in output order, with the formatter used
# for the terminal line. The keys are the InfluxDB field names.
FIELD_FORMATS: Mapping[str, Callable[[int | float], str]] = {
    "temperature": lambda value: f"{value:.2f} °C",
    "humidity": lambda value: f"{value} % RH",
    "dew_point": lambda value: f"dew point {value:.2f} °C",
    "heat_index": lambda value: f"heat index {value:.2f} °C",
    "wind_chill": lambda value: f"wind chill {value:.2f} °C",
    "wbgt": lambda value: f"WBGT {value:.2f} °C",
    "pressure": lambda value: f"{value:.1f} hPa",
    "wind_speed": lambda value: f"wind {value:.2f} m/s",
    "wind_gust": lambda value: f"gust {value:.2f} m/s",
    "wind_direction": lambda value: f"direction {value}°",
    "rain_rate": lambda value: f"rain {value:.1f} mm/h",
    "rain_hourly": lambda value: f"hourly rain {value:.1f} mm",
    "rain_daily": lambda value: f"daily rain {value:.1f} mm",
    "rain_weekly": lambda value: f"weekly rain {value:.1f} mm",
    "rain_monthly": lambda value: f"monthly rain {value:.1f} mm",
    "rain_yearly": lambda value: f"yearly rain {value:.1f} mm",
    "solar_radiation": lambda value: f"solar {value:.1f} W/m²",
    "uv_index": lambda value: f"UV {value:.1f}",
    "battery_ok": lambda value: "battery ok" if value else "battery low",
}

AVAILABLE_FIELDS = frozenset(FIELD_FORMATS)


@dataclass(frozen=True, slots=True)
class SensorReading:
    """Normalized snapshot of one station sensor taken from one upload."""

    sensor_id: str
    name: str
    model: str | None

    # Where the station stands; the same for every sensor of one collector
    # and ``None`` when not configured.
    locality: str | None

    reachable: bool

    # Metric values keyed by InfluxDB field name; only measured values are
    # present.
    values: Mapping[str, int | float]

    # This timestamp is always UTC and is used for InfluxDB.
    observed_at: datetime

    def measurement_fields(self) -> dict[str, int | float]:
        """Return all available values suitable for InfluxDB fields.

        Reachability is intentionally not a field: readings of unreachable
        sensors are never written (see ``ReachabilityGate``).
        """
        return {
            name: self.values[name]
            for name in FIELD_FORMATS
            if name in self.values
        }

    def display_line(self) -> str:
        """Create a human-readable terminal output line."""
        values = [
            FIELD_FORMATS[name](value)
            for name, value in self.measurement_fields().items()
        ]

        if not values:
            values.append("no measurements available")

        status = "online" if self.reachable else "offline"

        return (
            f"{self.name} "
            f"[{self.sensor_id}, {status}]: "
            + ", ".join(values)
        )


class SensorTracker:
    """Turn the per-sensor values of each upload into readings.

    A sensor is reachable when the upload says it is connected (WSLink) or,
    when the upload does not say, when it carries at least one value of the
    sensor (PWS/WU reports only the sensors the console receives).

    To make an outage visible, the tracker remembers every sensor that has
    been reachable and returns an unreachable reading whenever such a
    sensor is disconnected or missing in a later upload. Sensors that were
    never reachable, such as unused channels, are not listed at all.

    State is kept in memory only: after a restart a sensor is known again
    once it reports for the first time.
    """

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._known: set[str] = set()

    def readings(
        self,
        payloads: list[SensorPayload],
        observed_at: datetime,
    ) -> list[SensorReading]:
        """Return one reading per reporting or known sensor."""
        by_sensor = {payload.sensor_id: payload for payload in payloads}
        readings: list[SensorReading] = []

        for sensor_id in SENSOR_IDS:
            payload = by_sensor.get(sensor_id)
            values = payload.values if payload is not None else {}

            if payload is not None and payload.connected is not None:
                reachable = payload.connected
            else:
                reachable = bool(values)

            if reachable:
                if sensor_id not in self._known:
                    self._known.add(sensor_id)
                    LOGGER.info(
                        "Sensor %s (%s) reported its first values",
                        self._name(sensor_id),
                        sensor_id,
                    )

                readings.append(
                    self._reading(sensor_id, True, values, observed_at)
                )
            elif sensor_id in self._known:
                # Values sent for a disconnected sensor are shown for
                # diagnostics; the reachability gate keeps them out of
                # InfluxDB.
                readings.append(
                    self._reading(sensor_id, False, values, observed_at)
                )

        return readings

    def _name(self, sensor_id: str) -> str:
        """Return the configured or default name of a sensor."""
        return (
            self._settings.sensor_names.get(sensor_id)
            or DEFAULT_SENSOR_NAMES[sensor_id]
        )

    def _reading(
        self,
        sensor_id: str,
        reachable: bool,
        values: Mapping[str, int | float],
        observed_at: datetime,
    ) -> SensorReading:
        """Create a reading with the configured name, model and locality."""
        return SensorReading(
            sensor_id=sensor_id,
            name=self._name(sensor_id),
            model=self._settings.station_model,
            locality=self._settings.station_locality or None,
            reachable=reachable,
            values=dict(values),
            observed_at=observed_at,
        )
