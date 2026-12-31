[![GitHub Tag](https://img.shields.io/github/v/tag/f18m/viessmann-optolink2mqtt)](https://github.com/f18m/viessmann-optolink2mqtt/releases)
[![PyPI - Version](https://img.shields.io/pypi/v/viessmann-optolink2mqtt)](https://pypi.org/project/viessmann-optolink2mqtt/)
[![Docker Image](https://img.shields.io/badge/ghcr.io-viessmann--optolink2mqtt-blue?logo=docker)](https://github.com/f18m/viessmann-optolink2mqtt/pkgs/container/optolink2mqtt)


# viessmann-optolink2mqtt

<div align="center">

⭐ If you find this App useful, please star this repo - it helps others discover the project! ⭐

</div>

Open-source [MQTT](https://en.wikipedia.org/wiki/MQTT) bridge for [Viessmann](https://en.wikipedia.org/wiki/Viessmann) heating systems using the Optolink interface.

This project connects a [Viessmann](https://en.wikipedia.org/wiki/Viessmann) device such as a heat pump or gas boiler to a local [MQTT](https://en.wikipedia.org/wiki/MQTT) broker, allowing you to read live telemetry, control writable registers, and integrate everything into Home Assistant or any other MQTT-capable automation stack without sending data to a vendor cloud.

> [!IMPORTANT]
> This project is an independent work and is not associated with, sponsored by, or connected to the Viessmann company in any manner. Viessmann and all related trademarks, product names, and device names are trademarks or registered trademarks of Viessmann and remain the exclusive property of Viessmann.

> [!IMPORTANT]
> Upgrading from version 1.x.x ? Use the [configuration upgrade tool](https://f18m.github.io/viessmann-optolink2mqtt/config-upgrade/) for easy migration to 2.x.x

<a id="table-of-contents"></a>

## Table of contents

- [What is Optolink?](#what-is-optolink)
- [Architecture](#architecture)
- [Hardware requirements](#hardware-requirements)
- [Features](#features)
- [Installation](#installation)
  - [PyPI package](#pypi-package)
  - [Docker](#docker)
  - [Docker Compose](#docker-compose)
- [Configuration](#configuration)
  - [Register entries](#register-entries)
  - [Register types](#register-types)
  - [Byte order](#byte-order)
  - [Formatting](#formatting)
  - [Split registers](#split-registers)
  - [Configuration version](#configuration-version)
- [How to discover register addresses/length/encoding](#how-to-discover-register-addresseslengthencoding)
- [Reading a single register with `read-register`](#reading-a-single-register-with-read-register)
- [Reading and writing registers over MQTT and HTTP](#register-commands)
- [Serial port naming](#serial-port-naming)
- [Home Assistant integration](#home-assistant-integration)
- [Labelling the hardware](#labelling-the-hardware)
- [Roadmap](#roadmap)
- [Related projects](#related-projects)

<a id="what-is-optolink"></a>

## 🧩 What is Optolink?

Some Viessmann devices, especially those manufactured before roughly 2014, expose an optical interface called Optolink for communication with third-party tools.

This interface is normally located in the Vitotronic panel and is officially intended for use with the VitoConnect device. But it also allows advanced users to read and write registers on the heating system to collect telemetry such as temperatures and component states, and to change settings such as heating mode or target temperatures.

This project lets you connect to that interface and publish the data to a local MQTT broker, keeping the information on your own network instead of routing it through a vendor cloud.

<a id="architecture"></a>

## 🏗️ Architecture

<img title="Setup" alt="Architecture" src="docs/architecture.png">

<a id="hardware-requirements"></a>

## 🛠️ Hardware requirements

- A small single-board computer (SBC) capable of running Python and exposing a USB-A port if you use the original Viessmann Optolink USB cable. A typical choice is a [Raspberry Pi](https://www.raspberrypi.com/products/raspberry-pi-5/); the author has also used an [OLinuXino A64](https://www.olimex.com/Products/OLinuXino/A64/A64-OLinuXino/) as a lower-cost alternative.
- An Optolink-to-USB cable. You can either:
  - buy the original Viessmann cable from a specialist vendor such as [Loebbe Shop](https://www.loebbeshop.de/), or
  - build a compatible cable yourself; more details are available from projects such as [MyVitotronicLogger](https://github.com/Ixtalo/MyVitotronicLogger) and the [Optolink Splitter project](https://github.com/philippoo66/optolink-splitter).

<a id="features"></a>

## ✨ Features

This project is designed to be:

- reliable and ready to run 24/7, with robust error handling, automatic reconnection to the MQTT broker, and serial-port recovery after transient failures
- easy to configure through a single YAML file for all device parameters and metadata
- capable of both reading values from the heating system and writing writable registers such as heating modes or target temperatures
- open to exploration: any register can be read or written on demand, over MQTT or an HTTP API, while the polling goes on
- Home Assistant friendly, with MQTT discovery support to make entities appear automatically in Home Assistant
- straightforward to install via PyPI or Docker, with simple upgrade paths

Current limitation:

- compatibility with VitoConnect is not implemented; if you need that approach, check out [Optolink Splitter](https://github.com/philippoo66/optolink-splitter) or [Optolink Bridge](https://github.com/kristian/optolink-bridge/).

<a id="installation"></a>

## 🚀 Installation

This project supports two main setup paths: PyPI and Docker. Both are intended for Linux systems with the USB cable connected to the Optolink interface.

<a id="pypi-package"></a>

### PyPI package

```sh
python3 -m venv optolink2mqtt-venv
source optolink2mqtt-venv/bin/activate
pip install viessmann-optolink2mqtt

optolink2mqtt --help
```

<a id="python-compatibility"></a>

#### Python compatibility

The project aims to stay compatible with **Python 3.9**, to support **Debian 11 (bullseye) and its derivatives**, such as Raspberry Pi OS Legacy, which ship Python 3.9. The CI runs the unit tests on Python 3.9 (the oldest supported version), 3.11 and 3.15 (the latest release).

For this reason, dependencies are pinned to the last versions that still support Python 3.9. For example, `platformdirs` stays at 4.4.0, since later releases require Python 3.10 or 3.11.

On Debian 11, the `venv` module is in a separate package. Debian 11's pip (20.3) is old, so upgrade it inside the virtual environment before installing:

```sh
sudo apt install python3-venv
python3 -m venv optolink2mqtt-venv
source optolink2mqtt-venv/bin/activate
pip install --upgrade pip
pip install viessmann-optolink2mqtt
```

The Docker image ships its own Python, so it doesn't depend on the Python version of the host.

<a id="docker"></a>

### Docker

When using Docker, provide the YAML config path. 
You also need to give access to the serial port device, e.g., `/dev/ttyUSB0`.
The suggested way to do this is by mounting the whole `/dev` host folder in the container
so that in case of USB re-enumeration the container can see the newly-created USB serial
port (see [this issue](https://github.com/f18m/viessmann-optolink2mqtt/issues/111) for more details):

```sh
docker run -d \
    -v <your config file>:/etc/optolink2mqtt/optolink2mqtt.yaml \
    -v /dev:/hostdev:ro \
    --hostname $(hostname) \
    --name optolink2mqtt \
    --restart=unless-stopped \
    ghcr.io/f18m/optolink2mqtt:latest

docker logs -f optolink2mqtt
```

The `--restart=unless-stopped` option ensures the container is restarted after a system reboot.

`-v /dev:/hostdev:ro` gives the container a copy of the host device tree. This helps in case of USB resets; see also [stable udev symlink](#serial-port-naming) to learn how to create a stable name like e.g. `/dev/optolinkUSB` for your USB Optolink adapter.
In alternative you can use `--device=/dev/optolinkUSB` if you don't like mounting the whole `/dev`.

The container runs as an unprivileged user that belongs to the `dialout` group (gid 20), which owns serial devices on Debian, Ubuntu and Raspberry Pi OS. If the serial device on your host belongs to another group (check with `ls -ln /dev/ttyUSB0`), add `--group-add <gid of that group>` to the `docker run` command.

The Docker image supports three architectures: `amd64`, `armv7`, and `arm64`.

If your MQTT broker requires authentication, set `MQTT_BROKER_PASSWORD` to provide the password as an environment variable. Alternatively, mount a Docker secret file and set `MQTT_BROKER_PASSWORD_FILE` to the file path:

```sh
docker run -d \
    -v <your config file>:/etc/optolink2mqtt/optolink2mqtt.yaml \
    -v /dev:/hostdev:ro \
    -v <path to secret file>:/run/secrets/mqtt_broker_password:ro \
    --env MQTT_BROKER_PASSWORD_FILE=/run/secrets/mqtt_broker_password \
    --hostname $(hostname) \
    --name optolink2mqtt \
    --restart=unless-stopped \
    ghcr.io/f18m/optolink2mqtt:latest
```

The broker username is configured in `mqtt.broker.username` in the YAML file. `MQTT_BROKER_PASSWORD` takes precedence over `MQTT_BROKER_PASSWORD_FILE`, and either environment variable overrides `mqtt.broker.password` in the YAML configuration. A trailing newline in the password file is ignored. The password is only sent when `mqtt.broker.username` is set too.

To connect over TLS, set `mqtt.broker.tls: true` (the default when `mqtt.broker.port` is 8883). The broker certificate is always verified, against the system CA store or the CA bundle in `mqtt.broker.ca_certs`; `mqtt.broker.certfile` and `mqtt.broker.keyfile` provide an optional client certificate. Without TLS, credentials are sent in plaintext.

<a id="docker-compose"></a>

### Docker Compose

If you prefer Docker Compose, use the provided [docker-compose.yml](./docker-compose.yml) file. 

<a id="configuration"></a>

## ⚙️ Configuration

This software accepts declarative configuration in YAML format. Use [optolink2mqtt.yaml](./optolink2mqtt.yaml) as the reference for the supported syntax and configuration structure.

<a id="register-entries"></a>

### Register entries

Each entry of `registers_poll_list` has a `name`, which also gives its MQTT topic, and up to three sections:

| Section | Keys | Purpose |
|---|---|---|
| `register` | `address`, `length`, `type`, `encoding`, `signed`, `scale_factor`, `enum`, `writable`, `copy_from` | the register of the Viessmann device, and how its bytes are decoded; this information is the hard part to discover, see the section `How to discover register addresses/length/encoding`  |
| `processing` | `sampling_period_seconds` (mandatory), `byte_filter`, `formatter` | how often the register is polled, and how the decoded value is transformed |
| `ha_discovery` | see [optolink2mqtt.yaml](./optolink2mqtt.yaml) | how the value is presented to Home Assistant (optional) |

Example:

```yaml
  - name: external_temperature
    register: # this section lists all properties of the register that were defined by Viessmann and cannot be customized
      address: 0x0101
      length: 2
      type: float
      scale_factor: 0.1
      signed: true
    processing: # this section defines how this software will process the acquired register value
      sampling_period_seconds: 10
      formatter: "{{ x }}"
    ha_discovery: # this section defines how to present the register to HomeAssistant (optional)
      name: "External Temperature"
      platform: sensor
      device_class: temperature
      unit_of_measurement: "°C"
```

<a id="register-types"></a>

### Register types

The `register.type` attribute of each entry says how its bytes are decoded:

| `type` | Bytes | Published value |
|---|---|---|
| `int` (default) | little-endian integer, `signed` or not | integer, e.g. `42` |
| `float` | little-endian integer multiplied by `scale_factor` | number, e.g. `21.5` |
| `enum` | little-endian integer mapped to a label by the `enum` dictionary | label, e.g. `DHW only` |
| `datetime_bcd` | the 8-byte Viessmann DateTimeBCD format | ISO 8601 date/time, e.g. `2026-12-24T00:00:00+01:00` |
| `day_to_date` | the 2-byte Viessmann DayToDate format: little-endian count of days since 1970-01-01 | ISO 8601 date, e.g. `2027-01-14` |

A `scale_factor` other than 1 requires `type: float`, and an `enum` dictionary requires `type: enum`.

An `enum` register is published as the label of its value, or as `Unknown (<value>)` for a value missing from the `enum` dictionary. Like `int` registers, it can decode only some bytes of a longer register with a `byte_filter` (see [Split registers](#split-registers)), for reads and writes.
In Home Assistant, use the `select` platform for a writable register, or the `sensor` platform for a read-only one. Home Assistant receives the labels as the entity `options`, so a `sensor` gets `device_class: enum` by default and cannot have a `state_class` or `unit_of_measurement`. Home Assistant ignores values that are not among the options, so list every value in the `enum` dictionary. A sensor with a `formatter` is a plain text sensor instead, without options.

A `datetime_bcd` register is published as an ISO 8601 date/time, or as `None` when the date/time is not set on the device (Viessmann stores 1970-01-01 for that). The device clock has no timezone: set `optolink.timezone` to its IANA timezone, e.g. `Europe/Berlin`, otherwise the timezone of the host is used. Writing an ISO 8601 date/time sets the register, converting it to the device timezone if it carries a timezone; writing `None` clears it.
In Home Assistant, use the `datetime` platform for a writable register (Home Assistant 2026.5 or later), or the `sensor` platform with `device_class: timestamp` for a read-only one.

A `day_to_date` value is 2 bytes long: either the whole register (`length: 2`) or the 2 bytes selected by a `byte_filter` of a longer register. It is published as an ISO 8601 date, or as `None` for day 0 (1970-01-01), which Viessmann uses for "not set". Writing a date between 1970-01-01 and 2149-06-06 sets it; writing `None` clears it.
In Home Assistant, use the `date` platform for a writable register (Home Assistant 2026.5 or later), or the `sensor` platform with `device_class: date` for a read-only one.
For example, the holiday program of heating circuit 1 of a CU401B_S control unit stores its start and end dates in the 4 bytes at `0xB100`; the bytes `60 51 63 51` are published as start `2027-01-14` and end `2027-01-17`:

```yaml
  - name: holiday_hk1_start
    register:
      address: 0xB100
      length: 4
      type: day_to_date
      writable: true
    processing:
      sampling_period_seconds: 600
      byte_filter: "b:0:1"
    ha_discovery:
      name: "Holiday Start"
      platform: date
  - name: holiday_hk1_end
    register:
      copy_from: holiday_hk1_start
    processing:
      sampling_period_seconds: 600
      byte_filter: "b:2:3"
    ha_discovery:
      name: "Holiday End"
      platform: date
```

<a id="byte-order"></a>

### Byte order

The `register.encoding` attribute sets the byte order of `int`, `float` and `enum` registers: `little_endian` (the default) or `big_endian`. With `big_endian` the bytes are kept in address order, the first one being the most significant.

<a id="formatting"></a>

### Formatting

The `processing.formatter` attribute is a [Jinja2 template](https://jinja.palletsprojects.com/en/stable/templates/) that renders the decoded value `x` into the published string, e.g. `"0x{{ '%04X' | format(x) }}"`. It is optional, and it can only be used on read-only registers. Some common templates:

| Template | Register `type` | Decoded `x` | Published |
|---|---|---|---|
| `"0x{{ '%04X' \| format(x) }}"` | `int` | `1234` | `0x04D2` |
| `"{{ '%X' \| format(x) }}"` | `int` | `1234` | `4D2` |
| `"{{ '%.1f' \| format(x) }}"` | `float` | `21.461` | `21.5` |

Formatters run in a Jinja2 sandbox and are checked at startup; a formatter failing on a value at runtime logs an error and skips publishing that value. A sensor with a formatter gets no default `state_class`, since its value may not be a number.

<a id="split-registers"></a>

### Split registers

Some registers pack several values, e.g. the 8-byte device identification block at `0x00F8`. Two optional attributes help to publish each value on its own:

- `processing.byte_filter` decodes only the bytes `b:<start>:<end>` (both inclusive, zero-based) of an `int`, `float`, `enum` or `day_to_date` register. By default all bytes are decoded. Writing a register with a `byte_filter` reads the register first and changes only the filtered bytes, so the other values it holds are kept.
- `register.copy_from` names another entry whose whole `register` section is copied; the keys set next to `copy_from` override the copied ones.

All entries with the same register address and length are read from the device only once per poll and decoded for each of them, so they must have the same `processing.sampling_period_seconds`. For example, with the bytes `20 CB 04 60 00 00 01 0A`:

```yaml
  - name: device_code
    register:
      address: 0x00F8
      length: 8
      encoding: big_endian
    processing:
      sampling_period_seconds: 3600
      byte_filter: "b:0:1"
      formatter: "{{ '%04X' | format(x) }}"   # publishes "20CB"
  - name: device_hardware_index
    register:
      copy_from: device_code
    processing:
      sampling_period_seconds: 3600
      byte_filter: "b:2:2"
      formatter: "0x{{ '%02X' | format(x) }}" # publishes "0x04"
```

<a id="configuration-version"></a>

### Configuration version

The top-level `config_version` key says which version of the configuration format a file is written for. Each optolink2mqtt release accepts exactly one version and refuses to start (exit code 2) with any other, explaining why. Files without `config_version` are version 1. The version matches the major version of optolink2mqtt: 1.x releases use version 1, 2.x releases version 2. Version 2 moved the keys of each register entry into the `register` and `processing` sections, renaming `register` to `address`, and requires a `type` for scaled and enumerated registers.

When a release bumps the version, convert your file with the [configuration upgrade tool](https://f18m.github.io/viessmann-optolink2mqtt/config-upgrade/): paste the current file and copy the converted one, with the changes highlighted. It runs entirely in your browser.


<a id="how-to-discover-register-addresseslengthencoding"></a>

## How to discover register addresses/length/encoding

This is typically the most difficult/convoluted step.
I tried to provide a step-by-step procedure in [this wiki page](https://github.com/f18m/viessmann-optolink2mqtt/wiki/How-to-find-the-register-mappings-for-your-device).
The wiki includes suggestions on how to use AI agents / AI-assisted registry discovery. In my experience this is very effective and an AI agent loaded with the right context and with the `viessmann-optolink2mqtt` tool (in read-only mode) can quickly give you the full configuration and save you a lot of time.
Feedback is welcome.

As you will read on the wiki, exploring the registers of your Viessmann device is much simpler using the `read-register` helper provided by viessmann-optolink2mqtt. So checkout next section.


<a id="reading-a-single-register-with-read-register"></a>

## Reading a single register with `read-register`

`optolink2mqtt` has two modes:

- `optolink2mqtt run` polls the registers in the configuration file and bridges them to MQTT. It is the default mode, used when no mode is given.
- `optolink2mqtt read-register <address> <length> [signed] [scale_factor] [byte_filter]` reads one register once, prints everything about it on stdout, and exits. No MQTT broker is needed.

Use `read-register` to try out a register before adding it to `registers_poll_list`. The arguments match the register keys of the configuration file:

| Argument | Meaning | Default |
|---|---|---|
| `address` | register address, hexadecimal (`0x0800`) or decimal | (required) |
| `length` | number of bytes to read | (required) |
| `signed` | `signed`/`true` or `unsigned`/`false` | `unsigned` |
| `scale_factor` | factor the decoded integer is multiplied by, e.g. `0.1` | `1.0` |
| `byte_filter` | decode only bytes `b:<start>:<end>` (both inclusive) | none |

The serial port is read from the configuration file. To skip the configuration file, pass `--serial-port /dev/ttyUSB0`. Add `--show-received-bytes` to log the raw serial traffic.

For example, to read the 2-byte signed outdoor temperature at `0x0800`, scaled by 0.1:

```sh
optolink2mqtt read-register --serial-port /dev/ttyUSB0 0x0800 2 signed 0.1
```

The output shows:

- the serial port settings, and whether the VS2 handshake succeeded;
- the raw bytes, one per line, in hex, decimal and binary;
- the value decoded with the given parameters;
- other ways to read the same bytes (signed/unsigned, little/big endian, scaled by 0.1 and 0.01, ASCII), which help you guess the format;
- a `registers_poll_list` snippet you can paste into the configuration file.

Only one program at a time can talk over the Optolink interface. `read-register` refuses to start, with exit code 5, if the serial port is already in use, for example by an `optolink2mqtt run` instance. Stop that instance first (e.g. `docker stop optolink2mqtt`) and restart it when you are done, or [send it the request over MQTT or HTTP](#register-commands) instead.

With Docker, run the mode in a temporary container:

```sh
docker run --rm --device=/dev/ttyUSB0 \
    ghcr.io/f18m/optolink2mqtt:latest \
    python -m src.main read-register --serial-port /dev/ttyUSB0 0x0800 2 signed 0.1
```

`read-register` exits with code 0 if the read succeeded. It exits with 2 if the configuration file cannot be loaded, 4 if the register arguments are invalid, 5 if the serial port is busy, 6 if the Optolink connection cannot be set up, and 7 if the read failed.


<a id="register-commands"></a>

## Reading and writing registers over MQTT and HTTP

A running `optolink2mqtt` keeps the serial port busy, but it can read and write registers on your behalf, including those missing from `registers_poll_list`. There are two commands, `read_register` and `write_register`, each available over MQTT and over HTTP. They are all disabled by default; enable the ones you need:

```yaml
mqtt:
  commands:
    read_register:
      enabled: true
    write_register:
      enabled: false

http:
  host: 127.0.0.1  # default; 0.0.0.0 accepts connections from the network
  port: 8080       # default
  auth_token: "a long random string"
  commands:
    read_register:
      enabled: true
    write_register:
      enabled: false
```

The topics and the paths are fixed. Once a command is enabled, use:

| Command | MQTT request topic | MQTT response topic | HTTP request |
|---|---|---|---|
| `read_register` | `<publish_topic_prefix>/read_register` | `<publish_topic_prefix>/read_register/response` | `POST /api/read_register` |
| `write_register` | `<publish_topic_prefix>/write_register` | `<publish_topic_prefix>/write_register/response` | `POST /api/write_register` |

`<publish_topic_prefix>` is the `mqtt.publish_topic_prefix` setting, the same prefix of the topics of the registers. It defaults to `optolink2mqtt/<hostname>`, e.g. `optolink2mqtt/raspberrypi/read_register`.

> [!WARNING]
> `write_register` can write **any** register: the `writable` key and the `min`/`max` limits of `registers_poll_list` don't apply to it. A wrong value can change how your heating system behaves. Enable it only if every client that can reach the MQTT topic or the HTTP port is trusted.

### Requests

A request is a JSON object, the same for MQTT and HTTP:

| Key | Meaning | Default |
|---|---|---|
| `address` | register address: a string such as `"0x0800"`, or an integer | (required) |
| `length` | number of bytes of the register | (required) |
| `value` | value to write, a number or a string (only for `write_register`) | (required) |
| `signed` | `true` or `false` | `false` |
| `scale_factor` | factor the integer is multiplied by, e.g. `0.1` | `1.0` |
| `byte_filter` | use only bytes `b:<start>:<end>` (both inclusive); a write keeps the other bytes | none |
| `type` | `int`, `float`, `datetime_bcd` or `day_to_date`, see [Register types](#register-types) | `float` with a `scale_factor`, otherwise `int` |
| `encoding` | `little_endian` or `big_endian` | `little_endian` |
| `request_id` | a string or an integer, copied to the response | none |

### Responses

A successful read returns the raw bytes and the decoded value, which is `null` if the bytes are not valid for the requested `type` or `scale_factor`:

```json
{"success": true, "command": "read_register", "request_id": "42", "address": "0x0800", "length": 2, "raw": "2a01", "value": 29.8}
```

The response to a write has no `raw` and `value`: `success` means that the device acknowledged the write. The entries of `registers_poll_list` holding the written bytes are read again and published right away.

A failure returns an error:

```json
{"success": false, "command": "read_register", "request_id": "42", "error": {"code": "device_error", "message": "read_register failed on register 0x1234 with length 2: ErrorMessage"}}
```

| `error.code` | Meaning | HTTP status |
|---|---|---|
| `invalid_request` | the request is not valid | 400 (or another 4xx, e.g. 401 for a wrong token) |
| `device_error` | the device refused the request, e.g. because it has no such register, or did not answer | 502 |
| `optolink_disconnected` | the Optolink connection is down, retry later | 503 |
| `busy` | too many pending requests (HTTP only) | 503 |
| `timeout` | no result within 30 seconds (HTTP only) | 504 |

### Over MQTT

Publish the request on the topic of the command, and wait for the response on the same topic followed by `/response`. All clients share the response topic, so use `request_id` to recognize your response:

```sh
mosquitto_sub -t optolink2mqtt/raspberrypi/read_register/response &
mosquitto_pub -t optolink2mqtt/raspberrypi/read_register \
    -m '{"address": "0x0800", "length": 2, "signed": true, "scale_factor": 0.1, "request_id": "42"}'
```

Retained requests are ignored, since the broker would send them again at every reconnection. If several `optolink2mqtt` instances use the same broker, give each one its own `publish_topic_prefix`, unless their hostnames differ.

### Over HTTP

Send the request as the body of a `POST`, with the `application/json` content type:

```sh
curl -X POST http://127.0.0.1:8080/api/read_register \
    -H "Authorization: Bearer <your token>" -H "Content-Type: application/json" \
    -d '{"address": "0x0800", "length": 2, "signed": true, "scale_factor": 0.1}'
```

The `Authorization` header is needed only if `http.auth_token` is set. The token can also come from the `HTTP_AUTH_TOKEN` environment variable, or from the file named by `HTTP_AUTH_TOKEN_FILE`; both override the YAML configuration. The API has no TLS support: use a reverse proxy if you need HTTPS.

With Docker, set `http.host: 0.0.0.0` and publish the port: uncomment `ports` in [docker-compose.yml](./docker-compose.yml), or pass `-p 127.0.0.1:8080:8080` to `docker run`. Replace `127.0.0.1` with `0.0.0.0` in the mapping only if other computers must reach the API.

`optolink2mqtt` exits with code 8 at startup if it cannot listen on the configured address and port.


<a id="serial-port-naming"></a>

## 🔌 Serial port naming

A common issue on some Linux platforms is that a USB serial adapter may be re-enumerated by the kernel after a bus reset, causing the device name to change from `/dev/ttyUSB0` to `/dev/ttyUSB1` or similar. In that case, a config file that references the old device path will stop working.

The recommended solution is to create a stable [udev](https://en.wikipedia.org/wiki/Udev) symlink for the adapter and use that path instead.

1. Use `lsusb` to identify the Viessmann Optolink adapter details. For example:

```sh
Bus 002 Device 006: ID 1a86:7523 QinHeng Electronics CH340 serial converter
```

In this example, `1a86` is the vendor ID and `7523` is the product ID.

2. Create a udev rule:

```sh
sudo nano /etc/udev/rules.d/99_optolink_usb.rules
```

Then add a line like:

```sh
SUBSYSTEM=="tty", ATTRS{idVendor}=="1a86", ATTRS{idProduct}=="7523", SYMLINK+="optolinkUSB"
```

3. Unplug and reconnect the Optolink cable.

4. Use `/dev/optolinkUSB` in [optolink2mqtt.yaml](./optolink2mqtt.yaml) and pass `--device=/dev/optolinkUSB` in Docker commands when needed.

With Docker, a stable symlink is not enough on its own, because a running container keeps the device it was given at start: see [Docker](#docker) and [Docker Compose](#docker-compose) for an approach mounting the whole `/dev` that you can use in combination to the stable symlink approach described above.


<a id="home-assistant-integration"></a>

## 🏠 Home Assistant integration

This project makes it easy to expose Viessmann entities to Home Assistant through MQTT discovery.

The `ha_discovery` section of each register in [optolink2mqtt.yaml](./optolink2mqtt.yaml) contains metadata that tells Home Assistant how to create entities automatically.

<img title="HA integration" alt="HA integration" src="docs/home_assistant_mqtt_device.png">

This makes it possible to build a Home Assistant dashboard that reflects the state of your Viessmann system. For example, the dashboard below was created for a heat pump:

<img title="HA dashboard" alt="HA dashboard" src="docs/home_assistant_dashboard2.png">

<a id="labelling-the-hardware"></a>

## Labelling the hardware

Your Viessmann device and the SBC used to monitor it may stay in service for many years. To make future maintenance easier, it's a good idea to document what is running where.

A simple approach is to print a QR code pointing to this project and attach it physically to the SBC so that anyone inspecting it can quickly find the relevant documentation.

Here's a QR code generated for that purpose:

<img title="QRCode" alt="QRCode" src="docs/qr-code.png">

<a id="roadmap"></a>

## 🗺️ Roadmap

Planned work includes:

- Prometheus support for health statistics such as Optolink errors and network issues

If you are looking for a specific feature, open an [issue](https://github.com/f18m/viessmann-optolink2mqtt/issues).

<a id="related-projects"></a>

## 🔗 Related projects

- [Viessmann Register Map](https://github.com/f18m/viessmann-parameters-english): Viessmann register maps
- [Optolink Splitter](https://github.com/philippoo66/optolink-splitter): the original project that inspired this one
- [Optolink Bridge](https://github.com/kristian/optolink-bridge/): an approach based on the Optolink Splitter idea that requires a VitoConnect device and creates a man-in-the-middle bridge
- [openv vcontrold](https://github.com/openv/vcontrold): an older C-based implementation of the VS1 and VS2 protocols; its wiki contains extensive protocol details in German
- [VitoWiFi](https://github.com/bertmelis/VitoWiFi): a C++ implementation of the VS1 (KW) and VS2 (P300) Optolink protocols for Linux and ESP-based systems
- [FloorHeatingController](https://github.com/f18m/floor-heating-controller): firmware for controlling floor-heating valves and replacing physical thermostats with Home Assistant virtual thermostats
