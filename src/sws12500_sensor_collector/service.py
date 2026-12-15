"""Collector service: receive station uploads and write them to InfluxDB.

Run it with the ``sws12500-sensor-collector`` command or
``python -m sws12500_sensor_collector``.
"""

from __future__ import annotations

import logging
import signal
import threading
import time as time_module
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from .config import DEFAULT_LOG_LEVEL, Settings, env_log_level
from .influx import InfluxOutput
from .protocol import Protocol, parse_upload, redact_credentials
from .reachability import ReachabilityGate, format_duration
from .sensors import SensorReading, SensorTracker
from .server import StationServer, Upload, create_server
from .watchdog import StationWatchdog


LOGGER = logging.getLogger("sws12500-sensors")
STOP_EVENT = threading.Event()

# Pause after an unexpected listener error, so a persistent failure cannot
# turn the service loop into a busy loop that floods the log.
LISTENER_FAILURE_PAUSE_SECONDS = 1.0


@dataclass(slots=True)
class Pipeline:
    """Everything an upload passes through after it has been received."""

    tracker: SensorTracker
    gate: ReachabilityGate
    influx: InfluxOutput
    watchdog: StationWatchdog

    # Uploads that could not be processed since the last successful one.
    consecutive_failures: int = 0

    # Protocols the station has used since the service started.
    protocols_seen: set[Protocol] = field(default_factory=set)

    @classmethod
    def from_settings(cls, settings: Settings) -> "Pipeline":
        """Create the processing chain for the given configuration."""
        return cls(
            tracker=SensorTracker(settings),
            gate=ReachabilityGate(
                hold_seconds=settings.influx_recovery_hold_seconds,
                min_unreachable_samples=(
                    settings.influx_recovery_hold_min_unreachable_samples
                ),
            ),
            influx=InfluxOutput(settings),
            watchdog=StationWatchdog(settings.station_timeout_seconds),
        )


def install_signal_handlers() -> None:
    """Request a clean shutdown on SIGINT or SIGTERM."""

    def stop_handler(signum: int, _frame: Any) -> None:
        """Ask the service loop to stop after the current iteration."""
        LOGGER.info("Received signal %s; stopping", signum)
        STOP_EVENT.set()

    signal.signal(signal.SIGINT, stop_handler)
    signal.signal(signal.SIGTERM, stop_handler)


def log_configuration(
    settings: Settings,
    server: StationServer,
    influx: InfluxOutput,
) -> None:
    """Log the effective application configuration."""
    LOGGER.info(
        "Listening for station uploads on %s port %d (%s)",
        settings.listen_host,
        server.port,
        "HTTPS" if server.tls_enabled else "plain HTTP",
    )

    LOGGER.info("Station model: %s", settings.station_model)
    LOGGER.info(
        "Station locality: %s",
        settings.station_locality or "not set (no locality tag)",
    )
    LOGGER.info(
        "Configured sensor names: %s",
        (
            ", ".join(
                f"{sensor_id}={value}"
                for sensor_id, value in settings.sensor_names.items()
            )
            if settings.sensor_names
            else "none"
        ),
    )

    LOGGER.info(
        "InfluxDB measurement: %s",
        settings.influx_measurement,
    )

    LOGGER.info(
        "Ignored InfluxDB fields: %s",
        (
            ", ".join(sorted(settings.influx_ignored_fields))
            if settings.influx_ignored_fields
            else "none"
        ),
    )

    LOGGER.info(
        "Ignored InfluxDB tags: %s",
        (
            ", ".join(sorted(settings.influx_ignored_tags))
            if settings.influx_ignored_tags
            else "none"
        ),
    )

    if influx.dry_run:
        LOGGER.info(
            "InfluxDB dry-run is enabled; "
            "data will be printed but not sent"
        )
        LOGGER.info("InfluxDB writing is disabled")
    else:
        LOGGER.info(
            "InfluxDB writing is %s",
            "enabled" if influx.enabled else "disabled",
        )

    local_now = datetime.now().astimezone()

    LOGGER.info(
        "System local time: %s",
        local_now.strftime("%Y-%m-%d %H:%M:%S %Z (%z)"),
    )

    LOGGER.info("InfluxDB timestamps are generated in UTC")

    LOGGER.info(
        "Readings of unreachable sensors are not written to InfluxDB; "
        "after %d or more consecutive unreachable readings a %s recovery "
        "hold applies",
        settings.influx_recovery_hold_min_unreachable_samples,
        format_duration(settings.influx_recovery_hold_seconds),
    )

    if settings.station_timeout_seconds > 0:
        LOGGER.info(
            "A warning is logged when the station sends nothing for %s",
            format_duration(settings.station_timeout_seconds),
        )
    else:
        LOGGER.info("The station watchdog is disabled")


