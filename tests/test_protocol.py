"""Tests for upload parsing, authentication and unit conversion (protocol.py)."""

from __future__ import annotations

import pytest

from fakes import STATION_ID, STATION_KEY, pws_params, wslink_params
from sws12500_sensor_collector.protocol import (
    PWS_FIELDS,
    WSLINK_CONNECTIONS,
    WSLINK_FIELDS,
    Protocol,
    SensorPayload,
    as_sent,
    credentials_match,
    fahrenheit_to_celsius,
    inches_to_mm,
    inhg_to_hpa,
    mph_to_ms,
    one_decimal,
    parse_number,
    parse_pws,
    parse_upload,
    parse_wslink,
    redact_credentials,
    two_decimals,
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

    def test_metric_values_are_only_rounded(self) -> None:
        assert two_decimals(11.279999) == 11.28
        assert type(two_decimals(11)) is float
        assert one_decimal(1013.25) == 1013.2
        assert one_decimal(0.26) == 0.3
        assert type(one_decimal(5)) is float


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

    @pytest.mark.parametrize("raw", ["1e308", "-1e308", "1000000.1", "99999999999999999999"])
    def test_absurd_magnitude_is_rejected(self, raw: str) -> None:
        assert parse_number(raw) is None

    def test_largest_plausible_values_are_kept(self) -> None:
        assert parse_number("1000000") == 1_000_000.0
        assert parse_number("-1000000") == -1_000_000.0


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

    def test_absurd_value_cannot_break_the_upload(self) -> None:
        values = by_sensor(
            parse_pws(pws_params(humidity="1e308", tempf="1e400", winddir="9e99"))
        )

        assert "humidity" not in values["outdoor"]
        assert "temperature" not in values["outdoor"]
        assert "wind_direction" not in values["outdoor"]
        assert values["outdoor"]["dew_point"] == 10.06

    def test_pool_sensor_has_a_temperature_only(self) -> None:
        # A pool thermometer measures no humidity; the station fills the
        # parameter with 255.
        values = by_sensor(
            parse_pws(pws_params(soiltemp2f="66.7", soilmoisture2="255"))
        )

        assert values["ch2"] == {"temperature": 19.28}
        assert values["ch1"] == {"temperature": 18.89, "humidity": 51}

    def test_placeholder_humidity_alone_is_not_a_reading(self) -> None:
        # Otherwise a sensor without any measurement would count as reachable.
        values = by_sensor(parse_pws(pws_params(soiltemp2f="", soilmoisture2="255")))

        assert "ch2" not in values

    @pytest.mark.parametrize("raw", ["-1", "100.5", "101", "255"])
    def test_impossible_humidity_yields_no_field(self, raw: str) -> None:
        values = by_sensor(
            parse_pws(pws_params(humidity=raw, indoorhumidity=raw, soilmoisture=raw))
        )

        assert "humidity" not in values["outdoor"]
        assert "humidity" not in values["indoor"]
        assert values["ch1"] == {"temperature": 18.89}

    @pytest.mark.parametrize(("raw", "expected"), [("0", 0), ("100", 100)])
    def test_humidity_limits_are_valid_values(self, raw: str, expected: int) -> None:
        values = by_sensor(parse_pws(pws_params(humidity=raw)))

        assert values["outdoor"]["humidity"] == expected

    def test_only_humidity_is_limited_to_percent(self) -> None:
        values = by_sensor(parse_pws(pws_params(winddir="255", solarradiation="255")))

        assert values["outdoor"]["wind_direction"] == 255
        assert values["outdoor"]["solar_radiation"] == 255.0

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


class TestParseWslink:
    def test_complete_upload(self) -> None:
        payloads = parse_wslink(wslink_params())

        assert [payload.sensor_id for payload in payloads] == [
            "outdoor",
            "indoor",
            "ch1",
            "ch2",
            "ch3",
        ]
        assert by_sensor(payloads) == {
            "outdoor": {
                "temperature": 11.3,
                "humidity": 92,
                "dew_point": 10.1,
                "heat_index": 11.3,
                "wind_chill": 10.4,
                "wbgt": 10.8,
                "wind_speed": 2.1,
                "wind_gust": 4.0,
                "wind_direction": 225,
                "rain_rate": 0.0,
                "rain_hourly": 0.2,
                "rain_daily": 1.2,
                "rain_weekly": 5.4,
                "rain_monthly": 20.1,
                "rain_yearly": 320.5,
                "solar_radiation": 120.5,
                "uv_index": 1.0,
                "battery_ok": 1,
            },
            "indoor": {
                "temperature": 22.4,
                "humidity": 44,
                "pressure": 1013.3,
                "battery_ok": 1,
            },
            "ch1": {
                "temperature": 18.9,
                "humidity": 51,
                "battery_ok": 0,
            },
            "ch2": {},
            "ch3": {},
        }

    def test_connection_flags(self) -> None:
        connected = {
            payload.sensor_id: payload.connected
            for payload in parse_wslink(wslink_params())
        }

        assert connected == {
            "outdoor": True,
            "indoor": None,  # the console has no connection flag
            "ch1": True,
            "ch2": False,
            "ch3": False,
        }

    @pytest.mark.parametrize(
        ("flag", "expected"),
        [("1", True), ("1.0", True), ("0", False), ("2", False), ("", None), ("x", None)],
    )
    def test_connection_flag_values(self, flag: str, expected: bool | None) -> None:
        (outdoor,) = [
            payload
            for payload in parse_wslink(wslink_params(t1cn=flag))
            if payload.sensor_id == "outdoor"
        ]

        assert outdoor.connected is expected

    def test_values_are_not_converted_but_types_match_pws(self) -> None:
        wslink = by_sensor(parse_wslink(wslink_params(t1tem="11", t1uvi="1", rbar="1013")))
        pws = by_sensor(parse_pws(pws_params()))

        assert wslink["outdoor"]["temperature"] == 11.0

        for sensor_id, values in pws.items():
            for field, value in values.items():
                assert type(wslink[sensor_id][field]) is type(value), (sensor_id, field)

    def test_empty_value_yields_no_field(self) -> None:
        values = by_sensor(parse_wslink(wslink_params(t1tem="", t1bat="", intem=None)))

        assert "temperature" not in values["outdoor"]
        assert "battery_ok" not in values["outdoor"]
        assert "temperature" not in values["indoor"]

    def test_impossible_humidity_yields_no_field(self) -> None:
        values = by_sensor(
            parse_wslink(wslink_params(t1hum="255", inhum="255", t234c1hum="255"))
        )

        assert "humidity" not in values["outdoor"]
        assert "humidity" not in values["indoor"]
        assert values["ch1"] == {"temperature": 18.9, "battery_ok": 0}

    def test_pool_sensor_has_no_humidity(self) -> None:
        # WSLink leaves the humidity of a pool sensor (type 3) out.
        (pool,) = parse_wslink(
            {"t234c5cn": "1", "t234c5tem": "27.4", "t234c5bat": "1", "t234c5tp": "3"}
        )

        assert pool.sensor_id == "ch5"
        assert pool.connected is True
        assert pool.values == {"temperature": 27.4, "battery_ok": 1}

    def test_sensor_without_values_and_flag_is_omitted(self) -> None:
        payloads = parse_wslink({"intem": "20", "inhum": "40"})

        assert [payload.sensor_id for payload in payloads] == ["indoor"]

    def test_channel_parameters(self) -> None:
        for channel in range(1, 8):
            sensor_id = f"ch{channel}"
            assert WSLINK_FIELDS[f"t234c{channel}tem"].sensor_id == sensor_id
            assert WSLINK_FIELDS[f"t234c{channel}hum"].sensor_id == sensor_id
            assert WSLINK_FIELDS[f"t234c{channel}bat"].sensor_id == sensor_id
            assert WSLINK_CONNECTIONS[f"t234c{channel}cn"] == sensor_id

        assert WSLINK_CONNECTIONS["t1cn"] == "outdoor"
        assert "t234c8tem" not in WSLINK_FIELDS

    def test_both_protocols_use_the_same_field_names(self) -> None:
        pws_fields = {(spec.sensor_id, spec.field) for spec in PWS_FIELDS.values()}
        wslink_fields = {(spec.sensor_id, spec.field) for spec in WSLINK_FIELDS.values()}

        assert pws_fields <= wslink_fields

    def test_parse_upload_dispatches_by_protocol(self) -> None:
        assert parse_upload(Protocol.WSLINK, wslink_params()) == parse_wslink(
            wslink_params()
        )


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

    def test_wslink_uses_its_own_parameters(self) -> None:
        assert credentials_match(
            wslink_params(), Protocol.WSLINK, STATION_ID, STATION_KEY
        )
        assert not credentials_match(
            wslink_params(wspw="other"), Protocol.WSLINK, STATION_ID, STATION_KEY
        )
        # Credentials under the names of the other protocol do not count.
        assert not credentials_match(
            pws_params(), Protocol.WSLINK, STATION_ID, STATION_KEY
        )
        assert not credentials_match(
            wslink_params(), Protocol.PWS, STATION_ID, STATION_KEY
        )

    def test_redact_wslink_credentials(self) -> None:
        redacted = redact_credentials(wslink_params())

        assert redacted["wsid"] == "<redacted>"
        assert redacted["wspw"] == "<redacted>"
        assert redacted["t1tem"] == "11.3"

    def test_redaction_covers_the_credentials_of_every_protocol(self) -> None:
        mixed = {**pws_params(), **wslink_params()}

        redacted = redact_credentials(mixed)

        assert STATION_ID not in str(redacted)
        assert STATION_KEY not in str(redacted)

    def test_redact_credentials(self) -> None:
        redacted = redact_credentials(pws_params())

        assert redacted["ID"] == "<redacted>"
        assert redacted["PASSWORD"] == "<redacted>"
        assert redacted["tempf"] == "52.3"
        assert STATION_ID not in str(redacted)
        assert STATION_KEY not in str(redacted)
