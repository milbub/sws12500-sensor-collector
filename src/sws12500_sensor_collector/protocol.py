"""Station upload protocols: authentication, parsing and unit conversion.

The station pushes its data as HTTP parameters, in one of two protocols:

* PWS/WU (Weather Underground) – SWS 12500 with firmware older than 3.0.
  Values are imperial; everything is converted to metric units here, so
  the rest of the application never sees an imperial value.
* WSLink – SWS 16600 and SWS 12500 with firmware 3.0 or newer. Values are
  already metric, and the station also reports whether each sensor is
  connected and whether its battery is low.

Both protocols produce the same field names and units.

The parameter mappings are derived from
https://github.com/schizza/SWS-12500-custom-component (MIT).
"""

from __future__ import annotations

import hmac
import logging
import math
from dataclasses import dataclass
from enum import Enum
from typing import Callable, Mapping

from .config import (
    CHANNEL_COUNT,
    INDOOR_SENSOR_ID,
    OUTDOOR_SENSOR_ID,
    SENSOR_IDS,
)


LOGGER = logging.getLogger("sws12500-sensors")


PWS_PATH = "/weatherstation/updateweatherstation.php"
WSLINK_PATH = "/data/upload.php"

# Parameters that carry the station credentials.
PWS_ID_PARAMETER = "ID"
PWS_KEY_PARAMETER = "PASSWORD"
WSLINK_ID_PARAMETER = "wsid"
WSLINK_KEY_PARAMETER = "wspw"

REDACTED = "<redacted>"

# No quantity the station measures comes anywhere near this magnitude; a
# larger number is a transmission glitch and would overflow an InfluxDB
# integer field.
MAX_PLAUSIBLE_MAGNITUDE = 1_000_000.0

# Values outside these limits are placeholders, not measurements. For a
# sensor without a hygrometer, such as a pool thermometer, a station can
# send a humidity of 255. Keyed by InfluxDB field name, so the limits hold
# for every sensor and both protocols.
FIELD_LIMITS: Mapping[str, tuple[float, float]] = {
    "humidity": (0.0, 100.0),
}


class Protocol(Enum):
    """Upload protocol spoken by the station."""

    PWS = "PWS/WU"
    WSLINK = "WSLink"


@dataclass(frozen=True, slots=True)
class ProtocolSpec:
    """How one protocol names its credentials."""

    id_parameter: str
    key_parameter: str


PROTOCOL_SPECS: Mapping[Protocol, ProtocolSpec] = {
    Protocol.PWS: ProtocolSpec(
        id_parameter=PWS_ID_PARAMETER,
        key_parameter=PWS_KEY_PARAMETER,
    ),
    Protocol.WSLINK: ProtocolSpec(
        id_parameter=WSLINK_ID_PARAMETER,
        key_parameter=WSLINK_KEY_PARAMETER,
    ),
}


CREDENTIAL_PARAMETERS = frozenset(
    parameter
    for spec in PROTOCOL_SPECS.values()
    for parameter in (spec.id_parameter, spec.key_parameter)
)


def fahrenheit_to_celsius(value: float) -> float:
    """Convert °F to °C, rounded to two decimals."""
    return round((value - 32.0) * 5.0 / 9.0, 2)


def inhg_to_hpa(value: float) -> float:
    """Convert inches of mercury to hPa, rounded to one decimal."""
    return round(value * 33.8639, 1)


def mph_to_ms(value: float) -> float:
    """Convert miles per hour to m/s, rounded to two decimals."""
    return round(value * 0.44704, 2)


def inches_to_mm(value: float) -> float:
    """Convert inches (or in/h) to mm (or mm/h), rounded to one decimal."""
    return round(value * 25.4, 1)


def two_decimals(value: float) -> float:
    """Round a value that is already metric to two decimals."""
    return round(float(value), 2)


def one_decimal(value: float) -> float:
    """Round a value that is already metric to one decimal."""
    return round(float(value), 1)


def whole_number(value: float) -> int:
    """Return a value that needs no conversion as an integer."""
    return int(round(value))


def as_sent(value: float) -> float:
    """Return a value that needs no conversion, always as a float.

    Keeping the type stable matters: InfluxDB rejects a point whose field
    type differs from the type already stored for that field.
    """
    return float(value)


def parse_number(raw: str | None) -> float | None:
    """Parse a numeric parameter; empty, invalid or absurd values give ``None``."""
    if raw is None:
        return None

    text = raw.strip()

    if not text:
        return None

    try:
        number = float(text)
    except ValueError:
        return None

    if not math.isfinite(number) or abs(number) > MAX_PLAUSIBLE_MAGNITUDE:
        return None

    return number


def within_limits(field: str, number: float) -> bool:
    """Return whether a value is possible for the given InfluxDB field."""
    limits = FIELD_LIMITS.get(field)

    return limits is None or limits[0] <= number <= limits[1]


