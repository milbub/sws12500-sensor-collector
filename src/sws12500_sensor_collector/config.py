"""Runtime configuration loaded from environment variables."""

from __future__ import annotations

import logging
import math
import os
from dataclasses import dataclass
from typing import Mapping


LOGGER = logging.getLogger("sws12500-sensors")


# Sensor IDs used as the ``sensor_id`` tag and as keys of SENSOR_NAMES.
# The station console supports up to seven additional thermo-hygro
# sensors, one per channel.
OUTDOOR_SENSOR_ID = "outdoor"
INDOOR_SENSOR_ID = "indoor"
CHANNEL_COUNT = 7
CHANNEL_SENSOR_IDS = tuple(
    f"ch{channel}" for channel in range(1, CHANNEL_COUNT + 1)
)
SENSOR_IDS = (OUTDOOR_SENSOR_ID, INDOOR_SENSOR_ID, *CHANNEL_SENSOR_IDS)


# Log levels accepted in LOG_LEVEL, case-insensitively.
LOG_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL")
DEFAULT_LOG_LEVEL = "INFO"


def env_bool(name: str, default: bool = False) -> bool:
    """Read and validate a boolean environment variable."""
    value = os.getenv(name)

    if value is None:
        return default

    normalized = value.strip().lower()

    if normalized in {"1", "true", "yes", "on"}:
        return True

    if normalized in {"0", "false", "no", "off"}:
        return False

    raise ValueError(
        f"{name} must be one of: "
        "true, false, 1, 0, yes, no, on, off"
    )


def env_float(name: str, default: float) -> float:
    """Read and validate a floating-point environment variable."""
    value = os.getenv(name, "").strip()

    if not value:
        return default

    try:
        number = float(value)
    except ValueError as exc:
        raise ValueError(
            f"{name} must be a number; received {value!r}"
        ) from exc

    # float() also accepts "nan" and "inf", which no setting can use: they
    # slip through range checks and break duration arithmetic later.
    if not math.isfinite(number):
        raise ValueError(
            f"{name} must be a finite number; received {value!r}"
        )

    return number


def env_int(name: str, default: int) -> int:
    """Read and validate an integer environment variable."""
    value = os.getenv(name, "").strip()

    if not value:
        return default

    try:
        return int(value)
    except ValueError as exc:
        raise ValueError(
            f"{name} must be an integer; received {value!r}"
        ) from exc


def env_log_level(name: str) -> str:
    """Read and validate a log level; an empty value gives the default."""
    value = os.getenv(name, "").strip().upper()

    if not value:
        return DEFAULT_LOG_LEVEL

    if value not in LOG_LEVELS:
        raise ValueError(
            f"{name} must be one of: " + ", ".join(LOG_LEVELS)
            + f"; received {value!r}"
        )

    return value


def env_csv_set(name: str) -> frozenset[str]:
    """Read a comma-separated environment variable as a set."""
    return frozenset(
        item.strip()
        for item in os.getenv(name, "").split(",")
        if item.strip()
    )


def env_sensor_map(name: str) -> dict[str, str]:
    """Read ``sensor_id=value`` pairs separated by commas.

    Example: ``outdoor=Garden,ch1=Cellar``. Sensor IDs are case-insensitive;
    values keep their case and may contain spaces but not commas.
    """
    result: dict[str, str] = {}

    for item in os.getenv(name, "").split(","):
        entry = item.strip()

        if not entry:
            continue

        sensor_id, separator, value = entry.partition("=")
        sensor_id = sensor_id.strip().lower()
        value = value.strip()

        if not separator or not sensor_id or not value:
            raise ValueError(
                f"{name} must be a comma-separated list of "
                f"sensor_id=value pairs; received {entry!r}"
            )

        if sensor_id not in SENSOR_IDS:
            raise ValueError(
                f"{name} contains unknown sensor ID {sensor_id!r}. "
                "Known sensor IDs: " + ", ".join(SENSOR_IDS)
            )

        if sensor_id in result:
            raise ValueError(
                f"{name} contains sensor ID {sensor_id!r} more than once"
            )

        result[sensor_id] = value

    return result


