"""HTTP(S) listener that receives and authenticates station uploads.

The listener only answers the station and queues authenticated uploads;
parsing and output happen in the service loop after the connection is
closed, so a slow InfluxDB never keeps the station waiting.
"""

from __future__ import annotations

import io
import logging
import re
import socket
import socketserver
import ssl
import time as time_module
from dataclasses import dataclass
from datetime import datetime, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any, Mapping
from urllib.parse import parse_qsl, urlsplit

from .config import Settings
from .protocol import PWS_PATH, WSLINK_PATH, Protocol, credentials_match


LOGGER = logging.getLogger("sws12500-sensors")


# A request that has not arrived completely within this time is dropped,
# and so is a TLS handshake that takes longer. The service is
# single-threaded, so this bounds how long one client can block it.
REQUEST_TIMEOUT_SECONDS = 10.0

# How long ``handle_request`` waits for a connection before it returns to
# the service loop.
ACCEPT_TIMEOUT_SECONDS = 1.0

# Largest request body accepted from a station; real uploads are well
# below one kilobyte.
MAX_BODY_BYTES = 64 * 1024

ROUTES: Mapping[str, Protocol] = {
    PWS_PATH: Protocol.PWS,
    WSLINK_PATH: Protocol.WSLINK,
}

# Longest client-supplied text copied into one log record.
MAX_LOGGED_CHARACTERS = 200

# Everything after the first question mark. The query string cannot be
# told apart from what follows it: a key sent without URL encoding may
# contain spaces and quotes.
_QUERY_PATTERN = re.compile(r"\?.*", re.DOTALL)
_REPEATED_SLASHES = re.compile(r"/{2,}")


def strip_query(text: str) -> str:
    """Remove a query string and everything after it from a log message.

    The query string of an upload contains the station ID and key, which
    must never reach the logs. Nothing behind the first question mark is
    kept, because a station that does not URL-encode its key may send
    spaces or quotes in the middle of the query string.
    """
    return _QUERY_PATTERN.sub("?<redacted>", text, count=1)


def loggable(text: str) -> str:
    """Make client-supplied text safe to copy into a log record.

    Query strings are removed, control characters are replaced so a client
    cannot forge log lines or terminal escapes, and the text is cut to a
    sane length.
    """
    cleaned = "".join(
        character if character.isprintable() else "?"
        for character in strip_query(text)
    )

    if len(cleaned) > MAX_LOGGED_CHARACTERS:
        return cleaned[:MAX_LOGGED_CHARACTERS] + "…"

    return cleaned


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


class DeadlineReader(io.RawIOBase):
    """Read from a connection until a deadline shared by the whole request.

    A socket timeout only limits each single read, so a client could keep
    the single-threaded service busy for as long as it likes by sending a
    few bytes at a time. Every read here gets only the time that is left
    until the deadline; after it, reading raises ``TimeoutError``.
    """

    def __init__(self, connection: socket.socket, deadline: float) -> None:
        super().__init__()
        self._connection = connection

        # A ``time.monotonic()`` value.
        self._deadline = deadline

    def readable(self) -> bool:
        """Return that the stream supports reading."""
        return True

    def readinto(self, buffer: bytearray | memoryview) -> int:
        """Read into ``buffer``; raise ``TimeoutError`` at the deadline."""
        remaining = self._deadline - time_module.monotonic()

        if remaining <= 0:
            raise TimeoutError("the request arrived too slowly")

        self._connection.settimeout(remaining)

        return self._connection.recv_into(buffer)


