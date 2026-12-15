import json
import tempfile
import threading
import time
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from socketserver import StreamRequestHandler, ThreadingTCPServer
from unittest.mock import Mock, patch
from urllib.request import urlopen

from hil.probe import CommandResult
from hil.server import (
    KISSStreamDecoder,
    build_ssh_report,
    decode_ax25_frame,
    kiss_packet_event,
    make_handler,
    parse_runtime_power,
    remote_commands,
)


def runtime_snapshot(epoch=1000, readings=None):
    return {
        "schema": "cubesatsim.hil.runtime-power.v1",
        "captured_at_epoch": epoch,
        "source": "hardware",
        "failure_mode": -1,
        "readings": readings
        if readings is not None
        else [
            {
                "sample_index": index,
                "bus_voltage_v": index + 1,
                "current_ma": index + 10,
            }
            for index in range(8)
        ],
    }


def ax25_address(callsign, ssid, last):
    name = callsign.upper().ljust(6)[:6]
    return bytes(ord(char) << 1 for char in name) + bytes(
        [0x60 | (ssid << 1) | int(last)]
    )


def kiss_encode(ax25_frame):
    data = bytearray([0x00])
    for byte in ax25_frame:
        if byte == KISSStreamDecoder.FEND:
            data.extend((KISSStreamDecoder.FESC, KISSStreamDecoder.TFEND))
        elif byte == KISSStreamDecoder.FESC:
            data.extend((KISSStreamDecoder.FESC, KISSStreamDecoder.TFESC))
        else:
            data.append(byte)
    return bytes([KISSStreamDecoder.FEND]) + data + bytes(
        [KISSStreamDecoder.FEND]
    )


class RuntimePowerSnapshotTests(unittest.TestCase):
    def test_maps_runtime_sample_order_to_named_channels(self):
        report = parse_runtime_power(json.dumps(runtime_snapshot()), now=1010)

        snapshot = report["raw_snapshot"]
        self.assertEqual(report["status"], "ok")
        self.assertEqual(snapshot["source"], "hardware")
        self.assertEqual(snapshot["readings"][0]["channel"], "+X")
        self.assertEqual(snapshot["readings"][0]["bus_voltage_v"], 1)
        self.assertEqual(snapshot["readings"][2]["channel"], "+Z")
        self.assertEqual(snapshot["readings"][2]["bus_voltage_v"], 5)
        self.assertEqual(snapshot["readings"][2]["raw"]["current_ma"], "14.000")
        self.assertIsNone(snapshot["readings"][0]["i2c_address_responded"])

    def test_stale_and_null_values_are_not_reported_as_current_success(self):
        readings = runtime_snapshot()["readings"]
        readings[0]["current_ma"] = None
        report = parse_runtime_power(
            json.dumps(runtime_snapshot(epoch=1000, readings=readings)),
            now=1061,
        )

        self.assertEqual(report["status"], "stale")
        self.assertIsNone(report["raw_snapshot"]["readings"][0]["current_ma"])
        self.assertEqual(report["raw_snapshot"]["reason"], "stale_snapshot")

    def test_invalid_or_unsupported_snapshots_are_unavailable(self):
        invalid = parse_runtime_power("{", now=1000)
        unsupported = parse_runtime_power(
            json.dumps({"schema": "other"}), now=1000
        )

        self.assertEqual(invalid["status"], "unavailable")
        self.assertEqual(invalid["reason"], "invalid_snapshot")
        self.assertEqual(unsupported["reason"], "unsupported_snapshot")


