"""Tests for upload processing, the service loop and the entry point (service.py)."""

from __future__ import annotations

import logging
import os
import signal
import time
from typing import Iterator

import pytest

from conftest import SettingsFactory
from fakes import (
    STATION_ID,
    STATION_KEY,
    pws_params,
    pws_target,
    send,
    wslink_params,
    wslink_target,
)
from sws12500_sensor_collector import service
from sws12500_sensor_collector.reachability import ReachabilityGate
from sws12500_sensor_collector.server import StationServer
from sws12500_sensor_collector.service import Pipeline, serve_once
from sws12500_sensor_collector.watchdog import StationWatchdog

CHANNEL_MISSING = {"soiltempf": "", "soilmoisture": ""}


@pytest.fixture(autouse=True)
def reset_stop_event() -> Iterator[None]:
    """Keep the module-level stop flag from leaking between tests."""
    service.STOP_EVENT.clear()

    yield

    service.STOP_EVENT.clear()


@pytest.fixture
def pipeline(server: StationServer) -> Pipeline:
    """Processing chain with InfluxDB output switched off."""
    return Pipeline.from_settings(server.settings)


@pytest.fixture
def dry_run_pipeline(make_settings: SettingsFactory) -> Pipeline:
    """Processing chain that prints line protocol instead of writing."""
    return Pipeline.from_settings(make_settings(INFLUX_DRY_RUN="true"))


def upload(
    server: StationServer,
    pipeline: Pipeline,
    target: str | None = None,
) -> int:
    """Send one upload through a complete ``serve_once`` cycle."""
    status, _, _ = send(
        pws_target() if target is None else target,
        server.port,
        lambda: serve_once(server, pipeline),
    )

    return status


def raw_lines(output: str) -> list[str]:
    return [line for line in output.splitlines() if line.startswith("INFLUX RAW")]