def process_upload(upload: Upload, pipeline: Pipeline) -> None:
    """Convert one upload into readings, print them and write them."""
    if upload.protocol not in pipeline.protocols_seen:
        pipeline.protocols_seen.add(upload.protocol)
        LOGGER.info(
            "Receiving %s uploads from the station at %s",
            upload.protocol.value,
            upload.client,
        )

    LOGGER.debug(
        "%s upload from %s: %s",
        upload.protocol.value,
        upload.client,
        redact_credentials(upload.params),
    )

    readings = pipeline.tracker.readings(
        parse_upload(upload.protocol, upload.params),
        upload.received_at,
    )

    if not readings:
        LOGGER.warning(
            "The %s upload from %s contained no sensor values",
            upload.protocol.value,
            upload.client,
        )
        return

    readings_to_send: list[SensorReading] = []

    for reading in readings:
        # Reachability is tracked even when InfluxDB output is off, so
        # enabling it later does not change the semantics.
        decision = pipeline.gate.evaluate(reading)
        line = reading.display_line()

        if pipeline.influx.active:
            line = f"{line} ({decision.describe()})"

        print(line, flush=True)

        if decision.send:
            readings_to_send.append(reading)

    pipeline.influx.process(readings_to_send)


def serve_once(server: StationServer, pipeline: Pipeline) -> None:
    """Wait briefly for one request and process the uploads it produced.

    A failing request, upload or InfluxDB write is logged and never stops
    the service; the station simply uploads again.
    """
    try:
        server.handle_request()
    except Exception:
        LOGGER.exception("Handling a request failed. The service continues.")
        # Do not spin when the listener keeps failing.
        STOP_EVENT.wait(LISTENER_FAILURE_PAUSE_SECONDS)

    for upload in server.take_uploads():
        pipeline.watchdog.record_upload()

        try:
            process_upload(upload, pipeline)
            pipeline.consecutive_failures = 0
        except Exception:
            pipeline.consecutive_failures += 1

            LOGGER.exception(
                "Processing the upload from %s failed "
                "(consecutive failures: %d). "
                "The next upload will be processed as usual.",
                upload.client,
                pipeline.consecutive_failures,
            )

    pipeline.watchdog.check()


def run(settings: Settings) -> None:
    """Receive and process station uploads until asked to stop."""
    server = create_server(settings)

    try:
        pipeline = Pipeline.from_settings(settings)

        try:
            log_configuration(settings, server, pipeline.influx)

            while not STOP_EVENT.is_set():
                serve_once(server, pipeline)

        finally:
            pipeline.influx.close()

    finally:
        server.server_close()
        LOGGER.info("Collector stopped")


def configure_logging() -> None:
    """Configure application logs to use the system-local timezone.

    An invalid ``LOG_LEVEL`` raises ``ValueError``, but only after logging
    has been set up with the default level, so the caller can log it like
    any other configuration error.
    """
    # Python logging already uses local time by default. Assigning the
    # converter explicitly documents and enforces the intended behavior.
    logging.Formatter.converter = time_module.localtime

    level = DEFAULT_LOG_LEVEL
    error: ValueError | None = None

    try:
        level = env_log_level("LOG_LEVEL")
    except ValueError as exc:
        error = exc

    logging.basicConfig(
        level=level,
        format=(
            "%(asctime)s %(levelname)s "
            "%(name)s: %(message)s"
        ),
    )

    if error is not None:
        raise error


def main() -> int:
    """Configure and start the application."""
    try:
        configure_logging()
        settings = Settings.from_environment()
        install_signal_handlers()
        run(settings)
    except (ValueError, RuntimeError) as exc:
        LOGGER.error("%s", exc)
        return 2
    except Exception:
        LOGGER.exception("Fatal error")
        return 1

    return 0
