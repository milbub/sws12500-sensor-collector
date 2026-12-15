"""Sample station uploads and helpers that talk to a loopback listener."""

from __future__ import annotations

import http.client
import threading
from typing import Callable, Mapping
from urllib.parse import urlencode

from sws12500_sensor_collector.protocol import PWS_PATH
from sws12500_sensor_collector.server import StationServer

STATION_ID = "test-station"
STATION_KEY = "test-key"


def pws_params(**overrides: str | None) -> dict[str, str]:
    """Return a complete PWS/WU upload; ``None`` removes a parameter."""
    params: dict[str, str] = {
        "ID": STATION_ID,
        "PASSWORD": STATION_KEY,
        "action": "updateraw",
        "realtime": "1",
        "rtfreq": "5",
        "dateutc": "now",
        "baromin": "29.923",
        "tempf": "52.3",
        "dewptf": "50.1",
        "humidity": "92",
        "windspeedmph": "4.7",
        "windgustmph": "9.0",
        "winddir": "225",
        "rainin": "0.0",
        "dailyrainin": "0.047",
        "solarradiation": "120.5",
        "UV": "1",
        "indoortempf": "72.3",
        "indoorhumidity": "44",
        "soiltempf": "66.0",
        "soilmoisture": "51",
    }

    for name, value in overrides.items():
        if value is None:
            params.pop(name, None)
        else:
            params[name] = value

    return params


def pws_target(params: Mapping[str, str] | None = None) -> str:
    """Return the request target of a PWS/WU upload."""
    return f"{PWS_PATH}?{urlencode(pws_params() if params is None else params)}"


def send(
    target: str,
    port: int,
    serve: Callable[[], None],
    method: str = "GET",
    body: str | None = None,
    headers: Mapping[str, str] | None = None,
) -> tuple[int, str, Mapping[str, str]]:
    """Send one request while ``serve`` handles it in a helper thread.

    Returns the status, body and headers once ``serve`` has finished, so
    everything the request triggered is observable afterwards.
    """
    thread = threading.Thread(target=serve, daemon=True)
    thread.start()

    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)

    try:
        connection.request(method, target, body=body, headers=dict(headers or {}))
        response = connection.getresponse()
        text = response.read().decode("utf-8")
        result = (response.status, text, dict(response.getheaders()))
    finally:
        connection.close()
        thread.join(timeout=5)

    assert not thread.is_alive(), "the listener did not finish the request"

    return result


def send_to(
    server: StationServer,
    target: str,
    method: str = "GET",
    body: str | None = None,
    headers: Mapping[str, str] | None = None,
) -> tuple[int, str, Mapping[str, str]]:
    """Send one request to a listener that handles exactly that request."""
    return send(
        target,
        server.port,
        server.handle_request,
        method=method,
        body=body,
        headers=headers,
    )
