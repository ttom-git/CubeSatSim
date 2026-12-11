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