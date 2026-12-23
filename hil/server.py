#!/usr/bin/env python3
"""Serve HIL from the PC with SSH, Direwolf KISS, or FoxTelem FOXDB sources."""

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
    from .foxdb import (
        FoxDBError,
        FoxDBReader,
        load_profiles,
        load_profiles_from_uploads,
    )
    from .inventory import (
        parse_i2c_clients,
        parse_i2c_devices,
        parse_serial_devices,
    )
    from .csv_logging import CSVSessionLogger, LoggingError
    from .probe import CommandResult, run_remote_batch
except ImportError:
    from foxdb import (
        FoxDBError,
        FoxDBReader,
        load_profiles,
        load_profiles_from_uploads,
    )
    from inventory import (
        parse_i2c_clients,
        parse_i2c_devices,
        parse_serial_devices,
    )
    from csv_logging import CSVSessionLogger, LoggingError
    from probe import CommandResult, run_remote_batch


STALE_AFTER_SECONDS = 60
MAX_KISS_FRAME_BYTES = 4_096
DEFAULT_DASHBOARD = Path(__file__).resolve().parent / "dashboard"
DEFAULT_TELEMETRY_LOG = "/home/pi/CubeSatSim/telem.txt"
DEFAULT_CAMERA_IMAGE_PATH = "/home/pi/CubeSatSim/camera_out.jpg"
DEFAULT_CAMERA_TEST_IMAGE_PATH = "/tmp/camera-test.jpg"
DEFAULT_KISS_PORT = 8203
DEFAULT_FOXDB_DIR = Path.home() / "FoxTelem" / "FOXDB"
DEFAULT_LOG_DIR = Path.home() / "CubeSatSim-HIL" / "logs"
MAX_LOG_REQUEST_BYTES = 1_048_576
MAX_PROFILE_UPLOAD_BYTES = 1_048_576
MAX_CAMERA_IMAGE_BYTES = 5 * 1_048_576
I2C_CLIENT_RE = re.compile(r"(\d+)-([0-9a-fA-F]{4})")


class RemoteCameraImageError(Exception):
    def __init__(self, status_code: int, message: str):
        super().__init__(message)
        self.status_code = status_code


