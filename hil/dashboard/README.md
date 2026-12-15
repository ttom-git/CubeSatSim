# CubeSatSim HIL dashboard

Static HTML, CSS, and ES modules with no build step or third-party dependencies.
The same page offers demo fixtures, SSH-only hardware inspection, or RF-only
packet reception.

## Run on the control PC

First configure key/agent-based SSH to the Pi and verify it works without a
password prompt:

```sh
ssh -o BatchMode=yes pi@<PI-IP> true
```

Start the dashboard/API from the repository root:

```sh
python3 hil/server.py --pi-host <PI-IP> --pi-user pi
```

Open `http://127.0.0.1:8081/HIL-testing/` and select **SSH ONLY** or **RF ONLY**
in the header. The server binds to loopback by default.

## SSH ONLY

The PC queries the Pi over SSH. It reads device nodes, sysfs clients, running
services, the passive runtime snapshot at
`/run/cubesatsim-hil.snapshot.json`, and the last line of `telem.txt`. It does
not invoke `config -v`, `config -p`, `ina219.py`, `i2cdetect`, or read the UART.
The Pico / UART panel is explicitly a runtime log view, not radio telemetry.
No active I2C bus scan is performed.

The CubeSatSim runtime must be rebuilt and restarted on the Pi to publish its
INA snapshot. Readings older than 60 seconds are shown as stale.

## RF ONLY

The PC connects to Direwolf's KISS TCP server (default `127.0.0.1:8203`, set
`--kiss-host` or `--kiss-port` to match the active Direwolf configuration).
The stream is read-only: the dashboard sends no KISS commands or transmit
frames. AX.25 addresses, control/PID bytes, information text, and raw frame
hex are displayed. This first adapter does not interpret application-specific
telemetry fields or judge whether a received packet is correct.

`GET /api/hil/v1/ssh/snapshot` provides the SSH snapshot;
`GET /api/hil/v1/rf/stream` provides server-sent RF packet events. The page uses
only the selected mode. This keeps hardware discovery and RF reception separate
while allowing both to share the same interface.

## Demo fixtures and presentation

The default mode is Demo / Fixture. The fixture selector still loads invented
examples; these are not live readings.

- Exact zero, near-zero, missing, `null`, empty lists, stale data, and errors
  remain distinct. Highlight colors are presentation only.
- I2C addresses are observations, not identified components.
- Raw text is escaped before it is rendered.
