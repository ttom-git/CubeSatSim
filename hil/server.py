#!/usr/bin/env python3
"""Serve the HIL dashboard from the PC with SSH and Direwolf RF sources."""

from __future__ import annotations

import argparse
import json
import math
import mimetypes
import re
import shlex
import socket
import subprocess
import sys
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path, PurePosixPath
from typing import Any, Optional
from urllib.parse import unquote, urlsplit

try:
    from .inventory import (
        INA219_CHANNELS,
        parse_i2c_clients,
        parse_i2c_devices,
        parse_serial_devices,
    )
    from .probe import CommandResult, run_remote_batch
except ImportError:
    from inventory import (
        INA219_CHANNELS,
        parse_i2c_clients,
        parse_i2c_devices,
        parse_serial_devices,
    )
    from probe import CommandResult, run_remote_batch


RUNTIME_SCHEMA = "cubesatsim.hil.runtime-power.v1"
MAX_SNAPSHOT_BYTES = 16_384
STALE_AFTER_SECONDS = 60
MAX_KISS_FRAME_BYTES = 4_096
DEFAULT_DASHBOARD = Path(__file__).resolve().parent / "dashboard"
DEFAULT_RUNTIME_SNAPSHOT = "/run/cubesatsim-hil.snapshot.json"
DEFAULT_TELEMETRY_LOG = "/home/pi/CubeSatSim/telem.txt"
DEFAULT_KISS_PORT = 8203
I2C_CLIENT_RE = re.compile(r"(\d+)-([0-9a-fA-F]{4})")


def iso_timestamp(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, timezone.utc).isoformat()


def unavailable_power(reason: str, raw_error: str = "") -> dict[str, Any]:
    return {
        "adapter": "cubesatsim.runtime-power",
        "status": "unavailable",
        "reason": reason,
        "readings": {},
        "raw_output": "",
        "raw_error": raw_error,
        "raw_snapshot": {
            "adapter": "cubesatsim.runtime-power",
            "status": "unavailable",
            "reason": reason,
            "readings": [],
            "raw_output": "",
            "raw_error": raw_error,
        },
    }


def parse_runtime_power(raw: str, now: Optional[float] = None) -> dict[str, Any]:
    if len(raw.encode("utf-8")) > MAX_SNAPSHOT_BYTES:
        return unavailable_power("snapshot_too_large")
    try:
        snapshot = json.loads(raw)
    except json.JSONDecodeError as error:
        return unavailable_power("invalid_snapshot", str(error))
    if not isinstance(snapshot, dict) or snapshot.get("schema") != RUNTIME_SCHEMA:
        return unavailable_power("unsupported_snapshot")

    captured_epoch = snapshot.get("captured_at_epoch")
    if (
        isinstance(captured_epoch, bool)
        or not isinstance(captured_epoch, (int, float))
        or not math.isfinite(captured_epoch)
    ):
        return unavailable_power("missing_timestamp")
    current_time = time.time() if now is None else now
    age = max(0.0, current_time - captured_epoch)
    snapshot_source = snapshot.get("source")
    if snapshot_source not in ("hardware", "simulated"):
        snapshot_source = None

    samples = snapshot.get("readings")
    by_index = {}
    if isinstance(samples, list):
        for sample in samples:
            if not isinstance(sample, dict):
                continue
            index = sample.get("sample_index")
            if isinstance(index, int) and not isinstance(index, bool):
                by_index[index] = sample

    readings = []
    for channel in INA219_CHANNELS:
        sample = by_index.get(channel.sample_index)
        if sample is None:
            continue
        voltage = sample.get("bus_voltage_v")
        current = sample.get("current_ma")
        if voltage is not None and (
            isinstance(voltage, bool)
            or not isinstance(voltage, (int, float))
            or not math.isfinite(voltage)
        ):
            voltage = None
        if current is not None and (
            isinstance(current, bool)
            or not isinstance(current, (int, float))
            or not math.isfinite(current)
        ):
            current = None

        def raw_number(value: Any) -> Optional[str]:
            return f"{value:.3f}" if value is not None else None

        readings.append(
            {
                "reader": "CubeSatSim runtime",
                "channel": channel.label,
                "role": channel.role,
                "bus": channel.bus,
                "address": f"0x{channel.address:02x}",
                "bus_voltage_v": voltage,
                "current_ma": current,
                "raw": {
                    "bus_voltage_v": raw_number(voltage),
                    "current_ma": raw_number(current),
                },
                "i2c_address_responded": None,
            }
        )

    complete = len(readings) == len(INA219_CHANNELS) and all(
        reading["bus_voltage_v"] is not None
        and reading["current_ma"] is not None
        for reading in readings
    )
    status = (
        "unavailable"
        if not readings
        else "stale"
        if age > STALE_AFTER_SECONDS
        else "partial"
        if not complete
        else "ok"
    )
    captured_at = iso_timestamp(captured_epoch)
    raw_snapshot = {
        "adapter": "cubesatsim.runtime-power",
        "status": status,
        "reason": "stale_snapshot" if status == "stale" else None,
        "captured_at": captured_at,
        "age_seconds": round(age, 1),
        "source": snapshot_source,
        "failure_mode": snapshot.get("failure_mode"),
        "readings": readings,
        "raw_output": json.dumps(snapshot, indent=2),
        "raw_error": "",
    }
    return {
        "adapter": "cubesatsim.runtime-power",
        "status": status,
        "reason": raw_snapshot["reason"],
        "readings": {},
        "raw_output": "",
        "raw_error": "",
        "raw_snapshot": raw_snapshot,
    }


