"""Shared fixtures: a clean environment, loopback listener and reading factory."""

from __future__ import annotations

import os
from dataclasses import replace
from datetime import datetime, timezone
from typing import Any, Callable, Iterator

import pytest

from fakes import STATION_ID, STATION_KEY
from sws12500_sensor_collector.config import Settings
from sws12500_sensor_collector.sensors import SensorReading
from sws12500_sensor_collector.server import StationServer

# Every application environment variable starts with one of these.
APP_ENV_PREFIXES = (
    "STATION_",
    "LISTEN_",
    "SENSOR_",
    "INFLUX_",
    "TLS_",
    "LOG_LEVEL",
)

SettingsFactory = Callable[..., Settings]


@pytest.fixture(autouse=True)
def clean_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """Remove all application environment variables for every test."""
    for name in list(os.environ):
        if name.startswith(APP_ENV_PREFIXES):
            monkeypatch.delenv(name)


@pytest.fixture
def base_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Set the minimal valid configuration."""
    monkeypatch.setenv("STATION_ID", STATION_ID)
    monkeypatch.setenv("STATION_KEY", STATION_KEY)


@pytest.fixture
def make_settings(monkeypatch: pytest.MonkeyPatch) -> SettingsFactory:
    """Factory for loopback ``Settings`` built from environment overrides.

    The listener binds to an ephemeral port on 127.0.0.1, so tests never
    need root and never collide with a running service.
    """

    def factory(**env: str) -> Settings:
        monkeypatch.setenv("STATION_ID", STATION_ID)
        monkeypatch.setenv("STATION_KEY", STATION_KEY)
        monkeypatch.setenv("LISTEN_HOST", "127.0.0.1")

        for name, value in env.items():
            monkeypatch.setenv(name, value)

        return replace(Settings.from_environment(), listen_port=0)

    return factory


@pytest.fixture
def server(make_settings: SettingsFactory) -> Iterator[StationServer]:
    """Listener on an ephemeral loopback port."""
    station_server = StationServer(make_settings())

    yield station_server

    station_server.server_close()


@pytest.fixture
def make_reading() -> Callable[..., SensorReading]:
    """Factory for ``SensorReading`` with sensible defaults."""

    def factory(**overrides: Any) -> SensorReading:
        values: dict[str, Any] = {
            "sensor_id": "ch1",
            "name": "Channel 1",
            "model": "SWS 12500",
            "locality": None,
            "reachable": True,
            "values": {"temperature": 21.5, "humidity": 45},
            "observed_at": datetime(2026, 1, 1, tzinfo=timezone.utc),
        }
        values.update(overrides)
        return SensorReading(**values)

    return factory