@dataclass(frozen=True, slots=True)
class Settings:
    """Runtime configuration loaded from environment variables."""

    station_id: str
    station_key: str
    station_model: str

    # Where the station stands; empty when not configured.
    station_locality: str

    listen_host: str
    listen_port: int
    tls_cert_file: str
    tls_key_file: str
    station_timeout_seconds: float
    sensor_names: Mapping[str, str]

    influx_enabled: bool
    influx_dry_run: bool
    influx_url: str
    influx_token: str
    influx_org: str
    influx_bucket: str
    influx_measurement: str
    influx_ignored_fields: frozenset[str]
    influx_ignored_tags: frozenset[str]
    influx_recovery_hold_seconds: float
    influx_recovery_hold_min_unreachable_samples: int

    @classmethod
    def from_environment(cls) -> "Settings":
        """Create and validate settings from environment variables."""
        influx_dry_run = env_bool(
            "INFLUX_DRY_RUN",
            default=False,
        )
        requested_influx_enabled = env_bool(
            "INFLUX_ENABLED",
            default=False,
        )

        # Dry-run and real writes are mutually exclusive. Dry-run always wins.
        effective_influx_enabled = (
            requested_influx_enabled and not influx_dry_run
        )

        settings = cls(
            station_id=os.getenv(
                "STATION_ID",
                "",
            ).strip(),
            station_key=os.getenv(
                "STATION_KEY",
                "",
            ).strip(),
            station_model=os.getenv(
                "STATION_MODEL",
                "SWS 12500",
            ).strip(),
            station_locality=os.getenv(
                "STATION_LOCALITY",
                "",
            ).strip(),
            listen_host=os.getenv(
                "LISTEN_HOST",
                "0.0.0.0",
            ).strip(),
            listen_port=env_int(
                "LISTEN_PORT",
                default=80,
            ),
            tls_cert_file=os.getenv(
                "TLS_CERT_FILE",
                "",
            ).strip(),
            tls_key_file=os.getenv(
                "TLS_KEY_FILE",
                "",
            ).strip(),
            station_timeout_seconds=env_float(
                "STATION_TIMEOUT_SECONDS",
                default=300.0,
            ),
            sensor_names=env_sensor_map("SENSOR_NAMES"),
            influx_enabled=effective_influx_enabled,
            influx_dry_run=influx_dry_run,
            influx_url=os.getenv(
                "INFLUX_URL",
                "http://localhost:8086",
            ).strip(),
            influx_token=os.getenv(
                "INFLUX_TOKEN",
                "",
            ).strip(),
            influx_org=os.getenv(
                "INFLUX_ORG",
                "",
            ).strip(),
            influx_bucket=os.getenv(
                "INFLUX_BUCKET",
                "sensors",
            ).strip(),
            influx_measurement=os.getenv(
                "INFLUX_MEASUREMENT",
                "weather_station",
            ).strip(),
            influx_ignored_fields=env_csv_set(
                "INFLUX_IGNORED_FIELDS"
            ),
            influx_ignored_tags=env_csv_set(
                "INFLUX_IGNORED_TAGS"
            ),
            influx_recovery_hold_seconds=env_float(
                "INFLUX_RECOVERY_HOLD_SECONDS",
                default=1800.0,
            ),
            influx_recovery_hold_min_unreachable_samples=env_int(
                "INFLUX_RECOVERY_HOLD_MIN_UNREACHABLE_SAMPLES",
                default=2,
            ),
        )

        settings.validate()

        if influx_dry_run and requested_influx_enabled:
            LOGGER.warning(
                "INFLUX_DRY_RUN=true overrides INFLUX_ENABLED=true; "
                "no data will be sent to InfluxDB"
            )

        return settings

    def validate(self) -> None:
        """Validate configuration before opening sockets or connections."""
        if not self.station_id:
            raise ValueError(
                "STATION_ID is empty. "
                "Set it to the Station ID configured in the weather station."
            )

        if not self.station_key:
            raise ValueError(
                "STATION_KEY is empty. "
                "Set it to the Station key configured in the weather station."
            )

        if not self.station_model:
            raise ValueError(
                "STATION_MODEL must not be empty. "
                "Add model to INFLUX_IGNORED_TAGS to leave the tag out."
            )

        if not self.listen_host:
            raise ValueError("LISTEN_HOST must not be empty")

        if not 1 <= self.listen_port <= 65535:
            raise ValueError(
                "LISTEN_PORT must be between 1 and 65535"
            )

        if self.tls_key_file and not self.tls_cert_file:
            raise ValueError(
                "TLS_KEY_FILE is set, but TLS_CERT_FILE is empty. "
                "Set both to enable HTTPS, or neither."
            )

        if self.station_timeout_seconds < 0:
            raise ValueError(
                "STATION_TIMEOUT_SECONDS must not be negative"
            )

        if not self.influx_measurement:
            raise ValueError(
                "INFLUX_MEASUREMENT must not be empty"
            )

        if self.influx_recovery_hold_seconds < 0:
            raise ValueError(
                "INFLUX_RECOVERY_HOLD_SECONDS must not be negative"
            )

        if self.influx_recovery_hold_min_unreachable_samples < 1:
            raise ValueError(
                "INFLUX_RECOVERY_HOLD_MIN_UNREACHABLE_SAMPLES must be "
                "at least 1"
            )

        if self.influx_enabled:
            required_values = {
                "INFLUX_URL": self.influx_url,
                "INFLUX_TOKEN": self.influx_token,
                "INFLUX_ORG": self.influx_org,
                "INFLUX_BUCKET": self.influx_bucket,
            }

            missing = [
                name
                for name, value in required_values.items()
                if not value
            ]

            if missing:
                raise ValueError(
                    "InfluxDB is enabled, but these variables are empty: "
                    + ", ".join(missing)
                )