class TestServeOnce:
    def test_prints_one_line_per_sensor(
        self,
        server: StationServer,
        pipeline: Pipeline,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        assert upload(server, pipeline) == 200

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
        pipeline: Pipeline,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        upload(server, pipeline)
        capsys.readouterr()

        upload(server, pipeline, pws_target(pws_params(**CHANNEL_MISSING)))

        assert capsys.readouterr().out.splitlines()[2] == (
            "Channel 1 [ch1, offline]: no measurements available"
        )

    def test_rejected_upload_prints_nothing(
        self,
        server: StationServer,
        pipeline: Pipeline,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        status = upload(server, pipeline, pws_target(pws_params(PASSWORD="wrong")))

        assert status == 401
        assert capsys.readouterr().out == ""

    def test_upload_without_sensor_values_is_reported(
        self,
        server: StationServer,
        pipeline: Pipeline,
        capsys: pytest.CaptureFixture[str],
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        target = pws_target({"ID": STATION_ID, "PASSWORD": STATION_KEY})

        with caplog.at_level(logging.WARNING, logger="sws12500-sensors"):
            assert upload(server, pipeline, target) == 200

        assert capsys.readouterr().out == ""
        assert "contained no sensor values" in caplog.text

    def test_failing_upload_does_not_stop_the_service(
        self,
        server: StationServer,
        pipeline: Pipeline,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        def broken(*_args: object) -> None:
            raise OSError("boom")

        monkeypatch.setattr(service, "parse_upload", broken)

        with caplog.at_level(logging.ERROR, logger="sws12500-sensors"):
            assert upload(server, pipeline) == 200

        assert "Processing the upload from 127.0.0.1 failed" in caplog.text
        assert "(consecutive failures: 1)" in caplog.text
        assert pipeline.consecutive_failures == 1

        monkeypatch.undo()
        capsys.readouterr()
        assert upload(server, pipeline) == 200
        assert "Outdoor [outdoor, online]" in capsys.readouterr().out
        assert pipeline.consecutive_failures == 0

    def test_failing_listener_does_not_stop_the_service(
        self,
        server: StationServer,
        pipeline: Pipeline,
        monkeypatch: pytest.MonkeyPatch,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        def broken() -> None:
            raise OSError("boom")

        monkeypatch.setattr(server, "handle_request", broken)
        monkeypatch.setattr(service, "LISTENER_FAILURE_PAUSE_SECONDS", 0.2)
        started = time.monotonic()

        with caplog.at_level(logging.ERROR, logger="sws12500-sensors"):
            serve_once(server, pipeline)

        assert "Handling a request failed" in caplog.text
        # The pause keeps a persistent failure from becoming a busy loop.
        assert time.monotonic() - started >= 0.2

    def test_pause_after_a_listener_failure_ends_when_stopping(
        self,
        server: StationServer,
        pipeline: Pipeline,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        def broken() -> None:
            raise OSError("boom")

        monkeypatch.setattr(server, "handle_request", broken)
        monkeypatch.setattr(service, "LISTENER_FAILURE_PAUSE_SECONDS", 30)
        service.STOP_EVENT.set()
        started = time.monotonic()

        serve_once(server, pipeline)

        assert time.monotonic() - started < 2

    def test_debug_log_shows_the_upload_without_credentials(
        self,
        server: StationServer,
        pipeline: Pipeline,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        with caplog.at_level(logging.DEBUG, logger="sws12500-sensors"):
            upload(server, pipeline)

        assert "PWS/WU upload from 127.0.0.1" in caplog.text
        assert "'tempf': '52.3'" in caplog.text
        assert STATION_ID not in caplog.text
        assert STATION_KEY not in caplog.text


class TestProtocolAnnouncement:
    def test_protocol_is_logged_once_per_protocol(
        self,
        server: StationServer,
        pipeline: Pipeline,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        with caplog.at_level(logging.INFO, logger="sws12500-sensors"):
            upload(server, pipeline)
            upload(server, pipeline)
            upload(server, pipeline, wslink_target())
            upload(server, pipeline, wslink_target())

        assert caplog.text.count("Receiving PWS/WU uploads from the station at 127.0.0.1") == 1
        assert caplog.text.count("Receiving WSLink uploads from the station at 127.0.0.1") == 1

    def test_rejected_upload_announces_nothing(
        self,
        server: StationServer,
        pipeline: Pipeline,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        with caplog.at_level(logging.INFO, logger="sws12500-sensors"):
            upload(server, pipeline, pws_target(pws_params(PASSWORD="wrong")))

        assert "Receiving" not in caplog.text
        assert pipeline.protocols_seen == set()


class TestInfluxOutput:
    def test_suffix_is_shown_only_when_output_is_active(
        self,
        server: StationServer,
        pipeline: Pipeline,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        upload(server, pipeline)

        assert "InfluxDB:" not in capsys.readouterr().out

    def test_dry_run_prints_line_protocol_for_every_sensor(
        self,
        server: StationServer,
        dry_run_pipeline: Pipeline,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        upload(server, dry_run_pipeline)

        out = capsys.readouterr().out
        assert out.count("(InfluxDB: sent)") == 3
        lines = raw_lines(out)
        assert len(lines) == 3
        assert lines[1].startswith(
            "INFLUX RAW DATA: weather_station,model=SWS\\ 12500,name=Indoor,"
            "sensor_id=indoor humidity=44i,pressure=1013.3,temperature=22.39 "
        )

    def test_points_of_one_upload_share_its_utc_timestamp(
        self,
        server: StationServer,
        dry_run_pipeline: Pipeline,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        before = time.time_ns()
        upload(server, dry_run_pipeline)
        after = time.time_ns()

        timestamps = {
            int(line.rsplit(" ", 1)[1]) for line in raw_lines(capsys.readouterr().out)
        }

        assert len(timestamps) == 1
        assert before <= timestamps.pop() <= after

    def test_offline_sensor_is_printed_but_not_written(
        self,
        server: StationServer,
        dry_run_pipeline: Pipeline,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        upload(server, dry_run_pipeline)
        capsys.readouterr()

        upload(server, dry_run_pipeline, pws_target(pws_params(**CHANNEL_MISSING)))

        out = capsys.readouterr().out
        assert (
            "Channel 1 [ch1, offline]: no measurements available "
            "(InfluxDB: skipped, sensor offline)"
        ) in out
        lines = raw_lines(out)
        assert len(lines) == 2
        assert not any("sensor_id=ch1" in line for line in lines)

    def test_recovery_hold_across_uploads(
        self,
        server: StationServer,
        dry_run_pipeline: Pipeline,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        missing = pws_target(pws_params(**CHANNEL_MISSING))

        upload(server, dry_run_pipeline)
        upload(server, dry_run_pipeline, missing)
        upload(server, dry_run_pipeline, missing)
        capsys.readouterr()

        upload(server, dry_run_pipeline)

        out = capsys.readouterr().out
        assert "Channel 1 [ch1, online]: 18.89 °C, 51 % RH (InfluxDB: recovery hold, " in out
        assert not any("sensor_id=ch1" in line for line in raw_lines(out))
        assert len(raw_lines(out)) == 2

    def test_single_missing_upload_does_not_start_a_hold(
        self,
        server: StationServer,
        dry_run_pipeline: Pipeline,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        upload(server, dry_run_pipeline)
        upload(server, dry_run_pipeline, pws_target(pws_params(**CHANNEL_MISSING)))
        capsys.readouterr()

        upload(server, dry_run_pipeline)

        assert len(raw_lines(capsys.readouterr().out)) == 3

    def test_recovery_hold_can_be_disabled(
        self,
        server: StationServer,
        make_settings: SettingsFactory,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        pipeline = Pipeline.from_settings(
            make_settings(INFLUX_DRY_RUN="true", INFLUX_RECOVERY_HOLD_SECONDS="0")
        )
        missing = pws_target(pws_params(**CHANNEL_MISSING))

        upload(server, pipeline)
        upload(server, pipeline, missing)
        upload(server, pipeline, missing)
        capsys.readouterr()

        upload(server, pipeline)

        assert len(raw_lines(capsys.readouterr().out)) == 3

    def test_failed_write_is_logged_and_the_next_upload_is_written(
        self,
        server: StationServer,
        dry_run_pipeline: Pipeline,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        def unavailable(_readings: object) -> None:
            raise ConnectionError("InfluxDB is down")

        with monkeypatch.context() as patch:
            patch.setattr(dry_run_pipeline.influx, "process", unavailable)

            with caplog.at_level(logging.ERROR, logger="sws12500-sensors"):
                assert upload(server, dry_run_pipeline) == 200
                assert upload(server, dry_run_pipeline) == 200

        assert "InfluxDB is down" in caplog.text
        assert "(consecutive failures: 2)" in caplog.text
        capsys.readouterr()

        upload(server, dry_run_pipeline)

        assert len(raw_lines(capsys.readouterr().out)) == 3
        assert dry_run_pipeline.consecutive_failures == 0


class TestWslink:
    def test_upload_is_printed_and_written_like_pws(
        self,
        server: StationServer,
        dry_run_pipeline: Pipeline,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        assert upload(server, dry_run_pipeline, wslink_target()) == 200

        out = capsys.readouterr().out
        printed = [line for line in out.splitlines() if "InfluxDB:" in line]
        # Channels 2 and 3 are reported as not connected and were never
        # seen, so they are not listed.
        assert [line.split(" [")[0] for line in printed] == [
            "Outdoor",
            "Indoor",
            "Channel 1",
        ]
        lines = raw_lines(out)
        assert len(lines) == 3
        assert lines[2].startswith(
            "INFLUX RAW DATA: weather_station,model=SWS\\ 12500,name=Channel\\ 1,"
            "sensor_id=ch1 battery_ok=0i,humidity=51i,temperature=18.9 "
        )

    def test_disconnected_sensor_is_not_written_despite_its_values(
        self,
        server: StationServer,
        dry_run_pipeline: Pipeline,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        upload(server, dry_run_pipeline, wslink_target())
        capsys.readouterr()

        upload(server, dry_run_pipeline, wslink_target(wslink_params(t1cn="0")))

        out = capsys.readouterr().out
        assert "Outdoor [outdoor, offline]: 11.30 °C" in out
        assert "(InfluxDB: skipped, sensor offline)" in out
        assert not any("sensor_id=outdoor" in line for line in raw_lines(out))
        assert len(raw_lines(out)) == 2

    def test_connection_flags_drive_the_recovery_hold(
        self,
        server: StationServer,
        dry_run_pipeline: Pipeline,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        disconnected = wslink_target(wslink_params(t234c1cn="0"))

        upload(server, dry_run_pipeline, wslink_target())
        upload(server, dry_run_pipeline, disconnected)
        upload(server, dry_run_pipeline, disconnected)
        capsys.readouterr()

        upload(server, dry_run_pipeline, wslink_target())

        out = capsys.readouterr().out
        assert "Channel 1 [ch1, online]: 18.90 °C, 51 % RH, battery low (InfluxDB: recovery hold, " in out
        assert not any("sensor_id=ch1" in line for line in raw_lines(out))

    def test_station_model_tag(
        self,
        server: StationServer,
        make_settings: SettingsFactory,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        pipeline = Pipeline.from_settings(
            make_settings(INFLUX_DRY_RUN="true", STATION_MODEL="SWS 16600")
        )

        upload(server, pipeline, wslink_target())

        assert all(
            "model=SWS\\ 16600," in line for line in raw_lines(capsys.readouterr().out)
        )


    def test_locality_tag_is_on_every_point(
        self,
        server: StationServer,
        make_settings: SettingsFactory,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        pipeline = Pipeline.from_settings(
            make_settings(INFLUX_DRY_RUN="true", STATION_LOCALITY="Summer house")
        )

        upload(server, pipeline)
        upload(server, pipeline, wslink_target())

        lines = raw_lines(capsys.readouterr().out)
        assert len(lines) == 6
        assert all(
            line.startswith("INFLUX RAW DATA: weather_station,locality=Summer\\ house,model=")
            for line in lines
        )

    def test_no_locality_tag_by_default(
        self,
        server: StationServer,
        dry_run_pipeline: Pipeline,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        upload(server, dry_run_pipeline)

        lines = raw_lines(capsys.readouterr().out)
        assert lines
        assert not any("locality" in line for line in lines)


class TestWatchdog:
    def test_accepted_upload_feeds_the_watchdog(
        self,
        server: StationServer,
        pipeline: Pipeline,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        # The station was already silent when this upload arrived.
        pipeline.watchdog = StationWatchdog(60, now=time.monotonic() - 3600)
        assert pipeline.watchdog.check() is True

        with caplog.at_level(logging.INFO, logger="sws12500-sensors"):
            upload(server, pipeline)

        assert pipeline.watchdog.silent is False
        assert "The station is sending data again" in caplog.text

    def test_rejected_upload_does_not_feed_the_watchdog(
        self,
        server: StationServer,
        pipeline: Pipeline,
    ) -> None:
        pipeline.watchdog = StationWatchdog(60, now=time.monotonic() - 3600)

        upload(server, pipeline, pws_target(pws_params(PASSWORD="wrong")))

        assert pipeline.watchdog.silent is True

    def test_silence_is_detected_without_any_request(
        self,
        server: StationServer,
        pipeline: Pipeline,
        monkeypatch: pytest.MonkeyPatch,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        monkeypatch.setattr(server, "timeout", 0.01)
        pipeline.watchdog = StationWatchdog(60, now=time.monotonic() - 61)

        with caplog.at_level(logging.WARNING, logger="sws12500-sensors"):
            serve_once(server, pipeline)

        assert "No data has been received from the station" in caplog.text


class TestPipeline:
    def test_from_settings_applies_the_configuration(
        self, make_settings: SettingsFactory
    ) -> None:
        pipeline = Pipeline.from_settings(
            make_settings(
                INFLUX_DRY_RUN="true",
                INFLUX_RECOVERY_HOLD_SECONDS="600",
                INFLUX_RECOVERY_HOLD_MIN_UNREACHABLE_SAMPLES="5",
                STATION_TIMEOUT_SECONDS="0",
            )
        )

        assert isinstance(pipeline.gate, ReachabilityGate)
        assert pipeline.gate.hold_seconds == 600
        assert pipeline.gate.min_unreachable_samples == 5
        assert pipeline.influx.dry_run is True
        assert pipeline.watchdog.enabled is False
        assert pipeline.consecutive_failures == 0
        assert pipeline.protocols_seen == set()


class TestLogConfiguration:
    def test_defaults(
        self,
        server: StationServer,
        pipeline: Pipeline,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        with caplog.at_level(logging.INFO, logger="sws12500-sensors"):
            service.log_configuration(server.settings, server, pipeline.influx)

        assert (
            f"Listening for station uploads on 127.0.0.1 port {server.port} "
            "(plain HTTP)"
        ) in caplog.text
        assert "Station model: SWS 12500" in caplog.text
        assert "Station locality: not set (no locality tag)" in caplog.text
        assert "Configured sensor names: none" in caplog.text
        assert "rooms" not in caplog.text
        assert "InfluxDB measurement: weather_station" in caplog.text
        assert "InfluxDB writing is disabled" in caplog.text
        assert "InfluxDB timestamps are generated in UTC" in caplog.text
        assert "after 2 or more consecutive unreachable readings a 30m 00s" in caplog.text
        assert "when the station sends nothing for 5m 00s" in caplog.text
        assert STATION_ID not in caplog.text
        assert STATION_KEY not in caplog.text

    def test_customized(
        self,
        server: StationServer,
        make_settings: SettingsFactory,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        settings = make_settings(
            INFLUX_DRY_RUN="true",
            INFLUX_IGNORED_FIELDS="uv_index,dew_point",
            INFLUX_IGNORED_TAGS="model",
            SENSOR_NAMES="outdoor=Garden,ch1=Cellar",
            STATION_LOCALITY="Summer house",
            STATION_TIMEOUT_SECONDS="0",
        )
        pipeline = Pipeline.from_settings(settings)

        with caplog.at_level(logging.INFO, logger="sws12500-sensors"):
            service.log_configuration(settings, server, pipeline.influx)

        assert "Configured sensor names: outdoor=Garden, ch1=Cellar" in caplog.text
        assert "Station locality: Summer house" in caplog.text
        assert "Ignored InfluxDB fields: dew_point, uv_index" in caplog.text
        assert "Ignored InfluxDB tags: model" in caplog.text
        assert "InfluxDB dry-run is enabled" in caplog.text
        assert "The station watchdog is disabled" in caplog.text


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


class TestConfigureLogging:
    @pytest.fixture
    def basic_config(self, monkeypatch: pytest.MonkeyPatch) -> list[dict]:
        # pytest owns the root logger, so the call is recorded instead.
        calls: list[dict] = []
        monkeypatch.setattr(
            service.logging, "basicConfig", lambda **kwargs: calls.append(kwargs)
        )

        return calls

    def test_default_level(self, basic_config: list[dict]) -> None:
        service.configure_logging()

        assert [call["level"] for call in basic_config] == ["INFO"]

    def test_configured_level(
        self, basic_config: list[dict], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("LOG_LEVEL", "debug")

        service.configure_logging()

        assert [call["level"] for call in basic_config] == ["DEBUG"]

    @pytest.mark.parametrize("raw", ["verbose", "NOTSET", "10"])
    def test_invalid_level_is_reported_after_logging_is_set_up(
        self,
        basic_config: list[dict],
        monkeypatch: pytest.MonkeyPatch,
        raw: str,
    ) -> None:
        monkeypatch.setenv("LOG_LEVEL", raw)

        with pytest.raises(ValueError, match="LOG_LEVEL must be one of"):
            service.configure_logging()

        # Logging works with the default level, so the error can be logged.
        assert [call["level"] for call in basic_config] == ["INFO"]

    def test_every_accepted_level_is_known_to_logging(self) -> None:
        from sws12500_sensor_collector.config import LOG_LEVELS

        for level in LOG_LEVELS:
            assert isinstance(logging.getLevelName(level), int)


class TestMain:
    def test_invalid_log_level_returns_2(
        self,
        base_env: None,
        monkeypatch: pytest.MonkeyPatch,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        monkeypatch.setenv("LOG_LEVEL", "verbose")
        monkeypatch.setattr(
            service, "run", lambda _settings: pytest.fail("must not start")
        )

        with caplog.at_level(logging.ERROR, logger="sws12500-sensors"):
            assert service.main() == 2

        assert (
            "LOG_LEVEL must be one of: DEBUG, INFO, WARNING, ERROR, CRITICAL; "
            "received 'VERBOSE'"
        ) in caplog.text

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
