import csv
import json
import tempfile
import threading
import time
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from socketserver import StreamRequestHandler, ThreadingTCPServer
from unittest.mock import Mock, patch
from urllib.request import Request, urlopen

from hil.probe import CommandResult
from hil.server import (
    KISSStreamDecoder,
    RemoteCameraImageError,
    build_ssh_report,
    decode_ax25_frame,
    fetch_remote_camera_image,
    kiss_packet_event,
    make_handler,
    parse_cubesatsim_aprs_telemetry,
    remote_commands,
)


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

    def test_decodes_battery_and_flags_but_preserves_sensor_tokens(self):
        information = (
            b"=4912.34N/12345.67W\\S hi hi BAT 4.12 -25.0 C S "
            b"OK BME280 21.5 FUTURE_SENSOR 7.2"
        )
        ax25 = (
            ax25_address("APRS", 0, False)
            + ax25_address("N0CALL", 1, True)
            + bytes([0x03, 0xF0])
            + information
        )

        packet = kiss_packet_event(bytes([0x00]) + ax25, now=1000)

        self.assertEqual(packet["telemetry"]["status"], "decoded")
        self.assertEqual(packet["telemetry"]["battery_voltage_v"], 4.12)
        self.assertEqual(packet["telemetry"]["battery_current_ma"], -25.0)
        self.assertEqual(packet["telemetry"]["flags"], ["C", "S"])
        self.assertEqual(
            packet["telemetry"]["payload_tokens"],
            ["OK", "BME280", "21.5", "FUTURE_SENSOR", "7.2"],
        )

    def test_telemetry_decoder_reports_missing_or_invalid_battery_data(self):
        self.assertEqual(
            parse_cubesatsim_aprs_telemetry("APRS packet"),
            {"status": "not_found"},
        )
        self.assertEqual(
            parse_cubesatsim_aprs_telemetry("BAT NaN 12"),
            {
                "status": "invalid_battery_values",
                "battery_voltage_raw": "NaN",
                "battery_current_raw": "12",
            },
        )

    def test_rf_endpoint_streams_kiss_packets_as_server_sent_events(self):
        ax25 = (
            ax25_address("APRS", 0, False)
            + ax25_address("N0CALL", 1, True)
            + bytes([0x03, 0xF0])
            + b"=4912.34N/12345.67W\\S hi hi BAT 4.12 25.0 C S OK BME280 21.5"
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
        self.assertIn('"battery_voltage_v": 4.12', stream)
        self.assertIn('"payload_tokens": ["OK", "BME280", "21.5"]', stream)


def ssh_results(commands, now):
    values = {
        "identity": (0, "cubesatsim", ""),
        "i2c_devices": (0, "/dev/i2c-1\n/dev/i2c-3", ""),
        "i2c_clients": (0, "1-0040\n3-0044", ""),
        "serial_devices": (0, "/dev/ttyAMA0", ""),
        "services": (0, "cubesatsim.service loaded active running", ""),
        "config_exists": (0, "", ""),
        "i2cdetect_exists": (0, "", ""),
        "payload_log": (0, "time BAT 4.1 12 _START_FLAG_data_END_FLAG_", ""),
        "payload_log_mtime": (0, str(now), ""),
    }
    return {
        name: CommandResult(commands[name], *values[name])
        for name in commands
    }


class SSHCollectorTests(unittest.TestCase):
    def test_collects_inventory_over_ssh_without_probing_buses_or_uart(self):
        now = time.time()
        commands = remote_commands("/home/pi/CubeSatSim/telem.txt")
        with patch(
            "hil.server.run_remote_batch",
            return_value=(0, ssh_results(commands, now), ""),
        ) as run_batch:
            report = build_ssh_report("10.0.0.2", "pi", 8, now=now)

        self.assertEqual(report["transport"], "ssh")
        self.assertTrue(report["ssh_ok"])
        self.assertEqual(report["adapters"]["power"]["status"], "not_collected")
        self.assertEqual(report["components"]["i2c"]["buses"][1]["addresses"], ["0x44"])
        self.assertEqual(report["adapters"]["payload"]["status"], "observed")
        args = run_batch.call_args
        self.assertEqual(args.args[0], "pi@10.0.0.2")
        self.assertIn("BatchMode=yes", args.kwargs["ssh_options"])
        remote_command_text = "\n".join(commands.values())
        self.assertNotIn("i2cdetect -r", remote_command_text)
        self.assertNotIn("config -p", remote_command_text)
        self.assertNotIn("ina219.py", remote_command_text)
        self.assertNotIn("runtime-power", remote_command_text)

    def test_ssh_failure_does_not_appear_as_an_empty_hardware_inventory(self):
        commands = remote_commands("/home/pi/CubeSatSim/telem.txt")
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
        self.assertEqual(report["adapters"]["power"]["status"], "not_collected")

    def test_fetches_decoded_jpeg_over_noninteractive_ssh(self):
        image = b"\xff\xd8\xfftest-jpeg"
        with patch(
            "hil.server.subprocess.run",
            return_value=Mock(returncode=0, stdout=image, stderr=b""),
        ) as run:
            result = fetch_remote_camera_image(
                "10.0.0.2", "pi", 8, "/tmp/image file.jpeg"
            )

        self.assertEqual(result, image)
        command = run.call_args.args[0]
        self.assertEqual(command[0], "ssh")
        self.assertIn("BatchMode=yes", command)
        self.assertEqual(command[-2], "pi@10.0.0.2")
        self.assertIn("'/tmp/image file.jpeg'", command[-1])

    def test_camera_image_fetch_reports_missing_or_invalid_files(self):
        with self.assertRaises(ValueError):
            fetch_remote_camera_image("10.0.0.2", "pi", 8, "relative/image.jpeg")

        with patch(
            "hil.server.subprocess.run",
            return_value=Mock(returncode=66, stdout=b"", stderr=b""),
        ):
            with self.assertRaises(RemoteCameraImageError) as missing:
                fetch_remote_camera_image(
                    "10.0.0.2",
                    "pi",
                    8,
                    "/home/pi/fctelem/public_html/image_file.jpeg",
                )
        self.assertEqual(missing.exception.status_code, 404)

        with patch(
            "hil.server.subprocess.run",
            return_value=Mock(returncode=0, stdout=b"not a jpeg", stderr=b""),
        ):
            with self.assertRaises(RemoteCameraImageError) as invalid:
                fetch_remote_camera_image(
                    "10.0.0.2",
                    "pi",
                    8,
                    "/home/pi/fctelem/public_html/image_file.jpeg",
                )
        self.assertEqual(invalid.exception.status_code, 502)

        with patch(
            "hil.server.subprocess.run",
            return_value=Mock(returncode=75, stdout=b"", stderr=b""),
        ):
            with self.assertRaises(RemoteCameraImageError) as oversized:
                fetch_remote_camera_image(
                    "10.0.0.2",
                    "pi",
                    8,
                    "/home/pi/fctelem/public_html/image_file.jpeg",
                )
        self.assertEqual(oversized.exception.status_code, 413)


class DashboardApiTests(unittest.TestCase):
    def test_logging_api_writes_ssh_snapshots_to_field_oriented_csv(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            dashboard = root / "dashboard"
            dashboard.mkdir()
            log_dir = root / "logs"
            handler = make_handler(
                dashboard,
                "unused",
                "pi",
                1,
                "/unused",
                "127.0.0.1",
                8203,
                log_dir=log_dir,
            )
            server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
            thread = threading.Thread(target=server.serve_forever)
            try:
                thread.start()
                base_url = f"http://127.0.0.1:{server.server_port}"

                def post(path, payload):
                    request = Request(
                        f"{base_url}/api/hil/v1/log/{path}",
                        data=json.dumps(payload).encode("utf-8"),
                        headers={"Content-Type": "application/json"},
                        method="POST",
                    )
                    with urlopen(request) as response:
                        return json.load(response)

                started = post("start", {"source_mode": "ssh"})
                appended = post(
                    "append",
                    {
                        "source_mode": "ssh",
                        "event_type": "ssh_snapshot",
                        "record": {
                            "ssh_ok": True,
                            "components": {"i2c": {"buses": []}},
                        },
                    },
                )
                stopped = post("stop", {})
                with urlopen(f"{base_url}/api/hil/v1/log/status") as response:
                    final_status = json.load(response)

                with Path(started["path"]).open(
                    newline="", encoding="utf-8"
                ) as source:
                    rows = list(csv.DictReader(source))
            finally:
                server.shutdown()
                thread.join()
                server.server_close()

        self.assertEqual(appended["events"], 1)
        self.assertEqual(stopped["active"], False)
        self.assertEqual(final_status["active"], False)
        self.assertEqual(
            {(row["field_path"], row["value_json"]) for row in rows},
            {
                ("ssh_ok", "true"),
                ("components.i2c.buses", "[]"),
            },
        )

    def test_cancelled_http_response_does_not_raise_broken_pipe(self):
        with tempfile.TemporaryDirectory() as directory:
            handler_type = make_handler(
                Path(directory), "unused", "pi", 1, "/unused",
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
                "/home/pi/CubeSatSim/telem.txt",
                "127.0.0.1",
                8203,
            )
            server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
            thread = threading.Thread(target=server.serve_forever)
            commands = remote_commands("/home/pi/CubeSatSim/telem.txt")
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
        self.assertEqual(response_report["adapters"]["power"]["status"], "not_collected")
        self.assertEqual(page, "dashboard")

    def test_camera_image_endpoint_serves_test_and_transmitting_jpegs(self):
        image = b"\xff\xd8\xfftransmitting-jpeg"
        test_image = b"\xff\xd8\xfftest-jpeg"
        with tempfile.TemporaryDirectory() as directory:
            handler = make_handler(
                Path(directory),
                "10.0.0.2",
                "pi",
                8,
                "/unused",
                "127.0.0.1",
                8203,
                camera_image_path="/remote/transmitting.jpeg",
                camera_test_image_path="/tmp/test.jpeg",
            )
            server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
            thread = threading.Thread(target=server.serve_forever)
            try:
                thread.start()
                with patch(
                    "hil.server.fetch_remote_camera_image",
                    side_effect=[image, test_image],
                ) as fetch:
                    with urlopen(
                        f"http://127.0.0.1:{server.server_port}"
                        "/api/hil/v1/camera/image/transmitting"
                    ) as response:
                        body = response.read()
                        self.assertEqual(response.headers["Content-Type"], "image/jpeg")
                        self.assertEqual(response.headers["Cache-Control"], "no-store")
                    with urlopen(
                        f"http://127.0.0.1:{server.server_port}"
                        "/api/hil/v1/camera/image/test"
                    ) as response:
                        test_body = response.read()
                self.assertEqual(
                    fetch.call_args_list[0].args[-1], "/remote/transmitting.jpeg"
                )
                self.assertEqual(fetch.call_args_list[1].args[-1], "/tmp/test.jpeg")
            finally:
                server.shutdown()
                thread.join()
                server.server_close()

        self.assertEqual(body, image)
        self.assertEqual(test_body, test_image)


if __name__ == "__main__":
    unittest.main()
