# sws12500-sensor-collector – roadmap

A small Python service that receives weather data pushed by a **Sencor
SWS 12500** weather station and writes it to **InfluxDB 2.x**. It is a
sibling of
[dirigera-sensor-collector](https://github.com/milbub/dirigera-sensor-collector)
and deliberately mirrors its structure, features, configuration and
deployment. How the station data is captured is derived from
[schizza/SWS-12500-custom-component](https://github.com/schizza/SWS-12500-custom-component)
(MIT).

Status: **implemented, not yet verified on a real station.** Milestones
M0–M3 and M5 are done and covered by tests; M4 needs the station itself.

## Scope

- Sencor SWS 12500 with firmware < 3.0 (PWS/WU protocol) is the primary
  target.
- Sencor SWS 16600 and SWS 12500 with firmware ≥ 3.0 (WSLink protocol) are
  supported as well.
- Other stations and vendors, Home Assistant, and re-sending data to Windy
  or Počasí Meteo are out of scope.

## Decisions

| Topic | Decision |
| --- | --- |
| Protocol | PWS/WU and WSLink, each on its own route, both active at the same time |
| Listening port | `80` by default, because with firmware 1.0 the station sends nothing at all when its URL contains `:port`, and port 80 without it; the systemd unit grants `CAP_NET_BIND_SERVICE` so the service still runs unprivileged |
| HTTP server | Python standard library, single-threaded with timeouts; `influxdb-client` stays the only runtime dependency |
| Units | Everything is stored in metric units (see [Unit conversion](#unit-conversion)) |
| Data model | One InfluxDB point per sensor and upload, as in dirigera-sensor-collector |
| Offline sensors | A sensor whose values are missing from an upload is not written; recovery hold with the same rules and variables as dirigera-sensor-collector |
| Watchdog | Warning when the station has sent nothing for `STATION_TIMEOUT_SECONDS`, info when it recovers |
| Timestamps | UTC, taken when the upload is received (the station sends `dateutc=now`) |
| Authentication | Uploads with a wrong station ID or key get `401`; credentials are never logged |
| Language | Code, comments, logs and docs in English |

Not planned: a minimum write interval, forwarding uploads to another
server, and derived values the station does not send over PWS/WU (heat
index, wind chill, compass direction as text).

## How the station sends data

The station pushes; the collector is an HTTP server.

| | PWS/WU (firmware < 3.0) | WSLink (firmware ≥ 3.0, SWS 16600) |
| --- | --- | --- |
| Request | `GET /weatherstation/updateweatherstation.php` | `GET` or `POST /data/upload.php` |
| Credentials | `ID`, `PASSWORD` | `wsid`, `wspw` |
| Units | imperial | metric |
| Transport | plain HTTP | often HTTPS |
| Sensor state | only a missing or empty value | connection flags, battery levels |
| Additional sensors | channels 1–4 | channels 1–7 |

PWS/WU has only four slots for additional sensors (`soiltempf`,
`soiltemp2f`…`soiltemp4f`), so sensors on channels 5–7 never reach the
collector over this protocol.

The station is configured in AP mode: hold `[SENSOR / WI-FI]` for 6 s,
join the `PWS-XXXXXX` network and open `http://192.168.1.1`. The SETUP
page has a third weather server section (URL, Station ID, Station key)
for a custom server; the Wunderground and Weathercloud sections stay
independent. All fields must be filled in again on every edit.

## Unit conversion

PWS/WU uploads are imperial. Every value is converted before it is
printed or written, so InfluxDB only ever contains metric values.
Conversion lives in `protocol.py` and is covered by tests with exact
expected values.

| PWS/WU parameter | Sent as | Stored as | Conversion | Decimals |
| --- | --- | --- | --- | --- |
| `tempf`, `dewptf`, `indoortempf`, `soiltempf`, `soiltemp2f`… | °F | °C | (°F − 32) × 5 / 9 | 2 |
| `baromin` | inHg | hPa | inHg × 33.8639 | 1 |
| `windspeedmph`, `windgustmph` | mph | m/s | mph × 0.44704 | 2 |
| `rainin` | in/h | mm/h | in/h × 25.4 | 1 |
| `dailyrainin` | in | mm | in × 25.4 | 1 |
| `humidity`, `indoorhumidity`, `soilmoisture`… | % | % | none | integer |
| `winddir` | ° | ° | none | integer |
| `solarradiation` | W/m² | W/m² | none | as sent |
| `UV` | index | index | none | as sent |

Rules:

- Results are rounded to the listed decimals so float artefacts such as
  `11.279999` never reach InfluxDB.
- Temperatures keep two decimals: a 0.1 °F step is about 0.06 °C, so one
  decimal would lose resolution of values sent in tenths of °F.
- An empty, missing or non-numeric value yields no field; it is never
  converted to zero. The same goes for a number beyond ±1 000 000, which
  no quantity of the station can reach.
- A humidity outside 0–100 % yields no field either: stations of this
  family send `255` for a sensor that measures only temperature, such as
  a pool sensor.
- WSLink uploads are already metric and are stored without conversion,
  using the same field names and units.

## InfluxDB data model

Measurement `weather_station` (configurable), one point per sensor and
upload.

- **Tags:** `sensor_id` (`outdoor`, `indoor`, `ch1`…`ch7`), `name`,
  `model`, `locality`. `model` comes from `STATION_MODEL`; `locality`
  comes from `STATION_LOCALITY`, is the same on every point of one
  collector and is left out when not configured. It replaces the
  per-sensor `room` tag of dirigera-sensor-collector, so that several
  stations can share a bucket.
- **Fields:**
  - `outdoor` (7-in-1 sensor): `temperature` (°C), `humidity` (%),
    `dew_point` (°C), `wind_speed` (m/s), `wind_gust` (m/s),
    `wind_direction` (°), `rain_rate` (mm/h), `rain_daily` (mm),
    `solar_radiation` (W/m²), `uv_index`
  - `indoor` (console): `temperature` (°C), `humidity` (%), `pressure`
    (hPa)
  - `ch1`…`ch7` (additional sensors): `temperature` (°C), `humidity` (%);
    over PWS/WU only `ch1`…`ch4`, and no `humidity` for sensors that
    measure only temperature
  - WSLink only: `heat_index`, `wind_chill`, `wbgt` (°C), `rain_hourly`,
    `rain_weekly`, `rain_monthly`, `rain_yearly` (mm) on `outdoor`, and
    `battery_ok` (1 = normal, 0 = low) on every sensor

Example:

```text
weather_station,model=SWS\ 12500,name=Outdoor,sensor_id=outdoor dew_point=10.06,humidity=92i,rain_daily=1.2,rain_rate=0,solar_radiation=120.5,temperature=11.28,uv_index=1,wind_direction=225i,wind_gust=4.02,wind_speed=2.1
weather_station,model=SWS\ 12500,name=Indoor,sensor_id=indoor humidity=44i,pressure=1013.3,temperature=22.39
weather_station,model=SWS\ 12500,name=Channel\ 1,sensor_id=ch1 humidity=51i,temperature=18.89
```

## Configuration

Environment variables only, as in dirigera-sensor-collector.

| Variable | Default | Notes |
| --- | --- | --- |
| `STATION_ID` | – (required) | Station ID the station must send |
| `STATION_KEY` | – (required) | Station key the station must send |
| `STATION_MODEL` | `SWS 12500` | Value of the `model` tag |
| `STATION_LOCALITY` | – | Optional `locality` tag on every point; no tag when unset |
| `LISTEN_HOST` | `0.0.0.0` | Address to listen on |
| `LISTEN_PORT` | `80` | Port to listen on |
| `TLS_CERT_FILE`, `TLS_KEY_FILE` | – | Serve HTTPS instead of HTTP |
| `STATION_TIMEOUT_SECONDS` | `300` | Watchdog; `0` disables it |
| `SENSOR_NAMES` | `Outdoor`, `Indoor`, `Channel 1`…`Channel 7` | `name` tags, e.g. `outdoor=Garden,ch1=Cellar` |
| `LOG_LEVEL` | `INFO` | Unchanged |
| `INFLUX_ENABLED`, `INFLUX_DRY_RUN`, `INFLUX_URL`, `INFLUX_TOKEN`, `INFLUX_ORG`, `INFLUX_BUCKET` | unchanged | Same meaning and defaults |
| `INFLUX_MEASUREMENT` | `weather_station` | Only the default differs |
| `INFLUX_IGNORED_FIELDS`, `INFLUX_IGNORED_TAGS` | – | Unchanged |
| `INFLUX_RECOVERY_HOLD_SECONDS`, `INFLUX_RECOVERY_HOLD_MIN_UNREACHABLE_SAMPLES` | `1800`, `2` | Unchanged; to be reviewed in M4 |

Dropped because they are DIRIGERA-specific: `DIRIGERA_IP`,
`DIRIGERA_TOKEN`, `POLL_INTERVAL_SECONDS`, `ALPSTUGA_DISPLAY_CONTROL_*`.

## Project structure

```text
├── pyproject.toml           package metadata, command, pytest config
├── requirements.txt         pinned runtime dependencies
├── requirements-dev.txt     + pytest and an editable install
├── .env.example             configuration template
├── deploy/
│   └── install_service.sh   systemd service installer / uninstaller
├── src/sws12500_sensor_collector/
│   ├── __main__.py          python -m sws12500_sensor_collector
│   ├── config.py            Settings loaded from environment variables
│   ├── protocol.py          upload parsing, authentication, unit conversion
│   ├── sensors.py           per-sensor readings and output lines
│   ├── reachability.py      offline filtering and recovery hold
│   ├── influx.py            InfluxDB points, writes and dry-run
│   ├── server.py            HTTP(S) listener
│   ├── watchdog.py          station timeout detection
│   └── service.py           main loop and entry point
└── tests/                   pytest suite, one module per source module
```

## Milestones

### M0 – Skeleton ✅

- `pyproject.toml`, pinned requirements, MIT license, `.gitignore`,
  `AGENTS.md` with the same rules as dirigera-sensor-collector.
- `config.py` with validation, `.env.example`, and the test that keeps
  the code, `.env.example` and the README in sync.

### M1 – PWS/WU ingest ✅

- `protocol.py`: query parsing, constant-time credential check, unit
  conversion as specified above.
- `sensors.py`: split one upload into `outdoor`, `indoor` and `chN`
  readings; human-readable output line per sensor.
- `server.py` and `service.py`: listener, routing, signal handling, clean
  shutdown.
- Tests against a real loopback HTTP server; no station needed.

### M2 – InfluxDB, reachability, watchdog ✅

- `influx.py` with field and tag filtering and dry-run line protocol.
- `reachability.py`: skip offline sensors, recovery hold.
- `watchdog.py`: station timeout warning and recovery message.

### M3 – Deployment and documentation ✅

- `deploy/install_service.sh` for `sws12500-sensors.service`, with
  `CAP_NET_BIND_SERVICE` and the hardening options of
  dirigera-sensor-collector.
- README: installation, configuration, data model, unit conversion,
  troubleshooting.
- Station setup guide: AP mode, the custom server section, the firmware
  port bug, and testing with `curl`.

### M4 – Verification on a real station ⏳

Not started – it cannot be done without the hardware.

1. Install the service on the target host with
   `sudo deploy/install_service.sh`. The installer has only been checked
   for syntax and by its tests; it has not run on a systemd host yet.
2. Configure the station as described in the README and capture real
   uploads with `LOG_LEVEL=DEBUG` and `INFLUX_DRY_RUN=true`.
3. Settle the open questions below and adjust defaults where needed.
4. Enable InfluxDB writes.

### M5 – WSLink / SWS 16600 ✅

- `/data/upload.php` over `GET` and `POST`, `wsid`/`wspw`.
- Connection flags drive reachability; battery levels; hourly to yearly
  rain totals; heat index, wind chill and WBGT as sent by the station.
- Optional TLS termination (`TLS_CERT_FILE`, `TLS_KEY_FILE`).
- `STATION_MODEL` sets the `model` tag.

Implemented from the upstream parameter mapping; not verified against a
real WSLink station.

## Open questions for M4

- **Channel mapping:** upstream labels `soiltempf` as "CH2"; the
  assumption here is that it is channel 1 on the console.
- **Disconnected sensor:** unknown whether the station omits the
  parameter, sends it empty, or repeats the last value. In the last case
  the recovery hold cannot work over PWS/WU.
- **Upload interval:** unknown; the watchdog default depends on it.
- **Recovery hold defaults:** 1800 s after 2 samples comes from
  dirigera-sensor-collector and may be too long for a weather station.
- **URL field:** the README says to enter only the address of the
  collector, as the upstream guide does. Whether the station also accepts
  an `http://` prefix or a host name is unknown.
- **Sentinel values:** a humidity of `255` is known and ignored. Unknown
  whether the station ever sends a placeholder such as `-9999` for
  another quantity; such a value would currently be stored as a
  measurement.
- **WSLink over HTTPS:** unknown which TLS versions the stations support;
  the listener uses Python's defaults (TLS 1.2 and newer).