class RFFrameTests(unittest.TestCase):
    def test_kiss_decoder_handles_split_frames_and_escaped_bytes(self):
        information = b"APRS:" + bytes(
            [KISSStreamDecoder.FEND, KISSStreamDecoder.FESC]
        )
        ax25 = (
            ax25_address("APRS", 0, False)
            + ax25_address("N0CALL", 1, True)
            + bytes([0x03, 0xF0])
            + information
        )
        encoded = kiss_encode(ax25)
        decoder = KISSStreamDecoder()

        self.assertEqual(decoder.feed(encoded[:7]), [])
        frames = decoder.feed(encoded[7:])
        self.assertEqual(len(frames), 1)
        self.assertEqual(frames[0][0], 0x00)
        self.assertEqual(frames[0][1:], ax25)

        packet = kiss_packet_event(frames[0], now=1000)
        self.assertEqual(packet["destination"], "APRS")
        self.assertEqual(packet["source"], "N0CALL-1")
        self.assertEqual(packet["information_hex"], information.hex())
        self.assertEqual(packet["transport"], "direwolf-kiss")

    def test_malformed_ax25_header_remains_available_as_raw_frame(self):
        packet = decode_ax25_frame(b"\x01\x02\x03")

        self.assertEqual(packet["decode_status"], "invalid_ax25_header")
        self.assertEqual(packet["frame_hex"], "010203")

    def test_rf_endpoint_streams_kiss_packets_as_server_sent_events(self):
        ax25 = (
            ax25_address("APRS", 0, False)
            + ax25_address("N0CALL", 1, True)
            + bytes([0x03, 0xF0])
            + b"APRS test"
        )
        encoded = kiss_encode(ax25)

        class KISSPacketHandler(StreamRequestHandler):
            def handle(self):
                self.wfile.write(encoded)
                self.wfile.flush()

        with tempfile.TemporaryDirectory() as directory:
            dashboard = Path(directory)
            (dashboard / "index.html").write_text("dashboard", encoding="utf-8")
            receiver = ThreadingTCPServer(
                ("127.0.0.1", 0), KISSPacketHandler
            )
            receiver_thread = threading.Thread(target=receiver.serve_forever)
            handler = make_handler(
                dashboard,
                "unused",
                "pi",
                1,
                "/unused",
                "/unused",
                "127.0.0.1",
                receiver.server_address[1],
            )
            http_server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
            http_thread = threading.Thread(target=http_server.serve_forever)
            try:
                receiver_thread.start()
                http_thread.start()
                url = (
                    f"http://127.0.0.1:{http_server.server_port}"
                    "/api/hil/v1/rf/stream"
                )
                with urlopen(url, timeout=5) as response:
                    stream = response.read().decode("utf-8")
            finally:
                http_server.shutdown()
                http_thread.join()
                http_server.server_close()
                receiver.shutdown()
                receiver_thread.join()
                receiver.server_close()

        self.assertIn("event: status", stream)
        self.assertIn("event: packet", stream)
        self.assertIn('"information_text": "APRS test"', stream)


def ssh_results(commands, now):
    snapshot = json.dumps(runtime_snapshot(epoch=now))
    values = {
        "identity": (0, "cubesatsim", ""),
        "i2c_devices": (0, "/dev/i2c-1\n/dev/i2c-3", ""),
        "i2c_clients": (0, "1-0040\n3-0044", ""),
        "serial_devices": (0, "/dev/ttyAMA0", ""),
        "services": (0, "cubesatsim.service loaded active running", ""),
        "config_exists": (0, "", ""),
        "i2cdetect_exists": (0, "", ""),
        "runtime_snapshot": (0, snapshot, ""),
        "payload_log": (0, "time BAT 4.1 12 _START_FLAG_data_END_FLAG_", ""),
        "payload_log_mtime": (0, str(now), ""),
    }
    return {
        name: CommandResult(commands[name], *values[name])
        for name in commands
    }


