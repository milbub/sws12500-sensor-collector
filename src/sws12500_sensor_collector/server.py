"""HTTP listener that receives and authenticates station uploads.

The listener only answers the station and queues authenticated uploads;
parsing and output happen in the service loop after the connection is
closed, so a slow InfluxDB never keeps the station waiting.
"""

from __future__ import annotations

import logging
import re
import socket
import socketserver
from dataclasses import dataclass
from datetime import datetime, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any, Mapping
from urllib.parse import parse_qsl, urlsplit

from .config import Settings
from .protocol import PWS_PATH, Protocol, credentials_match


LOGGER = logging.getLogger("sws12500-sensors")


# A connection that stays silent for this long is dropped. The service is
# single-threaded, so this also bounds how long one client can block it.
REQUEST_TIMEOUT_SECONDS = 10.0

# How long ``handle_request`` waits for a connection before it returns to
# the service loop.
ACCEPT_TIMEOUT_SECONDS = 1.0

ROUTES: Mapping[str, Protocol] = {
    PWS_PATH: Protocol.PWS,
}

_QUERY_PATTERN = re.compile(r"\?[^\s'\"]*")
_REPEATED_SLASHES = re.compile(r"/{2,}")


def strip_query(text: str) -> str:
    """Remove query strings from a log message.

    The query string of an upload contains the station ID and key, which
    must never reach the logs.
    """
    return _QUERY_PATTERN.sub("?<redacted>", text)


def parse_parameters(encoded: str) -> dict[str, str]:
    """Decode URL-encoded parameters; the last value of a name wins."""
    return dict(
        parse_qsl(
            encoded,
            keep_blank_values=True,
            encoding="utf-8",
            errors="replace",
        )
    )


@dataclass(frozen=True, slots=True)
class Upload:
    """One authenticated upload waiting to be processed."""

    protocol: Protocol
    params: Mapping[str, str]

    # Always UTC; used as the InfluxDB timestamp of the readings.
    received_at: datetime

    client: str


class StationRequestHandler(BaseHTTPRequestHandler):
    """Answer one station request and queue its upload."""

    server: "StationServer"

    server_version = "sws12500-sensor-collector"
    sys_version = ""
    timeout = REQUEST_TIMEOUT_SECONDS

    def do_GET(self) -> None:  # noqa: N802 - name required by http.server
        """Handle an upload sent as query parameters."""
        url = urlsplit(self.path)
        path = _REPEATED_SLASHES.sub("/", url.path)
        protocol = ROUTES.get(path)
        client = self.client_address[0]

        if protocol is None:
            LOGGER.info(
                "Ignoring request for unknown path %s from %s",
                path,
                client,
            )
            self._respond(HTTPStatus.NOT_FOUND, "Not Found")
            return

        params = parse_parameters(url.query)
        settings = self.server.settings

        if not credentials_match(
            params,
            protocol,
            settings.station_id,
            settings.station_key,
        ):
            LOGGER.warning(
                "Rejected %s upload from %s: the station ID or key is "
                "missing or does not match STATION_ID and STATION_KEY",
                protocol.value,
                client,
            )
            self._respond(HTTPStatus.UNAUTHORIZED, "Unauthorized")
            return

        self.server.uploads.append(
            Upload(
                protocol=protocol,
                params=params,
                received_at=datetime.now(timezone.utc),
                client=client,
            )
        )
        self._respond(HTTPStatus.OK, "OK")

    def _respond(self, status: HTTPStatus, text: str) -> None:
        """Send a short plain-text response and close the connection."""
        body = text.encode("utf-8")

        self.send_response(status)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)

    def version_string(self) -> str:
        """Return the Server header without the Python version."""
        return self.server_version

    def log_request(self, code: Any = "-", size: Any = "-") -> None:
        """Log the request at DEBUG level, without its query string."""
        LOGGER.debug(
            "%s %s from %s -> %s",
            self.command or "-",
            # A malformed request line leaves the handler without a path.
            strip_query(getattr(self, "path", "") or "-"),
            self.client_address[0],
            getattr(code, "value", code),
        )

    def log_message(self, format: str, *args: Any) -> None:
        """Route http.server diagnostics to the application logger."""
        LOGGER.debug(
            "HTTP %s: %s",
            self.client_address[0],
            strip_query(format % args),
        )


class StationServer(HTTPServer):
    """Single-threaded HTTP server for station uploads.

    ``handle_request`` serves at most one connection and returns after
    ``ACCEPT_TIMEOUT_SECONDS`` when nothing connects; authenticated uploads
    are collected in ``uploads`` until ``take_uploads`` is called.
    """

    timeout = ACCEPT_TIMEOUT_SECONDS

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.uploads: list[Upload] = []

        if ":" in settings.listen_host:
            self.address_family = socket.AF_INET6

        super().__init__(
            (settings.listen_host, settings.listen_port),
            StationRequestHandler,
        )

    def server_bind(self) -> None:
        """Bind without the reverse DNS lookup done by ``HTTPServer``."""
        socketserver.TCPServer.server_bind(self)
        host, port = self.server_address[:2]
        self.server_name = str(host)
        self.server_port = port

    @property
    def port(self) -> int:
        """Return the port the server is actually bound to."""
        return self.server_port

    def take_uploads(self) -> list[Upload]:
        """Return and forget the uploads received so far."""
        uploads = self.uploads
        self.uploads = []

        return uploads

    def handle_error(self, request: Any, client_address: Any) -> None:
        """Log an unexpected handler error instead of printing it."""
        LOGGER.exception(
            "Unhandled error while handling a request from %s",
            client_address[0] if client_address else "unknown client",
        )


def create_server(settings: Settings) -> StationServer:
    """Create the listener; a bind failure becomes a configuration error."""
    try:
        return StationServer(settings)
    except OSError as exc:
        hint = ""

        if settings.listen_port < 1024:
            hint = (
                " Ports below 1024 need the CAP_NET_BIND_SERVICE capability "
                "(granted by the systemd unit) or root."
            )

        raise RuntimeError(
            f"Cannot listen on {settings.listen_host}:"
            f"{settings.listen_port}: {exc}.{hint}"
        ) from exc
