# CubeSatSim HIL

The HIL tools run on the control PC and communicate with the Raspberry Pi over SSH. 

**PROBE** 
Acts as a read-only probe: it establishes that(/if) the remote connection and 
the current CubeSatSim runtime are observable w/o doing any sensor injection

Run from the repository root:

```sh:
python3 hil/probe.py --host cubesatsim.local --user pi

#or

python3 hil/probe.py --host cubesatsim.local --user pi --json   #for machine-readable output
```

The probe checks the `cubesatsim` and `transmit` services, current mode, simulation flags, 
I2C device nodes and payload UART availability.



**INVENTORY (DiSCOVERY)**
Collect the "inventory" with:

```sh
python3 hil/inventory.py --host cubesatsim.local --user pi

#or 

python3 hil/inventory.py --host cubesatsim.local --user pi --json   #for machine-readable output
```

read-only and discovery-style without any assumption on buses, channels, or a particula payload. The report always includes raw command output aswell


CubeSatSim-specific checks are optional adapters (run with the tag `--adapters`):

The adapters run `config -v` and `config -p` only when requested. A missing adapter dependency or optional component is reported as unavailable and does not invalidate the generic discovery. 
The power adapter also takes a one-shot snapshot from `ina219.py`, exposing readings by bus/address with the original three-decimal text values alongside numeric values.

## Dashboard and source modes (PC)

Run `python3 hil/server.py --pi-host <PI-IP> --pi-user pi` on the control PC.
The server serves the dashboard and exposes SSH and RF modes:

- `SSH ONLY`: gathers sysfs, services, and the last
  payload log line over SSH. It does not run `config -v`, `config -p`,
  `ina219.py`, `i2cdetect`, or read the UART. Power telemetry is intentionally
  not sampled over SSH; use RF ONLY for transmitted telemetry.
- `RF ONLY`: subscribes to the local Direwolf KISS TCP port and streams decoded
  AX.25 frames to the page. It decodes CubeSatSim's battery values and status
  flags while preserving the sensor payload as ordered raw tokens. It does not
  query the Pi.
- The RF backend defaults to Direwolf KISS. To read decoded FSK/BPSK records
  already saved by FoxTelem instead, start the server with
  `--rf-source foxdb --foxdb-dir "$HOME/FoxTelem/FOXDB"`. The server validates
  that this directory exists; `--foxdb-dir` defaults to
  `~/FoxTelem/FOXDB`. Select `RF ONLY` in the dashboard as usual.

The HTTP server binds to loopback by default. Open
`http://127.0.0.1:8081/HIL-testing/` and select the mode in the header. SSH
collection uses `BatchMode=yes`, so configure and verify non-interactive SSH
from the PC first. The default Direwolf KISS port is 8203; use `--kiss-port`
to match the active Direwolf configuration.

### SSH key setup (SSH ONLY)

The HIL collector runs SSH non-interactively (`BatchMode=yes`), so logging in
manually with the Pi password does not by itself configure SSH mode. First test
the same password-free connection the collector will use:

```sh
ssh -o BatchMode=yes pi@cubesatsim.local true
```

If it prints an error such as
`Permission denied (publickey,password)`, install a public key on the Pi. Use
an existing public key (the filename ends in `.pub`; substitute its path if it
is not `id_ed25519.pub`):

```sh
ssh-copy-id -i ~/.ssh/id_ed25519.pub pi@cubesatsim.local
```

That command may ask for the Pi password once to install the public key. Never
copy or share the matching private key, whose filename does not end in `.pub`.
If the key is protected by a passphrase, load it into the SSH agent with
`ssh-add ~/.ssh/id_ed25519` before starting the HIL server. Retry the
`BatchMode` test; success produces no output and returns exit status `0`.

Then start the dashboard/API from the repository root:

```sh
python3 hil/server.py --pi-host cubesatsim.local --pi-user pi
```

`--pi-host` takes only the hostname or IP address, not `pi@hostname`; the
server combines it with `--pi-user` to form the SSH target. For a different
Pi address, replace `cubesatsim.local` in both the test and server command.

### Logging live observations

