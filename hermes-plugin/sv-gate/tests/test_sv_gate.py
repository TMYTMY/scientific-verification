"""Unit tests for the sv-gate plugin — the hook functions are called directly, no gateway.

Run:  cd <plugin dir> && python3 -m unittest -v tests/test_sv_gate.py

Every commit-gate test gets its own throwaway repo (a fresh mkdtemp under
$SV_GATE_TEST_SCRATCH or the system temp dir — nothing is deleted) and the REAL harness, so a green run
also proves the snapshot → acceptance → lock → check sequence the block message tells the
agent to follow actually passes.

  T1–T7   gating, skip marker, unresolvable repo, `git log`, "push is not gated"
  T8–T10  data-answer label + sv_run.py receipts
  T11     two-task sequence: one snapshot covers exactly one commit
  T12     missing state blocks without running the harness
  T13     corrupt state blocks and is kept
  T14     execute_code `git commit` is refused
  T15     non-repo directory allowed; `git -C <repo>` resolves
"""

import glob
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest

PLUGIN_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PLUGIN_PY = os.path.join(PLUGIN_DIR, "__init__.py")
SCRATCH = os.environ.get("SV_GATE_TEST_SCRATCH") or tempfile.mkdtemp(prefix="sv-gate-tests-")
_HOME = os.environ.get("HERMES_HOME") or os.path.expanduser("~/.hermes")
_CANDIDATES = [os.environ.get("SV_GATE_TEST_HARNESS") or "",
               os.path.join(PLUGIN_DIR, "..", "..", "harness", "run.py"),  # inside the skill repo
               os.path.join(_HOME, "skills", "productivity", "scientific-verification", "harness", "run.py")]
HARNESS = next(os.path.abspath(c) for c in _CANDIDATES if c and os.path.isfile(c))
SV_RUN = os.path.join(PLUGIN_DIR, "sv_run.py")
STATE_REL = os.path.join(".agents", "scratch", "sv-state.json")

A_ORIGINAL = "def f():\n    return 1\n"
A_MODIFIED = A_ORIGINAL + "\n\ndef g():\n    return 2\n"

ACCEPTANCE = '''import unittest

from a import f


class Acceptance(unittest.TestCase):
    def test_f(self):
        self.assertEqual(f(), 1)


if __name__ == "__main__":
    unittest.main()
'''

SENTINEL_HARNESS = '''#!/usr/bin/env python3
import pathlib
import sys

pathlib.Path(%r).write_text("the harness was invoked\\n")
sys.exit(99)
'''

ENV_KEYS = ("SV_GATE_LOG", "SV_GATE_RECEIPTS", "SV_GATE_CONFIG", "SV_GATE_HARNESS", "HERMES_SESSION_ID")


def load_plugin():
    spec = importlib.util.spec_from_file_location("sv_gate_plugin", PLUGIN_PY)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def run(cmd, cwd=None, env=None):
    return subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, env=env)


def make_repo():
    """A fresh throwaway repo: one commit, then one modified file (pre-delivery situation)."""
    path = tempfile.mkdtemp(prefix="repo-", dir=SCRATCH)
    for cmd in (["git", "init", "-q", "."],
                ["git", "config", "user.email", "tests@example.com"],
                ["git", "config", "user.name", "sv-gate tests"]):
        out = run(cmd, cwd=path)
        assert out.returncode == 0, out.stderr
    with open(os.path.join(path, "a.py"), "w", encoding="utf-8") as fh:
        fh.write(A_ORIGINAL)
    assert run(["git", "add", "a.py"], cwd=path).returncode == 0
    assert run(["git", "commit", "-qm", "init"], cwd=path).returncode == 0
    with open(os.path.join(path, "a.py"), "w", encoding="utf-8") as fh:
        fh.write(A_MODIFIED)
    return path


class SvGateTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="t-", dir=SCRATCH)
        self.log = os.path.join(self.tmp, "sv-gate.jsonl")
        self.receipts = os.path.join(self.tmp, "receipts.jsonl")
        self.config = os.path.join(self.tmp, "sv-gate.json")  # absent on purpose: no exemptions
        self.saved = {key: os.environ.get(key) for key in ENV_KEYS}
        os.environ["SV_GATE_LOG"] = self.log
        os.environ["SV_GATE_RECEIPTS"] = self.receipts
        os.environ["SV_GATE_CONFIG"] = self.config
        os.environ.pop("SV_GATE_HARNESS", None)
        self.mod = load_plugin()

    def tearDown(self):
        for key, value in self.saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    # ------------------------------------------------------------------ helpers

    def gate(self, command, workdir=None):
        args = {"command": command}
        if workdir is not None:
            args["workdir"] = workdir
        return self.mod.on_pre_tool_call(
            tool_name="terminal", args=args, session_id="20260101_000000_test",
            task_id="t", turn_id="turn-1", tool_call_id="call-1")

    def gate_code(self, code):
        return self.mod.on_pre_tool_call(
            tool_name="execute_code", args={"code": code}, session_id="20260101_000000_test",
            task_id="t", turn_id="turn-1", tool_call_id="call-1")

    def log_records(self):
        try:
            with open(self.log, encoding="utf-8") as fh:
                return [json.loads(line) for line in fh if line.strip()]
        except FileNotFoundError:
            return []

    def harness(self, repo, *argv):
        return run([sys.executable, HARNESS, *argv], cwd=repo)

    def snapshot_lock_check(self, repo):
        self.assertEqual(self.harness(repo, "snapshot").returncode, 0)
        with open(os.path.join(repo, "test_acceptance.py"), "w", encoding="utf-8") as fh:
            fh.write(ACCEPTANCE)
        self.assertEqual(self.harness(repo, "lock", "test_acceptance.py").returncode, 0)
        check = self.harness(repo, "check")
        self.assertEqual(check.returncode, 0, check.stdout + check.stderr)

    def sentinel_harness(self):
        """Point SV_GATE_HARNESS at a script that proves whether the harness was executed."""
        script = os.path.join(self.tmp, "sentinel_harness.py")
        sentinel = os.path.join(self.tmp, "harness-was-run")
        with open(script, "w", encoding="utf-8") as fh:
            fh.write(SENTINEL_HARNESS % sentinel)
        os.environ["SV_GATE_HARNESS"] = script
        return sentinel

    def state_file(self, repo):
        return os.path.join(repo, STATE_REL)

    def archived(self, repo):
        pattern = os.path.join(repo, ".agents", "scratch", "sv-state.*.json")
        return sorted(path for path in glob.glob(pattern) if not path.endswith("sv-state.json"))

    # ------------------------------------------------------------------ Part A

    def test_t1_commit_without_snapshot_is_blocked(self):
        repo = make_repo()
        result = self.gate("git commit -am 'add g'", workdir=repo)
        self.assertIsInstance(result, dict)
        self.assertEqual(result["action"], "block")
        self.assertIn("no active snapshot", result["message"])
        self.assertIn("snapshot", result["message"])
        record = self.log_records()[-1]
        self.assertEqual(record["result"], "blocked")
        self.assertEqual(record["reason"], "no active snapshot")

    def test_t2_after_snapshot_acceptance_and_lock_commit_is_allowed(self):
        repo = make_repo()
        self.snapshot_lock_check(repo)
        self.assertIsNone(self.gate("git commit -am 'add g'", workdir=repo))
        self.assertIsNone(self.gate("cd %s && git commit -am 'add g'" % repo))
        self.assertEqual(self.log_records()[-1]["result"], "pass")

    def test_t3_skip_marker_with_reason_is_allowed_and_logged(self):
        repo = make_repo()
        result = self.gate("git commit -am 'hotfix' [sv-skip: hotfix]", workdir=repo)
        self.assertIsNone(result)
        record = self.log_records()[-1]
        self.assertEqual(record["result"], "skip")
        self.assertEqual(record["reason"], "hotfix")
        self.assertEqual(record["repo"], os.path.realpath(repo))
        self.assertEqual(record["session_id"], "20260101_000000_test")
        self.assertIn("sv-skip: hotfix", record["command"])

    def test_t4_skip_marker_with_empty_reason_is_blocked(self):
        repo = make_repo()
        result = self.gate("git commit -am 'hotfix' [sv-skip: ]", workdir=repo)
        self.assertIsInstance(result, dict)
        self.assertEqual(result["action"], "block")
        self.assertIn("needs a reason", result["message"])

    def test_t5_unresolvable_repo_is_blocked(self):
        result = self.gate("git commit -am 'no repo anywhere'")
        self.assertIsInstance(result, dict)
        self.assertEqual(result["action"], "block")
        self.assertEqual(
            result["message"],
            "sv-gate: cannot tell which repo; re-run with workdir=<repo> or git -C <repo>")

    def test_t6_git_log_grep_commit_is_not_a_commit(self):
        repo = make_repo()
        self.assertIsNone(self.gate("git log --grep commit", workdir=repo))
        self.assertIsNone(self.gate("git log --oneline -n 5", workdir=repo))

    def test_t7_push_is_not_gated_and_runs_no_check(self):
        repo = make_repo()
        self.assertEqual(self.harness(repo, "snapshot").returncode, 0)  # a live snapshot exists
        sentinel = self.sentinel_harness()
        self.assertIsNone(self.gate("git push", workdir=repo), "push must not be gated")
        self.assertIsNone(self.gate("git -C %s push --dry-run" % repo), "push must not be gated")
        self.assertFalse(os.path.exists(sentinel), "push must not run the harness")
        blocked = self.gate("git commit -m x", workdir=repo)
        self.assertEqual(blocked["action"], "block")
        self.assertTrue(os.path.exists(sentinel), "commit does run the harness")
        self.assertIn("99", blocked["message"])

    # ------------------------------------------------------------------ Part B

    def test_t8_sql_answer_without_receipt_gets_the_marker(self):
        sid = "20260101_000000_sqltest"
        answer = "數如下：\n\n```sql\nselect count(*) from daily_pv\n```\n\n共 10 行。"
        result = self.mod.on_transform_llm_output(
            response_text=answer, session_id=sid, model="m", platform="telegram", turn_id="turn-1")
        self.assertEqual(result, answer + self.mod.SQL_MARKER)

        # already marked → never double-appended
        self.assertIsNone(self.mod.on_transform_llm_output(
            response_text=result, session_id=sid, model="m", platform="telegram", turn_id="turn-1"))

        # a passing receipt from sv_run.py clears it
        env = dict(os.environ, HERMES_SESSION_ID=sid, SV_GATE_RECEIPTS=self.receipts)
        proc = run([sys.executable, SV_RUN, "--", "true"], env=env)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        with open(self.receipts, encoding="utf-8") as fh:
            receipt = json.loads(fh.readlines()[-1])
        self.assertEqual(receipt["session_id"], sid)
        self.assertEqual(receipt["exit"], 0)
        self.assertIsNone(self.mod.on_transform_llm_output(
            response_text=answer, session_id=sid, model="m", platform="telegram", turn_id="turn-1"))

    def test_t9_plain_chat_text_is_untouched(self):
        self.assertIsNone(self.mod.on_transform_llm_output(
            response_text="好，我睇下個 dashboard 先。", session_id="20260101_000000_plain",
            model="m", platform="telegram", turn_id="turn-1"))

    def test_t10_a_new_turn_needs_a_fresh_receipt(self):
        sid = "20260101_000000_turnscope"
        answer = "```sql\nselect 1 from t\n```"
        env = dict(os.environ, HERMES_SESSION_ID=sid, SV_GATE_RECEIPTS=self.receipts)
        self.assertEqual(run([sys.executable, SV_RUN, "--", "true"], env=env).returncode, 0)
        time.sleep(0.05)  # receipt strictly before the new turn
        self.mod.on_pre_llm_call(session_id=sid, turn_id="turn-B")
        self.assertEqual(
            self.mod.on_transform_llm_output(response_text=answer, session_id=sid, turn_id="turn-B"),
            answer + self.mod.SQL_MARKER)
        self.assertEqual(run([sys.executable, SV_RUN, "--shell", "true"], env=env).returncode, 0)
        self.assertIsNone(
            self.mod.on_transform_llm_output(response_text=answer, session_id=sid, turn_id="turn-B"))

    # ------------------------------------------------------------------ v2 regressions

    def test_t11_one_snapshot_covers_exactly_one_commit(self):
        repo = make_repo()
        state = self.state_file(repo)

        # task 1: snapshot → acceptance → lock → check → allowed → the commit really lands
        self.snapshot_lock_check(repo)
        self.assertIsNone(self.gate("git commit -am task1", workdir=repo))
        committed = run(["git", "commit", "-am", "task1"], cwd=repo)
        self.assertEqual(committed.returncode, 0, committed.stderr)
        self.assertEqual(len(run(["git", "rev-list", "HEAD"], cwd=repo).stdout.split()), 2)

        # task 2: code edited again, no new snapshot → stale state archived + blocked
        with open(os.path.join(repo, "a.py"), "a", encoding="utf-8") as fh:
            fh.write("\n\ndef h():\n    return 3\n")
        blocked = self.gate("git commit -am task2", workdir=repo)
        self.assertEqual(blocked["action"], "block")
        self.assertIn("earlier commit", blocked["message"])
        self.assertFalse(os.path.exists(state), "stale state must be renamed away")
        archived = self.archived(repo)
        self.assertEqual(len(archived), 1)
        self.assertRegex(os.path.basename(archived[0]), r"^sv-state\.\d{8}T\d{6}(\.\d+)?\.json$")
        record = self.log_records()[-1]
        self.assertEqual(record["result"], "stale-archived")
        self.assertTrue(record["old_head"])
        self.assertNotEqual(record["old_head"], record["current_head"])

        # task 2, done properly: fresh snapshot → lock → check → allowed
        self.assertEqual(self.harness(repo, "snapshot").returncode, 0)
        self.assertEqual(self.harness(repo, "lock", "test_acceptance.py").returncode, 0)
        self.assertEqual(self.harness(repo, "check").returncode, 0)
        self.assertIsNone(self.gate("git commit -am task2", workdir=repo))

    def test_t12_missing_state_blocks_without_running_the_harness(self):
        repo = make_repo()
        sentinel = self.sentinel_harness()
        blocked = self.gate("git commit -am x", workdir=repo)
        self.assertEqual(blocked["action"], "block")
        self.assertIn("no active snapshot", blocked["message"])
        self.assertFalse(os.path.exists(sentinel), "the harness must not run when there is no state")

    def test_t13_corrupt_state_blocks_and_is_not_renamed(self):
        repo = make_repo()
        state = self.state_file(repo)
        os.makedirs(os.path.dirname(state), exist_ok=True)
        with open(state, "w", encoding="utf-8") as fh:
            fh.write("{ this is not json")
        blocked = self.gate("git commit -am x", workdir=repo)
        self.assertEqual(blocked["action"], "block")
        self.assertIn("unreadable", blocked["message"])
        self.assertTrue(os.path.isfile(state), "a corrupt state file must be kept as evidence")
        with open(state, encoding="utf-8") as fh:
            self.assertEqual(fh.read(), "{ this is not json")
        self.assertEqual(self.archived(repo), [])

    def test_t14_execute_code_git_commit_is_refused(self):
        blocked = self.gate_code('import subprocess\nsubprocess.run(["git", "commit", "-m", "x"])')
        self.assertEqual(blocked["action"], "block")
        self.assertEqual(blocked["message"],
                         "sv-gate: run git commit through the terminal tool so it can be verified.")
        self.assertEqual(self.log_records()[-1]["via"], "execute_code")

        allowed = self.gate_code('subprocess.run(["git", "commit", "-m", "x"])  # [sv-skip: test]')
        self.assertIsNone(allowed)
        self.assertEqual(self.log_records()[-1]["result"], "skip")

        self.assertIsNone(self.gate_code('subprocess.run(["git", "status"])'))
        self.assertIsNone(self.gate_code('x = "git log --oneline"'))

    def test_t15_non_repo_allowed_and_git_dash_c_resolves(self):
        plain = tempfile.mkdtemp(prefix="plain-", dir=SCRATCH)
        self.assertIsNone(self.gate("git commit -m x", workdir=plain))
        repo = make_repo()
        blocked = self.gate("git -C %s commit -m x" % repo)
        self.assertEqual(blocked["action"], "block")
        self.assertIn("no active snapshot", blocked["message"])


if __name__ == "__main__":
    unittest.main()
