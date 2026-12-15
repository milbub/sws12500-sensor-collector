"""Tests for the HTTP listener against a real loopback socket (server.py)."""

from __future__ import annotations

import logging
import socket
import threading
import time
from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest

from conftest import SettingsFactory
from fakes import STATION_ID, STATION_KEY, pws_params, pws_target, send_to
from sws12500_sensor_collector import server as server_module
from sws12500_sensor_collector.protocol import PWS_PATH, Protocol
from sws12500_sensor_collector.server import (
    StationRequestHandler,
    StationServer,
    create_server,
    parse_parameters,
    strip_query,
)


def raw_exchange(station_server: StationServer, payload: bytes) -> bytes:
    """Send raw bytes to the listener and return everything it answers."""
    thread = threading.Thread(target=station_server.handle_request, daemon=True)
    thread.start()

    with socket.create_connection(("127.0.0.1", station_server.port), timeout=5) as sock:
        if payload:
            sock.sendall(payload)

        chunks: list[bytes] = []

        while chunk := sock.recv(4096):
            chunks.append(chunk)

    thread.join(timeout=5)
    assert not thread.is_alive()

    return b"".join(chunks)


class TestHelpers:
    def test_strip_query(self) -> None:
        assert strip_query("GET /a/b.php?ID=x&PASSWORD=y HTTP/1.1") == (
            "GET /a/b.php?<redacted> HTTP/1.1"
        )
        assert strip_query("Bad request syntax ('/x?PASSWORD=y')") == (
            "Bad request syntax ('/x?<redacted>')"
        )
        assert strip_query("no query here") == "no query here"

    def test_parse_parameters(self) -> None:
        assert parse_parameters("a=1&b=&a=2&c=x%20y&d=%C4%8D") == {
            "a": "2",
            "b": "",
            "c": "x y",
            "d": "č",
        }
        assert parse_parameters("") == {}


class TestUploads:
    def test_valid_upload_is_acknowledged_and_queued(
        self, server: StationServer
    ) -> None:
        before = datetime.now(timezone.utc)

        status, body, headers = send_to(server, pws_target())

        assert (status, body) == (200, "OK")
        assert headers["Content-Type"] == "text/plain; charset=utf-8"
        assert headers["Connection"] == "close"

        (upload,) = server.take_uploads()
        assert upload.protocol is Protocol.PWS
        assert upload.params == pws_params()
        assert upload.client == "127.0.0.1"
        assert upload.received_at.tzinfo is timezone.utc
        assert before <= upload.received_at <= before + timedelta(seconds=5)

    def test_take_uploads_empties_the_queue(self, server: StationServer) -> None:
        send_to(server, pws_target())
        send_to(server, pws_target(pws_params(tempf="60")))

        uploads = server.take_uploads()

        assert [upload.params["tempf"] for upload in uploads] == ["52.3", "60"]
        assert server.take_uploads() == []

    def test_url_encoded_credentials(self, make_settings: SettingsFactory) -> None:
        settings = replace(make_settings(), station_id="my station", station_key="k&y=č")
        station_server = StationServer(settings)

        try:
            status, _, _ = send_to(
                station_server,
                pws_target(pws_params(ID="my station", PASSWORD="k&y=č")),
            )
        finally:
            station_server.server_close()

        assert status == 200

    def test_repeated_slashes_in_the_path_are_tolerated(
        self, server: StationServer
    ) -> None:
        # Happens when the station URL is entered with a trailing slash.
        status, body, _ = send_to(server, "/" + pws_target())

        assert (status, body) == (200, "OK")
        assert len(server.take_uploads()) == 1

    def test_server_header_does_not_reveal_python(self, server: StationServer) -> None:
        _, _, headers = send_to(server, pws_target())

        assert headers["Server"] == "sws12500-sensor-collector"


