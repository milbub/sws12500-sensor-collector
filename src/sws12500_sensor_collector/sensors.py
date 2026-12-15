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


STATION_MODEL = "SWS 12500"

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
    "pressure": lambda value: f"{value:.1f} hPa",
    "wind_speed": lambda value: f"wind {value:.2f} m/s",
    "wind_gust": lambda value: f"gust {value:.2f} m/s",
    "wind_direction": lambda value: f"direction {value}°",
    "rain_rate": lambda value: f"rain {value:.1f} mm/h",
    "rain_daily": lambda value: f"daily rain {value:.1f} mm",
    "solar_radiation": lambda value: f"solar {value:.1f} W/m²",
    "uv_index": lambda value: f"UV {value:.1f}",
}

AVAILABLE_FIELDS = frozenset(FIELD_FORMATS)


@dataclass(frozen=True, slots=True)
class SensorReading:
    """Normalized snapshot of one station sensor taken from one upload."""

    sensor_id: str
    name: str
    model: str | None
    room: str | None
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
        location = f", room={self.room}" if self.room else ""

        return (
            f"{self.name} "
            f"[{self.sensor_id}, {status}{location}]: "
            + ", ".join(values)
        )


class SensorTracker:
    """Turn the per-sensor values of each upload into readings.

    The station only reports sensors it currently receives. To make an
    outage visible, the tracker remembers every sensor that has reported
    values and returns an unreachable reading without values whenever such
    a sensor is missing from a later upload.

    State is kept in memory only: after a restart a sensor is known again
    once it reports its first values.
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

            if payload is not None and payload.values:
                if sensor_id not in self._known:
                    self._known.add(sensor_id)
                    LOGGER.info(
                        "Sensor %s (%s) reported its first values",
                        self._name(sensor_id),
                        sensor_id,
                    )

                readings.append(
                    self._reading(sensor_id, True, payload.values, observed_at)
                )
            elif sensor_id in self._known:
                readings.append(
                    self._reading(sensor_id, False, {}, observed_at)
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
        """Create a reading with the configured name and room."""
        return SensorReading(
            sensor_id=sensor_id,
            name=self._name(sensor_id),
            model=STATION_MODEL,
            room=self._settings.sensor_rooms.get(sensor_id),
            reachable=reachable,
            values=dict(values),
            observed_at=observed_at,
        )