@dataclass(frozen=True, slots=True)
class FieldSpec:
    """Where one upload parameter is stored and how it is converted."""

    sensor_id: str
    field: str
    convert: Callable[[float], int | float]


def _pws_channel_parameters(channel: int) -> tuple[str, str]:
    """Return the temperature and humidity parameters of a channel.

    The station reuses the Weather Underground soil parameters for its
    additional sensors: ``soiltempf`` / ``soilmoisture`` for the first
    one, ``soiltemp2f`` / ``soilmoisture2`` for the second, …

    The protocol ends at the fourth channel, so a sensor on channel 5 to 7
    is not sent at all. Their parameters are mapped by the same pattern
    only in case some firmware does send them.
    """
    suffix = "" if channel == 1 else str(channel)

    return f"soiltemp{suffix}f", f"soilmoisture{suffix}"


def _build_pws_fields() -> dict[str, FieldSpec]:
    """Build the PWS/WU parameter mapping."""
    outdoor = OUTDOOR_SENSOR_ID
    indoor = INDOOR_SENSOR_ID

    fields = {
        "tempf": FieldSpec(outdoor, "temperature", fahrenheit_to_celsius),
        "humidity": FieldSpec(outdoor, "humidity", whole_number),
        "dewptf": FieldSpec(outdoor, "dew_point", fahrenheit_to_celsius),
        "windspeedmph": FieldSpec(outdoor, "wind_speed", mph_to_ms),
        "windgustmph": FieldSpec(outdoor, "wind_gust", mph_to_ms),
        "winddir": FieldSpec(outdoor, "wind_direction", whole_number),
        "rainin": FieldSpec(outdoor, "rain_rate", inches_to_mm),
        "dailyrainin": FieldSpec(outdoor, "rain_daily", inches_to_mm),
        "solarradiation": FieldSpec(outdoor, "solar_radiation", as_sent),
        "UV": FieldSpec(outdoor, "uv_index", as_sent),
        "indoortempf": FieldSpec(indoor, "temperature", fahrenheit_to_celsius),
        "indoorhumidity": FieldSpec(indoor, "humidity", whole_number),
        "baromin": FieldSpec(indoor, "pressure", inhg_to_hpa),
    }

    for channel in range(1, CHANNEL_COUNT + 1):
        sensor_id = f"ch{channel}"
        temperature, humidity = _pws_channel_parameters(channel)
        fields[temperature] = FieldSpec(
            sensor_id, "temperature", fahrenheit_to_celsius
        )
        fields[humidity] = FieldSpec(sensor_id, "humidity", whole_number)

    return fields


def _build_wslink_fields() -> dict[str, FieldSpec]:
    """Build the WSLink parameter mapping.

    WSLink values are metric; they are only rounded like the converted
    PWS/WU values so both protocols store identical field types.
    """
    outdoor = OUTDOOR_SENSOR_ID
    indoor = INDOOR_SENSOR_ID

    fields = {
        "t1tem": FieldSpec(outdoor, "temperature", two_decimals),
        "t1hum": FieldSpec(outdoor, "humidity", whole_number),
        "t1dew": FieldSpec(outdoor, "dew_point", two_decimals),
        "t1heat": FieldSpec(outdoor, "heat_index", two_decimals),
        "t1chill": FieldSpec(outdoor, "wind_chill", two_decimals),
        "t1wbgt": FieldSpec(outdoor, "wbgt", two_decimals),
        "t1ws": FieldSpec(outdoor, "wind_speed", two_decimals),
        "t1wgust": FieldSpec(outdoor, "wind_gust", two_decimals),
        "t1wdir": FieldSpec(outdoor, "wind_direction", whole_number),
        "t1rainra": FieldSpec(outdoor, "rain_rate", one_decimal),
        "t1rainhr": FieldSpec(outdoor, "rain_hourly", one_decimal),
        "t1raindy": FieldSpec(outdoor, "rain_daily", one_decimal),
        "t1rainwy": FieldSpec(outdoor, "rain_weekly", one_decimal),
        "t1rainmth": FieldSpec(outdoor, "rain_monthly", one_decimal),
        "t1rainyr": FieldSpec(outdoor, "rain_yearly", one_decimal),
        "t1solrad": FieldSpec(outdoor, "solar_radiation", as_sent),
        "t1uvi": FieldSpec(outdoor, "uv_index", as_sent),
        "t1bat": FieldSpec(outdoor, "battery_ok", whole_number),
        "intem": FieldSpec(indoor, "temperature", two_decimals),
        "inhum": FieldSpec(indoor, "humidity", whole_number),
        "rbar": FieldSpec(indoor, "pressure", one_decimal),
        "inbat": FieldSpec(indoor, "battery_ok", whole_number),
    }

    for channel in range(1, CHANNEL_COUNT + 1):
        sensor_id = f"ch{channel}"
        prefix = f"t234c{channel}"
        fields[f"{prefix}tem"] = FieldSpec(sensor_id, "temperature", two_decimals)
        fields[f"{prefix}hum"] = FieldSpec(sensor_id, "humidity", whole_number)
        fields[f"{prefix}bat"] = FieldSpec(sensor_id, "battery_ok", whole_number)

    return fields


