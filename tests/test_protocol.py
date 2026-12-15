"""Tests for upload parsing, authentication and unit conversion (protocol.py)."""

from __future__ import annotations

import pytest

from fakes import STATION_ID, STATION_KEY, pws_params
from sws12500_sensor_collector.protocol import (
    PWS_FIELDS,
    Protocol,
    SensorPayload,
    as_sent,
    credentials_match,
    fahrenheit_to_celsius,
    inches_to_mm,
    inhg_to_hpa,
    mph_to_ms,
    parse_number,
    parse_pws,
    parse_upload,
    redact_credentials,
    whole_number,
)


def by_sensor(payloads: list[SensorPayload]) -> dict[str, dict[str, int | float]]:
    return {payload.sensor_id: dict(payload.values) for payload in payloads}


class TestConversions:
    @pytest.mark.parametrize(
        ("fahrenheit", "celsius"),
        [
            (32.0, 0.0),
            (212.0, 100.0),
            (-40.0, -40.0),
            (0.0, -17.78),
            (52.3, 11.28),
            (52.4, 11.33),
            (50.1, 10.06),
            (72.3, 22.39),
            (66.0, 18.89),
            (14.9, -9.5),
        ],
    )
    def test_fahrenheit_to_celsius(self, fahrenheit: float, celsius: float) -> None:
        assert fahrenheit_to_celsius(fahrenheit) == celsius

    def test_temperature_keeps_tenth_of_fahrenheit_resolution(self) -> None:
        # Neighbouring 0.1 °F steps must stay distinguishable after
        # conversion; with one decimal several of them would collapse.
        converted = [fahrenheit_to_celsius(50.0 + step / 10) for step in range(50)]

        assert len(set(converted)) == len(converted)

    @pytest.mark.parametrize(
        ("inhg", "hpa"),
        [(29.92, 1013.2), (29.923, 1013.3), (30.0, 1015.9), (0.0, 0.0)],
    )
    def test_inhg_to_hpa(self, inhg: float, hpa: float) -> None:
        assert inhg_to_hpa(inhg) == hpa

    @pytest.mark.parametrize(
        ("mph", "ms"),
        [(0.0, 0.0), (1.0, 0.45), (4.7, 2.1), (9.0, 4.02), (22.4, 10.01)],
    )
    def test_mph_to_ms(self, mph: float, ms: float) -> None:
        assert mph_to_ms(mph) == ms

    @pytest.mark.parametrize(
        ("inches", "mm"),
        [(0.0, 0.0), (0.01, 0.3), (0.047, 1.2), (1.0, 25.4), (2.5, 63.5)],
    )
    def test_inches_to_mm(self, inches: float, mm: float) -> None:
        assert inches_to_mm(inches) == mm

    def test_values_without_conversion_keep_a_stable_type(self) -> None:
        assert whole_number(92.0) == 92
        assert isinstance(whole_number(92.0), int)
        assert whole_number(224.6) == 225
        assert as_sent(120) == 120.0
        assert isinstance(as_sent(120), float)


class TestParseNumber:
    @pytest.mark.parametrize(
        ("raw", "expected"),
        [("1.5", 1.5), (" 2 ", 2.0), ("-3", -3.0), ("0", 0.0), ("0.00", 0.0)],
    )
    def test_numbers(self, raw: str, expected: float) -> None:
        assert parse_number(raw) == expected

    @pytest.mark.parametrize("raw", [None, "", "  ", "abc", "1,5", "nan", "inf", "-inf"])
    def test_missing_or_invalid(self, raw: str | None) -> None:
        assert parse_number(raw) is None