class TestRejections:
    @pytest.mark.parametrize(
        "overrides",
        [
            {"PASSWORD": "wrong"},
            {"ID": "wrong"},
            {"ID": None},
            {"PASSWORD": None},
            {"ID": None, "PASSWORD": None},
        ],
    )
    def test_wrong_or_missing_credentials(
        self,
        server: StationServer,
        overrides: dict[str, str | None],
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        with caplog.at_level(logging.WARNING, logger="sws12500-sensors"):
            status, body, _ = send_to(server, pws_target(pws_params(**overrides)))

        assert (status, body) == (401, "Unauthorized")
        assert server.take_uploads() == []
        assert "Rejected PWS/WU upload from 127.0.0.1" in caplog.text

    def test_request_without_query(self, server: StationServer) -> None:
        status, _, _ = send_to(server, PWS_PATH)

        assert status == 401
        assert server.take_uploads() == []

    @pytest.mark.parametrize(
        "target",
        ["/", "/favicon.ico", "/weatherstation/", PWS_PATH + "/extra", "/data/other.php"],
    )
    def test_unknown_path(
        self,
        server: StationServer,
        target: str,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        with caplog.at_level(logging.INFO, logger="sws12500-sensors"):
            status, body, _ = send_to(server, target + "?ID=a&PASSWORD=b")

        assert (status, body) == (404, "Not Found")
        assert server.take_uploads() == []
        assert "Ignoring request for unknown path" in caplog.text

    def test_unsupported_method(self, server: StationServer) -> None:
        status, _, _ = send_to(server, pws_target(), method="DELETE")

        assert status == 501
        assert server.take_uploads() == []

    def test_malformed_request_does_not_break_the_listener(
        self, server: StationServer
    ) -> None:
        answer = raw_exchange(server, b"THIS IS NOT HTTP AT ALL\r\n\r\n")

        # http.server answers an unparsable request line in HTTP/0.9 style:
        # an error page without a status line.
        assert b"Error code: 400" in answer

        status, _, _ = send_to(server, pws_target())
        assert status == 200

    def test_silent_client_is_dropped_after_the_timeout(
        self, server: StationServer, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(StationRequestHandler, "timeout", 0.2)
        started = time.monotonic()

        answer = raw_exchange(server, b"")

        assert answer == b""
        assert time.monotonic() - started < 3

        status, _, _ = send_to(server, pws_target())
        assert status == 200

    def test_handle_request_returns_when_nobody_connects(
        self, server: StationServer, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(server, "timeout", 0.05)
        started = time.monotonic()

        server.handle_request()

        assert time.monotonic() - started < 2
        assert server.take_uploads() == []


class TestCredentialsNeverReachTheLog:
    def check(self, caplog: pytest.LogCaptureFixture) -> None:
        assert caplog.records, "expected at least one DEBUG record"
        assert STATION_ID not in caplog.text
        assert STATION_KEY not in caplog.text
        assert "wrong-secret" not in caplog.text

    def test_accepted_upload(
        self, server: StationServer, caplog: pytest.LogCaptureFixture
    ) -> None:
        with caplog.at_level(logging.DEBUG, logger="sws12500-sensors"):
            send_to(server, pws_target())

        self.check(caplog)
        assert f"GET {PWS_PATH}?<redacted> from 127.0.0.1 -> 200" in caplog.text

    def test_rejected_upload(
        self, server: StationServer, caplog: pytest.LogCaptureFixture
    ) -> None:
        with caplog.at_level(logging.DEBUG, logger="sws12500-sensors"):
            send_to(server, pws_target(pws_params(PASSWORD="wrong-secret")))

        self.check(caplog)

    def test_unknown_path(
        self, server: StationServer, caplog: pytest.LogCaptureFixture
    ) -> None:
        with caplog.at_level(logging.DEBUG, logger="sws12500-sensors"):
            send_to(server, f"/other?ID={STATION_ID}&PASSWORD={STATION_KEY}")

        self.check(caplog)

    def test_malformed_request_line(
        self, server: StationServer, caplog: pytest.LogCaptureFixture
    ) -> None:
        request = (
            f"GET {PWS_PATH}?ID={STATION_ID}&PASSWORD={STATION_KEY} "
            "HTTP/1.1 extra words\r\n\r\n"
        ).encode()

        with caplog.at_level(logging.DEBUG, logger="sws12500-sensors"):
            answer = raw_exchange(server, request)

        assert b"Error code: 400" in answer
        self.check(caplog)


class TestCreateServer:
    def test_creates_a_listener(self, make_settings: SettingsFactory) -> None:
        station_server = create_server(make_settings())

        try:
            assert station_server.port > 0
            assert station_server.server_name == "127.0.0.1"
        finally:
            station_server.server_close()

    def test_port_in_use(self, server: StationServer) -> None:
        settings = replace(server.settings, listen_port=server.port)

        with pytest.raises(RuntimeError, match="Cannot listen on 127.0.0.1:") as error:
            create_server(settings)

        assert "CAP_NET_BIND_SERVICE" not in str(error.value)

    def test_privileged_port_hint(
        self, make_settings: SettingsFactory, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def refuse(self: StationServer, settings: object) -> None:
            raise PermissionError(13, "Permission denied")

        monkeypatch.setattr(server_module.StationServer, "__init__", refuse)
        settings = replace(make_settings(), listen_port=80)

        with pytest.raises(RuntimeError, match="CAP_NET_BIND_SERVICE") as error:
            create_server(settings)

        assert "Cannot listen on 127.0.0.1:80" in str(error.value)

    def test_ipv6_listener(self, make_settings: SettingsFactory) -> None:
        settings = replace(make_settings(), listen_host="::1")

        try:
            station_server = StationServer(settings)
        except OSError:
            pytest.skip("IPv6 loopback is not available")

        try:
            assert station_server.address_family == socket.AF_INET6
        finally:
            station_server.server_close()
