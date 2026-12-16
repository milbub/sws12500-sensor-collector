"""Tests for readings, sensor tracking and output lines (sensors.py)."""

from __future__ import annotations

import logging
from datetime import datetime, timezone

from conftest import SettingsFactory
from fakes import pws_params, wslink_params
from sws12500_sensor_collector.protocol import SensorPayload, parse_pws, parse_wslink
from sws12500_sensor_collector.sensors import (
    AVAILABLE_FIELDS,
    SensorReading,
    SensorTracker,
)

NOW = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)
LATER = datetime(2026, 1, 1, 12, 1, tzinfo=timezone.utc)


def reading(**overrides: object) -> SensorReading:
    values: dict[str, object] = {
        "sensor_id": "outdoor",
        "name": "Outdoor",
        "model": "SWS 12500",
        "locality": None,
        "reachable": True,
        "values": {"temperature": 11.28, "humidity": 92},
        "observed_at": NOW,
    }
    values.update(overrides)
    return SensorReading(**values)  # type: ignore[arg-type]


class TestSensorReading:
    def test_measurement_fields_use_a_stable_order(self) -> None:
        fields = reading(
            values={"uv_index": 1.0, "humidity": 92, "temperature": 11.28}
        ).measurement_fields()

        assert list(fields) == ["temperature", "humidity", "uv_index"]

    def test_available_fields(self) -> None:
        assert AVAILABLE_FIELDS == {
            "temperature",
            "humidity",
            "dew_point",
            "heat_index",
            "wind_chill",
            "wbgt",
            "pressure",
            "wind_speed",
            "wind_gust",
            "wind_direction",
            "rain_rate",
            "rain_hourly",
            "rain_daily",
            "rain_weekly",
            "rain_monthly",
            "rain_yearly",
            "solar_radiation",
            "uv_index",
            "battery_ok",
        }

    def test_display_line_wslink(self, make_settings: SettingsFactory) -> None:
        tracker = SensorTracker(make_settings())
        outdoor, indoor, channel = tracker.readings(parse_wslink(wslink_params()), NOW)

        assert outdoor.display_line() == (
            "Outdoor [outdoor, online]: 11.30 °C, 92 % RH, dew point 10.10 °C, "
            "heat index 11.30 °C, wind chill 10.40 °C, WBGT 10.80 °C, "
            "wind 2.10 m/s, gust 4.00 m/s, direction 225°, rain 0.0 mm/h, "
            "hourly rain 0.2 mm, daily rain 1.2 mm, weekly rain 5.4 mm, "
            "monthly rain 20.1 mm, yearly rain 320.5 mm, solar 120.5 W/m², "
            "UV 1.0, battery ok"
        )
        assert indoor.display_line() == (
            "Indoor [indoor, online]: 22.40 °C, 44 % RH, 1013.3 hPa, battery ok"
        )
        assert channel.display_line() == (
            "Channel 1 [ch1, online]: 18.90 °C, 51 % RH, battery low"
        )

    def test_display_line_outdoor(self, make_settings: SettingsFactory) -> None:
        tracker = SensorTracker(make_settings())
        outdoor, indoor, channel = tracker.readings(parse_pws(pws_params()), NOW)

        assert outdoor.display_line() == (
            "Outdoor [outdoor, online]: 11.28 °C, 92 % RH, dew point 10.06 °C, "
            "wind 2.10 m/s, gust 4.02 m/s, direction 225°, rain 0.0 mm/h, "
            "daily rain 1.2 mm, solar 120.5 W/m², UV 1.0"
        )
        assert indoor.display_line() == (
            "Indoor [indoor, online]: 22.39 °C, 44 % RH, 1013.3 hPa"
        )
        assert channel.display_line() == (
            "Channel 1 [ch1, online]: 18.89 °C, 51 % RH"
        )

    def test_display_line_does_not_repeat_the_locality(self) -> None:
        line = reading(sensor_id="ch1", name="Cellar", locality="Home").display_line()

        assert line == "Cellar [ch1, online]: 11.28 °C, 92 % RH"

    def test_display_line_offline_without_values(self) -> None:
        line = reading(reachable=False, values={}).display_line()

        assert line == "Outdoor [outdoor, offline]: no measurements available"

    def test_display_line_formats_whole_and_negative_values(self) -> None:
        line = reading(values={"temperature": -9.5, "humidity": 7}).display_line()

        assert line == "Outdoor [outdoor, online]: -9.50 °C, 7 % RH"


