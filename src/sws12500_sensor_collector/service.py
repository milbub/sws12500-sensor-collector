"""Collector service entry point.

Run it with the ``sws12500-sensor-collector`` command or
``python -m sws12500_sensor_collector``.
"""

from __future__ import annotations

import logging
import os
import time as time_module

from .config import Settings


LOGGER = logging.getLogger("sws12500-sensors")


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


def run(settings: Settings) -> None:
    """Run the collector until it is asked to stop."""
    raise RuntimeError(
        "Receiving station uploads is not implemented yet "
        f"(configured listener: {settings.listen_host}:{settings.listen_port})"
    )


def main() -> int:
    """Configure and start the application."""
    configure_logging()

    try:
        settings = Settings.from_environment()
        run(settings)
    except (ValueError, RuntimeError) as exc:
        LOGGER.error("%s", exc)
        return 2
    except Exception:
        LOGGER.exception("Fatal error")
        return 1

    return 0
