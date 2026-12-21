import json
import shutil
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.request import Request, urlopen

from hil.foxdb import (
    FoxDBError,
    FoxDBReader,
    load_profiles,
    load_profiles_from_uploads,
    parse_foxdb_row,
)
from hil.server import make_handler


FIXTURE = Path(__file__).parent / "fixtures" / "foxdb" / "CubeSatSim_12_345.log"
PROFILE_46 = (
    Path(__file__).parent.parent
    / "spacecraft"
    / "FoxTelem_1.09m"
    / "CubeSatSim_rttelemetry.csv"
)
PROFILE_46_MIN = PROFILE_46.with_name("CubeSatSim_mintelemetry.csv")
PROFILE_46_MAX = PROFILE_46.with_name("CubeSatSim_maxtelemetry.csv")


class FoxDBRowTests(unittest.TestCase):
    def test_known_layout_maps_names_but_keeps_saved_values_raw(self):
        row = parse_foxdb_row(FIXTURE.read_text(encoding="utf-8").strip())

        self.assertEqual(row["fox_id"], "50")
        self.assertEqual(row["layout_profile"], "CubeSatSim_rttelemetry.csv")
        self.assertEqual(row["value_format"], "raw_with_profile_conversions")
        self.assertEqual(row["fields"][2]["field"], "BATT_V")
        self.assertEqual(row["fields"][2]["raw_value"], "2")
        self.assertEqual(row["fields"][2]["converted_value"], "0.02")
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

    def test_imported_profile_maps_numeric_rt_type_and_converts_without_losing_raw(self):
        values = [str(index) for index in range(46)]
        values[2] = "89"
        row = parse_foxdb_row(
            ",".join(["date", "7", "62", "1653", "1", *values]),
            load_profiles([PROFILE_46]),
        )

        self.assertEqual(row["layout_profile"], "CubeSatSim_rttelemetry.csv")
        self.assertEqual(row["fields"][2]["field"], "BATT_V")
        self.assertEqual(row["fields"][2]["unit"], "V")
        self.assertEqual(row["fields"][2]["raw_value"], "89")
        self.assertEqual(row["fields"][2]["converted_value"], "0.89")

    def test_numeric_type_two_and_three_map_to_max_and_min_profiles(self):
        profiles = load_profiles([PROFILE_46, PROFILE_46_MIN, PROFILE_46_MAX])
        values = [str(index) for index in range(46)]
        values[2] = "90"
        maximum = parse_foxdb_row(
            ",".join(["20261221114618", "7", "75", "97", "2", *values]),
            profiles,
        )
        values[2] = "89"
        minimum = parse_foxdb_row(
            ",".join(["20261221114736", "7", "75", "175", "3", *values]),
            profiles,
        )

        self.assertEqual(maximum["telemetry_type"], "2")
        self.assertEqual(maximum["telemetry_type_name"], "MAX")
        self.assertEqual(maximum["layout_profile"], PROFILE_46_MAX.name)
        self.assertEqual(maximum["fields"][2]["field"], "BATT_V")
        self.assertEqual(maximum["fields"][2]["raw_value"], "90")
        self.assertEqual(maximum["fields"][2]["converted_value"], "0.90")
        self.assertEqual(minimum["telemetry_type"], "3")
        self.assertEqual(minimum["telemetry_type_name"], "MIN")
        self.assertEqual(minimum["layout_profile"], PROFILE_46_MIN.name)
        self.assertEqual(minimum["fields"][2]["field"], "BATT_V")
        self.assertEqual(minimum["fields"][2]["raw_value"], "89")
        self.assertEqual(minimum["fields"][2]["converted_value"], "0.89")

    def test_bpsk_type_two_is_not_mislabeled_as_fsk_max_telemetry(self):
        profiles = load_profiles([PROFILE_46, PROFILE_46_MIN, PROFILE_46_MAX])
        values = ["BPSK", *[str(index) for index in range(46)]]
        row = parse_foxdb_row(
            ",".join(["date", "7", "75", "97", "2", *values]), profiles
        )

        self.assertIsNone(row["layout_profile"])
        self.assertIsNone(row["telemetry_type_name"])
        self.assertEqual(row["fields"][0]["raw_value"], "BPSK")

    def test_browser_upload_loads_profile_with_optional_conversion_curves(self):
        curves_path = PROFILE_46.with_name("CubeSatSim_conversion_curves.csv")
        profiles = load_profiles_from_uploads(
            [
                (PROFILE_46.name, PROFILE_46.read_text(encoding="utf-8")),
                (curves_path.name, curves_path.read_text(encoding="utf-8")),
            ]
        )
        values = [str(index) for index in range(46)]
        values[2] = "89"
        row = parse_foxdb_row(
            ",".join(["date", "7", "62", "1653", "1", *values]), profiles
        )

        self.assertEqual(row["layout_profile"], PROFILE_46.name)
        self.assertEqual(row["fields"][2]["raw_value"], "89")
        self.assertEqual(row["fields"][2]["converted_value"], "0.89")

    def test_browser_upload_rejects_duplicate_layouts_and_path_names(self):
        content = PROFILE_46.read_text(encoding="utf-8")
        with self.assertRaises(FoxDBError):
            load_profiles_from_uploads(
                [("first.csv", content), ("second.csv", content)]
            )
        with self.assertRaises(FoxDBError):
            load_profiles_from_uploads([("../profile.csv", content)])

    def test_rejects_rows_without_required_metadata(self):
        with self.assertRaises(FoxDBError):
            parse_foxdb_row("date,50,1")