def fetch_remote_camera_image(
    host: str, user: str, timeout: float, remote_path: str
) -> bytes:
    image_path = PurePosixPath(remote_path)
    if not image_path.is_absolute():
        raise ValueError("camera image path must be absolute")

    quoted_path = shlex.quote(str(image_path))
    remote_command = (
        f"if [ ! -f {quoted_path} ] || [ ! -r {quoted_path} ]; then exit 66; fi; "
        f"size=$(stat -c %s -- {quoted_path}) || exit 74; "
        f"case \"$size\" in ''|*[!0-9]*) exit 74;; esac; "
        f"[ \"$size\" -le {MAX_CAMERA_IMAGE_BYTES} ] || exit 75; "
        f"head -c {MAX_CAMERA_IMAGE_BYTES + 1} -- {quoted_path}"
    )
    try:
        result = subprocess.run(
            [
                "ssh",
                "-o",
                "BatchMode=yes",
                "-o",
                f"ConnectTimeout={max(1, int(timeout))}",
                f"{user}@{host}",
                remote_command,
            ],
            capture_output=True,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired as error:
        raise RemoteCameraImageError(504, "SSH image fetch timed out") from error
    except OSError as error:
        raise RemoteCameraImageError(502, f"SSH image fetch failed: {error}") from error

    if result.returncode == 66:
        raise RemoteCameraImageError(404, "Remote image is missing or unreadable")
    if result.returncode == 75 or len(result.stdout) > MAX_CAMERA_IMAGE_BYTES:
        raise RemoteCameraImageError(413, "Remote image exceeds the 5 MiB limit")
    if result.returncode != 0:
        detail = result.stderr.decode("utf-8", errors="replace").strip()[:500]
        message = f"SSH image fetch failed (exit {result.returncode})"
        if detail:
            message += f": {detail}"
        raise RemoteCameraImageError(502, message)
    if not result.stdout.startswith(b"\xff\xd8\xff"):
        raise RemoteCameraImageError(502, "Remote file is not a JPEG image")
    return result.stdout


def iso_timestamp(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, timezone.utc).isoformat()


def power_not_collected() -> dict[str, Any]:
    return {
        "adapter": "cubesatsim.rf-telemetry",
        "status": "not_collected",
        "reason": "select_rf_mode_for_transmitted_telemetry",
        "readings": {},
        "raw_output": "",
        "raw_error": "",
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


def remote_commands(telemetry_log: str) -> dict[str, str]:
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
    telemetry_log: str = DEFAULT_TELEMETRY_LOG,
    now: Optional[float] = None,
) -> dict[str, Any]:
    target = f"{user}@{host}"
    commands = remote_commands(telemetry_log)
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
    power = power_not_collected()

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


def parse_cubesatsim_aprs_telemetry(information: str) -> dict[str, Any]:
    tokens = information.split()
    try:
        battery_index = tokens.index("BAT")
    except ValueError:
        return {"status": "not_found"}

    if battery_index + 2 >= len(tokens):
        return {"status": "invalid_battery_values"}

    voltage_raw, current_raw = tokens[battery_index + 1 : battery_index + 3]
    try:
        voltage_v = float(voltage_raw)
        current_ma = float(current_raw)
    except ValueError:
        return {
            "status": "invalid_battery_values",
            "battery_voltage_raw": voltage_raw,
            "battery_current_raw": current_raw,
        }
    if not math.isfinite(voltage_v) or not math.isfinite(current_ma):
        return {
            "status": "invalid_battery_values",
            "battery_voltage_raw": voltage_raw,
            "battery_current_raw": current_raw,
        }

    cursor = battery_index + 3
    flags = []
    while cursor < len(tokens) and tokens[cursor] in ("C", "S"):
        flags.append(tokens[cursor])
        cursor += 1
    payload_tokens = tokens[cursor:]
    return {
        "status": "decoded",
        "battery_voltage_v": voltage_v,
        "battery_voltage_raw": voltage_raw,
        "battery_current_ma": current_ma,
        "battery_current_raw": current_raw,
        "flags": flags,
        "payload_raw": " ".join(payload_tokens),
        "payload_tokens": payload_tokens,
    }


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
        "telemetry": None,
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

    information_bytes = frame[offset + 2 :]
    information_text = _safe_info_text(information_bytes)
    result.update(
        {
            "decode_status": "decoded",
            "destination": addresses[0],
            "source": addresses[1],
            "digipeaters": addresses[2:],
            "control": f"0x{frame[offset]:02x}",
            "pid": f"0x{frame[offset + 1]:02x}",
            "information_text": information_text,
            "information_hex": information_bytes.hex(),
            "telemetry": parse_cubesatsim_aprs_telemetry(information_text),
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
    telemetry_log: str,
    kiss_host: str,
    kiss_port: int,
    rf_source: str = "kiss",
    foxdb_dir: Path = DEFAULT_FOXDB_DIR,
    log_dir: Path = DEFAULT_LOG_DIR,
    foxdb_profiles: Optional[list[dict[str, Any]]] = None,
    camera_image_path: str = DEFAULT_CAMERA_IMAGE_PATH,
    camera_test_image_path: str = DEFAULT_CAMERA_TEST_IMAGE_PATH,
):
    root = dashboard_dir.resolve()
    session_logger = CSVSessionLogger(log_dir)
    rf_backend = f"rf-{rf_source}"
    profile_state = {
        "profiles": (
            foxdb_profiles
            if foxdb_profiles is not None
            else load_profiles() if rf_source == "foxdb" else []
        )
    }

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
            if urlsplit(self.path).path == "/api/hil/v1/log/status":
                self._send_json(200, session_logger.status())
                return
            self._serve_request()

        def do_POST(self) -> None:
            path = urlsplit(self.path).path
            if path == "/api/hil/v1/foxdb/profiles/import":
                if rf_source != "foxdb":
                    self._send_json(404, {"error": "FoxTelem FOXDB is not enabled"})
                    return
                self._import_foxdb_profiles()
                return
            if path not in (
                "/api/hil/v1/log/start",
                "/api/hil/v1/log/append",
                "/api/hil/v1/log/stop",
            ):
                self._send_json(404, {"error": "unknown logging endpoint"})
                return
            try:
                body = self._read_json_body() if path != "/api/hil/v1/log/stop" else {}
                if path == "/api/hil/v1/log/start":
                    source_mode = body.get("source_mode")
                    backend = "ssh" if source_mode == "ssh" else rf_backend
                    result = session_logger.start(source_mode, backend)
                elif path == "/api/hil/v1/log/append":
                    source_mode = body.get("source_mode")
                    event_type = body.get("event_type")
                    record = body.get("record")
                    if not isinstance(event_type, str) or not event_type:
                        raise ValueError("event_type must be a non-empty string")
                    if len(event_type) > 64:
                        raise ValueError("event_type is too long")
                    if not isinstance(record, dict):
                        raise ValueError("record must be a JSON object")
                    result = session_logger.append(source_mode, event_type, record)
                else:
                    result = session_logger.stop()
                self._send_json(200, result)
            except LoggingError as error:
                self._send_json(409, {"error": str(error)})
            except (ValueError, UnicodeDecodeError, json.JSONDecodeError) as error:
                self._send_json(400, {"error": str(error)})
            except OSError as error:
                self._send_json(500, {"error": f"logging I/O failed: {error}"})

        def _import_foxdb_profiles(self) -> None:
            try:
                body = self._read_json_body(MAX_PROFILE_UPLOAD_BYTES)
                files = body.get("files")
                if not isinstance(files, list) or not files:
                    raise ValueError("files must be a non-empty array")
                uploads = []
                upload_size = 0
                for item in files:
                    if not isinstance(item, dict):
                        raise ValueError("each uploaded file must be an object")
                    name = item.get("name")
                    content = item.get("content")
                    if not isinstance(name, str) or not isinstance(content, str):
                        raise ValueError("each file needs a name and text content")
                    upload_size += len(name.encode("utf-8")) + len(
                        content.encode("utf-8")
                    )
                    if upload_size > MAX_PROFILE_UPLOAD_BYTES:
                        raise ValueError("uploaded profile files exceed the size limit")
                    uploads.append((name, content))

                profiles = load_profiles_from_uploads(uploads)
                profile_state["profiles"] = profiles
                self._send_json(
                    200,
                    {
                        "profiles": [
                            {
                                "name": profile["name"],
                                "field_count": len(profile["fields"]),
                            }
                            for profile in profiles
                        ]
                    },
                )
            except (ValueError, UnicodeDecodeError, json.JSONDecodeError) as error:
                self._send_json(400, {"error": str(error)})

        def _read_json_body(
            self, max_bytes: int = MAX_LOG_REQUEST_BYTES
        ) -> dict[str, Any]:
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError as error:
                raise ValueError("invalid Content-Length") from error
            if length <= 0 or length > max_bytes:
                raise ValueError(
                    f"request body must be between 1 and {max_bytes} bytes"
                )
            try:
                body = json.loads(self.rfile.read(length))
            except json.JSONDecodeError as error:
                raise ValueError(f"invalid JSON body: {error}") from error
            if not isinstance(body, dict):
                raise ValueError("request body must be a JSON object")
            return body

        def _send_json(self, status_code: int, data: dict[str, Any]) -> None:
            body = json.dumps(data, ensure_ascii=True).encode("utf-8")
            self._send_bytes(
                status_code, "application/json; charset=utf-8", body, "no-store"
            )

        def do_HEAD(self) -> None:
            self._serve_request()

        def _serve_request(self) -> None:
            path = urlsplit(self.path).path
            camera_paths = {
                "/api/hil/v1/camera/image": camera_image_path,
                "/api/hil/v1/camera/image/transmitting": camera_image_path,
                "/api/hil/v1/camera/image/test": camera_test_image_path,
            }
            if path in camera_paths:
                try:
                    image = fetch_remote_camera_image(
                        ssh_host, ssh_user, ssh_timeout, camera_paths[path]
                    )
                except RemoteCameraImageError as error:
                    self._send_json(
                        error.status_code,
                        {"error": str(error)},
                    )
                except ValueError as error:
                    self._send_json(500, {"error": str(error)})
                else:
                    self._send_bytes(200, "image/jpeg", image, "no-store")
                return
            if path == "/api/hil/v1/ssh/snapshot":
                report = build_ssh_report(
                    ssh_host,
                    ssh_user,
                    ssh_timeout,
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
            if rf_source == "foxdb":
                self._serve_foxdb_stream()
                return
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

        def _serve_foxdb_stream(self) -> None:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache, no-transform")
            self.send_header("Connection", "close")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(b"retry: 5000\n\n")
            self.wfile.flush()
            reader = FoxDBReader(foxdb_dir, profile_state["profiles"])
            try:
                self._write_sse(
                    "status",
                    {
                        "status": "connected",
                        "receiver": "FoxTelem FOXDB",
                        "directory": str(foxdb_dir),
                        "read_only": True,
                    },
                )
                while True:
                    rows = reader.read_new()
                    if reader.errors:
                        self._write_sse(
                            "status",
                            {
                                "status": "connected",
                                "receiver": "FoxTelem FOXDB",
                                "directory": str(foxdb_dir),
                                "read_only": True,
                                "row_errors": reader.errors[:5],
                                "malformed_row_count": len(reader.errors),
                            },
                        )
                    for row in rows:
                        self._write_sse("packet", row)
                    self.wfile.write(b": keepalive\n\n")
                    self.wfile.flush()
                    time.sleep(1)
            except (OSError, UnicodeDecodeError) as error:
                try:
                    self._write_sse(
                        "status",
                        {
                            "status": "unavailable",
                            "receiver": "FoxTelem FOXDB",
                            "directory": str(foxdb_dir),
                            "error": str(error),
                        },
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
        "--camera-image-path",
        default=DEFAULT_CAMERA_IMAGE_PATH,
        help="JPEG encoded for CubeSatSim SSDV transmission (default: %(default)s)",
    )
    parser.add_argument(
        "--camera-test-image-path",
        default=DEFAULT_CAMERA_TEST_IMAGE_PATH,
        help="test JPEG path on the Pi (default: %(default)s)",
    )
    parser.add_argument(
        "--telemetry-log",
        default=DEFAULT_TELEMETRY_LOG,
        help="runtime telemetry log path on the Pi",
    )
    parser.add_argument("--kiss-host", default="127.0.0.1")
    parser.add_argument("--kiss-port", type=int, default=DEFAULT_KISS_PORT)
    parser.add_argument(
        "--rf-source",
        choices=("kiss", "foxdb"),
        default="kiss",
        help="read-only RF telemetry backend",
    )
    parser.add_argument(
        "--foxdb-dir",
        type=Path,
        default=DEFAULT_FOXDB_DIR,
        help=f"FoxTelem FOXDB directory (default: {DEFAULT_FOXDB_DIR})",
    )
    parser.add_argument(
        "--foxdb-profile",
        type=Path,
        action="append",
        default=None,
        help=(
            "FoxTelem telemetry profile CSV; repeat for additional layouts. "
            "The sibling CubeSatSim_conversion_curves.csv is loaded when present."
        ),
    )
    parser.add_argument(
        "--log-dir",
        type=Path,
        default=DEFAULT_LOG_DIR,
        help=f"directory for dashboard CSV logs (default: {DEFAULT_LOG_DIR})",
    )
    parser.add_argument("--dashboard-dir", type=Path, default=DEFAULT_DASHBOARD)
    args = parser.parse_args()

    if not args.dashboard_dir.is_dir():
        parser.error(f"dashboard directory does not exist: {args.dashboard_dir}")
    if not PurePosixPath(args.camera_image_path).is_absolute():
        parser.error("--camera-image-path must be an absolute Pi path")
    if not PurePosixPath(args.camera_test_image_path).is_absolute():
        parser.error("--camera-test-image-path must be an absolute Pi path")
    if args.rf_source == "foxdb" and not args.foxdb_dir.is_dir():
        parser.error(f"FoxTelem FOXDB directory does not exist: {args.foxdb_dir}")
    foxdb_profiles = None
    if args.rf_source == "foxdb":
        try:
            foxdb_profiles = load_profiles(args.foxdb_profile)
        except FoxDBError as error:
            parser.error(str(error))
    handler = make_handler(
        args.dashboard_dir,
        args.pi_host,
        args.pi_user,
        args.ssh_timeout,
        args.telemetry_log,
        args.kiss_host,
        args.kiss_port,
        args.rf_source,
        args.foxdb_dir,
        args.log_dir,
        foxdb_profiles,
        args.camera_image_path,
        args.camera_test_image_path,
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
