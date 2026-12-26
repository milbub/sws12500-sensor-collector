# sws12500-sensor-collector

A small Python service that receives weather data pushed by a **Sencor
SWS 12500** weather station (outdoor 7-in-1 sensor, the console's indoor
sensor and additional sensors on
[up to seven channels](#additional-sensors-and-channels)), converts it to
metric units and writes it to **InfluxDB 2.x**. The **Sencor SWS 16600**
is supported through the WSLink protocol.

It is a sibling of
[dirigera-sensor-collector](https://github.com/milbub/dirigera-sensor-collector)
and shares its structure, configuration and deployment. How the station
data is captured is derived from
[schizza/SWS-12500-custom-component](https://github.com/schizza/SWS-12500-custom-component).

## Features

- Listens for the uploads the station sends to a custom weather server –
  no cloud service and no Home Assistant needed. Both station protocols
  are accepted at the same time: PWS/WU (SWS 12500 with firmware older
  than 3.0) and WSLink (SWS 16600, SWS 12500 with firmware 3.0 or newer).
- Optional HTTPS for stations that refuse plain HTTP.
- Checks the Station ID and Station key of every upload; other senders get
  `401`.
- Stores metric units with fixed rounding, whichever protocol the station
  uses (see [Unit conversion](#unit-conversion)).
- Prints a human-readable line per sensor to stdout (journald when running
  as a service).
- Writes to InfluxDB with configurable measurement name and optional
  filtering of fields and tags; a dry-run mode prints line protocol instead.
- An optional `locality` tag keeps several stations apart in one bucket.
- Skips sensors that stopped reporting and, after a longer outage, holds
  writes for a recovery interval so unsettled values never reach InfluxDB
  (see [Reachability and recovery hold](#reachability-and-recovery-hold)).
- Warns when the station stops sending (see
  [Station watchdog](#station-watchdog)).
- Robust long-running loop: malformed requests and transient InfluxDB
  errors are logged and survived, clean shutdown on `SIGINT`/`SIGTERM`.
- systemd installer with hardening options; the service listens on port 80
  without running as root.

## Requirements

- Python **3.10+** (uses `dataclass(slots=True)` and `X | Y` type syntax)
- Sencor SWS 12500 or SWS 16600 connected to the same network as the
  collector (the SWS 12500 supports 2.4 GHz Wi-Fi only)
- A host with a fixed IP address and a free TCP port **80** (see
  [Why port 80](#why-port-80))
- InfluxDB 2.x (optional – only when writing is enabled)

Runtime dependencies are pinned exactly in `requirements.txt`, which
`pyproject.toml` reads, so installing the package installs these versions.
The HTTP listener uses only the Python standard library.

| Package | Version |
| --- | --- |
| [`influxdb-client`](https://github.com/influxdata/influxdb-client-python) | 1.50.0 |

## Installation

```bash
git clone <repository-url>
cd sws12500-sensor-collector
python3 -m venv .venv
.venv/bin/pip install -e .
```

The editable install (`-e`) makes a `git pull` take effect after a service
restart, without reinstalling. It provides the `sws12500-sensor-collector`
command in `.venv/bin/` (same as `python -m sws12500_sensor_collector`).

Create the configuration from the example:

```bash
cp .env.example .env && chmod 640 .env
```

Choose a Station ID and a Station key and put them in `.env` as
`STATION_ID` and `STATION_KEY`. They are not issued by anyone – pick any
values, for example two random strings:

```bash
openssl rand -hex 8
```

Letters and digits are the safe choice, because the station sends both
values as part of a URL. The same two values are entered in the station in
the next step.

## Station setup

The station pushes its data; the collector never contacts the station.
You tell the station where to send by entering the collector's address as
a custom weather server. How that is done depends on the firmware:

| Station | Configured with | Protocol | Section |
| --- | --- | --- | --- |
| SWS 12500, firmware < 3.0 | built-in web page in AP mode | PWS/WU, plain HTTP | [below](#sws-12500-with-firmware-older-than-30) |
| SWS 12500, firmware ≥ 3.0; SWS 16600 | WSLink app | WSLink, often HTTPS | [WSLink stations](#wslink-stations) |

The collector accepts both protocols without any setting and logs which
one the station uses when its first upload arrives.

### SWS 12500 with firmware older than 3.0

You enter the collector as a third weather server next to Weather
Underground and Weathercloud.

1. **Start the collector first** (see [Usage](#usage) or
   [Running as a systemd service](#running-as-a-systemd-service)) and note
   the IP address of its host, e.g. `192.168.1.50`. Reserve that address
   in your router so it does not change.
2. **Put the station into AP mode:** hold the `[SENSOR / WI-FI]` button on
   the back of the console for 6 seconds until `AP` flashes on the display.
3. **Connect to the station:** on a computer or phone join the Wi-Fi
   network `PWS-XXXXXX` and open `http://192.168.1.1` in a browser. Type the
   `http://` prefix, otherwise some browsers search for the address
   instead. If the computer is also connected by cable, unplug it for the
   setup to avoid an address conflict.
4. **Fill in the SETUP page – all of it.** The station does not keep the
   previous values: every field must be entered again each time, including
   the Wi-Fi router and its password.
   - *WiFi Router setup:* your 2.4 GHz network and its password.
   - *Weather server setup – Wunderground / Weathercloud:* fill in if you
     use them, otherwise leave their check boxes blank. They work
     independently of the collector.
   - *Weather server setup – third section:*

     | Field | Value |
     | --- | --- |
     | URL | IP address of the collector host, e.g. `192.168.1.50` |
     | Station ID | the value of `STATION_ID` |
     | Station key | the value of `STATION_KEY` |

     Enter only the address, without a port and without a path. The
     station adds `/weatherstation/updateweatherstation.php` itself and
     connects to port 80.
5. **Press Apply.** The station leaves AP mode and reconnects to your
   Wi-Fi; the Wi-Fi icon on the display stops flashing once connected.
   Holding `[SENSOR / WI-FI]` for 6 seconds again leaves AP mode without
   changes.
6. **Check the collector output.** Within a few minutes the first lines
   appear (see [Usage](#usage)). If they do not, see
   [Troubleshooting](#troubleshooting).

The firmware version is shown at the bottom of the SETUP page.

### WSLink stations

> WSLink support follows the parameter mapping of
> [schizza/SWS-12500-custom-component](https://github.com/schizza/SWS-12500-custom-component)
> and is covered by tests, but it has not been verified against a real
> station yet.

Stations set up with the WSLink app send to `/data/upload.php` and
identify themselves with the same Station ID and Station key. In the
custom server settings of the app enter the address of the collector host
and the two values from `.env`. As the API type choose *WSLink API*; with
*WUnderground* the station sends PWS/WU, which carries
[only channels 1–4](#additional-sensors-and-channels). Unlike firmware
1.0, these stations accept a port, e.g. `192.168.1.50:4443`; set
`LISTEN_PORT` to the same number.

Many of them only send over HTTPS. The collector then has to serve HTTPS
itself; a self-signed certificate is normally enough:

```bash
sudo mkdir -p /etc/sws12500-sensor-collector
```

```bash
sudo openssl req -x509 -newkey rsa:2048 -nodes -days 3650 -subj "/CN=sws12500-sensor-collector" -keyout /etc/sws12500-sensor-collector/key.pem -out /etc/sws12500-sensor-collector/cert.pem
```

The key must be readable by the service user and by nobody else (replace
`sensors` with that user):

```bash
sudo chown sensors /etc/sws12500-sensor-collector/key.pem && sudo chmod 600 /etc/sws12500-sensor-collector/key.pem
```

Then set in `.env`:

```ini
TLS_CERT_FILE=/etc/sws12500-sensor-collector/cert.pem
TLS_KEY_FILE=/etc/sws12500-sensor-collector/key.pem
LISTEN_PORT=4443
STATION_MODEL="SWS 16600"
```

With `TLS_CERT_FILE` set the listener speaks HTTPS only. Not sure which
your station uses? Start the collector without TLS and watch the log: a
station that insists on HTTPS produces `… connected with HTTPS, but the
listener serves plain HTTP`.

WSLink uploads carry more than PWS/WU ones: hourly to yearly rain totals,
heat index, wind chill, WBGT, a low-battery flag per sensor, and a
connection flag per sensor that the collector uses for
[reachability](#reachability-and-recovery-hold).

### Additional sensors and channels

The console receives up to seven additional sensors, one per channel, but
the protocol decides how many of them reach the collector:

| Protocol | Channels sent |
| --- | --- |
| PWS/WU | 1–4 |
| WSLink | 1–7 |

PWS/WU is the Weather Underground protocol, which has only four slots for
additional sensors. A sensor on channel 5, 6 or 7 is shown on the console,
but the station has no way to send it, so it never appears in the
collector's output. Either move the sensor to a free channel from 1 to 4,
or switch the station to WSLink if its firmware supports it.

Sensors that measure only temperature, such as the pool sensor Sencor SWS
T-POOL PRO, use a channel like any other sensor and are stored without
`humidity`.

### Why port 80

A station with firmware older than 3.0 connects to port 80. With firmware
1.0 a port cannot be chosen: when the URL field contains one
(`192.168.1.50:8080`), the station sends nothing at all – a
[known firmware bug](https://github.com/schizza/SWS-12500-custom-component/blob/main/firmware_bug.md).
That is why `LISTEN_PORT` defaults to `80` and the systemd unit grants the
service the single capability needed to bind to it. If port 80 is already
used on the host, either give the collector a host of its own or let the
existing web server forward `/weatherstation/` to the collector running on
another port.

### Testing without the station

A station upload is a plain HTTP `GET`, so `curl` can stand in for the
station. Replace the address, ID and key with your own:

```bash
curl "http://192.168.1.50/weatherstation/updateweatherstation.php?ID=my-station-id&PASSWORD=my-station-key&tempf=52.3&humidity=92&indoortempf=72.3&indoorhumidity=44&baromin=29.923"
```

The collector answers `OK` and prints an `Outdoor` and an `Indoor` line.
A wrong ID or key gives `Unauthorized`.

The collector cannot tell such an upload from a real one, so do not send
it to a collector that already records your station:

- with `INFLUX_ENABLED=true` the made-up values are written to InfluxDB
  next to the real ones;
- every sensor that has reported before and is missing from the test
  upload counts as [unreachable](#reachability-and-recovery-hold) – two
  such uploads in a row start its recovery hold, and its real readings
  are then skipped for `INFLUX_RECOVERY_HOLD_SECONDS`.

Test before the station is connected, or start a second collector for the
test on another port with `INFLUX_DRY_RUN=true` (see [Usage](#usage)).

The same for WSLink, which uses metric values and other parameter names
(add `-k` and `https://` when TLS is enabled):

```bash
curl "http://192.168.1.50/data/upload.php?wsid=my-station-id&wspw=my-station-key&t1cn=1&t1tem=11.3&t1hum=92&intem=22.4&inhum=44&rbar=1013.3"
```

## Configuration

All configuration is read from environment variables. For the systemd
service they live in `.env` in the project directory, using plain
`NAME=value` lines (no `export`, no `source`). [`.env.example`](.env.example)
lists every variable with its default.

| Variable | Default | Description |
| --- | --- | --- |
| `STATION_ID` | – (required) | Station ID the station must send; choose any value |
| `STATION_KEY` | – (required) | Station key the station must send; choose any value |
| `STATION_MODEL` | `SWS 12500` | Value of the `model` tag; must not be empty |
| `STATION_LOCALITY` | – | Value of the `locality` tag on every point, e.g. `Home`. Unset: no `locality` tag; see [Several stations](#several-stations) |
| `LISTEN_HOST` | `0.0.0.0` | Address to listen on (`::` for IPv6) |
| `LISTEN_PORT` | `80` | Port to listen on, 1–65535; see [Why port 80](#why-port-80) |
| `TLS_CERT_FILE` | – | PEM certificate. Unset: plain HTTP; set: HTTPS only (see [WSLink stations](#wslink-stations)) |
| `TLS_KEY_FILE` | – | PEM private key, only together with `TLS_CERT_FILE`. Unset: the key is read from `TLS_CERT_FILE` |
| `STATION_TIMEOUT_SECONDS` | `300` | Warn when the station is silent for this many seconds; `0` disables the watchdog |
| `SENSOR_NAMES` | `Outdoor`, `Indoor`, `Channel 1`…`Channel 7` | `name` tags as `sensor_id=value` pairs, e.g. `outdoor=Garden,ch1=Cellar`; sensors left out keep their default name |
| `LOG_LEVEL` | `INFO` | `DEBUG`, `INFO`, `WARNING`, `ERROR` or `CRITICAL`, in any letter case; `DEBUG` shows every upload as received |
| `INFLUX_ENABLED` | `false` | Write points to InfluxDB |
| `INFLUX_DRY_RUN` | `false` | Print line protocol, never connect; overrides `INFLUX_ENABLED` |
| `INFLUX_URL` | `http://localhost:8086` | InfluxDB URL |
| `INFLUX_TOKEN` | – (required with `INFLUX_ENABLED=true`) | API token allowed to write to the bucket |
| `INFLUX_ORG` | – (required with `INFLUX_ENABLED=true`) | InfluxDB organization |
| `INFLUX_BUCKET` | `sensors` | Target bucket |
| `INFLUX_MEASUREMENT` | `weather_station` | Measurement name; must not be empty |
| `INFLUX_IGNORED_FIELDS` | – | Comma-separated [fields](#influxdb-data-model) to leave out. Unset: every field is written |
| `INFLUX_IGNORED_TAGS` | – | Comma-separated tags to leave out: `sensor_id`, `name`, `model`, `locality`. Unset: every tag is written |
| `INFLUX_RECOVERY_HOLD_SECONDS` | `1800` | Seconds of [recovery hold](#reachability-and-recovery-hold) after a longer outage; `0` disables the hold |
| `INFLUX_RECOVERY_HOLD_MIN_UNREACHABLE_SAMPLES` | `2` | Consecutive unreachable readings that trigger the hold, ≥ 1 |

A `–` means there is no default. The service does not start without a
variable marked *required*; for the other ones the description says what
happens when they are unset. To get a default, leave the variable out or
commented out – an empty value (`NAME=`) is not the same and is rejected
for several variables.

Boolean variables accept `true/false`, `1/0`, `yes/no`, `on/off`.

Put a value that contains a space in double quotes, as in
`STATION_MODEL="SWS 16600"`. systemd would read it without them, but the
shell would not: when `.env` is loaded for a foreground run (see
[Usage](#usage)), an unquoted value is cut at the first space and the
variable is lost.

Sensor IDs are fixed: `outdoor` (7-in-1 sensor), `indoor` (console) and
`ch1`…`ch7` (additional sensors by channel; over PWS/WU
[only `ch1`…`ch4`](#additional-sensors-and-channels)). Names may contain
spaces but not commas.

Example `.env` with InfluxDB enabled:

```ini
STATION_ID=replace-me
STATION_KEY=replace-me
STATION_LOCALITY=Home

SENSOR_NAMES="outdoor=Garden,indoor=Living room,ch1=Cellar"

INFLUX_ENABLED=true
INFLUX_URL=http://localhost:8086
INFLUX_TOKEN=replace-me
INFLUX_ORG=home
INFLUX_BUCKET=sensors
```

## Usage

Run in the foreground (loads variables from `.env` into the shell first).
An unprivileged user usually cannot bind to port 80, so use another port
for a local test and send uploads with
[`curl`](#testing-without-the-station):

```bash
set -a; . ./.env; set +a; LISTEN_PORT=8080 .venv/bin/sws12500-sensor-collector
```

Example output:

```text
Garden [outdoor, online]: 11.28 °C, 92 % RH, dew point 10.06 °C, wind 2.10 m/s, gust 4.02 m/s, direction 225°, rain 0.0 mm/h, daily rain 1.2 mm, solar 120.5 W/m², UV 1.0 (InfluxDB: sent)
Living room [indoor, online]: 22.39 °C, 44 % RH, 1013.3 hPa (InfluxDB: sent)
Cellar [ch1, online]: 18.89 °C, 51 % RH (InfluxDB: recovery hold, 12m 30s left)
```

The `(InfluxDB: …)` suffix is shown only when InfluxDB writing or dry-run is
enabled.

Test the InfluxDB mapping without writing anything:

```bash
set -a; . ./.env; set +a; LISTEN_PORT=8080 INFLUX_DRY_RUN=true .venv/bin/sws12500-sensor-collector
```

## InfluxDB data model

One point per sensor and upload:

- **Measurement:** `INFLUX_MEASUREMENT`
- **Tags:**

  | Tag | Value | Present |
  | --- | --- | --- |
  | `sensor_id` | `outdoor`, `indoor`, `ch1`…`ch7` | always |
  | `name` | `SENSOR_NAMES`, else `Outdoor`, `Indoor`, `Channel N` | always |
  | `model` | `STATION_MODEL`, else `SWS 12500` | always |
  | `locality` | `STATION_LOCALITY` | only when configured |

  Any of them can be left out with `INFLUX_IGNORED_TAGS`.
- **Fields:**

  | Sensor | Field | Type | Unit |
  | --- | --- | --- | --- |
  | all | `temperature` | float | °C |
  | all | `humidity` | integer | % RH |
  | `outdoor` | `dew_point` | float | °C |
  | `outdoor` | `wind_speed` | float | m/s |
  | `outdoor` | `wind_gust` | float | m/s |
  | `outdoor` | `wind_direction` | integer | ° |
  | `outdoor` | `rain_rate` | float | mm/h |
  | `outdoor` | `rain_daily` | float | mm |
  | `outdoor` | `solar_radiation` | float | W/m² |
  | `outdoor` | `uv_index` | float | – |
  | `indoor` | `pressure` | float | hPa |
  | `outdoor` | `heat_index`, `wind_chill`, `wbgt` | float | °C |
  | `outdoor` | `rain_hourly`, `rain_weekly`, `rain_monthly`, `rain_yearly` | float | mm |
  | all | `battery_ok` | integer | 1 = normal, 0 = low |

  The last three rows are sent by WSLink stations only. Sensors that
  measure only temperature have no `humidity`.

- **Timestamp:** UTC, taken when the upload was received

All points of one upload share the same timestamp. Values the station does
not send are omitted; they are never written as zero.

With `STATION_LOCALITY=Home` and otherwise default settings:

```text
weather_station,locality=Home,model=SWS\ 12500,name=Outdoor,sensor_id=outdoor dew_point=10.06,humidity=92i,rain_daily=1.2,rain_rate=0,solar_radiation=120.5,temperature=11.28,uv_index=1,wind_direction=225i,wind_gust=4.02,wind_speed=2.1
weather_station,locality=Home,model=SWS\ 12500,name=Indoor,sensor_id=indoor humidity=44i,pressure=1013.3,temperature=22.39
weather_station,locality=Home,model=SWS\ 12500,name=Channel\ 1,sensor_id=ch1 humidity=51i,temperature=18.89
```

Reachability is not stored as a field: points are written only for sensors
that report and are outside a recovery hold, so a gap in the series means
the sensor was offline or settling.

### Several stations

One collector receives one station: it knows a single Station ID and key
and cannot tell two stations apart. For several stations run one collector
per station, each with its own `STATION_ID`, `STATION_KEY` and
`STATION_LOCALITY`; they can all write to the same bucket and measurement.
The sensor IDs repeat on every station, so `locality` is what separates
the series.

Set `STATION_LOCALITY` before the first write. Tags are part of a series
in InfluxDB: points written without the tag stay in a series of their own
and do not join the ones written with it later.

## Unit conversion

PWS/WU uploads are imperial. Every value is converted before it is
printed or written, so InfluxDB only ever contains metric values.

| Station parameter | Sent as | Stored as | Conversion | Decimals |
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

- Results are rounded to the listed decimals, so float artefacts such as
  `11.279999` never reach InfluxDB.
- Temperatures keep two decimals: a 0.1 °F step is about 0.06 °C, so one
  decimal would lose resolution of values sent in tenths of °F.
- An empty, missing or non-numeric value yields no field; it is never
  converted to zero. The same goes for a number beyond ±1 000 000, which
  no quantity of the station can reach.
- A humidity outside 0–100 % yields no field either. For a sensor that
  measures only temperature, such as a pool sensor, a station can send a
  humidity of `255`; only the temperature is stored then.
- The station reuses the Weather Underground soil parameters for its
  additional sensors: `soiltempf` / `soilmoisture` is channel 1,
  `soiltemp2f` / `soilmoisture2` channel 2, and so on up to channel 4. The
  protocol has no parameters for channels 5–7, see
  [Additional sensors and channels](#additional-sensors-and-channels).
- WSLink uploads are already metric. They are stored without conversion,
  only rounded to the same decimals, under the same field names – a
  station can be switched from one protocol to the other without a break
  in the series.

## Reachability and recovery hold

A sensor can be out of range or out of battery while the station keeps
uploading. The collector learns about it in one of two ways:

- **PWS/WU:** the station only reports sensors it currently receives. Once
  a sensor has reported values, an upload without any value of that sensor
  is an unreachable reading.
- **WSLink:** the station sends a connection flag per sensor. A flag of
  `0` is an unreachable reading, even when the upload still contains the
  last values of that sensor.

Right after a sensor comes back its measurements may need time to settle.
Each upload is therefore evaluated per sensor:

1. **Unreachable reading** – the sensor is printed as `offline` and nothing
   is written for it.
2. **Longer outage** – when a sensor is unreachable for at least
   `INFLUX_RECOVERY_HOLD_MIN_UNREACHABLE_SAMPLES` consecutive uploads
   (default 2), a recovery hold of `INFLUX_RECOVERY_HOLD_SECONDS` (default
   30 minutes) starts at the first upload in which it reports again. No
   readings are written until the hold ends; then everything works as
   usual.
3. **Outage during the hold** – any unreachable reading cancels the running
   hold; it starts again from zero after the sensor reports again.

A single upload without the sensor between two uploads with it is skipped
but does not start a hold. Uploads that never arrive produce no readings,
so a silent station neither counts towards nor interrupts a series of
unreachable readings. Transitions are logged at `INFO` level.

A sensor that has never been reachable since the service started is not
listed at all, so unused channels produce no output. The state is kept in memory
only; after a service restart all sensors start without a hold.

## Station watchdog

Because the station pushes, a station that lost its Wi-Fi connection or
its settings simply goes quiet. The collector logs a warning when no
accepted upload arrived for `STATION_TIMEOUT_SECONDS` (default 5 minutes)
and an `INFO` message with the length of the silence when uploads resume.
The warning is logged once per outage. The first interval starts when the
service starts, so a station that was never configured correctly is
reported too. Uploads rejected for a wrong ID or key do not count.

Set `STATION_TIMEOUT_SECONDS=0` to disable the watchdog.

## Running as a systemd service

`deploy/install_service.sh` creates, validates, enables and (re)starts
`sws12500-sensors.service`, which runs `python -m sws12500_sensor_collector`
from the virtual environment. It is idempotent – run it again after changes.

Complete the [installation](#installation) steps first (package installed
in `.venv/` and a `.env` file), then run from the project directory:

```bash
sudo deploy/install_service.sh
```

The installer checks that the package imports as the service user and
warns if it is not an editable install of the project directory. The new
unit is verified before it is installed; when verification fails, the
installed unit stays as it was. By default the service:

- uses the repository containing `deploy/` as the project directory,
- runs as the user who invoked `sudo` (or the owner of the project
  directory) and that user's primary group – never as root,
- uses `.venv/bin/python` and `.env` from the project directory,
- may bind to ports below 1024 (`CAP_NET_BIND_SERVICE`) and holds no other
  capability.

Override any of these with options:

| Option | Default |
| --- | --- |
| `-u`, `--user USER` | `$SUDO_USER`, otherwise owner of the project directory |
| `-g`, `--group GROUP` | primary group of the user |
| `-d`, `--project-dir DIR` | parent of `deploy/` |
| `-p`, `--python PATH` | `DIR/.venv/bin/python` |
| `-e`, `--env-file PATH` | `DIR/.env` |
| `-n`, `--service-name NAME` | `sws12500-sensors` |

```bash
sudo deploy/install_service.sh --user sensors --project-dir /opt/sws12500-sensor-collector
```

Relative paths are taken from the current directory. Paths must not
contain whitespace, `%`, `"` or `\` (they would need escaping in the
systemd unit).

If the host runs a firewall, allow the station to reach the collector, for
example with ufw:

```bash
sudo ufw allow 80/tcp
```

Follow the logs:

```bash
journalctl -u sws12500-sensors.service -f
```

Remove the service (project files are left untouched):

```bash
sudo deploy/install_service.sh --uninstall
```

### Updating

```bash
git pull
```

```bash
.venv/bin/pip install -e .
```

```bash
sudo systemctl restart sws12500-sensors.service
```

Reinstalling is only needed when dependencies or entry points changed, but
it is always safe.

## Troubleshooting

| Symptom | Cause and fix |
| --- | --- |
| `No data has been received from the station …` | The station does not reach the collector. Check the Wi-Fi icon on the console, the address in the third weather server section, the firewall (`sudo ufw allow 80/tcp`) and that the collector listens on port 80. Verify the collector itself with [`curl`](#testing-without-the-station) from another machine. |
| `Rejected PWS/WU upload from …` or `Rejected WSLink upload from …` | The station sends a different Station ID or key than `STATION_ID` / `STATION_KEY`. Enter them again in the station (in AP mode together with all other fields). |
| `Ignoring request for unknown path …` | Something other than the station called the collector. The station only uses `/weatherstation/updateweatherstation.php` and `/data/upload.php`. |
| `… connected with HTTPS, but the listener serves plain HTTP` | The station requires HTTPS. Set `TLS_CERT_FILE` and `TLS_KEY_FILE`, see [WSLink stations](#wslink-stations). |
| `… connected with plain HTTP, but the listener serves HTTPS` | The station does not use HTTPS. Remove `TLS_CERT_FILE` and `TLS_KEY_FILE`. |
| `Cannot load the TLS certificate …` | The files do not exist, are not PEM, or the service user cannot read them. |
| `Cannot listen on 0.0.0.0:80: … Permission denied` | Run it through the systemd service, or use a port ≥ 1024 for a foreground test. |
| `Cannot listen on 0.0.0.0:80: … Address already in use` | Another program uses the port: `sudo ss -ltnp 'sport = :80'`. See [Why port 80](#why-port-80). |
| `The … upload from … contained no sensor values` | The station authenticated but sent no known measurement. Set `LOG_LEVEL=DEBUG` to see the upload as received. |
| A sensor stays `offline` | The console does not receive it. Check its batteries and channel; unused channels are never listed. |
| A sensor is shown on the console but never appears in the output | It is on channel 5, 6 or 7 and the station uses PWS/WU, which carries only channels 1–4. See [Additional sensors and channels](#additional-sensors-and-channels). |
| `(InfluxDB: recovery hold, … left)` after a short dropout | Expected, see [Reachability and recovery hold](#reachability-and-recovery-hold). Lower `INFLUX_RECOVERY_HOLD_SECONDS` or set it to `0` to disable the hold. |

With `LOG_LEVEL=DEBUG` every request and every accepted upload is logged
with all its parameters. The Station ID and key are replaced by
`<redacted>` and never appear in the logs.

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

## Development

Install the development dependencies and run the test suite. It talks to
the listener over the loopback interface, so no weather station, InfluxDB,
root or systemd is needed:

```bash
.venv/bin/pip install -r requirements-dev.txt
```

```bash
.venv/bin/pytest
```

[ROADMAP.md](ROADMAP.md) lists the milestones, design decisions and the
questions that can only be answered with a real station.

## Acknowledgements

The upload protocol and parameter mapping were learned from
[schizza/SWS-12500-custom-component](https://github.com/schizza/SWS-12500-custom-component)
(MIT), a Home Assistant integration for the same station.

## License

[MIT](LICENSE)