def parse_payload_log(
    result: CommandResult, modified_epoch: Optional[float], now: Optional[float] = None
) -> dict[str, Any]:
    current_time = time.time() if now is None else now
    output = result.stdout
    raw_error = result.stderr
    if result.returncode != 0 and not raw_error:
        raw_error = f"remote log read exited with status {result.returncode}"
    status = (
        "unavailable"
        if result.returncode != 0 or not output
        else "stale"
        if modified_epoch is not None
        and current_time - modified_epoch > STALE_AFTER_SECONDS
        else "observed"
    )
    return {
        "adapter": "cubesatsim.telem.txt",
        "status": status,
        "raw_output": output,
        "raw_error": raw_error,
        "captured_at": (
            iso_timestamp(modified_epoch) if modified_epoch is not None else None
        ),
    }


def remote_commands(
    runtime_snapshot: str, telemetry_log: str
) -> dict[str, str]:
    snapshot_path = shlex.quote(runtime_snapshot)
    telemetry_path = shlex.quote(telemetry_log)
    return {
        "identity": "hostname",
        "i2c_devices": (
            "find /dev -maxdepth 1 -type c -name 'i2c-*' "
            "-printf '%p\\n' 2>/dev/null | sort -V"
        ),
        "i2c_clients": (
            "find /sys/bus/i2c/devices -mindepth 1 -maxdepth 1 "
            "-printf '%f\\n' 2>/dev/null | sort -V"
        ),
        "serial_devices": (
            "find /dev -maxdepth 1 \\( -name 'tty*' -o -name 'serial*' \\) "
            "-printf '%p\\n' 2>/dev/null | sort"
        ),
        "services": (
            "systemctl list-units --type=service --state=running "
            "--no-legend --no-pager"
        ),
        "config_exists": "test -x /home/pi/CubeSatSim/config",
        "i2cdetect_exists": (
            "command -v i2cdetect >/dev/null 2>&1 "
            "|| test -x /usr/sbin/i2cdetect"
        ),
        "runtime_snapshot": f"cat {snapshot_path}",
        "payload_log": f"tail -n 1 {telemetry_path}",
        "payload_log_mtime": f"stat -c %Y {telemetry_path}",
    }


def _failed_results(
    commands: dict[str, str], error: str
) -> dict[str, CommandResult]:
    return {
        name: CommandResult(command, 255, "", error)
        for name, command in commands.items()
    }