class SSHCollectorTests(unittest.TestCase):
    def test_collects_runtime_data_over_ssh_without_probing_buses_or_uart(self):
        now = time.time()
        commands = remote_commands(
            "/run/cubesatsim-hil.snapshot.json",
            "/home/pi/CubeSatSim/telem.txt",
        )
        with patch(
            "hil.server.run_remote_batch",
            return_value=(0, ssh_results(commands, now), ""),
        ) as run_batch:
            report = build_ssh_report("10.0.0.2", "pi", 8, now=now)

        self.assertEqual(report["transport"], "ssh")
        self.assertTrue(report["ssh_ok"])
        self.assertEqual(report["adapters"]["power"]["status"], "ok")
        self.assertEqual(report["components"]["i2c"]["buses"][1]["addresses"], ["0x44"])
        self.assertEqual(report["adapters"]["payload"]["status"], "observed")
        args = run_batch.call_args
        self.assertEqual(args.args[0], "pi@10.0.0.2")
        self.assertIn("BatchMode=yes", args.kwargs["ssh_options"])
        remote_command_text = "\n".join(commands.values())
        self.assertNotIn("i2cdetect -r", remote_command_text)
        self.assertNotIn("config -p", remote_command_text)
        self.assertNotIn("ina219.py", remote_command_text)

    def test_ssh_failure_does_not_appear_as_an_empty_hardware_inventory(self):
        commands = remote_commands(
            "/run/cubesatsim-hil.snapshot.json",
            "/home/pi/CubeSatSim/telem.txt",
        )
        failed = {
            name: CommandResult(command, 255, "", "SSH unavailable")
            for name, command in commands.items()
        }
        with patch(
            "hil.server.run_remote_batch",
            return_value=(255, failed, "SSH unavailable"),
        ):
            report = build_ssh_report("no-such-host", "pi", 1, now=1000)

        self.assertFalse(report["ssh_ok"])
        self.assertEqual(report["components"]["i2c"]["status"], "unavailable")
        self.assertEqual(report["components"]["i2c"]["buses"], [])
        self.assertEqual(report["adapters"]["power"]["reason"], "ssh_failed")


class DashboardApiTests(unittest.TestCase):
    def test_cancelled_http_response_does_not_raise_broken_pipe(self):
        with tempfile.TemporaryDirectory() as directory:
            handler_type = make_handler(
                Path(directory), "unused", "pi", 1, "/unused", "/unused",
                "127.0.0.1", 8203,
            )
        handler = object.__new__(handler_type)
        handler.command = "GET"
        handler.send_response = Mock()
        handler.send_header = Mock()
        handler.end_headers = Mock()
        handler.wfile = Mock()
        handler.wfile.write.side_effect = BrokenPipeError()

        handler._send_bytes(200, "application/json", b"{}", "no-store")

    def test_ssh_api_and_static_dashboard_share_the_pc_server(self):
        now = time.time()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            dashboard = root / "dashboard"
            dashboard.mkdir()
            (dashboard / "index.html").write_text("dashboard", encoding="utf-8")
            handler = make_handler(
                dashboard,
                "10.0.0.2",
                "pi",
                8,
                "/run/cubesatsim-hil.snapshot.json",
                "/home/pi/CubeSatSim/telem.txt",
                "127.0.0.1",
                8203,
            )
            server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
            thread = threading.Thread(target=server.serve_forever)
            commands = remote_commands(
                "/run/cubesatsim-hil.snapshot.json",
                "/home/pi/CubeSatSim/telem.txt",
            )
            try:
                thread.start()
                base_url = f"http://127.0.0.1:{server.server_port}"
                with patch(
                    "hil.server.run_remote_batch",
                    return_value=(0, ssh_results(commands, now), ""),
                ):
                    with urlopen(
                        f"{base_url}/api/hil/v1/ssh/snapshot"
                    ) as response:
                        response_report = json.load(response)
                with urlopen(f"{base_url}/HIL-testing/") as response:
                    page = response.read().decode("utf-8")
            finally:
                server.shutdown()
                thread.join()
                server.server_close()

        self.assertEqual(response_report["transport"], "ssh")
        self.assertEqual(response_report["adapters"]["power"]["status"], "ok")
        self.assertEqual(page, "dashboard")


if __name__ == "__main__":
    unittest.main()