class StationRequestHandler(BaseHTTPRequestHandler):
    """Answer one station request and queue its upload."""

    server: "StationServer"

    server_version = "sws12500-sensor-collector"
    sys_version = ""

    # Answer like the servers the station firmware was built for. Every
    # response carries "Connection: close", so a connection still serves
    # exactly one request.
    protocol_version = "HTTP/1.1"

    # Time allowed for the whole request, from the accepted connection to
    # the last byte of the body.
    timeout = REQUEST_TIMEOUT_SECONDS

    def setup(self) -> None:
        """Prepare the connection and start the deadline of the request."""
        super().setup()

        deadline = time_module.monotonic() + self.timeout

        self.rfile.close()
        self.rfile = io.BufferedReader(
            DeadlineReader(self.connection, deadline)
        )

    def handle(self) -> None:
        """Serve the connection unless the client speaks the wrong protocol.

        A station that insists on HTTPS would otherwise only show up as an
        unreadable request in the debug log, so an HTTPS client on the
        plain HTTP listener gets a warning that says what to configure.
        """
        if not self.server.tls_enabled:
            try:
                first_bytes = self.connection.recv(2, socket.MSG_PEEK)
            except OSError:
                LOGGER.debug(
                    "%s connected but sent nothing; closing the connection",
                    self.client_address[0],
                )
                return

            # Every TLS connection starts with a handshake record (0x16)
            # of protocol version 3.x; no HTTP method starts like that.
            if first_bytes == b"\x16\x03":
                LOGGER.warning(
                    "%s connected with HTTPS, but the listener serves plain "
                    "HTTP. If this is the weather station, set "
                    "TLS_CERT_FILE and TLS_KEY_FILE.",
                    self.client_address[0],
                )
                return

        super().handle()

    def do_GET(self) -> None:  # noqa: N802 - name required by http.server
        """Handle an upload sent as query parameters."""
        self._handle_upload(read_body=False)

    def do_POST(self) -> None:  # noqa: N802 - name required by http.server
        """Handle an upload sent as a form body, as some stations do."""
        self._handle_upload(read_body=True)

    def _handle_upload(self, read_body: bool) -> None:
        """Route, authenticate and queue one upload."""
        client = self.client_address[0]

        try:
            url = urlsplit(self.path)
        except ValueError:
            # For example an absolute URL with a broken IPv6 host.
            LOGGER.info(
                "Ignoring request with a malformed target from %s",
                client,
            )
            self._respond(HTTPStatus.BAD_REQUEST, "Bad Request")
            return

        path = _REPEATED_SLASHES.sub("/", url.path)
        protocol = ROUTES.get(path)

        if protocol is None:
            LOGGER.info(
                "Ignoring request for unknown path %s from %s",
                loggable(path),
                client,
            )
            self._respond(HTTPStatus.NOT_FOUND, "Not Found")
            return

        params = parse_parameters(url.query)

        if read_body:
            body = self._read_body()

            if body is None:
                return

            # Parameters may be split between the query string and the
            # body; the body wins when a name is in both.
            params.update(parse_parameters(body))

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

    def _read_body(self) -> str | None:
        """Read a form body; answer the request and return ``None`` on error."""
        try:
            length = int(self.headers.get("Content-Length", ""))
        except ValueError:
            length = -1

        if length < 0:
            self._respond(HTTPStatus.LENGTH_REQUIRED, "Length Required")
            return None

        if length > MAX_BODY_BYTES:
            LOGGER.warning(
                "Rejected a request from %s with a %d byte body",
                self.client_address[0],
                length,
            )
            self._respond(
                HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
                "Payload Too Large",
            )
            return None

        # Reading stops with ``TimeoutError`` at the deadline of the
        # request (see ``DeadlineReader``); http.server then drops the
        # connection.
        body = self.rfile.read(length)

        if len(body) < length:
            # The client closed the connection before sending it all.
            self.close_connection = True
            return None

        return body.decode("utf-8", errors="replace")

    def _respond(self, status: HTTPStatus, text: str) -> None:
        """Send a short plain-text response and close the connection."""
        body = text.encode("utf-8")

        # Reading may have left only the rest of the request deadline as
        # the socket timeout.
        self.connection.settimeout(self.timeout)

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
            loggable(getattr(self, "path", "") or "-"),
            self.client_address[0],
            getattr(code, "value", code),
        )

    def log_message(self, format: str, *args: Any) -> None:
        """Route http.server diagnostics to the application logger."""
        LOGGER.debug(
            "HTTP %s: %s",
            self.client_address[0],
            loggable(format % args),
        )


class StationServer(HTTPServer):
    """Single-threaded HTTP server for station uploads.

    ``handle_request`` serves at most one connection and returns after
    ``ACCEPT_TIMEOUT_SECONDS`` when nothing connects; authenticated uploads
    are collected in ``uploads`` until ``take_uploads`` is called.
    """

    timeout = ACCEPT_TIMEOUT_SECONDS

    # Restarting must not fail while old connections linger, but a second
    # collector must never be able to share the port. Set explicitly
    # because the defaults differ between Python versions.
    allow_reuse_address = True
    allow_reuse_port = False

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.uploads: list[Upload] = []
        self._tls_context = create_tls_context(settings)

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

    def get_request(self) -> tuple[socket.socket, Any]:
        """Accept a connection and, with TLS enabled, do the handshake.

        The handshake runs under the request timeout, so a client that
        connects and stays silent cannot block the single-threaded service.
        A failed handshake raises ``OSError``, which makes
        ``handle_request`` drop the connection.
        """
        connection, client_address = self.socket.accept()

        if self._tls_context is None:
            return connection, client_address

        try:
            connection.settimeout(REQUEST_TIMEOUT_SECONDS)

            return (
                self._tls_context.wrap_socket(connection, server_side=True),
                client_address,
            )
        except OSError as exc:
            if getattr(exc, "reason", None) == "HTTP_REQUEST":
                LOGGER.warning(
                    "%s connected with plain HTTP, but the listener serves "
                    "HTTPS. If this is the weather station, remove "
                    "TLS_CERT_FILE and TLS_KEY_FILE.",
                    client_address[0],
                )
            else:
                LOGGER.debug(
                    "TLS handshake with %s failed: %s",
                    client_address[0],
                    exc,
                )

            connection.close()
            raise

    @property
    def port(self) -> int:
        """Return the port the server is actually bound to."""
        return self.server_port

    @property
    def tls_enabled(self) -> bool:
        """Return whether the listener speaks HTTPS."""
        return self._tls_context is not None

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


def create_tls_context(settings: Settings) -> ssl.SSLContext | None:
    """Return a server TLS context, or ``None`` when TLS is not configured."""
    if not settings.tls_cert_file:
        return None

    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)

    try:
        context.load_cert_chain(
            certfile=settings.tls_cert_file,
            keyfile=settings.tls_key_file or None,
        )
    except (OSError, ssl.SSLError) as exc:
        raise RuntimeError(
            "Cannot load the TLS certificate from TLS_CERT_FILE "
            f"({settings.tls_cert_file}) and TLS_KEY_FILE "
            f"({settings.tls_key_file or 'not set'}): {exc}"
        ) from exc

    return context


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
