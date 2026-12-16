"""Tests for InfluxDB point creation, dry-run and writing (influx.py)."""

from __future__ import annotations

import logging
from typing import Any, Callable

import pytest

from conftest import SettingsFactory
from sws12500_sensor_collector.influx import InfluxOutput
from sws12500_sensor_collector.sensors import SensorReading

ReadingFactory = Callable[..., SensorReading]

# 2026-01-01T00:00:00Z in nanoseconds, the timestamp of ``make_reading``.
TIMESTAMP = "1767225600000000000"


class RecordingWriteApi:
    def __init__(self) -> None:
        self.writes: list[dict[str, Any]] = []

    def write(self, **kwargs: Any) -> None:
        self.writes.append(kwargs)


class RecordingClient:
    """Stand-in for ``influxdb_client.InfluxDBClient``."""

    instances: list["RecordingClient"] = []

    def __init__(self, **kwargs: Any) -> None:
        self.kwargs = kwargs
        self.write_api_instance = RecordingWriteApi()
        self.closed = False
        RecordingClient.instances.append(self)

    def write_api(self, **_kwargs: Any) -> RecordingWriteApi:
        return self.write_api_instance

    def close(self) -> None:
        self.closed = True


@pytest.fixture
def recording_client(monkeypatch: pytest.MonkeyPatch) -> type[RecordingClient]:
    RecordingClient.instances = []
    monkeypatch.setattr("influxdb_client.InfluxDBClient", RecordingClient)
    return RecordingClient


def test_disabled_output_does_nothing(
    make_settings: SettingsFactory,
    make_reading: ReadingFactory,
    recording_client: type[RecordingClient],
    capsys: pytest.CaptureFixture[str],
) -> None:
    influx = InfluxOutput(make_settings())

    influx.process([make_reading()])

    assert influx.active is False
    assert recording_client.instances == []
    assert capsys.readouterr().out == ""


def test_dry_run_prints_line_protocol_without_connecting(
    make_settings: SettingsFactory,
    make_reading: ReadingFactory,
    recording_client: type[RecordingClient],
    capsys: pytest.CaptureFixture[str],
) -> None:
    influx = InfluxOutput(make_settings(INFLUX_DRY_RUN="true"))

    influx.process(
        [
            make_reading(
                sensor_id="ch1",
                name="Wine cellar",
                locality="Summer house",
                values={"temperature": 18.89, "humidity": 51},
            )
        ]
    )

    assert influx.dry_run is True
    assert influx.enabled is False
    assert recording_client.instances == []
    assert capsys.readouterr().out == (
        "INFLUX RAW DATA: weather_station,locality=Summer\\ house,"
        "model=SWS\\ 12500,name=Wine\\ cellar,sensor_id=ch1 "
        f"humidity=51i,temperature=18.89 {TIMESTAMP}\n"
    )


def test_outdoor_point_types(
    make_settings: SettingsFactory, make_reading: ReadingFactory
) -> None:
    influx = InfluxOutput(make_settings(INFLUX_DRY_RUN="true"))

    line = influx.create_point(
        make_reading(
            sensor_id="outdoor",
            name="Outdoor",
            values={
                "temperature": 11.28,
                "humidity": 92,
                "dew_point": 10.06,
                "wind_speed": 2.1,
                "wind_gust": 4.02,
                "wind_direction": 225,
                "rain_rate": 0.0,
                "rain_daily": 1.2,
                "solar_radiation": 120.5,
                "uv_index": 1.0,
            },
        )
    ).to_line_protocol()

    # Integers carry the "i" suffix; everything else is a float even when
    # its value is whole, so a field never changes its type.
    assert line == (
        "weather_station,model=SWS\\ 12500,name=Outdoor,sensor_id=outdoor "
        "dew_point=10.06,humidity=92i,rain_daily=1.2,rain_rate=0,"
        "solar_radiation=120.5,temperature=11.28,uv_index=1,"
        "wind_direction=225i,wind_gust=4.02,wind_speed=2.1 "
        f"{TIMESTAMP}"
    )


def test_point_has_no_reachable_field(
    make_settings: SettingsFactory, make_reading: ReadingFactory
) -> None:
    influx = InfluxOutput(make_settings(INFLUX_DRY_RUN="true"))

    line = influx.create_point(make_reading()).to_line_protocol()

    assert "reachable" not in line


def test_ignored_fields_and_tags(
    make_settings: SettingsFactory, make_reading: ReadingFactory
) -> None:
    influx = InfluxOutput(
        make_settings(
            INFLUX_DRY_RUN="true",
            INFLUX_MEASUREMENT="weather",
            INFLUX_IGNORED_FIELDS="humidity",
            INFLUX_IGNORED_TAGS="model,name",
        )
    )

    line = influx.create_point(make_reading()).to_line_protocol()

    assert line == f"weather,sensor_id=ch1 temperature=21.5 {TIMESTAMP}"