def _build_wslink_connections() -> dict[str, str]:
    """Map the WSLink connection flags to sensor IDs.

    A flag is ``1`` while the console receives the sensor. The console
    itself (``indoor``) has no flag.
    """
    connections = {"t1cn": OUTDOOR_SENSOR_ID}

    for channel in range(1, CHANNEL_COUNT + 1):
        connections[f"t234c{channel}cn"] = f"ch{channel}"

    return connections


PWS_FIELDS: Mapping[str, FieldSpec] = _build_pws_fields()
WSLINK_FIELDS: Mapping[str, FieldSpec] = _build_wslink_fields()
WSLINK_CONNECTIONS: Mapping[str, str] = _build_wslink_connections()


@dataclass(frozen=True, slots=True)
class SensorPayload:
    """Metric values of one sensor taken from one upload."""

    sensor_id: str
    values: Mapping[str, int | float]

    # Whether the station reports the sensor as connected; ``None`` when
    # the upload does not say (PWS/WU never does).
    connected: bool | None = None


def credentials_match(
    params: Mapping[str, str],
    protocol: Protocol,
    station_id: str,
    station_key: str,
) -> bool:
    """Return whether an upload carries the configured station ID and key.

    Both values are always compared, in constant time, so the response time
    does not reveal which one was wrong.
    """
    spec = PROTOCOL_SPECS[protocol]
    sent_id = params.get(spec.id_parameter, "")
    sent_key = params.get(spec.key_parameter, "")

    id_matches = hmac.compare_digest(
        sent_id.encode("utf-8"),
        station_id.encode("utf-8"),
    )
    key_matches = hmac.compare_digest(
        sent_key.encode("utf-8"),
        station_key.encode("utf-8"),
    )

    return id_matches and key_matches


def redact_credentials(params: Mapping[str, str]) -> dict[str, str]:
    """Return a copy of the parameters that is safe to log.

    The credential parameters of every protocol are hidden, whichever
    route the upload arrived on, in case a station sends both sets.
    """
    return {
        name: REDACTED if name in CREDENTIAL_PARAMETERS else value
        for name, value in params.items()
    }


def _collect(
    params: Mapping[str, str],
    fields: Mapping[str, FieldSpec],
) -> dict[str, dict[str, int | float]]:
    """Convert all known parameters and group the values by sensor."""
    values: dict[str, dict[str, int | float]] = {}

    for parameter, spec in fields.items():
        raw = params.get(parameter)
        number = parse_number(raw)

        if number is None:
            # A missing or empty value means "not measured"; it must never
            # become a zero.
            if raw is not None and raw.strip():
                LOGGER.debug(
                    "Ignoring non-numeric value %r of parameter %s",
                    raw,
                    parameter,
                )
            continue

        if not within_limits(spec.field, number):
            LOGGER.debug(
                "Ignoring out-of-range value %r of parameter %s",
                raw,
                parameter,
            )
            continue

        values.setdefault(spec.sensor_id, {})[spec.field] = spec.convert(number)

    return values


def parse_pws(params: Mapping[str, str]) -> list[SensorPayload]:
    """Split a PWS/WU upload into metric per-sensor values.

    Only sensors with at least one value are returned, ordered as
    ``SENSOR_IDS``.
    """
    values = _collect(params, PWS_FIELDS)

    return [
        SensorPayload(sensor_id=sensor_id, values=values[sensor_id])
        for sensor_id in SENSOR_IDS
        if sensor_id in values
    ]


def parse_wslink(params: Mapping[str, str]) -> list[SensorPayload]:
    """Split a WSLink upload into per-sensor values and connection states.

    A sensor is returned when it has at least one value or a connection
    flag, ordered as ``SENSOR_IDS``.
    """
    values = _collect(params, WSLINK_FIELDS)
    connected: dict[str, bool] = {}

    for parameter, sensor_id in WSLINK_CONNECTIONS.items():
        flag = parse_number(params.get(parameter))

        if flag is not None:
            connected[sensor_id] = flag == 1

    return [
        SensorPayload(
            sensor_id=sensor_id,
            values=values.get(sensor_id, {}),
            connected=connected.get(sensor_id),
        )
        for sensor_id in SENSOR_IDS
        if sensor_id in values or sensor_id in connected
    ]


def parse_upload(
    protocol: Protocol,
    params: Mapping[str, str],
) -> list[SensorPayload]:
    """Parse an authenticated upload of the given protocol."""
    if protocol is Protocol.PWS:
        return parse_pws(params)

    if protocol is Protocol.WSLINK:
        return parse_wslink(params)

    raise ValueError(f"Unsupported protocol: {protocol}")
