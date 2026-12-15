"""Shared fixtures: a clean environment and the minimal configuration."""

from __future__ import annotations

import os

import pytest

# Every application environment variable starts with one of these.
APP_ENV_PREFIXES = (
    "STATION_",
    "LISTEN_",
    "SENSOR_",
    "INFLUX_",
    "TLS_",
    "LOG_LEVEL",
)

STATION_ID = "test-station"
STATION_KEY = "test-key"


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
