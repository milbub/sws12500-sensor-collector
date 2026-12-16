"""Detect a weather station that has stopped sending uploads."""

from __future__ import annotations

import logging
import time as time_module

from .reachability import format_duration


LOGGER = logging.getLogger("sws12500-sensors")


class StationWatchdog:
    """Warn once when the station is silent and report when it recovers.

    The station pushes its data, so the collector cannot ask whether it is
    alive; all it can observe is the time since the last authenticated
    upload. The service start counts as the beginning of the first interval,
    which also catches a station that was never configured correctly.

    ``timeout_seconds=0`` disables the watchdog. Times are
    ``time.monotonic()`` values and can be injected in tests.
    """

    def __init__(
        self,
        timeout_seconds: float,
        now: float | None = None,
    ) -> None:
        if timeout_seconds < 0:
            raise ValueError("timeout_seconds must not be negative")

        self._timeout_seconds = timeout_seconds
        self._last_activity = time_module.monotonic() if now is None else now
        self._upload_received = False
        self._silent = False

    @property
    def enabled(self) -> bool:
        """Return whether the watchdog checks anything."""
        return self._timeout_seconds > 0

    @property
    def silent(self) -> bool:
        """Return whether the station is currently considered silent."""
        return self._silent

    def record_upload(self, now: float | None = None) -> None:
        """Note that an authenticated upload has just been received."""
        current = time_module.monotonic() if now is None else now

        if self._silent:
            LOGGER.info(
                "The station is sending data again after %s of silence",
                format_duration(current - self._last_activity),
            )

        self._silent = False
        self._upload_received = True
        self._last_activity = current

    def check(self, now: float | None = None) -> bool:
        """Return whether the station is silent, warning when that starts."""
        if not self.enabled or self._silent:
            return self._silent

        current = time_module.monotonic() if now is None else now
        elapsed = current - self._last_activity

        if elapsed < self._timeout_seconds:
            return False

        self._silent = True

        if self._upload_received:
            LOGGER.warning(
                "The station has not sent any data for %s. Check that it "
                "is powered and connected to the Wi-Fi network.",
                format_duration(elapsed),
            )
        else:
            LOGGER.warning(
                "No data has been received from the station in the %s "
                "since the service started. Check the weather server "
                "settings of the station (URL, Station ID, Station key) "
                "and that it can reach this host.",
                format_duration(elapsed),
            )

        return True
