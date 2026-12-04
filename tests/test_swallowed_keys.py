'Headless regression tests for the swallowed-key benchmark; no SendInput calls.'
import os
import unittest

from eval.swallowed_keys import QUEUE_PANIC, run, run_case


class TestSwallowed(unittest.TestCase):
    def test_immediately(self):
        cases = run("immediate", 20, 23, "de")
        self.assertFalse([c["sentence"] for c in cases if c["violation"]])
        self.assertTrue(any(c["corrections"] for c in cases))

    def test_delayed(self):
        cases = run("delayed", 20, 23, "de")
        self.assertFalse([c["sentence"] for c in cases if c["violation"]])
        self.assertTrue(any(c["blocks"] for c in cases))

    def test_blind(self):
        cases = run("blind", 20, 23, "de")
        self.assertFalse([c["sentence"] for c in cases if c["violation"]])
        self.assertTrue(any(c["corrections"] for c in cases))

    @unittest.expectedFailure  # Known external-edit mismatch (23 September 2026): "er bist" -> "erist"
    def test_mismatch(self):
        case = run_case("er bist", "er ist", "minimal", "mismatch", 718375184)
        self.assertEqual(case["field"].strip(), "er ist")

    def test_backlog(self):
        cases = run("backlog", 20, 23, "de")
        self.assertFalse([c["sentence"] for c in cases if c["violation"]])
        self.assertGreater(max(c["queue_max"] for c in cases), QUEUE_PANIC)

    def test_tsf_packet_and_following_keys(self):
        for sentence, intended, seed, language in (
            ("ich glaube dass wir gehen.", "ich glaube, dass wir gehen.",
             358847448, "de"),
            ("i'm ready now.", "I'm ready now.", 1537941228, "en"),
        ):
            with self.subTest(language=language):
                if language == "en" and os.environ.get("GITHUB_ACTIONS") == "true":
                    # The apostrophe is resolved through the system keyboard
                    # layout (ToUnicodeEx); the runner's US layout differs from
                    # the German desktop layout this case was recorded on.
                    self.skipTest("depends on the desktop keyboard layout")
                old = run_case(sentence, intended, "tsf", "tsf", seed,
                               language=language, tsf_old=True)
                new = run_case(sentence, intended, "tsf", "tsf", seed,
                               language=language)
                self.assertTrue(old["violation"])
                self.assertTrue(old["tsf_dropped"])
                self.assertFalse(new["violation"])
                self.assertFalse(new["tsf_dropped"])


if __name__ == "__main__":
    unittest.main()
