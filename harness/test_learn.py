import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

CLI = Path(__file__).resolve().with_name("run.py")


class LearnTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def run_cli(self, *args, code=0):
        p = subprocess.run([sys.executable, "-B", str(CLI), "--repo", str(self.root), "learn", *args],
                           capture_output=True, text=True)
        self.assertEqual(p.returncode, code, p.stdout + p.stderr)
        return json.loads(p.stdout)

    def test_pass_escaped_stats_and_graduation_candidates(self):
        self.run_cli("--pass", "--domain", "web", "--note", "clean market card tweak", "--json")
        self.run_cli("--escaped", "--domain", "web", "--blindspot", "browser-only",
                     "--note", "button clipped on 390px", "--guard", "tests/market.spec.ts",
                     "--lesson", "Check clipped controls at 390px after editing tones.css", "--json")
        self.run_cli("--escaped", "--domain", "web", "--blindspot", "browser-only",
                     "--note", "card image broken", "--json")
        stats = self.run_cli("--stats", "--days", "14", "--json")
        self.assertEqual(stats["total"], 3)
        self.assertEqual(stats["pass"], 1)
        self.assertEqual(stats["escaped"], 2)
        self.assertAlmostEqual(stats["one_shot_rate"], 0.333, places=3)
        self.assertEqual(stats["unguarded_escaped"], 1)
        self.assertEqual(stats["active_lessons"], 1)
        self.assertEqual(stats["graduation_candidates"][0]["blindspot"], "browser-only")
        self.assertTrue((self.root / ".agents/lessons.md").is_file())

    def test_hard_cap_15_and_graduate(self):
        for i in range(15):
            self.run_cli("--escaped", "--domain", "code", "--blindspot", "edge-case",
                         "--note", "bug %d" % i, "--lesson", "Rule %d" % i, "--json")
        # 16th lesson must fail until one is graduated
        blocked = self.run_cli("--escaped", "--domain", "code", "--blindspot", "edge-case",
                               "--note", "bug 16", "--lesson", "Rule 16", "--json", code=1)
        self.assertEqual(blocked["active"], 15)
        self.run_cli("--graduate", "L01", "--reason", "automated in eslint", "--json")
        self.run_cli("--escaped", "--domain", "code", "--blindspot", "edge-case",
                     "--note", "bug 16", "--lesson", "Rule 16", "--json", code=0)
        listed = self.run_cli("--list", "--json")
        self.assertEqual(listed["active"], 15)
        ids = [x["id"] for x in listed["lessons"]]
        self.assertNotIn("L01", ids)
        self.assertIn("L16", ids)


if __name__ == "__main__":
    unittest.main(verbosity=2)
