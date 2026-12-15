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
The server serves the dashboard and exposes two separate modes:

- `SSH ONLY`: gathers sysfs, services, the runtime INA snapshot, and the last
  payload log line over SSH. It does not run `config -v`, `config -p`,
  `ina219.py`, `i2cdetect`, or read the UART.
- `RF ONLY`: subscribes to the local Direwolf KISS TCP port and streams decoded
  AX.25 frames to the page. It does not query the Pi.

The HTTP server binds to loopback by default. Open
`http://127.0.0.1:8081/HIL-testing/` and select the mode in the header. SSH
collection uses `BatchMode=yes`, so configure and verify non-interactive SSH
from the PC first. The default Direwolf KISS port is 8203; use `--kiss-port`
to match the active Direwolf configuration.

Power values come from the CubeSatSim runtime's atomic snapshot at
`/run/cubesatsim-hil.snapshot.json`; payload frames come from `telem.txt`.
Deploy and rebuild the C runtime on the Pi, then restart `cubesatsim.service`
for the power snapshot to be produced. Runtime data older than 60 seconds is
reported as stale. No active I2C scan is run by the dashboard API.