import unittest

from hil.inventory import parse_raw_power_adapter
from hil.probe import CommandResult


class RawPowerAdapterTests(unittest.TestCase):
    def test_exact_zero_values_are_reported_as_readings(self):
        output = " ".join(["0.000", "0.000"] * 8) + "\n"
        result = CommandResult("ina219.py", 0, output, "")

        report = parse_raw_power_adapter(result, {1: ["0x40"], 3: []})

        self.assertEqual(report["status"], "ok")
        self.assertEqual(len(report["readings"]), 8)
        self.assertEqual(report["readings"][0]["bus_voltage_v"], 0.0)
        self.assertEqual(report["readings"][0]["current_ma"], 0.0)
        self.assertEqual(report["readings"][0]["channel"], "+X")
        self.assertTrue(report["readings"][0]["i2c_address_responded"])
        self.assertEqual(report["readings"][2]["channel"], "+Z")
        self.assertFalse(report["readings"][2]["i2c_address_responded"])
        self.assertEqual(
            report["readings"][0]["raw"],
            {"bus_voltage_v": "0.000", "current_ma": "0.000"},
        )

    def test_reader_error_is_separate_from_zero_measurements(self):
        output = " ".join(["0.000", "0.000"] * 8)
        output += "\nPython Error Recovered!\n"
        result = CommandResult("ina219.py", 0, output, "")

        report = parse_raw_power_adapter(result, {})

        self.assertEqual(report["status"], "partial")
        self.assertEqual(report["readings"][0]["current_ma"], 0.0)
        self.assertEqual(report["reason"], "read_failed")

    def test_nonzero_exit_with_sample_is_partial(self):
        output = " ".join(["1.234", "5.678"] * 8) + "\n"
        result = CommandResult("ina219.py", 124, output, "")

        report = parse_raw_power_adapter(result, {})

        self.assertEqual(report["status"], "partial")
        self.assertEqual(report["reason"], "read_failed")


if __name__ == "__main__":
    unittest.main()