class FoxDBReaderTests(unittest.TestCase):
    def test_initial_record_uses_latest_report_date_across_segments(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            values = ",".join(str(index) for index in range(46))
            older = "20261106165253,7,30,102,2," + values + "\n"
            newer = "20261217172251,7,62,1708,1," + values + "\n"
            (root / "FOX7maxtelemetry_28_102.log").write_text(
                older, encoding="utf-8"
            )
            (root / "FOX7rttelemetry_28_35.log").write_text(
                newer, encoding="utf-8"
            )
            reader = FoxDBReader(root, load_profiles([PROFILE_46]))

            rows = reader.read_new()

            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["report_date"], "20261217172251")
            self.assertEqual(rows[0]["telemetry_type"], "1")
            self.assertEqual(rows[0]["layout_profile"], "CubeSatSim_rttelemetry.csv")
            self.assertEqual(reader.read_new(), [])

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
    def test_profile_upload_replaces_profiles_for_new_rf_stream(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            dashboard = root / "dashboard"
            dashboard.mkdir()
            foxdb = root / "FOXDB"
            foxdb.mkdir()
            values = [str(index) for index in range(46)]
            values[2] = "89"
            (foxdb / "FOX7rttelemetry_28_35.log").write_text(
                "20261217172251,7,62,1708,1," + ",".join(values) + "\n",
                encoding="utf-8",
            )
            curves_path = PROFILE_46.with_name("CubeSatSim_conversion_curves.csv")
            uploads = [
                {
                    "name": PROFILE_46.name,
                    "content": PROFILE_46.read_text(encoding="utf-8"),
                },
                {
                    "name": curves_path.name,
                    "content": curves_path.read_text(encoding="utf-8"),
                },
            ]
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
                base_url = f"http://127.0.0.1:{server.server_port}"
                request = Request(
                    f"{base_url}/api/hil/v1/foxdb/profiles/import",
                    data=json.dumps({"files": uploads}).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urlopen(request, timeout=5) as response:
                    imported = json.load(response)
                with urlopen(
                    f"{base_url}/api/hil/v1/rf/stream", timeout=5
                ) as response:
                    while (
                        response.readline().decode("utf-8").rstrip()
                        != "event: packet"
                    ):
                        pass
                    event_data = response.readline().decode("utf-8").strip()[6:]
            finally:
                server.shutdown()
                thread.join()
                server.server_close()

        record = json.loads(event_data)
        self.assertEqual(imported["profiles"][0]["field_count"], 46)
        self.assertEqual(record["layout_profile"], PROFILE_46.name)
        self.assertEqual(record["fields"][2]["raw_value"], "89")
        self.assertEqual(record["fields"][2]["converted_value"], "0.89")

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
        self.assertEqual(
            record["value_format"], "raw_with_profile_conversions"
        )
        self.assertEqual(record["fields"][2]["raw_value"], "2")


if __name__ == "__main__":
    unittest.main()