class TestSensorTracker:
    def test_readings_of_one_upload(self, make_settings: SettingsFactory) -> None:
        tracker = SensorTracker(make_settings())

        readings = tracker.readings(parse_pws(pws_params()), NOW)

        assert [item.sensor_id for item in readings] == ["outdoor", "indoor", "ch1"]
        assert [item.name for item in readings] == ["Outdoor", "Indoor", "Channel 1"]
        assert all(item.reachable for item in readings)
        assert all(item.model == "SWS 12500" for item in readings)

    def test_configured_station_model(self, make_settings: SettingsFactory) -> None:
        tracker = SensorTracker(make_settings(STATION_MODEL="SWS 16600"))

        readings = tracker.readings(parse_pws(pws_params()), NOW)

        assert {item.model for item in readings} == {"SWS 16600"}
        assert all(item.locality is None for item in readings)
        assert all(item.observed_at == NOW for item in readings)
        assert readings[1].values == {
            "temperature": 22.39,
            "humidity": 44,
            "pressure": 1013.3,
        }

    def test_configured_names(self, make_settings: SettingsFactory) -> None:
        tracker = SensorTracker(
            make_settings(SENSOR_NAMES="outdoor=Garden,ch1=Cellar")
        )

        outdoor, indoor, channel = tracker.readings(parse_pws(pws_params()), NOW)

        assert (outdoor.name, indoor.name, channel.name) == (
            "Garden",
            "Indoor",
            "Cellar",
        )

    def test_locality_applies_to_every_sensor(
        self, make_settings: SettingsFactory
    ) -> None:
        tracker = SensorTracker(make_settings(STATION_LOCALITY="Summer house"))

        readings = tracker.readings(parse_pws(pws_params()), NOW)
        offline = tracker.readings(
            parse_pws(pws_params(soiltempf="", soilmoisture="")), NOW
        )

        assert len(readings) == 3
        assert {item.locality for item in readings} == {"Summer house"}
        # Unreachable readings carry it too.
        assert {item.locality for item in offline} == {"Summer house"}
        assert [item.reachable for item in offline] == [True, True, False]

    def test_missing_sensor_becomes_unreachable(
        self, make_settings: SettingsFactory
    ) -> None:
        tracker = SensorTracker(make_settings())
        tracker.readings(parse_pws(pws_params()), NOW)

        readings = tracker.readings(
            parse_pws(pws_params(soiltempf="", soilmoisture="")), LATER
        )

        assert [item.sensor_id for item in readings] == ["outdoor", "indoor", "ch1"]
        channel = readings[2]
        assert channel.reachable is False
        assert channel.values == {}
        assert channel.name == "Channel 1"
        assert channel.observed_at == LATER
        assert readings[0].reachable is True

    def test_sensor_that_never_reported_is_not_listed(
        self, make_settings: SettingsFactory
    ) -> None:
        tracker = SensorTracker(make_settings())
        without_channel = parse_pws(pws_params(soiltempf=None, soilmoisture=None))

        assert [
            item.sensor_id for item in tracker.readings(without_channel, NOW)
        ] == ["outdoor", "indoor"]
        assert [
            item.sensor_id for item in tracker.readings(without_channel, LATER)
        ] == ["outdoor", "indoor"]

    def test_sensor_is_reachable_again_when_it_reports(
        self, make_settings: SettingsFactory
    ) -> None:
        tracker = SensorTracker(make_settings())
        tracker.readings(parse_pws(pws_params()), NOW)
        tracker.readings(parse_pws(pws_params(soiltempf="", soilmoisture="")), NOW)

        channel = tracker.readings(parse_pws(pws_params()), LATER)[2]

        assert channel.reachable is True
        assert channel.values == {"temperature": 18.89, "humidity": 51}

    def test_partial_values_keep_the_sensor_reachable(
        self, make_settings: SettingsFactory
    ) -> None:
        tracker = SensorTracker(make_settings())

        outdoor = tracker.readings(
            parse_pws(pws_params(tempf="", UV="")), NOW
        )[0]

        assert outdoor.reachable is True
        assert "temperature" not in outdoor.values
        assert outdoor.values["humidity"] == 92

    def test_upload_without_values_lists_known_sensors_as_unreachable(
        self, make_settings: SettingsFactory
    ) -> None:
        tracker = SensorTracker(make_settings())

        assert tracker.readings([], NOW) == []

        tracker.readings(parse_pws(pws_params()), NOW)
        readings = tracker.readings([], LATER)

        assert [item.sensor_id for item in readings] == ["outdoor", "indoor", "ch1"]
        assert not any(item.reachable for item in readings)

    def test_payload_without_values_does_not_make_a_sensor_known(
        self, make_settings: SettingsFactory
    ) -> None:
        tracker = SensorTracker(make_settings())

        assert tracker.readings([SensorPayload("ch2", {})], NOW) == []

    def test_first_values_are_logged_once(
        self, make_settings: SettingsFactory, caplog
    ) -> None:
        tracker = SensorTracker(make_settings(SENSOR_NAMES="ch1=Cellar"))

        with caplog.at_level(logging.INFO, logger="sws12500-sensors"):
            tracker.readings(parse_pws(pws_params()), NOW)
            tracker.readings(parse_pws(pws_params()), LATER)

        assert caplog.text.count("reported its first values") == 3
        assert "Sensor Cellar (ch1) reported its first values" in caplog.text

    def test_reading_does_not_share_the_payload_dictionary(
        self, make_settings: SettingsFactory
    ) -> None:
        tracker = SensorTracker(make_settings())
        values = {"temperature": 20.0}

        item = tracker.readings([SensorPayload("ch1", values)], NOW)[0]
        values["temperature"] = 99.0

        assert item.values == {"temperature": 20.0}


