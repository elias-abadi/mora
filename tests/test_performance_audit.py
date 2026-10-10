import unittest
from contextlib import redirect_stdout
from io import StringIO

from tools import performance_audit as audit


class TestPerformanceAudit(unittest.TestCase):
    def test_extracts_last_tagged_subprocess_result(self):
        out = 'noise\nAUDIT_RESULT {"value": 1}\nmore noise\n'
        self.assertEqual(audit._extract_result(out, audit.RESULT_PREFIX), {"value": 1})

    def test_evaluate_uses_documented_strict_budgets(self):
        report = {
            "engine": {"total_ms": 1_999.0, "working_set_mb": 499.0},
            "latency": {"p50_median_ms": 1.9, "p99_median_ms": 10.0},
            "ui": {"settings_median_ms": 149.0, "calc_median_ms": 99.0,
                   "activity_1000_frames_ms": 19.0},
            "live_app": {"working_set_mb": 599.0},
        }
        checks = {item["name"]: item for item in audit.evaluate(report)}
        self.assertTrue(checks["warm_start"]["passed"])
        self.assertTrue(checks["decoder_p50"]["passed"])
        self.assertFalse(checks["decoder_p99"]["passed"])
        self.assertTrue(checks["live_working_set"]["passed"])

    def test_missing_optional_ui_and_live_app_are_not_failures(self):
        report = {
            "engine": {"languages": ["de", "en"], "total_ms": 100.0,
                       "working_set_mb": 100.0},
            "latency": {"runs": 1, "p50_median_ms": 1.0, "p99_median_ms": 5.0,
                        "between_run_stdev_ms": None},
            "ui": None,
            "live_app": None,
        }
        checks = audit.evaluate(report)
        self.assertEqual({item["name"] for item in checks}, {
            "warm_start", "core_working_set", "decoder_p50", "decoder_p99",
        })
        self.assertTrue(all(item["passed"] for item in checks))
        report["checks"] = checks
        report["passed"] = True
        output = StringIO()
        with redirect_stdout(output):
            audit.print_report(report)
        self.assertIn("Overall: PASS", output.getvalue())
        self.assertNotIn("UI:", output.getvalue())

if __name__ == "__main__":
    unittest.main()