def test_locality_tag_is_left_out_when_not_configured(
    make_settings: SettingsFactory, make_reading: ReadingFactory
) -> None:
    influx = InfluxOutput(make_settings(INFLUX_DRY_RUN="true"))

    line = influx.create_point(make_reading(locality=None)).to_line_protocol()

    assert line == (
        "weather_station,model=SWS\\ 12500,name=Channel\\ 1,sensor_id=ch1 "
        f"humidity=45i,temperature=21.5 {TIMESTAMP}"
    )


def test_locality_tag_can_be_ignored(
    make_settings: SettingsFactory, make_reading: ReadingFactory
) -> None:
    influx = InfluxOutput(
        make_settings(INFLUX_DRY_RUN="true", INFLUX_IGNORED_TAGS="locality")
    )

    line = influx.create_point(make_reading(locality="Home")).to_line_protocol()

    assert "locality" not in line


def test_room_is_not_a_known_tag(
    make_settings: SettingsFactory, caplog: pytest.LogCaptureFixture
) -> None:
    assert "room" not in InfluxOutput.AVAILABLE_TAGS
    assert "locality" in InfluxOutput.AVAILABLE_TAGS

    with caplog.at_level(logging.WARNING, logger="sws12500-sensors"):
        InfluxOutput(make_settings(INFLUX_IGNORED_TAGS="room"))

    assert "room" in caplog.text


def test_point_skipped_when_no_fields_remain(
    make_settings: SettingsFactory,
    make_reading: ReadingFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    influx = InfluxOutput(
        make_settings(
            INFLUX_DRY_RUN="true",
            INFLUX_IGNORED_FIELDS="temperature,humidity",
        )
    )

    assert influx.create_point(make_reading()) is None
    assert "no fields remain" in caplog.text


def test_reading_without_values_creates_no_point(
    make_settings: SettingsFactory,
    make_reading: ReadingFactory,
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    influx = InfluxOutput(make_settings(INFLUX_DRY_RUN="true"))

    influx.process([make_reading(values={})])

    assert capsys.readouterr().out == ""
    # Nothing was filtered out, so the configuration is not to blame.
    assert caplog.text == ""


def test_battery_state_is_an_integer_field(
    make_settings: SettingsFactory, make_reading: ReadingFactory
) -> None:
    influx = InfluxOutput(make_settings(INFLUX_DRY_RUN="true"))

    line = influx.create_point(
        make_reading(values={"temperature": 18.9, "battery_ok": 0})
    ).to_line_protocol()

    assert "battery_ok=0i,temperature=18.9 " in line


def test_unknown_ignored_names_are_reported(
    make_settings: SettingsFactory, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.WARNING, logger="sws12500-sensors"):
        InfluxOutput(
            make_settings(
                INFLUX_IGNORED_FIELDS="reachable,temperature",
                INFLUX_IGNORED_TAGS="location",
            )
        )

    assert "INFLUX_IGNORED_FIELDS contains unknown fields: reachable" in caplog.text
    assert "INFLUX_IGNORED_TAGS contains unknown tags: location" in caplog.text
    assert "wind_speed" in caplog.text  # the available fields are listed


def test_writes_points_to_influxdb(
    make_settings: SettingsFactory,
    make_reading: ReadingFactory,
    recording_client: type[RecordingClient],
) -> None:
    influx = InfluxOutput(
        make_settings(
            INFLUX_ENABLED="true",
            INFLUX_URL="http://influx:8086",
            INFLUX_TOKEN="secret",
            INFLUX_ORG="home",
            INFLUX_BUCKET="weather",
        )
    )

    influx.process([make_reading(sensor_id="outdoor"), make_reading(sensor_id="ch1")])
    influx.close()

    [client] = recording_client.instances
    assert client.kwargs == {
        "url": "http://influx:8086",
        "token": "secret",
        "org": "home",
    }
    [write] = client.write_api_instance.writes
    assert write["bucket"] == "weather"
    assert write["org"] == "home"
    assert len(write["record"]) == 2
    assert client.closed is True


def test_empty_readings_are_not_written(
    make_settings: SettingsFactory,
    recording_client: type[RecordingClient],
) -> None:
    influx = InfluxOutput(
        make_settings(
            INFLUX_ENABLED="true",
            INFLUX_TOKEN="secret",
            INFLUX_ORG="home",
        )
    )

    influx.process([])

    assert recording_client.instances[0].write_api_instance.writes == []
