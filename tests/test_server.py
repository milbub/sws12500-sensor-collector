"""Tests for the HTTP listener against a real loopback socket (server.py)."""

from __future__ import annotations

import logging
import shutil
import socket
import subprocess
import threading
import time
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterator
from urllib.parse import urlencode

import pytest

from conftest import SettingsFactory
from fakes import (
    FORM_HEADERS,
    STATION_ID,
    STATION_KEY,
    pws_params,
    pws_target,
    send_to,
    wslink_params,
    wslink_target,
)
from sws12500_sensor_collector import server as server_module
from sws12500_sensor_collector.protocol import PWS_PATH, WSLINK_PATH, Protocol
from sws12500_sensor_collector.server import (
    MAX_BODY_BYTES,
    DeadlineReader,
    StationRequestHandler,
    StationServer,
    create_server,
    loggable,
    parse_parameters,
    strip_query,
)


def raw_exchange(station_server: StationServer, payload: bytes) -> bytes:
    """Send raw bytes to the listener and return everything it answers.

    The listener has always finished with the connection when this returns
    or raises, so its log records and queue can be inspected right away.
    """
    thread = threading.Thread(target=station_server.handle_request, daemon=True)
    thread.start()
    chunks: list[bytes] = []

    try:
        with socket.create_connection(
            ("127.0.0.1", station_server.port), timeout=5
        ) as sock:
            if payload:
                sock.sendall(payload)

            while chunk := sock.recv(4096):
                chunks.append(chunk)
    finally:
        thread.join(timeout=5)
        assert not thread.is_alive()

    return b"".join(chunks)


class TestHelpers:
    def test_strip_query(self) -> None:
        assert strip_query("/a/b.php?ID=x&PASSWORD=y") == "/a/b.php?<redacted>"
        assert strip_query("no query here") == "no query here"

    def test_strip_query_keeps_nothing_after_the_question_mark(self) -> None:
        # A key that is not URL-encoded may contain spaces and quotes, so
        # the end of the query string cannot be recognized.
        assert strip_query("GET /a/b.php?ID=x&PASSWORD=y HTTP/1.1") == (
            "GET /a/b.php?<redacted>"
        )
        assert strip_query("Bad request syntax ('/x?PASSWORD=a'b c')") == (
            "Bad request syntax ('/x?<redacted>"
        )
        assert strip_query("/x?PASSWORD=a\nb?c") == "/x?<redacted>"

    def test_loggable(self) -> None:
        assert loggable("/a/b.php?ID=x&PASSWORD=y") == "/a/b.php?<redacted>"
        assert loggable("/a\x1b[31m\x00b") == "/a?[31m?b"
        assert loggable("/ok/č") == "/ok/č"
        assert loggable("x" * 500) == "x" * 200 + "…"

    def test_parse_parameters(self) -> None:
        assert parse_parameters("a=1&b=&a=2&c=x%20y&d=%C4%8D") == {
            "a": "2",
            "b": "",
            "c": "x y",
            "d": "č",
        }
        assert parse_parameters("") == {}


