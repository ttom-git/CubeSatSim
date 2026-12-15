import json
import shutil
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.request import urlopen

from hil.foxdb import FoxDBError, FoxDBReader, parse_foxdb_row
from hil.server import make_handler


FIXTURE = Path(__file__).parent / "fixtures" / "foxdb" / "CubeSatSim_12_345.log"


class FoxDBRowTests(unittest.TestCase):
    def test_known_layout_maps_names_but_keeps_saved_values_raw(self):
        row = parse_foxdb_row(FIXTURE.read_text(encoding="utf-8").strip())

        self.assertEqual(row["fox_id"], "50")
        self.assertEqual(row["layout_profile"], "CubeSatSim_rttelemetry.csv")
        self.assertEqual(row["value_format"], "raw_unconverted")
        self.assertEqual(row["fields"][2]["field"], "BATT_V")
        self.assertEqual(row["fields"][2]["raw_value"], "2")
        self.assertNotIn("voltage_v", row["fields"][2])

    def test_optional_mode_and_unknown_layout_are_preserved(self):
        values = [str(index) for index in range(62)]
        row = parse_foxdb_row(
            ",".join(["date", "50", "1", "99", "realTime", "BPSK", *values])
        )
        self.assertEqual(row["mode"], "BPSK")
        self.assertEqual(row["layout_profile"], "CubeSatSim_PSK_rttelemetry.csv")
        self.assertEqual(row["fields"][2]["raw_value"], "2")

        unknown = parse_foxdb_row("date,50,1,99,WOD,abc,42")
        self.assertIsNone(unknown["layout_profile"])
        self.assertEqual(unknown["fields"][1]["field"], "field_1")
        self.assertEqual(unknown["fields"][1]["raw_value"], "42")

    def test_rejects_rows_without_required_metadata(self):
        with self.assertRaises(FoxDBError):
            parse_foxdb_row("date,50,1")


class FoxDBReaderTests(unittest.TestCase):
    def test_tails_latest_record_and_reads_only_complete_appends(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            segment = root / "CubeSatSim_12_345.log"
            shutil.copyfile(FIXTURE, segment)
            reader = FoxDBReader(root)

            first = reader.read_new()
            self.assertEqual(len(first), 1)
            self.assertEqual(first[0]["uptime"], "345")
            self.assertEqual(reader.read_new(), [])

            appended = "2026-12-15 10:00:01,50,12,346,RT," + ",".join(
                str(index + 1) for index in range(48)
            )
            next_row = "2026-12-15 10:00:02,50,12,347,RT," + ",".join(
                str(index + 2) for index in range(48)
            )
            with segment.open("a", encoding="utf-8") as output:
                output.write(appended + "\n")
                output.write(next_row[:20])
            self.assertEqual(len(reader.read_new()), 1)
            self.assertEqual(reader.read_new(), [])

            with segment.open("a", encoding="utf-8") as output:
                output.write(next_row[20:] + "\n")
            completed = reader.read_new()
            self.assertEqual(len(completed), 1)
            self.assertEqual(completed[0]["fields"][-1]["raw_value"], "49")

    def test_reads_a_new_segment_without_replaying_old_segments(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            shutil.copyfile(FIXTURE, root / "CubeSatSim_12_345.log")
            reader = FoxDBReader(root)
            self.assertEqual(len(reader.read_new()), 1)

            new_segment = root / "CubeSatSim_12_346.log"
            new_segment.write_text(
                FIXTURE.read_text(encoding="utf-8").replace(",345,RT,", ",346,RT,"),
                encoding="utf-8",
            )
            rows = reader.read_new()
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["uptime"], "346")

    def test_bad_rows_do_not_prevent_later_valid_rows(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            segment = root / "CubeSatSim_12_345.log"
            shutil.copyfile(FIXTURE, segment)
            reader = FoxDBReader(root)
            reader.read_new()
            with segment.open("a", encoding="utf-8") as output:
                output.write("bad,row\n")
                output.write(
                    "2026-12-15 10:00:01,50,12,346,RT,"
                    + ",".join(str(index) for index in range(48))
                    + "\n"
                )

            rows = reader.read_new()
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["uptime"], "346")
            self.assertEqual(len(reader.errors), 1)


class FoxDBEndpointTests(unittest.TestCase):
    def test_rf_stream_emits_read_only_foxdb_records(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            dashboard = root / "dashboard"
            dashboard.mkdir()
            foxdb = root / "FOXDB"
            foxdb.mkdir()
            shutil.copyfile(FIXTURE, foxdb / FIXTURE.name)
            handler = make_handler(
                dashboard,
                "unused",
                "pi",
                1,
                "/unused",
                "127.0.0.1",
                8203,
                "foxdb",
                foxdb,
            )
            server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
            thread = threading.Thread(target=server.serve_forever)
            try:
                thread.start()
                with urlopen(
                    f"http://127.0.0.1:{server.server_port}/api/hil/v1/rf/stream",
                    timeout=5,
                ) as response:
                    while response.readline().decode("utf-8").rstrip() != "event: packet":
                        pass
                    event_data = response.readline().decode("utf-8").strip()[6:]
            finally:
                server.shutdown()
                thread.join()
                server.server_close()

        record = json.loads(event_data)
        self.assertEqual(record["transport"], "foxtelem-foxdb")
        self.assertEqual(record["value_format"], "raw_unconverted")
        self.assertEqual(record["fields"][2]["raw_value"], "2")


if __name__ == "__main__":
    unittest.main()
