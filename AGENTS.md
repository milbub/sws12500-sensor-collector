# AGENTS.md

Guidance for AI coding agents working in this repository. See
[README.md](README.md) for user-facing documentation and
[ROADMAP.md](ROADMAP.md) for the plan, decisions and open questions.

## Git workflow

- **Commit automatically after each logical change.** One self-contained
  change = one commit (e.g. dependency bump, bug fix, refactor, docs).
  Do not batch unrelated changes into one commit.
- **Never push.** Pushing is done manually by the user.
- Commit messages: short imperative subject line in English (≤ 72 chars),
  blank line, optional body explaining *why*.
- Never commit secrets or personal data: `.env`, tokens, station IDs and
  keys, IP addresses, usernames or paths. Use obvious placeholders in docs.

## Project overview

Small Python service packaged with a src layout (`pyproject.toml`,
setuptools). It is a sibling of dirigera-sensor-collector and mirrors its
structure, configuration and deployment on purpose – keep them aligned.
Package `src/sws12500_sensor_collector/`, one concern per module:

- `config.py` – `Settings.from_environment()` loads and validates all env
  variables; invalid configuration raises `ValueError` → exit code 2. It
  also defines the sensor IDs (`outdoor`, `indoor`, `ch1`…`ch7`).
- `protocol.py` – wire level: PWS/WU and WSLink parameter mappings,
  constant-time credential check, imperial → metric conversion with fixed
  rounding (documented in README "Unit conversion" – keep both in sync).
  An empty or invalid value yields no field, never a zero. Both protocols
  must produce the same field names, units and types.
- `sensors.py` – `SensorReading` (UTC timestamp, values keyed by InfluxDB
  field name), the field catalogue `FIELD_FORMATS`, and `SensorTracker`,
  which reports a sensor as unreachable once it has been seen and then is
  missing from an upload (PWS/WU) or flagged as disconnected (WSLink).
- `reachability.py` – `ReachabilityGate` decides per sensor whether a
  reading is written: unreachable readings are skipped, and a longer
  outage starts an in-memory recovery hold (monotonic clock) after the
  sensor reports again. Same rules as dirigera-sensor-collector; they are
  documented in README "Reachability and recovery hold" – keep both in
  sync.
- `influx.py` – `InfluxOutput` builds `influxdb_client.Point`s, imported
  lazily; dry-run never opens a connection.
- `watchdog.py` – `StationWatchdog` warns once when no authenticated
  upload arrived for `STATION_TIMEOUT_SECONDS` and reports the recovery.
- `server.py` – standard-library HTTP(S) listener for both routes
  (`GET` and `POST`). It only authenticates, answers and queues uploads;
  `handle_request()` serves one connection with a timeout so the service
  loop stays single-threaded. With `TLS_CERT_FILE` the handshake is done
  per accepted connection under the same timeout.
- `service.py` – `Pipeline` (tracker, gate, InfluxDB output, watchdog)
  and the loop that alternates `handle_request()` with processing the
  queued uploads; signal handling, logging setup, `main()`.

Entry point (`[project.scripts]`): `sws12500-sensor-collector` →
`service:main`; `python -m sws12500_sensor_collector` runs the collector.
The logger name `sws12500-sensors` is part of the log output users see –
do not rename it casually.

`deploy/install_service.sh` – idempotent systemd installer/uninstaller,
kept as close as possible to the one in dirigera-sensor-collector. The
unit runs `python -m sws12500_sensor_collector` from the project venv and
grants `CAP_NET_BIND_SERVICE` (the station can only send to port 80).
Nothing is hard-coded: project dir defaults to the parent of `deploy/`,
user to `$SUDO_USER` (or the project dir owner), all overridable by
options. Keep it generic – no personal usernames, hosts or paths.

## Conventions

- Python ≥ 3.10, `from __future__ import annotations`, full type hints,
  frozen `slots=True` dataclasses, docstrings on every function/class.
- Code, comments, logs and docs in English.
- Keep the defensive style: a malformed or failing upload must be logged
  and answered, never crash the service.
- Never log the station ID or key, nor a raw query string that may
  contain them.
- Time handling: InfluxDB timestamps are **UTC**; log timestamps use
  **system local time**. Do not mix them.
- Configuration only via environment variables; document every new
  variable in the README configuration table and in `.env.example`
  (`tests/test_env_example.py` enforces this, and checks the Default
  column of the table, including its *required* marks, against the code).
- Keep one concern per module; add a matching `tests/test_<module>.py`.

## Dependencies

- Runtime versions are pinned exactly (`==`) in `requirements.txt`, the
  single source of truth: `pyproject.toml` reads it via
  `[tool.setuptools.dynamic]`. Dev tools are pinned in
  `requirements-dev.txt`, which also installs the package in editable
  mode. When updating, diff the library source between versions and
  reflect useful changes.
- `influxdb-client` is the only runtime dependency; the HTTP listener
  uses the standard library on purpose.

## Tests

The pytest suite lives in `tests/` (one test module per source module)
and runs against the installed package; it needs no weather station,
InfluxDB, root or systemd:

```bash
.venv/bin/pip install -r requirements-dev.txt
```

```bash
.venv/bin/pytest
```

- `tests/fakes.py` – sample uploads (`pws_params`, `wslink_params`) and
  `send()`, which sends one HTTP request while a helper thread serves it
  and returns only after that thread has finished, so tests never sleep
  or race.
- `tests/conftest.py` – autouse fixture that clears every application
  environment variable, plus `base_env`, `make_settings` and `server` (a
  real listener on an ephemeral loopback port). The TLS tests create a
  self-signed certificate with the `openssl` command and are skipped
  when it is missing.
- Expected converted values are written as literals, never computed with
  the code under test.
- Time-dependent logic takes an injectable monotonic time (`now=` for
  `ReachabilityGate` and `StationWatchdog`); tests pass explicit values
  instead of sleeping.
- Patch names where they are looked up, e.g. `service.parse_upload`.
  InfluxDB writes are tested by monkeypatching
  `influxdb_client.InfluxDBClient`; dry-run output is asserted as exact
  line protocol.
- InfluxDB field types must stay stable (`humidity`, `wind_direction` and
  `battery_ok` are integers, everything else is a float): a type change
  makes InfluxDB reject the points.

Every new feature or bug fix comes with tests. Run the whole suite before
each commit; it must pass.

Never write to a real InfluxDB without the user's consent.
