import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

CLI = Path(__file__).resolve().with_name("run.py")


class ScanAndCliTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.git("init", "-q")
        self.git("config", "user.name", "t")
        self.git("config", "user.email", "t@e.invalid")
        (self.root / "app.ts").write_text("export const x: number = 1;\n", encoding="utf-8")
        (self.root / "app.test.ts").write_text("expect(1).toBe(1);\nexpect(2).toBe(2);\n", encoding="utf-8")
        self.git("add", "-A")
        self.git("commit", "-qm", "base")

    def tearDown(self):
        self._tmp.cleanup()

    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.root, text=True).strip()

    def scan(self, *args, code=0):
        p = subprocess.run([sys.executable, "-B", str(CLI), "--repo", str(self.root), "scan", "--json", *args],
                           capture_output=True, text=True)
        self.assertEqual(p.returncode, code, p.stdout + p.stderr)
        return json.loads(p.stdout)

    def test_version_is_5_0_1(self):
        p = subprocess.run([sys.executable, "-B", str(CLI), "--version"], capture_output=True, text=True)
        self.assertEqual(p.returncode, 0)
        self.assertEqual((p.stdout or p.stderr).strip(), "5.0.1")

    def test_clean_change_passes(self):
        (self.root / "app.ts").write_text("export const x: number = 2;\n", encoding="utf-8")
        rep = self.scan(code=0)
        self.assertEqual(rep["verdict"], "pass")

    def test_as_any_and_removed_expect_fail(self):
        (self.root / "app.ts").write_text("export const x = (1 as any);\n", encoding="utf-8")
        (self.root / "app.test.ts").write_text("expect(1).toBe(1);\n", encoding="utf-8")
        rep = self.scan(code=1)
        self.assertEqual(rep["verdict"], "fail")
        self.assertEqual(rep["checks"]["scan_added"]["status"], "fail")
        self.assertEqual(rep["checks"]["scan_removed"]["status"], "fail")

    def test_high_risk_paths_escalate_and_tests_do_not(self):
        (self.root / "tests").mkdir()
        (self.root / "tests/test_billing.py").write_text("def test_ok():\n    assert 1 == 1\n", encoding="utf-8")
        rep_test = self.scan(code=0)
        self.assertEqual(rep_test["verdict"], "pass")

        p = self.root / "app/api/auth/route.ts"
        p.parent.mkdir(parents=True)
        p.write_text("export async function POST() { return null; }\n", encoding="utf-8")
        rep_auth = self.scan(code=1)
        self.assertEqual(rep_auth["verdict"], "escalate")
        self.assertIn("app/api/auth/route.ts", rep_auth["escalate_paths"])

        wf = self.root / ".github/workflows/deploy.yml"
        wf.parent.mkdir(parents=True)
        wf.write_text("name: deploy\n", encoding="utf-8")
        rep_wf = self.scan(code=1)
        self.assertEqual(rep_wf["verdict"], "escalate")
        self.assertIn(".github/workflows/deploy.yml", rep_wf["escalate_paths"])

    def test_scan_base_catches_earlier_commits_and_handles_diverged_base(self):
        base_branch = self.git("rev-parse", "--abbrev-ref", "HEAD")
        self.git("checkout", "-qb", "feat")
        # Commit 1 deletes an assertion on the feature branch
        (self.root / "app.test.ts").write_text("expect(1).toBe(1);\n", encoding="utf-8")
        self.git("add", "app.test.ts")
        self.git("commit", "-qm", "refactor tests")
        # Commit 2 makes a clean code edit
        (self.root / "app.ts").write_text("export const x: number = 2;\n", encoding="utf-8")
        self.git("add", "app.ts")
        self.git("commit", "-qm", "clean tweak")
        # Default scan (vs HEAD) sees clean worktree, while --base catches Commit 1's removed assertion
        self.assertEqual(self.scan(code=0)["verdict"], "pass")
        rep = self.scan("--base", base_branch, code=1)
        self.assertEqual(rep["verdict"], "fail")
        self.assertEqual(rep["checks"]["scan_removed"]["status"], "fail")

        # Diverge base branch with an unrelated commit containing `as any`: merge-base must NOT blame feat!
        self.git("checkout", "-q", base_branch)
        (self.root / "other.ts").write_text("export const y = (1 as any);\n", encoding="utf-8")
        self.git("add", "other.ts")
        self.git("commit", "-qm", "other work on base")
        self.git("checkout", "-q", "feat")
        # Restore assertion on feat so feat is now clean relative to fork point
        (self.root / "app.test.ts").write_text("expect(1).toBe(1);\nexpect(2).toBe(2);\n", encoding="utf-8")
        self.git("add", "app.test.ts")
        self.git("commit", "-qm", "restore assertion")
        rep_clean = self.scan("--base", base_branch, code=0)
        self.assertEqual(rep_clean["verdict"], "pass")

        # High-risk file committed earlier on branch escalates under --base
        auth = self.root / "app/api/auth/route.ts"
        auth.parent.mkdir(parents=True)
        auth.write_text("export async function GET() { return null; }\n", encoding="utf-8")
        self.git("add", "app/api/auth/route.ts")
        self.git("commit", "-qm", "add auth")
        rep_esc = self.scan("--base", base_branch, code=1)
        self.assertEqual(rep_esc["verdict"], "escalate")
        self.assertIn("app/api/auth/route.ts", rep_esc["escalate_paths"])

        # Invalid --base exits 2
        bad = subprocess.run([sys.executable, "-B", str(CLI), "--repo", str(self.root), "scan", "--base", "no-such-ref"],
                             capture_output=True, text=True)
        self.assertEqual(bad.returncode, 2)

    def test_unborn_head_scan_works(self):
        with tempfile.TemporaryDirectory() as td:
            r = Path(td)
            subprocess.check_call(["git", "init", "-q"], cwd=r)
            (r / "index.ts").write_text("export const a = 1;\n", encoding="utf-8")
            p = subprocess.run([sys.executable, "-B", str(CLI), "--repo", str(r), "scan", "--json"],
                               capture_output=True, text=True)
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
            self.assertEqual(json.loads(p.stdout)["verdict"], "pass")


if __name__ == "__main__":
    unittest.main(verbosity=2)