class TestParsePws:
    def test_complete_upload_is_converted_to_metric(self) -> None:
        payloads = parse_pws(pws_params())

        assert [payload.sensor_id for payload in payloads] == [
            "outdoor",
            "indoor",
            "ch1",
        ]
        assert by_sensor(payloads) == {
            "outdoor": {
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
            "indoor": {
                "temperature": 22.39,
                "humidity": 44,
                "pressure": 1013.3,
            },
            "ch1": {
                "temperature": 18.89,
                "humidity": 51,
            },
        }

    def test_field_types_do_not_depend_on_how_the_value_is_written(self) -> None:
        values = by_sensor(
            parse_pws(
                pws_params(
                    tempf="50",
                    humidity="92.0",
                    winddir="225.4",
                    solarradiation="120",
                    UV="1",
                    baromin="30",
                )
            )
        )

        assert type(values["outdoor"]["temperature"]) is float
        assert values["outdoor"]["temperature"] == 10.0
        assert type(values["outdoor"]["humidity"]) is int
        assert type(values["outdoor"]["wind_direction"]) is int
        assert values["outdoor"]["wind_direction"] == 225
        assert type(values["outdoor"]["solar_radiation"]) is float
        assert type(values["outdoor"]["uv_index"]) is float
        assert type(values["indoor"]["pressure"]) is float

    def test_empty_or_invalid_value_yields_no_field(self) -> None:
        values = by_sensor(
            parse_pws(pws_params(tempf="", dewptf=" ", UV="--", humidity=None))
        )

        assert "temperature" not in values["outdoor"]
        assert "dew_point" not in values["outdoor"]
        assert "uv_index" not in values["outdoor"]
        assert "humidity" not in values["outdoor"]
        assert values["outdoor"]["wind_speed"] == 2.1

    def test_zero_is_a_value(self) -> None:
        values = by_sensor(
            parse_pws(pws_params(tempf="32", rainin="0", windspeedmph="0.0", UV="0"))
        )

        assert values["outdoor"]["temperature"] == 0.0
        assert values["outdoor"]["rain_rate"] == 0.0
        assert values["outdoor"]["wind_speed"] == 0.0
        assert values["outdoor"]["uv_index"] == 0.0

    def test_sensor_without_values_is_omitted(self) -> None:
        payloads = parse_pws(pws_params(soiltempf="", soilmoisture=None))

        assert [payload.sensor_id for payload in payloads] == ["outdoor", "indoor"]

    def test_upload_without_sensor_values(self) -> None:
        assert parse_pws({"ID": STATION_ID, "PASSWORD": STATION_KEY}) == []

    def test_channel_parameters(self) -> None:
        # The first channel has no number in its parameter names.
        assert PWS_FIELDS["soiltempf"].sensor_id == "ch1"
        assert PWS_FIELDS["soilmoisture"].sensor_id == "ch1"

        for channel in range(2, 8):
            assert PWS_FIELDS[f"soiltemp{channel}f"].sensor_id == f"ch{channel}"
            assert PWS_FIELDS[f"soilmoisture{channel}"].sensor_id == f"ch{channel}"

        assert "soiltemp8f" not in PWS_FIELDS

    def test_all_channels(self) -> None:
        params = {"soiltempf": "68", "soilmoisture": "40"}

        for channel in range(2, 8):
            params[f"soiltemp{channel}f"] = str(68 + channel)
            params[f"soilmoisture{channel}"] = str(40 + channel)

        values = by_sensor(parse_pws(params))

        assert list(values) == [f"ch{channel}" for channel in range(1, 8)]
        assert values["ch1"] == {"temperature": 20.0, "humidity": 40}
        assert values["ch7"] == {"temperature": 23.89, "humidity": 47}

    def test_unknown_parameters_are_ignored(self) -> None:
        values = by_sensor(parse_pws(pws_params(softwaretype="x", lowbatt="1")))

        assert set(values) == {"outdoor", "indoor", "ch1"}

    def test_parse_upload_dispatches_by_protocol(self) -> None:
        assert parse_upload(Protocol.PWS, pws_params()) == parse_pws(pws_params())


class TestCredentials:
    def test_match(self) -> None:
        assert credentials_match(
            pws_params(), Protocol.PWS, STATION_ID, STATION_KEY
        )

    @pytest.mark.parametrize(
        "overrides",
        [
            {"ID": "other"},
            {"PASSWORD": "other"},
            {"ID": None},
            {"PASSWORD": None},
            {"ID": ""},
            {"PASSWORD": ""},
            {"ID": STATION_ID.upper()},
            {"PASSWORD": STATION_KEY + " "},
            {"ID": STATION_KEY, "PASSWORD": STATION_ID},
        ],
    )
    def test_mismatch(self, overrides: dict[str, str | None]) -> None:
        assert not credentials_match(
            pws_params(**overrides), Protocol.PWS, STATION_ID, STATION_KEY
        )

    def test_non_ascii_credentials(self) -> None:
        params = {"ID": "stanice-č", "PASSWORD": "klíč"}

        assert credentials_match(params, Protocol.PWS, "stanice-č", "klíč")
        assert not credentials_match(params, Protocol.PWS, "stanice-c", "klíč")

    def test_redact_credentials(self) -> None:
        redacted = redact_credentials(pws_params(), Protocol.PWS)

        assert redacted["ID"] == "<redacted>"
        assert redacted["PASSWORD"] == "<redacted>"
        assert redacted["tempf"] == "52.3"
        assert STATION_ID not in str(redacted)
        assert STATION_KEY not in str(redacted)