def build_ssh_report(
    host: str,
    user: str,
    timeout: float,
    runtime_snapshot: str = DEFAULT_RUNTIME_SNAPSHOT,
    telemetry_log: str = DEFAULT_TELEMETRY_LOG,
    now: Optional[float] = None,
) -> dict[str, Any]:
    target = f"{user}@{host}"
    commands = remote_commands(runtime_snapshot, telemetry_log)
    ssh_options = [
        "-o",
        "BatchMode=yes",
        "-o",
        f"ConnectTimeout={max(1, int(timeout))}",
    ]
    try:
        ssh_returncode, results, ssh_stderr = run_remote_batch(
            target, commands, timeout, ssh_options=ssh_options
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        ssh_returncode = 255
        ssh_stderr = str(error)
        results = _failed_results(commands, ssh_stderr)

    devices = parse_i2c_devices(results["i2c_devices"])
    clients = parse_i2c_clients(results["i2c_clients"])
    buses = []
    for device in devices:
        bus_number = device["bus"]
        addresses = sorted(set(clients.get(bus_number, [])))
        buses.append(
            {
                **device,
                "addresses": addresses,
                "scan_status": "not_run",
                "discovery_status": (
                    "registered_clients" if addresses else "bus_observed"
                ),
                "address_source": "sysfs_registered_clients",
                "raw_scan": "",
                "raw_error": "",
            }
        )

    ssh_ok = (
        ssh_returncode == 0
        and len(results) == len(commands)
        and all(result.returncode != 255 for result in results.values())
    )
    if ssh_ok:
        snapshot_result = results["runtime_snapshot"]
        if snapshot_result.returncode != 0 and not snapshot_result.stdout:
            power = unavailable_power(
                "snapshot_unavailable", snapshot_result.stderr
            )
        else:
            power = parse_runtime_power(snapshot_result.stdout, now)
    else:
        power = unavailable_power("ssh_failed", ssh_stderr)

    modified_epoch = None
    mtime_result = results["payload_log_mtime"]
    if mtime_result.returncode == 0:
        try:
            modified_epoch = float(mtime_result.stdout)
        except ValueError:
            modified_epoch = None
    payload = parse_payload_log(results["payload_log"], modified_epoch, now)
    raw = {name: vars(result) for name, result in results.items()}
    raw["ssh"] = {"returncode": ssh_returncode, "stderr": ssh_stderr}

    return {
        "schema": "cubesatsim.hil.inventory.v2",
        "target": target,
        "transport": "ssh",
        "ssh_ok": ssh_ok,
        "ssh_stderr": ssh_stderr,
        "captured_at": iso_timestamp(time.time() if now is None else now),
        "components": {
            "i2c": {"status": "observed" if ssh_ok else "unavailable", "buses": buses},
            "serial": {
                "status": "observed" if ssh_ok else "unavailable",
                "devices": parse_serial_devices(results["serial_devices"]),
            },
            "services": {
                "status": (
                    "observed"
                    if ssh_ok and results["services"].returncode == 0
                    else "unavailable"
                ),
                "running": [
                    line.strip()
                    for line in results["services"].stdout.splitlines()
                    if line.strip()
                ],
            },
        },
        "capabilities": {
            "config": results["config_exists"].returncode == 0,
            "i2cdetect": results["i2cdetect_exists"].returncode == 0,
        },
        "raw": raw,
        "adapters": {"power": power, "payload": payload},
    }


class KISSStreamDecoder:
    FEND = 0xC0
    FESC = 0xDB
    TFEND = 0xDC
    TFESC = 0xDD

    def __init__(self) -> None:
        self._inside = False
        self._escaped = False
        self._frame = bytearray()

    def feed(self, data: bytes) -> list[bytes]:
        frames = []
        for byte in data:
            if byte == self.FEND:
                if self._inside and self._frame:
                    frames.append(bytes(self._frame))
                self._inside = True
                self._escaped = False
                self._frame.clear()
                continue
            if not self._inside:
                continue
            if self._escaped:
                if byte == self.TFEND:
                    self._frame.append(self.FEND)
                elif byte == self.TFESC:
                    self._frame.append(self.FESC)
                else:
                    self._frame.clear()
                    self._inside = False
                self._escaped = False
                continue
            if byte == self.FESC:
                self._escaped = True
                continue
            self._frame.append(byte)
            if len(self._frame) > MAX_KISS_FRAME_BYTES:
                self._frame.clear()
                self._inside = False
                self._escaped = False
        return frames


def _ax25_address(block: bytes) -> str:
    callsign = "".join(chr(byte >> 1) for byte in block[:6]).strip()
    ssid = (block[6] >> 1) & 0x0F
    return f"{callsign}-{ssid}" if ssid else callsign


def _safe_info_text(data: bytes) -> str:
    return "".join(
        chr(byte) if byte in (9, 10, 13) or 32 <= byte <= 126 else f"\\x{byte:02x}"
        for byte in data
    )


def decode_ax25_frame(frame: bytes) -> dict[str, Any]:
    result: dict[str, Any] = {
        "decode_status": "unparsed_ax25",
        "frame_hex": frame.hex(),
        "destination": None,
        "source": None,
        "digipeaters": [],
        "control": None,
        "pid": None,
        "information_text": "",
        "information_hex": "",
    }
    offset = 0
    addresses = []
    address_field_complete = False
    while offset + 7 <= len(frame) and len(addresses) < 10:
        block = frame[offset : offset + 7]
        addresses.append(_ax25_address(block))
        offset += 7
        if block[6] & 0x01:
            address_field_complete = True
            break
    if not address_field_complete or len(addresses) < 2 or offset + 2 > len(frame):
        result["decode_status"] = "invalid_ax25_header"
        return result

    information = frame[offset + 2 :]
    result.update(
        {
            "decode_status": "decoded",
            "destination": addresses[0],
            "source": addresses[1],
            "digipeaters": addresses[2:],
            "control": f"0x{frame[offset]:02x}",
            "pid": f"0x{frame[offset + 1]:02x}",
            "information_text": _safe_info_text(information),
            "information_hex": information.hex(),
        }
    )
    return result


def kiss_packet_event(kiss_frame: bytes, now: Optional[float] = None) -> Optional[dict]:
    if not kiss_frame:
        return None
    command = kiss_frame[0]
    if command & 0x0F != 0:
        return None
    event = decode_ax25_frame(kiss_frame[1:])
    event.update(
        {
            "transport": "direwolf-kiss",
            "received_at": iso_timestamp(time.time() if now is None else now),
            "kiss_port": command >> 4,
        }
    )
    return event


def make_handler(
    dashboard_dir: Path,
    ssh_host: str,
    ssh_user: str,
    ssh_timeout: float,
    runtime_snapshot: str,
    telemetry_log: str,
    kiss_host: str,
    kiss_port: int,
):
    root = dashboard_dir.resolve()

    class DashboardHandler(BaseHTTPRequestHandler):
        server_version = "CubeSatSim-HIL/1"

        def _send_bytes(
            self, status: int, content_type: str, body: bytes, cache_control: str
        ) -> None:
            try:
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", cache_control)
                self.send_header("X-Content-Type-Options", "nosniff")
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                # Browsers may cancel an in-flight request when the mode changes.
                return

        def do_GET(self) -> None:
            self._serve_request()

        def do_HEAD(self) -> None:
            self._serve_request()

        def _serve_request(self) -> None:
            path = urlsplit(self.path).path
            if path == "/api/hil/v1/ssh/snapshot":
                report = build_ssh_report(
                    ssh_host,
                    ssh_user,
                    ssh_timeout,
                    runtime_snapshot,
                    telemetry_log,
                )
                body = json.dumps(report, indent=2).encode("utf-8")
                self._send_bytes(
                    200, "application/json; charset=utf-8", body, "no-store"
                )
                return
            if path == "/api/hil/v1/rf/stream":
                self._serve_rf_stream()
                return
            if path in ("/", "/HIL-testing"):
                self.send_response(302)
                self.send_header("Location", "/HIL-testing/")
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                return

            prefix = "/HIL-testing/"
            if not path.startswith(prefix):
                self.send_error(404)
                return
            relative = PurePosixPath(unquote(path[len(prefix) :]))
            requested = (root / Path(*relative.parts)).resolve()
            try:
                requested.relative_to(root)
            except ValueError:
                self.send_error(404)
                return
            if requested.is_dir():
                requested = requested / "index.html"
            try:
                body = requested.read_bytes()
            except OSError:
                self.send_error(404)
                return
            content_type = mimetypes.guess_type(requested.name)[0]
            if content_type is None:
                content_type = "application/octet-stream"
            if content_type.startswith("text/") or content_type in (
                "application/javascript",
                "application/json",
            ):
                content_type += "; charset=utf-8"
            self._send_bytes(200, content_type, body, "no-store")

        def _write_sse(self, event: str, data: dict[str, Any]) -> None:
            payload = json.dumps(data, ensure_ascii=True)
            self.wfile.write(
                f"event: {event}\ndata: {payload}\n\n".encode("utf-8")
            )
            self.wfile.flush()

        def _serve_rf_stream(self) -> None:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache, no-transform")
            self.send_header("Connection", "close")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(b"retry: 5000\n\n")
            self.wfile.flush()
            try:
                self._write_sse(
                    "status",
                    {
                        "status": "connecting",
                        "receiver": "Direwolf KISS",
                        "host": kiss_host,
                        "port": kiss_port,
                    },
                )
                with socket.create_connection((kiss_host, kiss_port), timeout=5) as conn:
                    conn.settimeout(15)
                    self._write_sse(
                        "status",
                        {
                            "status": "connected",
                            "receiver": "Direwolf KISS",
                            "host": kiss_host,
                            "port": kiss_port,
                        },
                    )
                    decoder = KISSStreamDecoder()
                    while True:
                        try:
                            chunk = conn.recv(4096)
                        except socket.timeout:
                            self.wfile.write(b": keepalive\n\n")
                            self.wfile.flush()
                            continue
                        if not chunk:
                            self._write_sse(
                                "status",
                                {"status": "disconnected", "reason": "receiver_closed"},
                            )
                            return
                        for kiss_frame in decoder.feed(chunk):
                            event = kiss_packet_event(kiss_frame)
                            if event is not None:
                                self._write_sse("packet", event)
            except OSError as error:
                try:
                    self._write_sse(
                        "status",
                        {"status": "unavailable", "error": str(error)},
                    )
                except OSError:
                    return

        def log_message(self, format_string: str, *args: Any) -> None:
            print(
                f"{self.client_address[0]} - {format_string % args}",
                file=sys.stderr,
            )

    return DashboardHandler


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bind", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8081)
    parser.add_argument("--pi-host", default="cubesatsim.local")
    parser.add_argument("--pi-user", default="pi")
    parser.add_argument("--ssh-timeout", type=float, default=12.0)
    parser.add_argument(
        "--runtime-snapshot",
        default=DEFAULT_RUNTIME_SNAPSHOT,
        help="snapshot path on the Pi",
    )
    parser.add_argument(
        "--telemetry-log",
        default=DEFAULT_TELEMETRY_LOG,
        help="runtime telemetry log path on the Pi",
    )
    parser.add_argument("--kiss-host", default="127.0.0.1")
    parser.add_argument("--kiss-port", type=int, default=DEFAULT_KISS_PORT)
    parser.add_argument("--dashboard-dir", type=Path, default=DEFAULT_DASHBOARD)
    args = parser.parse_args()

    if not args.dashboard_dir.is_dir():
        parser.error(f"dashboard directory does not exist: {args.dashboard_dir}")
    handler = make_handler(
        args.dashboard_dir,
        args.pi_host,
        args.pi_user,
        args.ssh_timeout,
        args.runtime_snapshot,
        args.telemetry_log,
        args.kiss_host,
        args.kiss_port,
    )
    server = ThreadingHTTPServer((args.bind, args.port), handler)
    print(
        f"HIL dashboard/API listening at http://{args.bind}:{args.port}/HIL-testing/",
        flush=True,
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
