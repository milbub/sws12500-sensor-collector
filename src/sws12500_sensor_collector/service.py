"""Collector service: receive station uploads and print the readings.

Run it with the ``sws12500-sensor-collector`` command or
``python -m sws12500_sensor_collector``.
"""

from __future__ import annotations

import logging
import os
import signal
import threading
import time as time_module
from datetime import datetime
from typing import Any

from .config import Settings
from .protocol import parse_upload, redact_credentials
from .sensors import SensorTracker
from .server import StationServer, Upload, create_server


LOGGER = logging.getLogger("sws12500-sensors")
STOP_EVENT = threading.Event()


def install_signal_handlers() -> None:
    """Request a clean shutdown on SIGINT or SIGTERM."""

    def stop_handler(signum: int, _frame: Any) -> None:
        LOGGER.info("Received signal %s; stopping", signum)
        STOP_EVENT.set()

    signal.signal(signal.SIGINT, stop_handler)
    signal.signal(signal.SIGTERM, stop_handler)


def log_configuration(settings: Settings, server: StationServer) -> None:
    """Log the effective application configuration."""
    LOGGER.info(
        "Listening for station uploads on %s port %d",
        settings.listen_host,
        server.port,
    )

    local_now = datetime.now().astimezone()

    LOGGER.info(
        "System local time: %s",
        local_now.strftime("%Y-%m-%d %H:%M:%S %Z (%z)"),
    )


def process_upload(upload: Upload, tracker: SensorTracker) -> None:
    """Convert one upload into readings and print them."""
    LOGGER.debug(
        "%s upload from %s: %s",
        upload.protocol.value,
        upload.client,
        redact_credentials(upload.params, upload.protocol),
    )

    readings = tracker.readings(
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

    for reading in readings:
        print(reading.display_line(), flush=True)


def serve_once(server: StationServer, tracker: SensorTracker) -> None:
    """Wait briefly for one request and process the uploads it produced.

    A failing request or upload is logged and never stops the service.
    """
    try:
        server.handle_request()
    except Exception:
        LOGGER.exception("Handling a request failed. The service continues.")

    for upload in server.take_uploads():
        try:
            process_upload(upload, tracker)
        except Exception:
            LOGGER.exception(
                "Processing the upload from %s failed. "
                "The service continues.",
                upload.client,
            )


def run(settings: Settings) -> None:
    """Receive and process station uploads until asked to stop."""
    server = create_server(settings)
    tracker = SensorTracker(settings)

    try:
        log_configuration(settings, server)

        while not STOP_EVENT.is_set():
            serve_once(server, tracker)

    finally:
        server.server_close()
        LOGGER.info("Collector stopped")


def configure_logging() -> None:
    """Configure application logs to use the system-local timezone."""
    # Python logging already uses local time by default. Assigning the
    # converter explicitly documents and enforces the intended behavior.
    logging.Formatter.converter = time_module.localtime

    logging.basicConfig(
        level=os.getenv(
            "LOG_LEVEL",
            "INFO",
        ).upper(),
        format=(
            "%(asctime)s %(levelname)s "
            "%(name)s: %(message)s"
        ),
    )


def main() -> int:
    """Configure and start the application."""
    configure_logging()

    try:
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
