# sws12500-sensor-collector

A small Python service that receives weather data pushed by a **Sencor
SWS 12500** weather station and writes it to **InfluxDB 2.x**.

Work in progress – see [ROADMAP.md](ROADMAP.md) for the plan and status.

## Configuration

All configuration is read from environment variables. For the systemd
service they live in `.env` in the project directory, using plain
`NAME=value` lines (no `export`, no `source`). [`.env.example`](.env.example)
lists every variable with its default.

| Variable | Default | Description |
| --- | --- | --- |
| `STATION_ID` | – (required) | Station ID the station must send |
| `STATION_KEY` | – (required) | Station key the station must send |
| `LISTEN_HOST` | `0.0.0.0` | Address to listen on |
| `LISTEN_PORT` | `80` | Port to listen on, 1–65535 |
| `STATION_TIMEOUT_SECONDS` | `300` | Warn when the station is silent for this long; `0` disables the watchdog |
| `SENSOR_NAMES` | – | `name` tags as `sensor_id=value` pairs, e.g. `outdoor=Garden,ch1=Cellar` |
| `SENSOR_ROOMS` | – | `room` tags, same format |
| `LOG_LEVEL` | `INFO` | Python log level |
| `INFLUX_ENABLED` | `false` | Write points to InfluxDB |
| `INFLUX_DRY_RUN` | `false` | Print line protocol, never connect; overrides `INFLUX_ENABLED` |
| `INFLUX_URL` | `http://localhost:8086` | InfluxDB URL |
| `INFLUX_TOKEN` | – | Required when writing is enabled |
| `INFLUX_ORG` | – | Required when writing is enabled |
| `INFLUX_BUCKET` | `sensors` | Target bucket |
| `INFLUX_MEASUREMENT` | `weather_station` | Measurement name |
| `INFLUX_IGNORED_FIELDS` | – | Comma-separated fields to skip |
| `INFLUX_IGNORED_TAGS` | – | Comma-separated tags to skip |
| `INFLUX_RECOVERY_HOLD_SECONDS` | `1800` | Recovery hold after a longer outage; `0` disables the hold |
| `INFLUX_RECOVERY_HOLD_MIN_UNREACHABLE_SAMPLES` | `2` | Consecutive unreachable readings that trigger the hold, ≥ 1 |

Boolean variables accept `true/false`, `1/0`, `yes/no`, `on/off`. Sensor
IDs are `outdoor`, `indoor` and `ch1`…`ch7`.

## Development

```bash
python3 -m venv .venv
```

```bash
.venv/bin/pip install -r requirements-dev.txt
```

```bash
.venv/bin/pytest
```

## License

[MIT](LICENSE)
