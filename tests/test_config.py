"""Tests for configuration loading (config.py)."""

from __future__ import annotations

import logging

import pytest

from sws12500_sensor_collector.config import (
    SENSOR_IDS,
    Settings,
    env_bool,
    env_csv_set,
    env_float,
    env_int,
    env_log_level,
    env_sensor_map,
)


class TestEnvHelpers:
    @pytest.mark.parametrize("raw", ["1", "true", " YES ", "On"])
    def test_env_bool_true(self, monkeypatch: pytest.MonkeyPatch, raw: str) -> None:
        monkeypatch.setenv("FLAG", raw)
        assert env_bool("FLAG") is True

    @pytest.mark.parametrize("raw", ["0", "false", "No", "off"])
    def test_env_bool_false(self, monkeypatch: pytest.MonkeyPatch, raw: str) -> None:
        monkeypatch.setenv("FLAG", raw)
        assert env_bool("FLAG", default=True) is False

    def test_env_bool_default_and_invalid(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv("FLAG", raising=False)
        assert env_bool("FLAG", default=True) is True

        monkeypatch.setenv("FLAG", "maybe")
        with pytest.raises(ValueError, match="FLAG must be one of"):
            env_bool("FLAG")

    def test_env_float(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv("NUM", raising=False)
        assert env_float("NUM", default=1.5) == 1.5

        monkeypatch.setenv("NUM", " ")
        assert env_float("NUM", default=1.5) == 1.5

        monkeypatch.setenv("NUM", "2.25")
        assert env_float("NUM", default=1.5) == 2.25

        monkeypatch.setenv("NUM", "abc")
        with pytest.raises(ValueError, match="NUM must be a number"):
            env_float("NUM", default=1.5)

    @pytest.mark.parametrize("value", ["nan", "NaN", "inf", "-inf", "Infinity"])
    def test_env_float_rejects_non_finite_values(
        self, monkeypatch: pytest.MonkeyPatch, value: str
    ) -> None:
        monkeypatch.setenv("NUM", value)

        with pytest.raises(ValueError, match="NUM must be a finite number"):
            env_float("NUM", default=1.5)

    def test_env_int(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("NUM", "3")
        assert env_int("NUM", default=1) == 3

        monkeypatch.setenv("NUM", "3.5")
        with pytest.raises(ValueError, match="NUM must be an integer"):
            env_int("NUM", default=1)

    def test_env_csv_set(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("LIST", " a, b ,,a ")
        assert env_csv_set("LIST") == frozenset({"a", "b"})

        monkeypatch.delenv("LIST")
        assert env_csv_set("LIST") == frozenset()


class TestEnvLogLevel:
    @pytest.mark.parametrize(
        "raw, expected",
        [
            ("DEBUG", "DEBUG"),
            ("debug", "DEBUG"),
            ("  Warning ", "WARNING"),
            ("ERROR", "ERROR"),
            ("critical", "CRITICAL"),
            ("INFO", "INFO"),
        ],
    )
    def test_valid(
        self, monkeypatch: pytest.MonkeyPatch, raw: str, expected: str
    ) -> None:
        monkeypatch.setenv("LOG_LEVEL", raw)
        assert env_log_level("LOG_LEVEL") == expected

    @pytest.mark.parametrize("raw", ["", "   "])
    def test_empty_gives_the_default(
        self, monkeypatch: pytest.MonkeyPatch, raw: str
    ) -> None:
        assert env_log_level("LOG_LEVEL") == "INFO"

        monkeypatch.setenv("LOG_LEVEL", raw)
        assert env_log_level("LOG_LEVEL") == "INFO"

    @pytest.mark.parametrize("raw", ["verbose", "10", "NOTSET", "INFO,DEBUG"])
    def test_invalid(self, monkeypatch: pytest.MonkeyPatch, raw: str) -> None:
        monkeypatch.setenv("LOG_LEVEL", raw)

        with pytest.raises(
            ValueError,
            match="LOG_LEVEL must be one of: DEBUG, INFO, WARNING, ERROR, CRITICAL",
        ):
            env_log_level("LOG_LEVEL")


class TestEnvSensorMap:
    def test_sensor_ids(self) -> None:
        assert SENSOR_IDS == (
            "outdoor",
            "indoor",
            "ch1",
            "ch2",
            "ch3",
            "ch4",
            "ch5",
            "ch6",
            "ch7",
        )

    def test_unset_or_empty(self, monkeypatch: pytest.MonkeyPatch) -> None:
        assert env_sensor_map("MAP") == {}

        monkeypatch.setenv("MAP", " , ")
        assert env_sensor_map("MAP") == {}

    def test_pairs(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("MAP", " outdoor = Garden ,CH1=Wine cellar,, ")

        assert env_sensor_map("MAP") == {
            "outdoor": "Garden",
            "ch1": "Wine cellar",
        }

    def test_value_may_contain_equals_sign(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("MAP", "indoor=a=b")

        assert env_sensor_map("MAP") == {"indoor": "a=b"}

    @pytest.mark.parametrize("raw", ["outdoor", "outdoor=", "=Garden", "ch1= "])
    def test_malformed_pair(self, monkeypatch: pytest.MonkeyPatch, raw: str) -> None:
        monkeypatch.setenv("MAP", raw)

        with pytest.raises(ValueError, match="MAP must be a comma-separated"):
            env_sensor_map("MAP")

    @pytest.mark.parametrize("raw", ["ch8=Attic", "ch0=Attic", "garden=Garden"])
    def test_unknown_sensor_id(self, monkeypatch: pytest.MonkeyPatch, raw: str) -> None:
        monkeypatch.setenv("MAP", raw)

        with pytest.raises(ValueError, match="MAP contains unknown sensor ID"):
            env_sensor_map("MAP")

    def test_duplicate_sensor_id(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("MAP", "ch1=Cellar,CH1=Attic")

        with pytest.raises(ValueError, match="'ch1' more than once"):
            env_sensor_map("MAP")


@pytest.mark.usefixtures("base_env")
class TestSettings:
    def test_defaults(self) -> None:
        settings = Settings.from_environment()

        assert settings.station_id == "test-station"
        assert settings.station_key == "test-key"
        assert settings.station_model == "SWS 12500"
        assert settings.listen_host == "0.0.0.0"
        assert settings.listen_port == 80
        assert settings.tls_cert_file == ""
        assert settings.tls_key_file == ""
        assert settings.station_timeout_seconds == 300.0
        assert settings.station_locality == ""
        assert settings.sensor_names == {}
        assert settings.influx_enabled is False
        assert settings.influx_dry_run is False
        assert settings.influx_url == "http://localhost:8086"
        assert settings.influx_bucket == "sensors"
        assert settings.influx_measurement == "weather_station"
        assert settings.influx_ignored_fields == frozenset()
        assert settings.influx_ignored_tags == frozenset()
        assert settings.influx_recovery_hold_seconds == 1800.0
        assert settings.influx_recovery_hold_min_unreachable_samples == 2

    @pytest.mark.parametrize("name", ["STATION_ID", "STATION_KEY"])
    def test_required_station_values(
        self, monkeypatch: pytest.MonkeyPatch, name: str
    ) -> None:
        monkeypatch.setenv(name, " ")

        with pytest.raises(ValueError, match=f"{name} is empty"):
            Settings.from_environment()

    def test_station_model(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("STATION_MODEL", " SWS 16600 ")
        assert Settings.from_environment().station_model == "SWS 16600"

        monkeypatch.setenv("STATION_MODEL", " ")
        with pytest.raises(ValueError, match="STATION_MODEL must not be empty"):
            Settings.from_environment()

    def test_tls_files(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("TLS_CERT_FILE", " /etc/ssl/collector.pem ")
        settings = Settings.from_environment()

        # The key may be stored in the certificate file.
        assert settings.tls_cert_file == "/etc/ssl/collector.pem"
        assert settings.tls_key_file == ""

        monkeypatch.setenv("TLS_KEY_FILE", "/etc/ssl/collector.key")
        assert Settings.from_environment().tls_key_file == "/etc/ssl/collector.key"

    def test_tls_key_requires_a_certificate(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("TLS_KEY_FILE", "/etc/ssl/collector.key")

        with pytest.raises(ValueError, match="TLS_CERT_FILE is empty"):
            Settings.from_environment()

    def test_listener(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("LISTEN_HOST", " 127.0.0.1 ")
        monkeypatch.setenv("LISTEN_PORT", "8080")

        settings = Settings.from_environment()

        assert settings.listen_host == "127.0.0.1"
        assert settings.listen_port == 8080

    def test_listen_host_must_not_be_empty(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("LISTEN_HOST", " ")

        with pytest.raises(ValueError, match="LISTEN_HOST must not be empty"):
            Settings.from_environment()

    @pytest.mark.parametrize("value", ["0", "-1", "65536"])
    def test_listen_port_range(
        self, monkeypatch: pytest.MonkeyPatch, value: str
    ) -> None:
        monkeypatch.setenv("LISTEN_PORT", value)

        with pytest.raises(ValueError, match="LISTEN_PORT must be between"):
            Settings.from_environment()

    def test_station_timeout(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("STATION_TIMEOUT_SECONDS", "0")
        assert Settings.from_environment().station_timeout_seconds == 0.0

        monkeypatch.setenv("STATION_TIMEOUT_SECONDS", "-1")
        with pytest.raises(ValueError, match="STATION_TIMEOUT_SECONDS"):
            Settings.from_environment()

    @pytest.mark.parametrize(
        "name", ["STATION_TIMEOUT_SECONDS", "INFLUX_RECOVERY_HOLD_SECONDS"]
    )
    @pytest.mark.parametrize("value", ["nan", "inf"])
    def test_durations_must_be_finite(
        self, monkeypatch: pytest.MonkeyPatch, name: str, value: str
    ) -> None:
        # nan would pass the "not negative" checks and silently disable the
        # watchdog or the hold; inf cannot be formatted as a duration.
        monkeypatch.setenv(name, value)

        with pytest.raises(ValueError, match=f"{name} must be a finite number"):
            Settings.from_environment()

    def test_station_locality(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("STATION_LOCALITY", "  Summer house ")
        assert Settings.from_environment().station_locality == "Summer house"

        # Unlike the model, the locality has no default and may stay empty.
        monkeypatch.setenv("STATION_LOCALITY", " ")
        assert Settings.from_environment().station_locality == ""

    def test_sensor_names(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("SENSOR_NAMES", "outdoor=Garden,ch1=Cellar")

        settings = Settings.from_environment()

        assert settings.sensor_names == {"outdoor": "Garden", "ch1": "Cellar"}

    def test_sensor_rooms_are_no_longer_a_setting(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # Not even validated: the variable is simply not read any more.
        monkeypatch.setenv("SENSOR_ROOMS", "not a valid map")

        settings = Settings.from_environment()

        assert not hasattr(settings, "sensor_rooms")

    def test_invalid_sensor_names(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("SENSOR_NAMES", "shed=Shed")

        with pytest.raises(ValueError, match="SENSOR_NAMES contains unknown"):
            Settings.from_environment()

    def test_influx_enabled_requires_connection_values(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("INFLUX_ENABLED", "true")

        with pytest.raises(ValueError, match="INFLUX_TOKEN, INFLUX_ORG"):
            Settings.from_environment()

    def test_influx_enabled(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("INFLUX_ENABLED", "true")
        monkeypatch.setenv("INFLUX_TOKEN", "t")
        monkeypatch.setenv("INFLUX_ORG", "home")

        settings = Settings.from_environment()

        assert settings.influx_enabled is True
        assert settings.influx_dry_run is False

    def test_dry_run_overrides_enabled(
        self,
        monkeypatch: pytest.MonkeyPatch,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        monkeypatch.setenv("INFLUX_ENABLED", "true")
        monkeypatch.setenv("INFLUX_DRY_RUN", "true")

        with caplog.at_level(logging.WARNING, logger="sws12500-sensors"):
            settings = Settings.from_environment()

        # No connection values are needed: dry-run never connects.
        assert settings.influx_enabled is False
        assert settings.influx_dry_run is True
        assert "INFLUX_DRY_RUN=true overrides INFLUX_ENABLED=true" in caplog.text

    def test_measurement_must_not_be_empty(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("INFLUX_MEASUREMENT", " ")

        with pytest.raises(ValueError, match="INFLUX_MEASUREMENT"):
            Settings.from_environment()

    def test_ignored_fields_and_tags(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("INFLUX_IGNORED_FIELDS", "dew_point, uv_index")
        monkeypatch.setenv("INFLUX_IGNORED_TAGS", "locality")

        settings = Settings.from_environment()

        assert settings.influx_ignored_fields == frozenset({"dew_point", "uv_index"})
        assert settings.influx_ignored_tags == frozenset({"locality"})

    def test_recovery_hold_validation(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("INFLUX_RECOVERY_HOLD_SECONDS", "-1")
        with pytest.raises(ValueError, match="INFLUX_RECOVERY_HOLD_SECONDS"):
            Settings.from_environment()

        monkeypatch.setenv("INFLUX_RECOVERY_HOLD_SECONDS", "0")
        monkeypatch.setenv("INFLUX_RECOVERY_HOLD_MIN_UNREACHABLE_SAMPLES", "0")
        with pytest.raises(
            ValueError, match="INFLUX_RECOVERY_HOLD_MIN_UNREACHABLE_SAMPLES"
        ):
            Settings.from_environment()