class TestDeadlineReader:
    def test_reads_what_the_client_sent(self) -> None:
        ours, theirs = socket.socketpair()

        with ours, theirs:
            theirs.sendall(b"hello")
            reader = DeadlineReader(ours, deadline=time.monotonic() + 5)
            buffer = bytearray(16)

            assert reader.readinto(buffer) == 5
            assert bytes(buffer[:5]) == b"hello"

    def test_end_of_stream(self) -> None:
        ours, theirs = socket.socketpair()

        with ours:
            theirs.close()
            reader = DeadlineReader(ours, deadline=time.monotonic() + 5)

            assert reader.readinto(bytearray(16)) == 0

    def test_nothing_is_read_after_the_deadline(self) -> None:
        ours, theirs = socket.socketpair()

        with ours, theirs:
            theirs.sendall(b"too late")
            reader = DeadlineReader(ours, deadline=time.monotonic() - 1)

            with pytest.raises(TimeoutError, match="too slowly"):
                reader.readinto(bytearray(16))

    def test_a_read_waits_only_until_the_deadline(self) -> None:
        ours, theirs = socket.socketpair()

        with ours, theirs:
            # Far longer than the deadline; it must not be what limits the
            # read.
            ours.settimeout(30)
            reader = DeadlineReader(ours, deadline=time.monotonic() + 0.05)
            started = time.monotonic()

            with pytest.raises(TimeoutError):
                reader.readinto(bytearray(16))

            assert time.monotonic() - started < 3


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

    @pytest.mark.parametrize("method", ["GET", "POST"])
    def test_malformed_target_is_answered(
        self,
        server: StationServer,
        caplog: pytest.LogCaptureFixture,
        method: str,
    ) -> None:
        # An absolute URL with a broken IPv6 host cannot be split.
        request = (
            f"{method} http://[x{PWS_PATH}?ID={STATION_ID}&PASSWORD={STATION_KEY} "
            "HTTP/1.1\r\nHost: x\r\nContent-Length: 0\r\n\r\n"
        ).encode()

        with caplog.at_level(logging.DEBUG, logger="sws12500-sensors"):
            answer = raw_exchange(server, request)

        assert answer.startswith(b"HTTP/1.1 400 Bad Request\r\n")
        assert answer.endswith(b"\r\n\r\nBad Request")
        assert server.take_uploads() == []
        assert "Ignoring request with a malformed target from 127.0.0.1" in (
            caplog.text
        )
        assert "Unhandled error" not in caplog.text
        assert STATION_KEY not in caplog.text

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

    def test_trickling_headers_are_dropped_at_the_deadline(
        self, server: StationServer, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # Each read succeeds well within the timeout, but the request as a
        # whole takes too long.
        monkeypatch.setattr(StationRequestHandler, "timeout", 0.3)
        thread = threading.Thread(target=server.handle_request, daemon=True)
        thread.start()
        started = time.monotonic()

        with socket.create_connection(("127.0.0.1", server.port), timeout=5) as sock:
            sock.sendall(f"GET {pws_target()} HTTP/1.1\r\nX-Slow: ".encode())

            try:
                # Without the deadline the listener would keep reading for
                # the whole five seconds.
                for _ in range(100):
                    sock.sendall(b"a")
                    time.sleep(0.05)

                    if not thread.is_alive():
                        break
            except OSError:
                pass  # the listener has already closed the connection

        thread.join(timeout=5)

        assert not thread.is_alive()
        assert time.monotonic() - started < 2
        assert server.take_uploads() == []

        status, _, _ = send_to(server, pws_target())
        assert status == 200

    def test_response_is_not_written_under_the_rest_of_the_deadline(
        self, server: StationServer, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        timeouts: list[float | None] = []
        respond = StationRequestHandler._respond

        def spy(handler: StationRequestHandler, *args: object) -> None:
            respond(handler, *args)
            timeouts.append(handler.connection.gettimeout())

        monkeypatch.setattr(StationRequestHandler, "_respond", spy)

        status, _, _ = send_to(server, pws_target())

        assert status == 200
        assert timeouts == [StationRequestHandler.timeout]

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

    def test_key_with_a_quote_sent_without_url_encoding(
        self, make_settings: SettingsFactory, caplog: pytest.LogCaptureFixture
    ) -> None:
        station_server = StationServer(make_settings(STATION_KEY="alpha'bravo"))
        request = (
            f"GET {PWS_PATH}?ID={STATION_ID}&PASSWORD=alpha'bravo&tempf=52.3 "
            "HTTP/1.1\r\nHost: x\r\n\r\n"
        ).encode()

        try:
            with caplog.at_level(logging.DEBUG, logger="sws12500-sensors"):
                answer = raw_exchange(station_server, request)

            uploads = station_server.take_uploads()
        finally:
            station_server.server_close()

        assert answer.startswith(b"HTTP/1.1 200 ")
        assert len(uploads) == 1
        assert f"GET {PWS_PATH}?<redacted> from 127.0.0.1 -> 200" in caplog.text
        assert "alpha" not in caplog.text
        assert "bravo" not in caplog.text

    def test_key_with_a_space_sent_without_url_encoding(
        self, server: StationServer, caplog: pytest.LogCaptureFixture
    ) -> None:
        # The space splits the request line into too many words, so
        # http.server rejects it and reports the whole line.
        request = (
            f"GET {PWS_PATH}?ID={STATION_ID}&PASSWORD=alpha'bravo charlie "
            "HTTP/1.1\r\nHost: x\r\n\r\n"
        ).encode()

        with caplog.at_level(logging.DEBUG, logger="sws12500-sensors"):
            answer = raw_exchange(server, request)

        assert b"400" in answer
        assert "Bad request syntax" in caplog.text
        self.check(caplog)
        assert "alpha" not in caplog.text
        assert "bravo" not in caplog.text
        assert "charlie" not in caplog.text


class TestLogSafety:
    def test_control_characters_in_the_path_are_not_logged(
        self, server: StationServer, caplog: pytest.LogCaptureFixture
    ) -> None:
        request = b"GET /evil\x1b[2J\x07path HTTP/1.1\r\nHost: x\r\n\r\n"

        with caplog.at_level(logging.DEBUG, logger="sws12500-sensors"):
            answer = raw_exchange(server, request)

        assert answer.startswith(b"HTTP/1.1 404 ")
        assert "\x1b" not in caplog.text
        assert "\x07" not in caplog.text
        assert "unknown path /evil?[2J?path from 127.0.0.1" in caplog.text

    def test_long_path_is_truncated_in_the_log(
        self, server: StationServer, caplog: pytest.LogCaptureFixture
    ) -> None:
        with caplog.at_level(logging.DEBUG, logger="sws12500-sensors"):
            send_to(server, "/" + "a" * 5000)

        assert all(len(record.getMessage()) < 400 for record in caplog.records)


class TestCreateServer:
    def test_creates_a_listener(self, make_settings: SettingsFactory) -> None:
        station_server = create_server(make_settings())

        try:
            assert station_server.port > 0
            assert station_server.server_name == "127.0.0.1"
        finally:
            station_server.server_close()

    def test_port_is_never_shared(self) -> None:
        assert StationServer.allow_reuse_address is True
        assert StationServer.allow_reuse_port is False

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


class TestWslinkUploads:
    def test_get(self, server: StationServer) -> None:
        status, body, _ = send_to(server, wslink_target())

        assert (status, body) == (200, "OK")
        (upload,) = server.take_uploads()
        assert upload.protocol is Protocol.WSLINK
        assert upload.params == wslink_params()

    def test_post_with_form_body(self, server: StationServer) -> None:
        status, body, _ = send_to(
            server,
            WSLINK_PATH,
            method="POST",
            body=urlencode(wslink_params()),
            headers=FORM_HEADERS,
        )

        assert (status, body) == (200, "OK")
        (upload,) = server.take_uploads()
        assert upload.protocol is Protocol.WSLINK
        assert upload.params == wslink_params()

    def test_post_merges_query_and_body_and_the_body_wins(
        self, server: StationServer
    ) -> None:
        query = urlencode({"wsid": STATION_ID, "wspw": "stale", "t1tem": "1.0"})
        body = urlencode({"wspw": STATION_KEY, "t1tem": "11.3", "t1hum": "92"})

        status, _, _ = send_to(
            server,
            f"{WSLINK_PATH}?{query}",
            method="POST",
            body=body,
            headers=FORM_HEADERS,
        )

        assert status == 200
        (upload,) = server.take_uploads()
        assert upload.params == {
            "wsid": STATION_ID,
            "wspw": STATION_KEY,
            "t1tem": "11.3",
            "t1hum": "92",
        }

    def test_post_to_the_pws_path_is_accepted_too(self, server: StationServer) -> None:
        status, _, _ = send_to(
            server,
            PWS_PATH,
            method="POST",
            body=urlencode(pws_params()),
            headers=FORM_HEADERS,
        )

        assert status == 200
        assert server.take_uploads()[0].protocol is Protocol.PWS

    @pytest.mark.parametrize("overrides", [{"wspw": "wrong"}, {"wsid": None}])
    def test_wrong_credentials(
        self,
        server: StationServer,
        overrides: dict[str, str | None],
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        with caplog.at_level(logging.WARNING, logger="sws12500-sensors"):
            status, _, _ = send_to(
                server,
                WSLINK_PATH,
                method="POST",
                body=urlencode(wslink_params(**overrides)),
                headers=FORM_HEADERS,
            )

        assert status == 401
        assert server.take_uploads() == []
        assert "Rejected WSLink upload from 127.0.0.1" in caplog.text

    def test_credentials_of_the_other_protocol_are_rejected(
        self, server: StationServer
    ) -> None:
        target = f"{WSLINK_PATH}?{urlencode(pws_params())}"

        status, _, _ = send_to(server, target)

        assert status == 401

    def test_post_without_content_length(self, server: StationServer) -> None:
        request = f"POST {WSLINK_PATH} HTTP/1.1\r\nHost: x\r\n\r\n".encode()

        answer = raw_exchange(server, request)

        assert answer.startswith(b"HTTP/1.1 411 ")
        assert server.take_uploads() == []

    def test_post_with_invalid_content_length(self, server: StationServer) -> None:
        request = (
            f"POST {WSLINK_PATH} HTTP/1.1\r\nHost: x\r\n"
            "Content-Length: -5\r\n\r\n"
        ).encode()

        assert raw_exchange(server, request).startswith(b"HTTP/1.1 411 ")

    def test_oversized_body_is_rejected_without_reading_it(
        self, server: StationServer, caplog: pytest.LogCaptureFixture
    ) -> None:
        request = (
            f"POST {WSLINK_PATH} HTTP/1.1\r\nHost: x\r\n"
            f"Content-Length: {MAX_BODY_BYTES + 1}\r\n\r\n"
        ).encode()

        with caplog.at_level(logging.WARNING, logger="sws12500-sensors"):
            answer = raw_exchange(server, request)

        assert answer.startswith(b"HTTP/1.1 413 ")
        assert server.take_uploads() == []
        assert "byte body" in caplog.text

    def test_body_at_the_size_limit_is_read(self, server: StationServer) -> None:
        padding = "x" * (MAX_BODY_BYTES - len(urlencode(wslink_params())) - 5)
        body = urlencode(wslink_params()) + "&pad=" + padding
        assert len(body) == MAX_BODY_BYTES

        status, _, _ = send_to(
            server, WSLINK_PATH, method="POST", body=body, headers=FORM_HEADERS
        )

        assert status == 200

    def test_incomplete_body_is_dropped_after_the_timeout(
        self, server: StationServer, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(StationRequestHandler, "timeout", 0.2)
        request = (
            f"POST {WSLINK_PATH} HTTP/1.1\r\nHost: x\r\n"
            "Content-Length: 100\r\n\r\nwsid=only-a-part"
        ).encode()
        started = time.monotonic()

        raw_exchange(server, request)

        assert time.monotonic() - started < 3
        assert server.take_uploads() == []

    def test_trickling_body_is_dropped_at_the_deadline(
        self, server: StationServer, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # Each read succeeds well within the socket timeout, but the body
        # as a whole takes too long.
        monkeypatch.setattr(StationRequestHandler, "timeout", 0.3)
        thread = threading.Thread(target=server.handle_request, daemon=True)
        thread.start()
        started = time.monotonic()

        with socket.create_connection(("127.0.0.1", server.port), timeout=5) as sock:
            sock.sendall(
                f"POST {WSLINK_PATH} HTTP/1.1\r\nHost: x\r\n"
                "Content-Length: 1000\r\n\r\n".encode()
            )

            try:
                # Without the deadline the listener would keep reading for
                # the whole five seconds.
                for _ in range(100):
                    sock.sendall(b"a")
                    time.sleep(0.05)

                    if not thread.is_alive():
                        break
            except OSError:
                pass  # the listener has already closed the connection

        thread.join(timeout=5)

        assert not thread.is_alive()
        assert time.monotonic() - started < 2
        assert server.take_uploads() == []

    def test_keep_alive_request_still_closes_the_connection(
        self, server: StationServer
    ) -> None:
        request = (
            f"GET {wslink_target()} HTTP/1.1\r\nHost: x\r\n"
            "Connection: keep-alive\r\n\r\n"
        ).encode()

        # raw_exchange reads until the listener closes the connection.
        answer = raw_exchange(server, request)

        assert answer.startswith(b"HTTP/1.1 200 OK\r\n")
        assert b"Connection: close\r\n" in answer
        assert answer.endswith(b"\r\n\r\nOK")

    def test_body_credentials_never_reach_the_log(
        self, server: StationServer, caplog: pytest.LogCaptureFixture
    ) -> None:
        with caplog.at_level(logging.DEBUG, logger="sws12500-sensors"):
            send_to(
                server,
                WSLINK_PATH,
                method="POST",
                body=urlencode(wslink_params()),
                headers=FORM_HEADERS,
            )

        assert f"POST {WSLINK_PATH} from 127.0.0.1 -> 200" in caplog.text
        assert STATION_ID not in caplog.text
        assert STATION_KEY not in caplog.text


@pytest.fixture(scope="module")
def certificate(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, Path]:
    """Self-signed certificate and key, like the ones the README describes."""
    openssl = shutil.which("openssl")

    if openssl is None:
        pytest.skip("openssl is not available")

    directory = tmp_path_factory.mktemp("tls")
    cert = directory / "cert.pem"
    key = directory / "key.pem"

    subprocess.run(
        [
            openssl, "req", "-x509", "-newkey", "rsa:2048", "-nodes",
            "-keyout", str(key), "-out", str(cert),
            "-days", "2", "-subj", "/CN=sws12500-sensor-collector",
        ],
        check=True,
        capture_output=True,
        timeout=60,
    )

    return cert, key


@pytest.fixture
def tls_server(
    make_settings: SettingsFactory, certificate: tuple[Path, Path]
) -> Iterator[StationServer]:
    cert, key = certificate
    station_server = StationServer(
        make_settings(TLS_CERT_FILE=str(cert), TLS_KEY_FILE=str(key))
    )

    yield station_server

    station_server.server_close()


class TestTls:
    def test_plain_listener_reports_no_tls(self, server: StationServer) -> None:
        assert server.tls_enabled is False

    def test_upload_over_https(self, tls_server: StationServer) -> None:
        assert tls_server.tls_enabled is True

        status, body, _ = send_to(
            tls_server,
            WSLINK_PATH,
            method="POST",
            body=urlencode(wslink_params()),
            headers=FORM_HEADERS,
            tls=True,
        )

        assert (status, body) == (200, "OK")
        assert tls_server.take_uploads()[0].protocol is Protocol.WSLINK

    def test_certificate_and_key_in_one_file(
        self,
        make_settings: SettingsFactory,
        certificate: tuple[Path, Path],
        tmp_path: Path,
    ) -> None:
        cert, key = certificate
        combined = tmp_path / "combined.pem"
        combined.write_text(key.read_text() + cert.read_text())
        station_server = StationServer(make_settings(TLS_CERT_FILE=str(combined)))

        try:
            status, _, _ = send_to(station_server, wslink_target(), tls=True)
        finally:
            station_server.server_close()

        assert status == 200

    def test_plain_http_client_is_dropped_and_the_listener_survives(
        self, tls_server: StationServer, caplog: pytest.LogCaptureFixture
    ) -> None:
        request = f"GET {wslink_target()} HTTP/1.1\r\nHost: x\r\n\r\n".encode()

        with caplog.at_level(logging.DEBUG, logger="sws12500-sensors"):
            try:
                answer = raw_exchange(tls_server, request)
            except ConnectionError:
                answer = b""

        assert b"200" not in answer
        assert tls_server.take_uploads() == []
        assert (
            "127.0.0.1 connected with plain HTTP, but the listener serves HTTPS"
        ) in caplog.text
        assert STATION_KEY not in caplog.text

        status, _, _ = send_to(tls_server, wslink_target(), tls=True)
        assert status == 200

    def test_silent_client_cannot_block_the_handshake(
        self,
        tls_server: StationServer,
        monkeypatch: pytest.MonkeyPatch,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        monkeypatch.setattr(server_module, "REQUEST_TIMEOUT_SECONDS", 0.2)
        started = time.monotonic()

        with caplog.at_level(logging.DEBUG, logger="sws12500-sensors"):
            try:
                raw_exchange(tls_server, b"")
            except ConnectionError:
                pass

        assert time.monotonic() - started < 3
        assert "TLS handshake with 127.0.0.1 failed" in caplog.text

        status, _, _ = send_to(tls_server, wslink_target(), tls=True)
        assert status == 200

    def test_https_client_on_the_plain_listener_is_reported(
        self, server: StationServer, caplog: pytest.LogCaptureFixture
    ) -> None:
        with caplog.at_level(logging.WARNING, logger="sws12500-sensors"):
            with pytest.raises((OSError, AssertionError)):
                send_to(server, wslink_target(), tls=True)

        assert (
            "127.0.0.1 connected with HTTPS, but the listener serves plain HTTP"
        ) in caplog.text
        assert "TLS_CERT_FILE" in caplog.text
        assert server.take_uploads() == []

        status, _, _ = send_to(server, wslink_target())
        assert status == 200

    def test_missing_certificate_is_a_configuration_error(
        self, make_settings: SettingsFactory, tmp_path: Path
    ) -> None:
        settings = make_settings(TLS_CERT_FILE=str(tmp_path / "missing.pem"))

        with pytest.raises(RuntimeError, match="Cannot load the TLS certificate"):
            create_server(settings)

    def test_invalid_certificate_is_a_configuration_error(
        self, make_settings: SettingsFactory, tmp_path: Path
    ) -> None:
        broken = tmp_path / "broken.pem"
        broken.write_text("this is not a certificate")

        with pytest.raises(RuntimeError, match="TLS_CERT_FILE"):
            create_server(make_settings(TLS_CERT_FILE=str(broken)))