Select **SSH ONLY** or **RF ONLY**, then click **Start logging**. SSH mode
collects and logs a new snapshot every five seconds while logging is active;
**Ricarica** also records an immediate SSH snapshot. RF mode records each
received Direwolf packet or FOXDB telemetry row, plus receiver status updates.
Click **Stop logging** to flush and close the current file. Demo/fixture mode
cannot be logged. Logging never writes to the Pi or to FoxTelem.

The PC-side server writes one CSV per logging session to
`~/CubeSatSim-HIL/logs/` by default. Change the directory with `--log-dir`.
Each event is expanded into rows with `event_id` and `field_path` columns;
`value_json` preserves the value and JSON type exactly as observed (for
example a raw string remains quoted, and numeric or boolean values remain
numeric or boolean). Array positions are included in paths, such as
`fields[0].raw_value`. The logged time is UTC; source-provided timestamps are
preserved as fields in the event. Only observations after logging starts are
included. Switching source stops the current session, and leaving or closing
the page attempts to stop it as well.

The CubeSatSim runtime is not modified by the HIL dashboard. The SSH collector
observes OS-level inventory and the existing `telem.txt` log; no active I2C
scan or INA read is run. RF ONLY receives values already transmitted by the
selected radio mode.

## Telemetry protocol locations

- AFSK APRS/AX.25: `main.c:get_tlm()` builds the position/comment and appends
  `BAT`, status flags, and payload text. `transmit.py` turns `t.txt` into AFSK
  audio using `gen_packets`. The current HIL RF adapter consumes Direwolf's
  KISS/AX.25 stream and parses this text format.
- FSK/BPSK/PacSat telemetry: `main.c:get_tlm_fox()` packs binary telemetry
  fields in the format intended for AMSAT FoxTelem; `TelemEncoding.c` contains
  the related encoding routines. The checked-in spacecraft definitions and
  `spacecraft/README.md` describe the FoxTelem decoder profile.
- FUNcube: `main.c:get_tlm_fc()` builds FUNcube-format blocks and calls the
  codec implemented in `codecAO40.c`.

These are different wire formats, not MAVLink. The FOXDB adapter does not
demodulate FSK/BPSK; FoxTelem must already be decoding and saving records.

## FoxTelem FOXDB (PC, read-only)

Install FoxTelem on the control PC and add the CubeSatSim-FSK and
CubeSatSim-BPSK spacecraft definitions as described in `spacecraft/README.md`.
Configure FoxTelem's data/log directory (File → Settings → Log Files
Directory); FOXDB files are in the `FOXDB` subdirectory of that directory.
Pass the path to that `FOXDB` directory itself, for example:

```sh
python3 hil/server.py --rf-source foxdb \
  --foxdb-dir "$HOME/FoxTelem/FOXDB" \
  --foxdb-profile "$HOME/FoxTelem/spacecraft/CubeSatSim_rttelemetry.csv"
```

The default is `~/FoxTelem/FOXDB`; use the explicit option when FoxTelem stores
data elsewhere. The directory must already exist. Existing saved FOXDB
segments are sufficient to test this backend; no radio, receiver, or CubeSatSim
hardware is required. FoxTelem should be left running to append newly decoded
records when testing a live receive chain. The adapter only reads segmented
`<base>_<reset>_<uptime>.log` files under FOXDB. It does not read the legacy
`Fox1rtTelemetry.log`, issue commands to FoxTelem, or perform RF demodulation.

Use `--foxdb-profile` to import the `*_rttelemetry.csv` profile FoxTelem uses;
repeat the option to load more layouts. The adapter matches profiles by message
type and exact field count, and loads a sibling `CubeSatSim_conversion_curves.csv`
when present. FOXDB type `1` is treated as real-time telemetry. The dashboard
shows profile names and units, preserves every raw value, and applies supported
polynomial conversion curves alongside the raw values. Other conversion types
remain raw; unmatched or ambiguous layouts keep positional `field_N` labels.
Without `--foxdb-profile`, the bundled FoxTelem 1.13i FSK and PSK profiles are
used. FUNcube remains unsupported by the RF dashboard.

The FoxTelem RF page also has a browser file picker for importing profile CSVs
at runtime. Select one or more profile files and, if available, the matching
`CubeSatSim_conversion_curves.csv`; the selected set replaces the active profile
set until the server restarts. Files are read in memory and are not written to
the server filesystem. This requires no compile-time schema change and leaves
raw FOXDB values intact.