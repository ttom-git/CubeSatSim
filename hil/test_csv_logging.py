import csv
import json
import tempfile
import unittest
from pathlib import Path

from hil.csv_logging import CSVSessionLogger, LoggingError


class CSVSessionLoggerTests(unittest.TestCase):
    def test_writes_every_nested_value_with_raw_json_and_grouped_event_id(self):
        with tempfile.TemporaryDirectory() as directory:
            logger = CSVSessionLogger(directory)
            started = logger.start("rf", "rf-foxdb")
            after_append = logger.append(
                "rf",
                "rf_record",
                {
                    "uptime": "123",
                    "fields": [
                        {"field": "BATT_V", "raw_value": "4012"},
                        {"field": "TEMP", "raw_value": "0"},
                    ],
                    "empty": [],
                    "missing": None,
                },
            )
            logger.stop()

            with Path(started["path"]).open(newline="", encoding="utf-8") as source:
                rows = list(csv.DictReader(source))

        self.assertEqual(after_append["events"], 1)
        self.assertEqual(after_append["rows"], 7)
        self.assertEqual(len(rows), 7)
        self.assertEqual({row["event_id"] for row in rows}, {"1"})
        values = {row["field_path"]: json.loads(row["value_json"]) for row in rows}
        self.assertEqual(values["uptime"], "123")
        self.assertEqual(values["fields[0].raw_value"], "4012")
        self.assertEqual(values["fields[1].raw_value"], "0")
        self.assertEqual(values["empty"], [])
        self.assertIsNone(values["missing"])
        self.assertTrue(all(row["source_backend"] == "rf-foxdb" for row in rows))

    def test_rejects_demo_duplicate_and_wrong_source_logging(self):
        with tempfile.TemporaryDirectory() as directory:
            logger = CSVSessionLogger(directory)
            with self.assertRaises(LoggingError):
                logger.start("demo", "demo")
            logger.start("ssh", "ssh")
            with self.assertRaises(LoggingError):
                logger.start("ssh", "ssh")
            with self.assertRaises(LoggingError):
                logger.append("rf", "rf_record", {"field": "value"})
            logger.stop()

    def test_rejects_non_json_values_without_writing_them(self):
        with tempfile.TemporaryDirectory() as directory:
            logger = CSVSessionLogger(directory)
            logger.start("ssh", "ssh")
            with self.assertRaises(LoggingError):
                logger.append("ssh", "ssh_snapshot", {"value": float("nan")})
            self.assertEqual(logger.status()["events"], 0)
            logger.stop()


if __name__ == "__main__":
    unittest.main()
