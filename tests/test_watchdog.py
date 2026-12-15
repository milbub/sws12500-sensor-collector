"""Tests for station timeout detection (watchdog.py)."""

from __future__ import annotations

import logging

import pytest

from sws12500_sensor_collector.watchdog import StationWatchdog


@pytest.fixture(autouse=True)
def capture_info(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, logger="sws12500-sensors")


def test_quiet_before_the_timeout(caplog: pytest.LogCaptureFixture) -> None:
    watchdog = StationWatchdog(300, now=0)

    assert watchdog.check(now=299.9) is False
    assert watchdog.silent is False
    assert caplog.text == ""


def test_station_that_never_sent_anything(caplog: pytest.LogCaptureFixture) -> None:
    watchdog = StationWatchdog(300, now=1000)

    assert watchdog.check(now=1300) is True

    assert watchdog.silent is True
    assert "No data has been received from the station in the 5m 00s" in caplog.text
    assert "Station ID, Station key" in caplog.text


def test_station_that_stops_sending(caplog: pytest.LogCaptureFixture) -> None:
    watchdog = StationWatchdog(300, now=0)
    watchdog.record_upload(now=60)

    assert watchdog.check(now=359) is False
    assert watchdog.check(now=365) is True

    assert "The station has not sent any data for 5m 05s" in caplog.text
    assert "since the service started" not in caplog.text


def test_warns_only_once_per_outage(caplog: pytest.LogCaptureFixture) -> None:
    watchdog = StationWatchdog(300, now=0)

    for now in (300, 301, 900, 86400):
        assert watchdog.check(now=now) is True

    assert len(caplog.records) == 1


def test_recovery_is_reported_with_the_outage_duration(
    caplog: pytest.LogCaptureFixture,
) -> None:
    watchdog = StationWatchdog(300, now=0)
    watchdog.record_upload(now=10)
    watchdog.check(now=400)
    caplog.clear()

    watchdog.record_upload(now=3735)

    assert watchdog.silent is False
    assert caplog.text.count("\n") == 1
    assert "sending data again after 1h 02m 05s of silence" in caplog.text
    assert watchdog.check(now=3800) is False


def test_regular_uploads_log_nothing(caplog: pytest.LogCaptureFixture) -> None:
    watchdog = StationWatchdog(300, now=0)

    for now in range(60, 3600, 60):
        watchdog.record_upload(now=now)
        assert watchdog.check(now=now + 30) is False

    assert caplog.text == ""


def test_second_outage_warns_again(caplog: pytest.LogCaptureFixture) -> None:
    watchdog = StationWatchdog(300, now=0)
    watchdog.check(now=300)
    watchdog.record_upload(now=310)
    caplog.clear()

    assert watchdog.check(now=609) is False
    assert watchdog.check(now=610) is True
    assert "The station has not sent any data for 5m 00s" in caplog.text


def test_zero_timeout_disables_the_watchdog(caplog: pytest.LogCaptureFixture) -> None:
    watchdog = StationWatchdog(0, now=0)

    assert watchdog.enabled is False
    assert watchdog.check(now=10**9) is False

    watchdog.record_upload(now=10**9)
    assert caplog.text == ""


def test_uses_the_monotonic_clock_by_default() -> None:
    watchdog = StationWatchdog(3600)

    assert watchdog.enabled is True
    assert watchdog.check() is False

    watchdog.record_upload()
    assert watchdog.check() is False


def test_negative_timeout_is_rejected() -> None:
    with pytest.raises(ValueError, match="timeout_seconds"):
        StationWatchdog(-1)