class TestSensorTrackerConnectionFlags:
    def test_disconnected_channels_that_never_reported_are_not_listed(
        self, make_settings: SettingsFactory
    ) -> None:
        tracker = SensorTracker(make_settings())

        readings = tracker.readings(parse_wslink(wslink_params()), NOW)

        assert [item.sensor_id for item in readings] == ["outdoor", "indoor", "ch1"]
        assert all(item.reachable for item in readings)

    def test_connection_flag_makes_a_known_sensor_unreachable(
        self, make_settings: SettingsFactory
    ) -> None:
        tracker = SensorTracker(make_settings())
        tracker.readings(parse_wslink(wslink_params()), NOW)

        # The station keeps sending the last values of the lost sensor.
        readings = tracker.readings(parse_wslink(wslink_params(t1cn="0")), LATER)

        outdoor = readings[0]
        assert outdoor.sensor_id == "outdoor"
        assert outdoor.reachable is False
        assert outdoor.values["temperature"] == 11.3
        assert "[outdoor, offline]: 11.30 °C" in outdoor.display_line()
        assert readings[1].reachable is True

    def test_connected_flag_wins_over_missing_values(
        self, make_settings: SettingsFactory
    ) -> None:
        tracker = SensorTracker(make_settings())

        (channel,) = tracker.readings([SensorPayload("ch2", {}, connected=True)], NOW)

        assert channel.reachable is True
        assert channel.display_line() == (
            "Channel 2 [ch2, online]: no measurements available"
        )

    def test_values_without_a_flag_mean_reachable(
        self, make_settings: SettingsFactory
    ) -> None:
        tracker = SensorTracker(make_settings())

        readings = tracker.readings(parse_wslink(wslink_params(t1cn=None)), NOW)

        assert readings[0].sensor_id == "outdoor"
        assert readings[0].reachable is True

    def test_sensor_reconnects(self, make_settings: SettingsFactory) -> None:
        tracker = SensorTracker(make_settings())
        tracker.readings(parse_wslink(wslink_params()), NOW)
        tracker.readings(parse_wslink(wslink_params(t234c1cn="0")), NOW)

        channel = tracker.readings(parse_wslink(wslink_params()), LATER)[2]

        assert channel.sensor_id == "ch1"
        assert channel.reachable is True
