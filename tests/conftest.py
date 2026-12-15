"""Shared fixtures: a clean environment and the minimal configuration."""

from __future__ import annotations

import os
from dataclasses import replace
from typing import Callable, Iterator

import pytest

from fakes import STATION_ID, STATION_KEY
from sws12500_sensor_collector.config import Settings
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
