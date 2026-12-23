# CubeSatSim HIL dashboard

Static HTML, CSS, and ES modules with no build step or third-party dependencies.
The same page offers demo fixtures, SSH-only hardware inspection, or RF-only
packet reception.

## Run on the control PC

For key setup and troubleshooting (`Permission denied` with `BatchMode=yes`),
see the [SSH key setup guide](../README.md#ssh-key-setup). Verify access
without a password prompt:

```sh
ssh -o BatchMode=yes pi@cubesatsim.local true
```

Start the dashboard/API from the repository root:

```sh
python3 hil/server.py --pi-host cubesatsim.local --pi-user pi
```

`--pi-host` is only the hostname or IP (do not include `pi@`); the user is
provided separately with `--pi-user`.

Open `http://127.0.0.1:8081/HIL-testing/` and select **SSH ONLY** or **RF ONLY**
in the header. The server binds to loopback by default.

## SSH ONLY

The PC queries the Pi over SSH. It reads device nodes, sysfs clients, running
services, and the last line of the existing `telem.txt` log. It does not invoke
`config -v`, `config -p`, `ina219.py`, `i2cdetect`, or read the UART. The Pico /
UART panel is explicitly a runtime log view, not radio telemetry. No active
I2C bus scan or INA read is performed. CubeSatSim source changes are not
required.

INA and other telemetry values are intentionally not collected in SSH mode.
Select RF ONLY to view the fields present in the received transmission.

In SSH mode, the **Immagine SSDV** tab has separate buttons for the camera test
shot and the JPEG source used by the transmitter's SSDV encoder. The test image
defaults to `/tmp/camera-test.jpg` (`--camera-test-image-path`); the SSDV source
defaults to `/home/pi/CubeSatSim/camera_out.jpg` (`--camera-image-path`). This
shows what the transmitter is encoding, not an image received over RF. HIL
starts neither the camera nor the transmitter.

## RF ONLY

The PC connects to Direwolf's KISS TCP server (default `127.0.0.1:8203`, set
`--kiss-host` or `--kiss-port` to match the active Direwolf configuration).
The stream is read-only: the dashboard sends no KISS commands or transmit
frames. AX.25 addresses, control/PID bytes, information text, and raw frame
hex are displayed. The CubeSatSim APRS comment parser extracts battery voltage,
battery current, and the optional `C` / `S` flags. Sensor payload tokens remain
in received order and are not assigned component-specific meanings, so unknown
or newly added sensors remain visible. Packets without a recognized `BAT`
field and malformed battery values are not treated as valid telemetry. The
dashboard does not judge whether a received packet is correct.

This adapter is specifically for AFSK APRS/AX.25. It does not decode binary
FoxTelem telemetry or FUNcube.

## FoxTelem FOXDB (FSK/BPSK)

The RF backend can instead consume records FoxTelem has already decoded and
saved. Install FoxTelem on the control PC and add the CubeSatSim-FSK and
CubeSatSim-BPSK spacecraft profiles using `spacecraft/README.md`. In FoxTelem,
set the data location under **File > Settings > Log Files Directory**. The
backend path is the `FOXDB` subdirectory of that location, not the FoxTelem
installation directory. For example, with FoxTelem data in `~/FoxTelem`, run:

```sh
python3 hil/server.py --rf-source foxdb \
  --foxdb-dir "$HOME/FoxTelem/FOXDB" \
  --foxdb-profile "$HOME/FoxTelem/spacecraft/CubeSatSim_rttelemetry.csv"
```

`--rf-source` defaults to `kiss`; `--foxdb-dir` defaults to
`~/FoxTelem/FOXDB` and must point to an existing directory when FOXDB is
selected. A saved FOXDB fixture can be used without a receiver or lab
hardware. For live records, leave FoxTelem running and decoding telemetry.
This read-only adapter polls segmented `<base>_<reset>_<uptime>.log` records
inside FOXDB. It does not use `Fox1rtTelemetry.log`, control FoxTelem, or
demodulate FSK/BPSK itself.

Use `--foxdb-profile` to import the active FoxTelem `*_rttelemetry.csv` profile;
repeat it for additional layouts. Also import matching `*_mintelemetry.csv` and
`*_maxtelemetry.csv` profiles for DUV/FSK type 3 and type 2 frames. HIL matches
by message type and field count and reads a sibling
`CubeSatSim_conversion_curves.csv` when present. It retains raw values and adds
profile labels, units, and supported polynomial conversions. Other conversions
and unmatched layouts remain raw (`field_N` labels).
The FoxTelem RF page can import profile CSVs using its file picker. Select the
RT, MIN, and MAX profiles plus the optional `CubeSatSim_conversion_curves.csv`;
this replaces the active profile set until the server restarts. Files are read
in memory, not saved to disk. In RF mode, **Overview** displays RT, MIN, and MAX
side by side; use **Ricezione RF** or **Raw JSON** to inspect individual records
and their preserved raw values.

`GET /api/hil/v1/ssh/snapshot` provides the SSH snapshot;
`GET /api/hil/v1/rf/stream` provides server-sent events from the selected RF
backend. The page uses only the selected mode. This keeps hardware discovery
and RF reception separate while allowing both to share the same interface.

## Logging

In SSH or RF mode, use **Start logging** and **Stop logging** in the header.
SSH snapshots are collected every five seconds while logging is active. RF
packets/FOXDB rows and receiver status updates are logged as they arrive.
Logs are written on the PC running the HIL server, one CSV file per session,
to `~/CubeSatSim-HIL/logs/` by default; override this with `--log-dir`.

The CSV uses one row per field, with `event_id` grouping fields from the same
snapshot or RF event. `field_path` identifies nested object/list fields and
`value_json` preserves each observed value without converting raw telemetry.
Demo data is not loggable. The logger is local and read-only with respect to
the Pi and FoxTelem.

## Demo fixtures and presentation

The default mode is Demo / Fixture. The fixture selector still loads invented
examples; these are not live readings.

- Exact zero, near-zero, missing, `null`, empty lists, stale data, and errors
  remain distinct. Highlight colors are presentation only.
- I2C addresses are observations, not identified components.
- Raw text is escaped before it is rendered.
