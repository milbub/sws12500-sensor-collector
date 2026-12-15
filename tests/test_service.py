"""Tests for upload processing, the service loop and the entry point (service.py)."""

from __future__ import annotations

import logging
import os
import signal
from typing import Iterator

import pytest

from conftest import SettingsFactory
from fakes import STATION_ID, STATION_KEY, pws_params, pws_target, send
from sws12500_sensor_collector import service
from sws12500_sensor_collector.sensors import SensorTracker
from sws12500_sensor_collector.server import StationServer
from sws12500_sensor_collector.service import serve_once


@pytest.fixture(autouse=True)
def reset_stop_event() -> Iterator[None]:
    """Keep the module-level stop flag from leaking between tests."""
    service.STOP_EVENT.clear()

    yield

    service.STOP_EVENT.clear()


@pytest.fixture
def tracker(server: StationServer) -> SensorTracker:
    return SensorTracker(server.settings)


def upload(
    server: StationServer,
    tracker: SensorTracker,
    target: str | None = None,
) -> int:
    """Send one upload through a complete ``serve_once`` cycle."""
    status, _, _ = send(
        pws_target() if target is None else target,
        server.port,
        lambda: serve_once(server, tracker),
    )

    return status


class TestServeOnce:
    def test_prints_one_line_per_sensor(
        self,
        server: StationServer,
        tracker: SensorTracker,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        assert upload(server, tracker) == 200

        assert capsys.readouterr().out.splitlines() == [
            "Outdoor [outdoor, online]: 11.28 °C, 92 % RH, dew point 10.06 °C, "
            "wind 2.10 m/s, gust 4.02 m/s, direction 225°, rain 0.0 mm/h, "
            "daily rain 1.2 mm, solar 120.5 W/m², UV 1.0",
            "Indoor [indoor, online]: 22.39 °C, 44 % RH, 1013.3 hPa",
            "Channel 1 [ch1, online]: 18.89 °C, 51 % RH",
        ]

    def test_missing_sensor_is_printed_as_offline(
        self,
        server: StationServer,
        tracker: SensorTracker,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        upload(server, tracker)
        capsys.readouterr()

        upload(server, tracker, pws_target(pws_params(soiltempf="", soilmoisture="")))

        assert capsys.readouterr().out.splitlines()[2] == (
            "Channel 1 [ch1, offline]: no measurements available"
        )

    def test_rejected_upload_prints_nothing(
        self,
        server: StationServer,
        tracker: SensorTracker,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        status = upload(server, tracker, pws_target(pws_params(PASSWORD="wrong")))

        assert status == 401
        assert capsys.readouterr().out == ""

    def test_upload_without_sensor_values_is_reported(
        self,
        server: StationServer,
        tracker: SensorTracker,
        capsys: pytest.CaptureFixture[str],
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        target = pws_target({"ID": STATION_ID, "PASSWORD": STATION_KEY})

        with caplog.at_level(logging.WARNING, logger="sws12500-sensors"):
            assert upload(server, tracker, target) == 200

        assert capsys.readouterr().out == ""
        assert "contained no sensor values" in caplog.text

    def test_failing_upload_does_not_stop_the_service(
        self,
        server: StationServer,
        tracker: SensorTracker,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        def broken(*_args: object) -> None:
            raise OSError("boom")

        monkeypatch.setattr(service, "parse_upload", broken)

        with caplog.at_level(logging.ERROR, logger="sws12500-sensors"):
            assert upload(server, tracker) == 200

        assert "Processing the upload from 127.0.0.1 failed" in caplog.text

        monkeypatch.undo()
        capsys.readouterr()
        assert upload(server, tracker) == 200
        assert "Outdoor [outdoor, online]" in capsys.readouterr().out

    def test_failing_listener_does_not_stop_the_service(
        self,
        server: StationServer,
        tracker: SensorTracker,
        monkeypatch: pytest.MonkeyPatch,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        def broken() -> None:
            raise OSError("boom")

        monkeypatch.setattr(server, "handle_request", broken)

        with caplog.at_level(logging.ERROR, logger="sws12500-sensors"):
            serve_once(server, tracker)

        assert "Handling a request failed" in caplog.text

    def test_debug_log_shows_the_upload_without_credentials(
        self,
        server: StationServer,
        tracker: SensorTracker,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        with caplog.at_level(logging.DEBUG, logger="sws12500-sensors"):
            upload(server, tracker)

        assert "PWS/WU upload from 127.0.0.1" in caplog.text
        assert "'tempf': '52.3'" in caplog.text
        assert STATION_ID not in caplog.text
        assert STATION_KEY not in caplog.text


class TestRun:
    def test_run_stops_when_requested_and_closes_the_listener(
        self,
        make_settings: SettingsFactory,
        monkeypatch: pytest.MonkeyPatch,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        created: list[StationServer] = []
        real_create_server = service.create_server

        def create_and_remember(settings: object) -> StationServer:
            created.append(real_create_server(settings))  # type: ignore[arg-type]
            return created[0]

        def stop_after_first_cycle(server: StationServer, *_args: object) -> None:
            service.STOP_EVENT.set()

        monkeypatch.setattr(service, "create_server", create_and_remember)
        monkeypatch.setattr(service, "serve_once", stop_after_first_cycle)

        with caplog.at_level(logging.INFO, logger="sws12500-sensors"):
            service.run(make_settings())

        assert "Listening for station uploads on 127.0.0.1 port" in caplog.text
        assert "Collector stopped" in caplog.text
        # A closed listening socket has no file descriptor any more.
        assert created[0].socket.fileno() == -1


class TestMain:
    def test_missing_configuration_returns_2(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        with caplog.at_level(logging.ERROR, logger="sws12500-sensors"):
            assert service.main() == 2

        assert "STATION_ID is empty" in caplog.text

    def test_bind_failure_returns_2(
        self,
        server: StationServer,
        monkeypatch: pytest.MonkeyPatch,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        monkeypatch.setenv("STATION_ID", STATION_ID)
        monkeypatch.setenv("STATION_KEY", STATION_KEY)
        monkeypatch.setenv("LISTEN_HOST", "127.0.0.1")
        monkeypatch.setenv("LISTEN_PORT", str(server.port))
        monkeypatch.setattr(service, "install_signal_handlers", lambda: None)

        with caplog.at_level(logging.ERROR, logger="sws12500-sensors"):
            assert service.main() == 2

        assert "Cannot listen on 127.0.0.1:" in caplog.text

    def test_unexpected_error_returns_1(
        self,
        base_env: None,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        def explode(_settings: object) -> None:
            raise KeyError("unexpected")

        monkeypatch.setattr(service, "install_signal_handlers", lambda: None)
        monkeypatch.setattr(service, "run", explode)

        assert service.main() == 1

    def test_clean_stop_returns_0(
        self,
        base_env: None,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr(service, "install_signal_handlers", lambda: None)
        monkeypatch.setattr(service, "run", lambda _settings: None)

        assert service.main() == 0


class TestSignals:
    @pytest.mark.parametrize("signum", [signal.SIGINT, signal.SIGTERM])
    def test_signal_requests_a_stop(self, signum: signal.Signals) -> None:
        previous = {
            number: signal.getsignal(number)
            for number in (signal.SIGINT, signal.SIGTERM)
        }

        try:
            service.install_signal_handlers()
            os.kill(os.getpid(), signum)

            assert service.STOP_EVENT.wait(timeout=5)
        finally:
            for number, handler in previous.items():
                signal.signal(number, handler)
