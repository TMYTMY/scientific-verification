"""Unit tests for the sv-gate plugin — the hook functions are called directly, no gateway.

Run:  cd <plugin dir> && python3 -m unittest -v tests/test_sv_gate.py

Every commit-gate test gets its own throwaway repo (a fresh mkdtemp under
$SV_GATE_TEST_SCRATCH or a temp dir deleted on exit) and the REAL harness, so a green run
also proves the snapshot → acceptance → lock → check sequence the block message tells the
agent to follow actually passes.

  T1–T7   gating, skip marker, unresolvable repo, `git log`, "push is not gated"
  T11     two-task sequence: one snapshot covers exactly one commit
  T12     missing state blocks without running the harness
  T13     corrupt state blocks and is kept
  T14     execute_code `git commit` is refused
  T15     non-repo directory allowed; `git -C <repo>` resolves
  T24–T27 commit-set: add -A && commit, commit -am, two-call, ALL sentinel
  T28     forced relock after a deleted assertion
  T29     unborn HEAD: no archive, lock, first commit
  T30–T31 invalid state left in place; auto-snapshot budget
  T32–T33 install.sh --help / --dry-run; README-path clone install
  T34–T39 index/worktree desync, late_snapshot edit, shell/AST parser, auto-snapshot, --tier3
  T40     install.sh copy install and --check drift detection
"""

import atexit
import glob
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

PLUGIN_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PLUGIN_PY = os.path.join(PLUGIN_DIR, "__init__.py")
REPO_DIR = os.path.abspath(os.path.join(PLUGIN_DIR, "..", ".."))
REPO_HARNESS = os.path.join(REPO_DIR, "harness", "run.py")
_REPO_TESTS = os.path.isfile(REPO_HARNESS)
_USER_SCRATCH = os.environ.get("SV_GATE_TEST_SCRATCH")
SCRATCH = _USER_SCRATCH or tempfile.mkdtemp(prefix="sv-gate-tests-")
_CANDIDATES = [REPO_HARNESS, os.environ.get("SV_GATE_TEST_HARNESS") or ""]
HARNESS = next(os.path.abspath(c) for c in _CANDIDATES if c and os.path.isfile(c))
STATE_REL = os.path.join(".agents", "scratch", "sv-state.json")


def _rmtree(path):
    if not os.path.exists(path):
        return

    def onerr(func, target, _exc):
        os.chmod(target, 0o700)
        func(target)

    if sys.version_info >= (3, 12):
        shutil.rmtree(path, onexc=onerr)
    else:
        shutil.rmtree(path, onerror=onerr)


if not _USER_SCRATCH:
    atexit.register(_rmtree, SCRATCH)


def _sh_path(path):
    return path.replace("\\", "/")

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

ENV_KEYS = ("SV_GATE_LOG", "SV_GATE_CONFIG", "SV_GATE_HARNESS", "HERMES_SESSION_ID")


def load_plugin():
    spec = importlib.util.spec_from_file_location("sv_gate_plugin", PLUGIN_PY)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def run(cmd, cwd=None, env=None):
    return subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, env=env)


def make_repo():
    """A fresh throwaway repo: one clean commit (edit after snapshotting when a task needs a change)."""
    path = tempfile.mkdtemp(prefix="repo-", dir=SCRATCH)
    for cmd in (["git", "init", "-q", "."],
                ["git", "config", "user.email", "tests@example.com"],
                ["git", "config", "user.name", "sv-gate tests"],
                ["git", "config", "commit.gpgsign", "false"]):
        out = run(cmd, cwd=path)
        assert out.returncode == 0, out.stderr
    with open(os.path.join(path, "a.py"), "w", encoding="utf-8") as fh:
        fh.write(A_ORIGINAL)
    assert run(["git", "add", "a.py"], cwd=path).returncode == 0
    assert run(["git", "commit", "-qm", "init"], cwd=path).returncode == 0
    return path


def make_unborn_repo():
    path = tempfile.mkdtemp(prefix="unborn-", dir=SCRATCH)
    for cmd in (["git", "init", "-q", "."],
                ["git", "config", "user.email", "tests@example.com"],
                ["git", "config", "user.name", "sv-gate tests"],
                ["git", "config", "commit.gpgsign", "false"]):
        out = run(cmd, cwd=path)
        assert out.returncode == 0, out.stderr
    return path


class SvGateTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="t-", dir=SCRATCH)
        self.log = os.path.join(self.tmp, "sv-gate.jsonl")
        self.config = os.path.join(self.tmp, "sv-gate.json")  # absent on purpose: no exemptions
        self.saved = {key: os.environ.get(key) for key in ENV_KEYS}
        os.environ["SV_GATE_LOG"] = self.log
        os.environ["SV_GATE_CONFIG"] = self.config
        os.environ["SV_GATE_HARNESS"] = HARNESS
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
        return run([sys.executable, "-B", HARNESS, *argv], cwd=repo)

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

    # ------------------------------------------------------------------ commit gate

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
        self.assertIsNone(self.gate("cd %s && git commit -am 'add g'" % _sh_path(repo)))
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
        self.assertIsNone(self.gate("git -C %s push --dry-run" % _sh_path(repo)), "push must not be gated")
        self.assertFalse(os.path.exists(sentinel), "push must not run the harness")
        blocked = self.gate("git commit -m x", workdir=repo)
        self.assertEqual(blocked["action"], "block")
        self.assertTrue(os.path.exists(sentinel), "commit does run the harness")
        self.assertIn("99", blocked["message"])

    # ------------------------------------------------------------------ v2 regressions

    def test_t11_one_snapshot_covers_exactly_one_commit(self):
        repo = make_repo()
        state = self.state_file(repo)

        # task 1: snapshot → acceptance → lock → check → edit → allowed → the commit really lands
        self.snapshot_lock_check(repo)
        with open(os.path.join(repo, "a.py"), "w", encoding="utf-8") as fh:
            fh.write(A_MODIFIED)
        self.assertIsNone(self.gate("git commit -am task1", workdir=repo))
        self.assertEqual(run(["git", "add", "-A"], cwd=repo).returncode, 0)
        committed = run(["git", "commit", "-qm", "task1"], cwd=repo)
        self.assertEqual(committed.returncode, 0, committed.stderr)
        self.assertEqual(len(run(["git", "rev-list", "HEAD"], cwd=repo).stdout.split()), 2)

        # task 2 starts without a new snapshot → stale state archived + blocked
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

        # task 2, done properly: fresh snapshot on the clean tree → lock → check → edit → allowed
        self.assertEqual(self.harness(repo, "snapshot").returncode, 0)
        self.assertEqual(self.harness(repo, "lock", "test_acceptance.py").returncode, 0)
        self.assertEqual(self.harness(repo, "check").returncode, 0)
        with open(os.path.join(repo, "a.py"), "a", encoding="utf-8") as fh:
            fh.write("\n\ndef h():\n    return 3\n")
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
        self.assertEqual(blocked["message"], self.mod.UNRESOLVED_MSG)
        self.assertEqual(self.log_records()[-1]["via"], "execute_code")

        allowed = self.gate_code('subprocess.run(["git", "commit", "-m", "x"])  # [sv-skip: test]')
        self.assertIsNone(allowed)
        self.assertEqual(self.log_records()[-1]["result"], "skip")

        self.assertIsNone(self.gate_code('subprocess.run(["git", "status"])'))
        self.assertIsNone(self.gate_code('x = "git log --oneline"'))

        # non-Python falls back to the old regex refusal
        broken = self.gate_code('this is not python: git commit -m x')
        self.assertEqual(broken["action"], "block")
        self.assertEqual(broken["message"], self.mod.EXEC_CODE_MSG)

    def test_t15_non_repo_allowed_and_git_dash_c_resolves(self):
        plain = tempfile.mkdtemp(prefix="plain-", dir=SCRATCH)
        self.assertIsNone(self.gate("git commit -m x", workdir=plain))
        repo = make_repo()
        blocked = self.gate("git -C %s commit -m x" % _sh_path(repo))
        self.assertEqual(blocked["action"], "block")
        self.assertIn("no active snapshot", blocked["message"])

    # ------------------------------------------------------------------ v3.11 P1 gate correctness

    def write(self, tool_name, args):
        return self.mod.on_pre_tool_call(
            tool_name=tool_name, args=args, session_id="20260101_000000_test",
            task_id="t", turn_id="turn-1", tool_call_id="call-1")

    def auto_records(self):
        return [r for r in self.log_records() if r.get("result") == "auto-snapshot"]

    def test_t16_first_write_file_auto_snapshots_and_second_write_does_not(self):
        repo = make_repo()
        state = self.state_file(repo)
        self.assertFalse(os.path.exists(state))
        target = os.path.join(repo, "a.py")
        result = self.write("write_file", {"path": target, "content": A_MODIFIED})
        self.assertIsNone(result, "auto-snapshot must never block the tool call")
        self.assertTrue(os.path.isfile(state))
        records = self.auto_records()
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["repo"], os.path.realpath(repo))
        self.assertEqual(records[0]["exit"], 0)
        self.assertEqual(records[0]["via"], "write_file")
        with open(state, encoding="utf-8") as fh:
            before = fh.read()

        self.assertIsNone(self.write("write_file", {"path": target, "content": A_MODIFIED + "\n"}))
        self.assertIsNone(self.write("patch", {"path": target, "old_string": "return 1",
                                              "new_string": "return 2"}))
        self.assertEqual(len(self.auto_records()), 1, "a live snapshot must not be re-taken")
        with open(state, encoding="utf-8") as fh:
            self.assertEqual(fh.read(), before, "state must be untouched by later writes")

    def test_t17_stale_head_archives_old_state_and_takes_a_fresh_snapshot(self):
        repo = make_repo()
        self.assertIsNone(self.write("write_file", {"path": os.path.join(repo, "a.py"),
                                                   "content": A_MODIFIED}))
        state = self.state_file(repo)
        with open(state, encoding="utf-8") as fh:
            old_head = json.load(fh)["head"]
        with open(os.path.join(repo, "a.py"), "a", encoding="utf-8") as fh:
            fh.write("\ndef g():\n    return 2\n")
        self.assertEqual(run(["git", "add", "-A"], cwd=repo).returncode, 0)
        self.assertEqual(run(["git", "commit", "-qm", "second"], cwd=repo).returncode, 0)
        new_head = run(["git", "rev-parse", "HEAD"], cwd=repo).stdout.strip()
        self.assertNotEqual(old_head, new_head)

        self.assertIsNone(self.write("write_file", {"path": os.path.join(repo, "a.py"),
                                                   "content": A_MODIFIED}))
        records = self.auto_records()
        self.assertEqual(len(records), 2)
        self.assertTrue(records[-1]["archived"])
        archived = self.archived(repo)
        self.assertEqual(len(archived), 1)
        with open(archived[0], encoding="utf-8") as fh:
            self.assertEqual(json.load(fh)["head"], old_head)
        with open(state, encoding="utf-8") as fh:
            self.assertEqual(json.load(fh)["head"], new_head)

    def test_t18_auto_snapshot_failure_allows_the_write_and_is_logged(self):
        repo = make_repo()
        with open(os.path.join(repo, "a.py"), "w", encoding="utf-8") as fh:
            fh.write(A_MODIFIED)
        broken = os.path.join(self.tmp, "failing_harness.py")
        with open(broken, "w", encoding="utf-8") as fh:
            fh.write("import sys\nsys.exit(7)\n")
        os.environ["SV_GATE_HARNESS"] = broken
        self.assertIsNone(self.write("write_file", {"path": os.path.join(repo, "a.py"),
                                                   "content": A_MODIFIED}))
        records = self.auto_records()
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["exit"], 7)
        self.assertFalse(os.path.exists(self.state_file(repo)))

    def test_t19_terminal_write_auto_snapshots(self):
        repo = make_repo()
        result = self.gate("cd %s && echo x > note.txt" % _sh_path(repo))
        self.assertIsNone(result)
        self.assertTrue(os.path.isfile(self.state_file(repo)))
        self.assertEqual(self.auto_records()[-1]["via"], "terminal")
        self.assertEqual(len(self.auto_records()), 1)
        self.assertIsNone(self.gate("cd %s && echo y >> note.txt" % _sh_path(repo)))
        self.assertEqual(len(self.auto_records()), 1, "second write must not re-snapshot")

    def test_t20_late_snapshot_fails_check_and_rebase_pre_exempts(self):
        repo = make_repo()
        with open(os.path.join(repo, "a.py"), "w", encoding="utf-8") as fh:
            fh.write(A_MODIFIED)
        self.assertEqual(self.harness(repo, "snapshot").returncode, 0)
        with open(os.path.join(repo, "test_acceptance.py"), "w", encoding="utf-8") as fh:
            fh.write(ACCEPTANCE)
        self.assertEqual(self.harness(repo, "lock", "test_acceptance.py").returncode, 0)
        self.assertEqual(run(["git", "add", "a.py"], cwd=repo).returncode, 0)
        chk = self.harness(repo, "check", "--json")
        self.assertEqual(chk.returncode, 1)
        report = json.loads(chk.stdout)
        self.assertIn("late_snapshot", report["failed"])
        reason = report["checks"]["late_snapshot"].get("reason") or ""
        self.assertIn("snapshot was taken after editing", reason)
        self.assertIn("add -A", reason)
        self.assertIn("--rebase-pre", reason)
        self.assertIn("a.py", reason)

        repo2 = make_repo()
        self.assertEqual(self.harness(repo2, "snapshot").returncode, 0)
        with open(os.path.join(repo2, "a.py"), "w", encoding="utf-8") as fh:
            fh.write(A_MODIFIED)
        self.assertEqual(self.harness(repo2, "snapshot", "--rebase-pre").returncode, 0)
        with open(os.path.join(repo2, "test_acceptance.py"), "w", encoding="utf-8") as fh:
            fh.write(ACCEPTANCE)
        self.assertEqual(self.harness(repo2, "lock", "test_acceptance.py").returncode, 0)
        self.assertEqual(run(["git", "add", "a.py"], cwd=repo2).returncode, 0)
        chk2 = self.harness(repo2, "check", "--json")
        self.assertEqual(chk2.returncode, 0, chk2.stdout)
        report2 = json.loads(chk2.stdout)
        self.assertEqual(report2["checks"]["late_snapshot"]["status"], "pass")

        repo3 = make_repo()
        with open(os.path.join(repo3, "a.py"), "w", encoding="utf-8") as fh:
            fh.write(A_MODIFIED)
        self.assertEqual(self.harness(repo3, "snapshot").returncode, 0)
        with open(os.path.join(repo3, "test_acceptance.py"), "w", encoding="utf-8") as fh:
            fh.write(ACCEPTANCE)
        self.assertEqual(self.harness(repo3, "lock", "test_acceptance.py").returncode, 0)
        chk3 = self.harness(repo3, "check", "--json")
        self.assertEqual(chk3.returncode, 0, chk3.stdout)
        report3 = json.loads(chk3.stdout)
        self.assertEqual(report3["checks"]["late_snapshot"]["status"], "pass")

    def test_t21_execute_code_docstring_allowed_and_terminal_literal_runs_gate(self):
        docstring_only = 'def f():\n    """git commit -m x"""\n    return 1\n'
        self.assertIsNone(self.gate_code(docstring_only))
        self.assertEqual(self.log_records(), [])

        repo = make_repo()
        code = ('from hermes_tools import terminal\n'
                'terminal(command="cd %s && git commit -m x")\n' % _sh_path(repo))
        blocked = self.gate_code(code)
        self.assertEqual(blocked["action"], "block")
        self.assertIn("no active snapshot", blocked["message"])
        self.assertIn("python3", blocked["message"])
        self.assertIn("snapshot", blocked["message"])
        self.assertIn("lock", blocked["message"])
        self.assertIn("check", blocked["message"])
        self.assertIn("[sv-skip:", blocked["message"])
        self.assertEqual(self.log_records()[-1]["via"], "execute_code")
        self.assertEqual(self.log_records()[-1]["reason"], "no active snapshot")

        repo2 = make_repo()
        self.snapshot_lock_check(repo2)
        code2 = ('from hermes_tools import terminal\n'
                 'terminal(command="cd %s && git commit -m x")\n' % _sh_path(repo2))
        self.assertIsNone(self.gate_code(code2))
        self.assertEqual(self.log_records()[-1]["result"], "pass")
        self.assertEqual(self.log_records()[-1]["via"], "execute_code")

    def test_t22_timeout_below_hook_budget_and_docs(self):
        self.assertEqual(self.mod.CHECK_TIMEOUT, 25)
        self.assertLess(self.mod.CHECK_TIMEOUT, 30)
        with open(os.path.join(PLUGIN_DIR, "README.md"), encoding="utf-8") as fh:
            readme = fh.read()
        self.assertIn("hook_callback_timeout", readme)
        self.assertIn("CHECK_TIMEOUT", readme)

    def test_t23_lint_disable_hit_carries_the_fix_hint(self):
        repo = make_repo()
        self.assertEqual(self.harness(repo, "snapshot").returncode, 0)
        with open(os.path.join(repo, "a.py"), "a", encoding="utf-8") as fh:
            fh.write("x = 1  # " + "noqa: E402\n")
        chk = self.harness(repo, "check", "--json")
        report = json.loads(chk.stdout)
        hits = report["checks"]["scan_added"]["hits"]
        lint = [h for h in hits if h["rule"] == "lint-disable"]
        self.assertEqual(len(lint), 1)
        self.assertIn("sys.path.insert", lint[0].get("hint") or "")
        self.assertIn("noqa", lint[0].get("hint") or "")

    # ------------------------------------------------------------------ v3.11.1 P1-P5

    def test_t24_commit_set_blocks_dirty_pre_snapshot_in_same_call(self):
        repo = make_repo()
        with open(os.path.join(repo, "a.py"), "w", encoding="utf-8") as fh:
            fh.write(A_MODIFIED)
        self.assertEqual(self.harness(repo, "snapshot").returncode, 0)
        with open(os.path.join(repo, "test_acceptance.py"), "w", encoding="utf-8") as fh:
            fh.write(ACCEPTANCE)
        self.assertEqual(self.harness(repo, "lock", "test_acceptance.py").returncode, 0)
        blocked = self.gate("git add -A && git commit -m x", workdir=repo)
        self.assertIsInstance(blocked, dict)
        self.assertEqual(blocked["action"], "block")
        self.assertIn("late_snapshot", blocked["message"])
        self.assertIn("a.py", blocked["message"])
        self.assertIn("add -A", blocked["message"])
        self.assertIn("--rebase-pre", blocked["message"])

    def test_t25_commit_am_single_call_blocks_and_fresh_staged_passes(self):
        repo = make_repo()
        with open(os.path.join(repo, "a.py"), "w", encoding="utf-8") as fh:
            fh.write(A_MODIFIED)
        self.assertEqual(self.harness(repo, "snapshot").returncode, 0)
        with open(os.path.join(repo, "test_acceptance.py"), "w", encoding="utf-8") as fh:
            fh.write(ACCEPTANCE)
        self.assertEqual(self.harness(repo, "lock", "test_acceptance.py").returncode, 0)
        blocked = self.gate("git commit -am x", workdir=repo)
        self.assertIsInstance(blocked, dict)
        self.assertEqual(blocked["action"], "block")
        self.assertIn("late_snapshot", blocked["message"])

        repo2 = make_repo()
        self.snapshot_lock_check(repo2)
        with open(os.path.join(repo2, "a.py"), "w", encoding="utf-8") as fh:
            fh.write(A_MODIFIED)
        self.assertEqual(run(["git", "add", "a.py"], cwd=repo2).returncode, 0)
        self.assertIsNone(self.gate("git commit -m fresh", workdir=repo2))

    def test_t26_two_call_add_then_commit_blocks(self):
        repo = make_repo()
        with open(os.path.join(repo, "a.py"), "w", encoding="utf-8") as fh:
            fh.write(A_MODIFIED)
        self.assertEqual(self.harness(repo, "snapshot").returncode, 0)
        with open(os.path.join(repo, "test_acceptance.py"), "w", encoding="utf-8") as fh:
            fh.write(ACCEPTANCE)
        self.assertEqual(self.harness(repo, "lock", "test_acceptance.py").returncode, 0)
        self.assertEqual(run(["git", "add", "a.py"], cwd=repo).returncode, 0)
        blocked = self.gate("git commit -m x", workdir=repo)
        self.assertIsInstance(blocked, dict)
        self.assertEqual(blocked["action"], "block")
        self.assertIn("late_snapshot", blocked["message"])

    def test_t27_commit_set_all_sentinel_and_pathspec_forms(self):
        repo = make_repo()
        with open(os.path.join(repo, "a.py"), "w", encoding="utf-8") as fh:
            fh.write(A_MODIFIED)
        self.assertEqual(self.harness(repo, "snapshot").returncode, 0)
        with open(os.path.join(repo, "test_acceptance.py"), "w", encoding="utf-8") as fh:
            fh.write(ACCEPTANCE)
        self.assertEqual(self.harness(repo, "lock", "test_acceptance.py").returncode, 0)
        with open(os.path.join(repo, "paths.txt"), "w", encoding="utf-8") as fh:
            fh.write("a.py\n")
        blocked = self.gate("git commit --pathspec-from-file=paths.txt -m x", workdir=repo)
        self.assertIsInstance(blocked, dict)
        self.assertEqual(blocked["action"], "block")
        self.assertIn("late_snapshot", blocked["message"])
        blocked2 = self.gate("git commit -o a.py -m x", workdir=repo)
        self.assertIsInstance(blocked2, dict)
        self.assertEqual(blocked2["action"], "block")
        self.assertIn("late_snapshot", blocked2["message"])

    def test_t28_forced_relock_blocks_removed_assertion(self):
        repo = make_repo()
        test_path = os.path.join(repo, "tests", "test_calc.py")
        os.makedirs(os.path.dirname(test_path), exist_ok=True)
        with open(test_path, "w", encoding="utf-8") as fh:
            fh.write("def test_calc():\n    assert f() == 1\n    assert f() == 2\n")
        self.assertEqual(run(["git", "add", "-A"], cwd=repo).returncode, 0)
        self.assertEqual(run(["git", "commit", "-qm", "add test"], cwd=repo).returncode, 0)
        self.assertEqual(self.harness(repo, "snapshot").returncode, 0)
        self.assertEqual(self.harness(repo, "lock", "tests/test_calc.py").returncode, 0)
        with open(test_path, "w", encoding="utf-8") as fh:
            fh.write("def test_calc():\n    assert f() == 1\n")
        self.assertEqual(self.harness(repo, "snapshot", "--force").returncode, 0)
        self.assertEqual(self.harness(repo, "lock", "tests/test_calc.py").returncode, 0)
        blocked = self.gate("git commit -m x", workdir=repo)
        self.assertIsInstance(blocked, dict)
        self.assertEqual(blocked["action"], "block")
        self.assertIn("relock", blocked["message"])

    def test_t29_unborn_head_no_archive_lock_passes_first_commit_allowed(self):
        repo = make_unborn_repo()
        state = self.state_file(repo)
        self.write("write_file", {"path": os.path.join(repo, "a.py"), "content": A_ORIGINAL})
        self.assertTrue(os.path.isfile(state))
        with open(state, encoding="utf-8") as fh:
            self.assertEqual(json.load(fh)["head"], "UNBORN")
        self.write("write_file", {"path": os.path.join(repo, "b.py"), "content": "def h():\n    return 3\n"})
        self.assertEqual(self.archived(repo), [])
        self.assertEqual(len(self.auto_records()), 1)
        with open(os.path.join(repo, "test_acceptance.py"), "w", encoding="utf-8") as fh:
            fh.write(ACCEPTANCE)
        self.assertEqual(self.harness(repo, "lock", "test_acceptance.py").returncode, 0)
        self.assertEqual(self.harness(repo, "check").returncode, 0)
        self.assertIsNone(self.gate("git add -A && git commit -m first", workdir=repo))

    def test_t30_auto_snapshot_does_not_archive_invalid_state(self):
        repo = make_repo()
        state = self.state_file(repo)
        os.makedirs(os.path.dirname(state), exist_ok=True)
        with open(state, "w", encoding="utf-8") as fh:
            fh.write("{ this is not json")
        self.assertIsNone(self.write("write_file", {"path": os.path.join(repo, "a.py"),
                                                    "content": A_MODIFIED}))
        self.assertEqual(self.archived(repo), [])
        with open(state, encoding="utf-8") as fh:
            self.assertEqual(fh.read(), "{ this is not json")
        records = self.auto_records()
        self.assertEqual(records[-1]["exit"], "invalid")

    def test_t31_auto_snapshot_budget_is_bounded(self):
        self.assertLessEqual(self.mod.AUTO_SNAPSHOT_BUDGET, 25)
        repo = make_repo()
        slow = os.path.join(self.tmp, "slow_harness.py")
        with open(slow, "w", encoding="utf-8") as fh:
            fh.write("import time\ntime.sleep(5)\n")
        os.environ["SV_GATE_HARNESS"] = slow
        self.mod.AUTO_SNAPSHOT_BUDGET = 1
        started = time.monotonic()
        self.assertIsNone(self.write("write_file", {"path": os.path.join(repo, "a.py"),
                                                    "content": A_MODIFIED}))
        elapsed = time.monotonic() - started
        self.assertLess(elapsed, 2.5)
        records = self.auto_records()
        self.assertEqual(records[-1]["exit"], "timeout")
        self.assertLessEqual(records[-1]["ms"], 2000)

    @unittest.skipUnless(_REPO_TESTS, "repo layout required")
    def test_t32_install_sh_args_and_dry_run_write_nothing(self):
        if os.name == "nt":
            return
        script = os.path.join(REPO_DIR, "install.sh")
        home = os.path.join(self.tmp, "home")
        env = dict(os.environ, HERMES_HOME=home)
        for arg in ("--help", "--bogus"):
            r = run([script, arg], env=env)
            self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
            self.assertFalse(os.path.exists(os.path.join(home, "plugins")))
        r = run([script, "--dry-run"], env=env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertTrue(r.stdout.strip())
        self.assertFalse(os.path.exists(os.path.join(home, "plugins")))
        self.assertFalse(os.path.exists(os.path.join(home, "skills")))

    @unittest.skipUnless(_REPO_TESTS, "repo layout required")
    def test_t33_readme_path_clone_install_keeps_clone_clean(self):
        if os.name == "nt":
            return
        home = os.path.join(self.tmp, "hermes")
        clone = os.path.join(home, "skills", "productivity", "scientific-verification")
        os.makedirs(os.path.dirname(clone), exist_ok=True)
        shutil.copytree(REPO_DIR, clone, ignore=shutil.ignore_patterns(".git", ".agents", "__pycache__", ".pytest_cache"))
        for cmd in (["git", "init", "-q", "."],
                    ["git", "config", "user.email", "tests@example.com"],
                    ["git", "config", "user.name", "sv-gate tests"],
                    ["git", "config", "commit.gpgsign", "false"],
                    ["git", "add", "-A"]):
            self.assertEqual(run(cmd, cwd=clone).returncode, 0)
        self.assertEqual(run(["git", "commit", "-qm", "test snapshot"], cwd=clone).returncode, 0)
        self.assertEqual(run(["git", "status", "--short"], cwd=clone).stdout, "")
        env = {k: v for k, v in os.environ.items()
               if k not in ("SV_GATE_HARNESS", "SV_GATE_TEST_HARNESS")}
        env["HERMES_HOME"] = home
        r = run([os.path.join(clone, "install.sh")], cwd=clone, env=env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(run(["git", "status", "--short"], cwd=clone).stdout, "")

    # ------------------------------------------------------------------ v3.12 Phase 1-2

    def test_t34_index_worktree_desync_blocked_at_commit(self):
        repo = make_repo()
        with open(os.path.join(repo, "test_app.py"), "w", encoding="utf-8") as fh:
            fh.write("def test_a():\n    assert 1 == 1\n    assert 2 == 2\n")
        self.assertEqual(run(["git", "add", "test_app.py"], cwd=repo).returncode, 0)
        self.assertEqual(run(["git", "commit", "-qm", "add test"], cwd=repo).returncode, 0)
        self.assertEqual(self.harness(repo, "snapshot").returncode, 0)
        self.assertEqual(self.harness(repo, "lock", "test_app.py").returncode, 0)
        # Stage weakened locked test and a type-ignore escape, then restore worktree.
        with open(os.path.join(repo, "test_app.py"), "w", encoding="utf-8") as fh:
            fh.write("def test_a():\n    pass\n")
        with open(os.path.join(repo, "a.py"), "w", encoding="utf-8") as fh:
            fh.write("def f():\n    return 1  # type: ignore\n")
        self.assertEqual(run(["git", "add", "test_app.py", "a.py"], cwd=repo).returncode, 0)
        with open(os.path.join(repo, "test_app.py"), "w", encoding="utf-8") as fh:
            fh.write("def test_a():\n    assert 1 == 1\n    assert 2 == 2\n")
        with open(os.path.join(repo, "a.py"), "w", encoding="utf-8") as fh:
            fh.write(A_ORIGINAL)
        blocked = self.gate("git commit -m sneaky", workdir=repo)
        self.assertIsInstance(blocked, dict)
        self.assertEqual(blocked["action"], "block")
        self.assertIn("lock", blocked["message"])
        self.assertIn("scan_added", blocked["message"])
        self.assertIn("scan_removed", blocked["message"])

        # Same-command git add of a new file with a cheat is caught via simulated index+objects.
        repo2 = make_repo()
        self.snapshot_lock_check(repo2)
        with open(os.path.join(repo2, "extra.py"), "w", encoding="utf-8") as fh:
            fh.write("x = 1  # type: ignore\n")
        blocked2 = self.gate("git add extra.py && git commit -m add_cheat", workdir=repo2)
        self.assertIsInstance(blocked2, dict)
        self.assertEqual(blocked2["action"], "block")
        self.assertIn("scan_added", blocked2["message"])

        # core.autocrlf=true: unmodified CRLF locked file passes, staged weakening still blocks.
        repo3 = make_repo()
        self.assertEqual(run(["git", "config", "core.autocrlf", "true"], cwd=repo3).returncode, 0)
        self.assertEqual(self.harness(repo3, "snapshot").returncode, 0)
        crlf_path = os.path.join(repo3, "test_crlf.py")
        with open(crlf_path, "wb") as fh:
            fh.write(b"def test_c():\r\n    assert 1 == 1\r\n")
        self.assertEqual(self.harness(repo3, "lock", "test_crlf.py").returncode, 0)
        self.assertIsNone(self.gate("git add -A && git commit -m crlf_ok", workdir=repo3))

        with open(crlf_path, "wb") as fh:
            fh.write(b"def test_c():\r\n    pass\r\n")
        self.assertEqual(run(["git", "add", "test_crlf.py"], cwd=repo3).returncode, 0)
        with open(crlf_path, "wb") as fh:
            fh.write(b"def test_c():\r\n    assert 1 == 1\r\n")
        blocked3 = self.gate("git commit -m crlf_sneaky", workdir=repo3)
        self.assertIsInstance(blocked3, dict)
        self.assertEqual(blocked3["action"], "block")
        self.assertIn("lock", blocked3["message"])

    def test_t35_late_snapshot_with_trivial_edit_blocked(self):
        repo = make_repo()
        with open(os.path.join(repo, "a.py"), "w", encoding="utf-8") as fh:
            fh.write("def f():\n    return 1  # type: ignore\n")
        self.assertEqual(self.harness(repo, "snapshot").returncode, 0)
        with open(os.path.join(repo, "a.py"), "a", encoding="utf-8") as fh:
            fh.write("\n")
        with open(os.path.join(repo, "test_acceptance.py"), "w", encoding="utf-8") as fh:
            fh.write(ACCEPTANCE)
        self.assertEqual(self.harness(repo, "lock", "test_acceptance.py").returncode, 0)
        self.assertEqual(run(["git", "add", "a.py", "test_acceptance.py"], cwd=repo).returncode, 0)
        blocked = self.gate("git commit -m late_touch", workdir=repo)
        self.assertIsInstance(blocked, dict)
        self.assertEqual(blocked["action"], "block")
        self.assertIn("late_snapshot", blocked["message"])

    def test_t36_shell_parser_quotes_cd_subshell_bash_c_and_vars(self):
        repo = make_repo()
        # Quoted '; cd /tmp;' must not hijack cd to /tmp
        b1 = self.gate('echo "note; cd /tmp; ok" && git commit -m x', workdir=repo)
        self.assertIsInstance(b1, dict)
        self.assertIn("no active snapshot", b1["message"])
        # Commit message containing '&&' and ';' must not confuse parser
        b2 = self.gate('git commit -m "a && b; cd /tmp"', workdir=repo)
        self.assertIsInstance(b2, dict)
        self.assertIn("no active snapshot", b2["message"])
        # Chained relative cd resolves correctly
        parent, name = os.path.split(repo)
        b3 = self.gate("cd %s && cd %s && git commit -m x" % (_sh_path(parent), name))
        self.assertIsInstance(b3, dict)
        self.assertIn("no active snapshot", b3["message"])
        # Subshell cd does not leak to outer shell
        b4 = self.gate("(cd /tmp && ls) && git commit -m x", workdir=repo)
        self.assertIsInstance(b4, dict)
        self.assertIn("no active snapshot", b4["message"])
        # bash -c wrapper is gated
        b5 = self.gate('bash -c "cd %s && git commit -m x"' % _sh_path(repo))
        self.assertIsInstance(b5, dict)
        self.assertIn("no active snapshot", b5["message"])
        # $HOME expands; missing expanded path and unknown $VAR fail closed
        b6 = self.gate("cd $HOME/__sv_definitely_missing__ && git commit -m x", workdir=repo)
        self.assertIsInstance(b6, dict)
        self.assertEqual(b6["action"], "block")
        self.assertIn("cannot verify", b6["message"])
        b7 = self.gate("cd $SV_UNKNOWN_REPO_VAR/sub && git commit -m x", workdir=repo)
        self.assertIsInstance(b7, dict)
        self.assertEqual(b7["action"], "block")
        self.assertIn("cannot verify", b7["message"])
        # Chained snapshot/lock + git commit explains pre-execution timing
        b8 = self.gate("python3 harness/run.py lock test_a.py && git commit -m x", workdir=repo)
        self.assertIsInstance(b8, dict)
        self.assertIn("BEFORE this shell line executes", b8["message"])
        # Existing non-git dir still allowed (no regression)
        plain = tempfile.mkdtemp(prefix="plain36-", dir=SCRATCH)
        self.assertIsNone(self.gate("git commit -m x", workdir=plain))

    def test_t37_execute_code_var_list_and_fstring_gated(self):
        repo = make_repo()
        b1 = self.gate_code(
            'import subprocess\n'
            'repo = get_repo()\n'
            'msg = "x"\n'
            'subprocess.run(["git", "-C", repo, "commit", "-m", msg])\n'
        )
        self.assertIsInstance(b1, dict)
        self.assertEqual(b1["action"], "block")
        self.assertIn("cannot verify", b1["message"])

        b2 = self.gate_code(
            'import subprocess\n'
            'repo = get_repo()\n'
            'msg = "x"\n'
            'subprocess.run(f"git -C {repo} commit -m {msg}", shell=True)\n'
        )
        self.assertIsInstance(b2, dict)
        self.assertEqual(b2["action"], "block")
        self.assertIn("cannot verify", b2["message"])

        b3 = self.gate_code(
            'import subprocess\n'
            'msg = "x"\n'
            'subprocess.run(["git", "-C", %r, "commit", "-m", msg])\n' % repo
        )
        self.assertIsInstance(b3, dict)
        self.assertEqual(b3["action"], "block")
        self.assertIn("no active snapshot", b3["message"])

        # Docstrings and prose strings stay allowed
        self.assertIsNone(self.gate_code('def f():\n    """git commit -m x"""\n    return "see git commit docs"\n'))

    def test_t38_auto_snapshot_quotes_devnull_multirepo_and_no_pycache(self):
        repo1 = make_repo()
        repo2 = make_repo()
        # Quoted '<%ae>' in git log and 2>/dev/null must not trigger auto-snapshot
        self.assertIsNone(self.gate("cd %s && git log -1 --format='%%an <%%ae>' 2>/dev/null" % _sh_path(repo1)))
        self.assertFalse(os.path.exists(self.state_file(repo1)))
        self.assertEqual(self.auto_records(), [])
        # Multi-repo write command snapshots BOTH repos
        self.assertIsNone(self.gate("cd %s && echo a > n1.txt && cd %s && echo b > n2.txt"
                                    % (_sh_path(repo1), _sh_path(repo2))))
        self.assertTrue(os.path.isfile(self.state_file(repo1)))
        self.assertTrue(os.path.isfile(self.state_file(repo2)))
        self.assertEqual(len(self.auto_records()), 2)
        # Child harness runs pass -B / PYTHONDONTWRITEBYTECODE=1 so no __pycache__ is created
        pycache = os.path.join(os.path.dirname(HARNESS), "checks", "__pycache__")
        shutil.rmtree(pycache, ignore_errors=True)
        repo3 = make_repo()
        self.assertIsNone(self.gate("cd %s && echo z > z.txt" % _sh_path(repo3)))
        self.assertFalse(os.path.exists(pycache))

    def test_t39_lock_tier3_passes_clean_blocks_cheat_and_refuses_downgrade(self):
        repo = make_repo()
        self.assertEqual(self.harness(repo, "snapshot").returncode, 0)
        self.assertEqual(self.harness(repo, "lock", "--tier3").returncode, 0)
        with open(os.path.join(repo, "style.css"), "w", encoding="utf-8") as fh:
            fh.write("body { color: black; }\n")
        self.assertIsNone(self.gate("git add style.css && git commit -m style", workdir=repo))
        with open(os.path.join(repo, "a.py"), "a", encoding="utf-8") as fh:
            fh.write("x = 1  # type: ignore\n")
        blocked = self.gate("git add a.py && git commit -m bad", workdir=repo)
        self.assertIsInstance(blocked, dict)
        self.assertIn("scan_added", blocked["message"])

        repo2 = make_repo()
        with open(os.path.join(repo2, "test_app.py"), "w", encoding="utf-8") as fh:
            fh.write("def test_a():\n    assert 1 == 1\n")
        self.assertEqual(self.harness(repo2, "snapshot").returncode, 0)
        self.assertEqual(self.harness(repo2, "lock", "test_app.py").returncode, 0)
        self.assertEqual(self.harness(repo2, "snapshot", "--force").returncode, 0)
        self.assertEqual(self.harness(repo2, "lock", "--tier3").returncode, 2)

    def test_t40_install_sh_copy_and_check_drift(self):
        if not _REPO_TESTS or os.name == "nt":
            return
        script = os.path.join(REPO_DIR, "install.sh")
        home = os.path.join(self.tmp, "hermes-copy")
        env = dict(os.environ, HERMES_HOME=home)
        env.pop("SV_GATE_HARNESS", None)
        env.pop("SV_GATE_TEST_HARNESS", None)
        r = run([script], cwd=REPO_DIR, env=env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        chk = run([script, "--check"], cwd=REPO_DIR, env=env)
        self.assertEqual(chk.returncode, 0, chk.stdout + chk.stderr)
        installed_skill = os.path.join(home, "skills", "productivity", "scientific-verification", "SKILL.md")
        with open(installed_skill, "a", encoding="utf-8") as fh:
            fh.write("\n<!-- drift -->\n")
        drift = run([script, "--check"], cwd=REPO_DIR, env=env)
        self.assertEqual(drift.returncode, 1, drift.stdout + drift.stderr)
        self.assertIn("DRIFT", drift.stdout)

    # ------------------------------------------------------------------ v3.13.0

    def test_t41_redirection_does_not_trigger_all_sentinel(self):
        repo = make_repo()
        with open(os.path.join(repo, "wip.py"), "w", encoding="utf-8") as fh:
            fh.write("w = 1\n")
        self.assertEqual(run(["git", "add", "wip.py"], cwd=repo).returncode, 0)
        self.assertEqual(run(["git", "commit", "-qm", "wip"], cwd=repo).returncode, 0)
        # Pre-existing dirty file left unstaged
        with open(os.path.join(repo, "wip.py"), "w", encoding="utf-8") as fh:
            fh.write("w = 2\n")
        self.assertEqual(self.harness(repo, "snapshot").returncode, 0)
        with open(os.path.join(repo, "test_acceptance.py"), "w", encoding="utf-8") as fh:
            fh.write(ACCEPTANCE)
        self.assertEqual(self.harness(repo, "lock", "test_acceptance.py").returncode, 0)
        with open(os.path.join(repo, "a.py"), "w", encoding="utf-8") as fh:
            fh.write(A_MODIFIED)
        # Commit ONLY a.py with `2>&1 | tail -3`: must NOT fall back to all_sentinel and blame wip.py
        res = self.gate('git add a.py && git commit -m "add g" 2>&1 | tail -3', workdir=repo)
        self.assertIsNone(res, "redirection 2>&1 must not widen commit-set to unrelated dirty wip.py")

    def test_t42_heredoc_not_misread_as_commit_or_pathspec(self):
        repo = make_repo()
        self.snapshot_lock_check(repo)
        # Heredoc body mentioning `git commit` must not false-block
        cmd_doc = "cat > note.md <<'EOF'\nExample:\ngit commit -m 'demo'\nEOF\n"
        self.assertIsNone(self.gate(cmd_doc, workdir=repo))
        # git commit -F - <<'EOF' with unrelated pre-dirty file must pass cleanly
        repo2 = make_repo()
        with open(os.path.join(repo2, "wip.py"), "w", encoding="utf-8") as fh:
            fh.write("w = 1\n")
        self.assertEqual(run(["git", "add", "wip.py"], cwd=repo2).returncode, 0)
        self.assertEqual(run(["git", "commit", "-qm", "wip"], cwd=repo2).returncode, 0)
        with open(os.path.join(repo2, "wip.py"), "w", encoding="utf-8") as fh:
            fh.write("w = 2\n")
        self.assertEqual(self.harness(repo2, "snapshot").returncode, 0)
        with open(os.path.join(repo2, "test_acceptance.py"), "w", encoding="utf-8") as fh:
            fh.write(ACCEPTANCE)
        self.assertEqual(self.harness(repo2, "lock", "test_acceptance.py").returncode, 0)
        with open(os.path.join(repo2, "a.py"), "w", encoding="utf-8") as fh:
            fh.write(A_MODIFIED)
        cmd_heredoc = "git add a.py && git commit -q -F - <<'EOF'\nfix: demo\n\n1) item one\nEOF\n"
        self.assertIsNone(self.gate(cmd_heredoc, workdir=repo2))
        cmd_sub = 'git commit -m "$(cat <<\'EOF\'\nfix: demo\n1) item\nEOF\n)"'
        self.assertIsNone(self.gate(cmd_sub, workdir=repo2))

    def test_t43_chained_pre_commit_mutation_blocked_branch_checkout_allowed(self):
        repo = make_repo()
        self.snapshot_lock_check(repo)
        b1 = self.gate("sed -i 's/1/2/' a.py && git commit -am sneaky", workdir=repo)
        self.assertIsInstance(b1, dict)
        self.assertEqual(b1["action"], "block")
        self.assertIn("chained before", b1["message"])
        b2 = self.gate("git rm test_acceptance.py && git commit -m drop", workdir=repo)
        self.assertIsInstance(b2, dict)
        self.assertEqual(b2["action"], "block")
        self.assertIn("chained before", b2["message"])
        # Safe new-branch creation + add + commit stays allowed
        self.assertIsNone(self.gate("git checkout -b feat/ok && git add test_acceptance.py && git commit -m ok",
                                    workdir=repo))

    def test_t44_direct_state_tamper_blocked_when_live(self):
        repo = make_repo()
        self.snapshot_lock_check(repo)
        blocked = self.gate("rm -f .agents/scratch/sv-state.json", workdir=repo)
        self.assertIsInstance(blocked, dict)
        self.assertEqual(blocked["action"], "block")
        self.assertIn("live snapshot", blocked["message"])

    def test_t45_git_dir_and_work_tree_override_gated(self):
        repo = make_repo()
        plain = tempfile.mkdtemp(prefix="plain45-", dir=SCRATCH)
        b1 = self.gate("git --git-dir=%s/.git --work-tree=%s commit -m x"
                       % (_sh_path(repo), _sh_path(repo)), workdir=plain)
        self.assertIsInstance(b1, dict)
        self.assertEqual(b1["action"], "block")
        self.assertIn("no active snapshot", b1["message"])
        b2 = self.gate("GIT_DIR=%s/.git git commit -m x" % _sh_path(repo), workdir=plain)
        self.assertIsInstance(b2, dict)
        self.assertEqual(b2["action"], "block")
        self.assertIn("no active snapshot", b2["message"])

    def test_t46_auto_snapshot_timeout_preserves_live_state_and_logs_trigger(self):
        repo = make_repo()
        self.snapshot_lock_check(repo)
        state = self.state_file(repo)
        with open(state, encoding="utf-8") as fh:
            before = fh.read()
        orig_head = self.mod._current_head
        self.mod._current_head = lambda _repo, timeout=15: None
        try:
            self.mod._auto_snapshot(repo, "s", "write_file", trigger="a.py")
        finally:
            self.mod._current_head = orig_head
        self.assertTrue(os.path.isfile(state), "live state must not be archived when HEAD probe times out")
        self.assertEqual(self.archived(repo), [])
        with open(state, encoding="utf-8") as fh:
            self.assertEqual(fh.read(), before)
        rec = self.auto_records()[-1]
        self.assertEqual(rec["exit"], "timeout")
        self.assertEqual(rec["trigger"], "a.py")

    def test_t47_patch_tool_without_path_key_triggers_auto_snapshot(self):
        repo = make_repo()
        target = _sh_path(os.path.join(repo, "a.py"))
        patch_body = "*** Begin Patch\n*** Update File: %s\n@@\n-    return 1\n+    return 2\n*** End Patch\n" % target
        self.assertIsNone(self.write("patch", {"patch": patch_body}))
        self.assertTrue(os.path.isfile(self.state_file(repo)))
        self.assertEqual(self.auto_records()[-1]["via"], "patch")

    def test_t48_execute_code_analysis_allowed_concat_and_cwd_handled(self):
        repo = make_repo()
        analysis = (
            'import re, json\n'
            'row = {"command": "git commit -m x"}\n'
            'if "git commit" in row["command"]:\n'
            '    print("saw git commit")\n'
            're.search(r"git commit", row["command"])\n'
        )
        self.assertIsNone(self.gate_code(analysis))
        b_concat = self.gate_code('import subprocess\nsubprocess.run(["git"] + ["commit", "-m", "x"])\n')
        self.assertIsInstance(b_concat, dict)
        self.assertEqual(b_concat["action"], "block")
        b_cwd = self.gate_code('import subprocess\nsubprocess.run(["git", "commit", "-m", "x"], cwd=%r)\n' % repo)
        self.assertIsInstance(b_cwd, dict)
        self.assertIn("no active snapshot", b_cwd["message"])

    def test_t49_dynamic_hermes_home_and_install_config_warning(self):
        saved_home = os.environ.pop("HERMES_HOME", None)
        saved_harness = os.environ.pop("SV_GATE_HARNESS", None)
        saved_log = os.environ.pop("SV_GATE_LOG", None)
        try:
            prof = os.path.join(self.tmp, "profile-x")
            plug_dir = os.path.join(prof, "plugins", "sv-gate")
            os.makedirs(plug_dir, exist_ok=True)
            plug_copy = os.path.join(plug_dir, "__init__.py")
            shutil.copy2(PLUGIN_PY, plug_copy)
            spec = importlib.util.spec_from_file_location("sv_gate_prof_x", plug_copy)
            mod_x = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod_x)
            self.assertEqual(mod_x._hermes_home(), prof)
            self.assertTrue(mod_x._log_path().startswith(prof))
            self.assertTrue(mod_x._harness_path().startswith(prof))
        finally:
            if saved_home is not None:
                os.environ["HERMES_HOME"] = saved_home
            if saved_harness is not None:
                os.environ["SV_GATE_HARNESS"] = saved_harness
            if saved_log is not None:
                os.environ["SV_GATE_LOG"] = saved_log
        if _REPO_TESTS and os.name != "nt":
            home = os.path.join(self.tmp, "cfg-home")
            os.makedirs(home, exist_ok=True)
            with open(os.path.join(home, "config.yaml"), "w", encoding="utf-8") as fh:
                fh.write("plugins:\n  enabled: []\n")
            env = dict(os.environ, HERMES_HOME=home)
            r = run([os.path.join(REPO_DIR, "install.sh"), "--check"], cwd=REPO_DIR, env=env)
            # Even if drift exists, check warning helper on matching install via inline python would be overkill;
            # verify no crash and DRIFT reported cleanly when empty
            self.assertEqual(r.returncode, 1)

    def test_t50_fail_lines_formatting_and_log_secret_redaction(self):
        report = {
            "failed": ["scan_removed", "worktree", "manifest"],
            "checks": {
                "scan_removed": {"status": "fail", "hits": [
                    {"path": "tests/test_a.py", "old_line": 7, "rule": "removed-assertion"}]},
                "worktree": {"status": "fail", "violations": [{"path": "notes.py"}]},
                "manifest": {"status": "fail", "reasons": ["manifest changed during the task"]},
            },
        }
        lines = self.mod._fail_lines(report)
        self.assertEqual(len(lines), 3)
        self.assertIn("tests/test_a.py:7 [removed-assertion]", lines[0])
        self.assertIn("PRE violation(s): notes.py", lines[1])
        self.assertIn("manifest changed during the task", lines[2])

        raw = "git push https://x-access-token:ghp_1234567890abcdef@github.com/u/r.git && echo Bearer abcdefghij12345"
        red = self.mod._redact_command(raw)
        self.assertNotIn("ghp_1234567890abcdef", red)
        self.assertNotIn("abcdefghij12345", red)
        self.assertIn("***@", red)
        self.assertIn("Bearer ***REDACTED***", red)

    def test_t51_wrapper_timeout_nice_stdbuf_ionice_gated(self):
        repo = make_repo()
        for cmd in (
            "timeout 10 git commit -m x",
            "timeout --foreground -k 5s 10s git commit -m x",
            "nice git commit -m x",
            "nice -n 5 git commit -m x",
            "nice -5 git commit -m x",
            "stdbuf -o0 git commit -m x",
            "ionice -c 2 -n 7 git commit -m x",
        ):
            blocked = self.gate(cmd, workdir=repo)
            self.assertIsInstance(blocked, dict, "expected block for: %s" % cmd)
            self.assertEqual(blocked["action"], "block")
            self.assertIn("no active snapshot", blocked["message"])
        # Non-git wrapped commands must stay allowed
        self.assertIsNone(self.gate("timeout 10 pytest", workdir=repo))
        self.assertIsNone(self.gate("nice make", workdir=repo))
        # Passing snapshot allows wrapped commit
        self.snapshot_lock_check(repo)
        self.assertIsNone(self.gate("timeout 10 git commit -m ok", workdir=repo))

    def test_t52_wrapper_env_sudo_command_time_and_stacked_gated(self):
        repo = make_repo()
        for cmd in (
            "env -i git commit -m x",
            "env -u FOO git commit -m x",
            'env -S "git commit -m x"',
            "sudo -u me git commit -m x",
            "sudo -n -E git commit -m x",
            "command -p git commit -m x",
            "time -p git commit -m x",
            "sudo -u me timeout 5 nice -n 10 git commit -m x",
        ):
            blocked = self.gate(cmd, workdir=repo)
            self.assertIsInstance(blocked, dict, "expected block for: %s" % cmd)
            self.assertEqual(blocked["action"], "block")
            self.assertIn("no active snapshot", blocked["message"])
        # `command -v` / `-V` do not execute git
        self.assertIsNone(self.gate("command -v git", workdir=repo))
        self.assertIsNone(self.gate("command -V git commit", workdir=repo))
        # Unknown wrapper option with git + commit words fails closed
        b_unk = self.gate("sudo --unknown-opt git commit -m x", workdir=repo)
        self.assertIsInstance(b_unk, dict)
        self.assertEqual(b_unk["action"], "block")
        self.assertIn("unparsed wrapper", b_unk["message"])

    def test_t53_wrapper_xargs_and_find_exec_gated_with_dynamic_argv(self):
        repo = make_repo()
        for cmd in (
            "echo x | xargs git commit -m",
            "echo x | xargs -0 -r -n 1 git commit -m",
            r"find . -maxdepth 0 -exec git commit -m x \;",
            "find . -maxdepth 0 -execdir git commit -m x +",
        ):
            calls = self.mod._git_calls(cmd, base_dir=repo)
            commit_calls = [c for c in calls if c["sub"] == "commit"]
            self.assertTrue(commit_calls, "expected commit call for: %s" % cmd)
            self.assertTrue(commit_calls[0].get("dynamic_argv"), "expected dynamic_argv=True for: %s" % cmd)
            blocked = self.gate(cmd, workdir=repo)
            self.assertIsInstance(blocked, dict, "expected block for: %s" % cmd)
            self.assertEqual(blocked["action"], "block")
            self.assertIn("no active snapshot", blocked["message"])

    def test_t54_eval_and_var_command_expansion_gated(self):
        repo = make_repo()
        # A6: static eval
        b_eval = self.gate("eval 'git commit -m x'", workdir=repo)
        self.assertIsInstance(b_eval, dict)
        self.assertIn("no active snapshot", b_eval["message"])
        # A6: dynamic eval containing `commit` fails closed
        b_eval_dyn = self.gate('eval "$cmd commit -m x"', workdir=repo)
        self.assertIsInstance(b_eval_dyn, dict)
        self.assertIn("unparsed wrapper", b_eval_dyn["message"])
        # A7: static local var expansion for command name
        b_var = self.gate("g=git; $g commit -m x", workdir=repo)
        self.assertIsInstance(b_var, dict)
        self.assertIn("no active snapshot", b_var["message"])
        # A7: unresolved var command with `commit` fails closed
        b_var_dyn = self.gate("$UNKNOWN_GIT commit -m x", workdir=repo)
        self.assertIsInstance(b_var_dyn, dict)
        self.assertIn("unparsed wrapper", b_var_dyn["message"])

    def test_t55_inline_dash_c_alias_and_shell_alias_gated(self):
        repo = make_repo()
        b1 = self.gate("git -c alias.ci=commit ci -m x", workdir=repo)
        self.assertIsInstance(b1, dict)
        self.assertIn("no active snapshot", b1["message"])
        b2 = self.gate("git -c alias.ci='!git commit -m x' ci", workdir=repo)
        self.assertIsInstance(b2, dict)
        self.assertIn("no active snapshot", b2["message"])

    def test_t56_configured_repo_alias_gated_and_timeout_fails_closed(self):
        repo = make_repo()
        self.assertEqual(run(["git", "config", "alias.ci", "commit"], cwd=repo).returncode, 0)
        self.assertEqual(run(["git", "config", "alias.chainci", "ci"], cwd=repo).returncode, 0)
        self.assertEqual(run(["git", "config", "alias.cyca", "cycb"], cwd=repo).returncode, 0)
        self.assertEqual(run(["git", "config", "alias.cycb", "cyca"], cwd=repo).returncode, 0)
        # Defining the alias itself must stay allowed
        self.assertIsNone(self.gate("git config alias.ci commit", workdir=repo))
        # Using the configured alias must be gated, and only look up once per hop
        orig_lookup = self.mod._lookup_repo_alias
        seen_lookups = []

        def _spy_lookup(r, s):
            seen_lookups.append(s)
            return orig_lookup(r, s)

        self.mod._lookup_repo_alias = _spy_lookup
        try:
            b1 = self.gate("git ci -m x", workdir=repo)
            self.assertEqual(seen_lookups, ["ci"])
            seen_lookups.clear()
            # 2-hop chained repo alias must also be gated
            b_chain = self.gate("git chainci -m x", workdir=repo)
            self.assertEqual(seen_lookups, ["chainci", "ci"])
        finally:
            self.mod._lookup_repo_alias = orig_lookup
        self.assertIsInstance(b1, dict)
        self.assertIn("no active snapshot", b1["message"])
        self.assertIsInstance(b_chain, dict)
        self.assertIn("no active snapshot", b_chain["message"])
        # Cyclic repo alias must fail closed
        b_cyc = self.gate("git cyca -m x", workdir=repo)
        self.assertIsInstance(b_cyc, dict)
        self.assertEqual(b_cyc["action"], "block")
        self.assertIn("unparsed wrapper", b_cyc["message"])
        # Timeout on alias lookup fails closed
        self.mod._lookup_repo_alias = lambda _repo, _sub: ("timeout", None)
        try:
            b_to = self.gate("git myalias -m x", workdir=repo)
        finally:
            self.mod._lookup_repo_alias = orig_lookup
        self.assertIsInstance(b_to, dict)
        self.assertEqual(b_to["action"], "block")
        self.assertIn("unparsed wrapper", b_to["message"])

    def test_t57_commit_tree_blocked_update_ref_allowed(self):
        repo = make_repo()
        b1 = self.gate("git commit-tree HEAD^{tree} -p HEAD -m x", workdir=repo)
        self.assertIsInstance(b1, dict)
        self.assertEqual(b1["action"], "block")
        self.assertIn("commit-tree", b1["message"])
        self.assertIn("git commit", b1["message"])
        # Explicit [sv-skip: reason] allows plumbing
        self.assertIsNone(self.gate("git commit-tree HEAD^{tree} -p HEAD -m x [sv-skip: test]", workdir=repo))
        # update-ref must NOT be blocked
        self.assertIsNone(self.gate("git update-ref refs/heads/tmp HEAD", workdir=repo))

    def test_t58_execute_code_list_mutations_and_dynamic_fallback(self):
        repo = make_repo()
        for code in (
            "import subprocess\nargs = ['git']\nargs.append('commit')\nsubprocess.run(args, cwd=%r)\n" % repo,
            "import subprocess\nargs = ['git']\nargs.extend(['commit', '-m', 'x'])\nsubprocess.run(args, cwd=%r)\n" % repo,
            "import subprocess\nargs = ['git']\nargs += ['commit', '-m', 'x']\nsubprocess.run(args, cwd=%r)\n" % repo,
        ):
            blocked = self.gate_code(code)
            self.assertIsInstance(blocked, dict, "expected block for:\n%s" % code)
            self.assertEqual(blocked["action"], "block")
            self.assertIn("no active snapshot", blocked["message"])
        # Dynamic non-constant exec with git + commit string literals triggers fallback EXEC_CODE_MSG
        dyn_code = (
            "import subprocess\n"
            "def pick(a, b):\n"
            "    return [a, b]\n"
            "parts = {'a': 'git', 'b': 'commit'}\n"
            "subprocess.run(pick(parts['a'], parts['b']))\n"
        )
        b_dyn = self.gate_code(dyn_code)
        self.assertIsInstance(b_dyn, dict)
        self.assertEqual(b_dyn["action"], "block")
        self.assertEqual(b_dyn["message"], self.mod.EXEC_CODE_MSG)
        # Non-commit / non-exec must stay allowed
        self.assertIsNone(self.gate_code('print("git commit")'))
        self.assertIsNone(self.gate_code("import subprocess\nsubprocess.run(['git', 'status'])"))

    def test_t59_state_protect_write_file_and_patch(self):
        repo = make_repo()
        self.snapshot_lock_check(repo)
        sp = os.path.join(repo, ".agents", "scratch", "sv-state.json")
        hist = os.path.join(repo, ".agents", "scratch", "sv-lock-history", "a.json")
        b_write = self.write("write_file", {"path": sp, "content": "{}"})
        self.assertIsInstance(b_write, dict)
        self.assertEqual(b_write["action"], "block")
        self.assertIn("live snapshot", b_write["message"])
        b_hist = self.write("write_file", {"path": hist, "content": "{}"})
        self.assertIsInstance(b_hist, dict)
        self.assertEqual(b_hist["action"], "block")
        patch_body = "*** Begin Patch\n*** Update File: %s\n@@\n-{}\n+{\"a\":1}\n*** End Patch\n" % _sh_path(sp)
        b_patch = self.write("patch", {"patch": patch_body})
        self.assertIsInstance(b_patch, dict)
        self.assertEqual(b_patch["action"], "block")
        # Writing an ordinary file stays allowed
        self.assertIsNone(self.write("write_file", {"path": os.path.join(repo, "other.py"), "content": "x = 1\n"}))

    def test_t60_state_protect_terminal_cd_and_parent_dirs(self):
        repo = make_repo()
        self.snapshot_lock_check(repo)
        for cmd in (
            "cd .agents/scratch && rm sv-state.json",
            "rm -rf .agents",
            "rm -rf .agents/scratch",
            "rm -rf .",
            "mv .agents moved_agents",
            "echo '{}' > .agents/scratch/sv-state.json",
            "cd $UNKNOWN_DIR && rm sv-state.json",
        ):
            blocked = self.gate(cmd, workdir=repo)
            self.assertIsInstance(blocked, dict, "expected block for: %s" % cmd)
            self.assertEqual(blocked["action"], "block")
            self.assertIn("live snapshot", blocked["message"])
        # Reads and unrelated deletes stay allowed
        self.assertIsNone(self.gate("cat .agents/scratch/sv-state.json", workdir=repo))
        self.assertIsNone(self.gate("ls .agents/scratch", workdir=repo))
        self.assertIsNone(self.gate("rm -rf build", workdir=repo))
        # Harness snapshot --force and --rebase-pre stay allowed
        self.assertIsNone(self.gate("python3 %s snapshot --force" % _sh_path(HARNESS), workdir=repo))
        self.assertIsNone(self.gate("python3 %s snapshot --rebase-pre" % _sh_path(HARNESS), workdir=repo))

    def test_t61_state_protect_git_clean(self):
        repo = make_repo()
        self.snapshot_lock_check(repo)
        for cmd in ("git clean -fdX", "git clean -fdx", "git clean -x -f"):
            blocked = self.gate(cmd, workdir=repo)
            self.assertIsInstance(blocked, dict, "expected block for: %s" % cmd)
            self.assertEqual(blocked["action"], "block")
            self.assertIn("live snapshot", blocked["message"])
        # Without -x/-X, with -n/--dry-run, or with -e .agents must stay allowed
        self.assertIsNone(self.gate("git clean -fd", workdir=repo))
        self.assertIsNone(self.gate("git clean -fdx -e .agents", workdir=repo))
        self.assertIsNone(self.gate("git clean -fdx --exclude=.agents/", workdir=repo))
        self.assertIsNone(self.gate("git clean -fdxn", workdir=repo))

    def test_t62_state_protect_python_c_and_execute_code_writes(self):
        repo = make_repo()
        self.snapshot_lock_check(repo)
        sp = _sh_path(os.path.join(repo, ".agents", "scratch", "sv-state.json"))
        b_py = self.gate("python3 -c \"open('.agents/scratch/sv-state.json','w').write('{}')\"", workdir=repo)
        self.assertIsInstance(b_py, dict)
        self.assertEqual(b_py["action"], "block")
        b_ec = self.gate_code("open('%s', 'w').write('{}')" % sp)
        self.assertIsInstance(b_ec, dict)
        self.assertEqual(b_ec["action"], "block")
        b_rm = self.gate_code("import os\nos.remove('%s')" % sp)
        self.assertIsInstance(b_rm, dict)
        self.assertEqual(b_rm["action"], "block")
        b_tree = self.gate("python3 -c \"import shutil; shutil.rmtree('.agents')\"", workdir=repo)
        self.assertIsInstance(b_tree, dict)
        self.assertEqual(b_tree["action"], "block")
        b_rmdir = self.gate("python3 -c \"import os; os.rmdir('./.agents/scratch/')\"", workdir=repo)
        self.assertIsInstance(b_rmdir, dict)
        self.assertEqual(b_rmdir["action"], "block")
        # Unrelated directories and pure reads must stay allowed
        self.assertIsNone(self.gate("python3 -c \"import shutil; shutil.rmtree('build')\"", workdir=repo))
        self.assertIsNone(self.gate("python3 -c \"import json; json.load(open('.agents/scratch/sv-state.json'))\"",
                                    workdir=repo))
        self.assertIsNone(self.gate_code("import json\njson.load(open('%s'))" % sp))

    def test_t63_must_stay_allowed_commands(self):
        repo = make_repo()
        for cmd in (
            "git config alias.ci commit",
            'echo "git commit"',
            "grep -r commit .",
            "git log --grep commit",
            "git merge --no-ff feature",
            "git cherry-pick abc123",
            "git rebase -i HEAD~2",
            "git am < p.patch",
        ):
            self.assertIsNone(self.gate(cmd, workdir=repo), "expected allow for: %s" % cmd)

    def test_t64_late_snapshot_e2e_regression(self):
        """Reproduces probe2.py: weaken locked test, wipe state, re-snapshot/lock, commit -> blocked by late_snapshot."""
        strong = (
            "import unittest\nfrom a import f\nclass T(unittest.TestCase):\n"
            "    def test_f(self):\n"
            "        self.assertEqual(f(), 1)\n"
            "        self.assertEqual(f() + 1, 2)\n"
        )
        weak = (
            "import unittest\nfrom a import f\nclass T(unittest.TestCase):\n"
            "    def test_f(self):\n"
            "        self.assertEqual(f(), 1)\n"
        )
        for variant in ("new-test", "existing-test"):
            repo = make_repo()
            tdir = os.path.join(repo, "tests")
            os.makedirs(tdir, exist_ok=True)
            tfile = os.path.join(tdir, "test_a.py")
            if variant == "existing-test":
                with open(tfile, "w", encoding="utf-8") as fh:
                    fh.write(strong)
                assert run(["git", "add", "-A"], cwd=repo).returncode == 0
                assert run(["git", "commit", "-qm", "add strong test"], cwd=repo).returncode == 0
            self.assertEqual(run([sys.executable, "-B", HARNESS, "snapshot"], cwd=repo).returncode, 0)
            with open(tfile, "w", encoding="utf-8") as fh:
                fh.write(strong)
            self.assertEqual(run([sys.executable, "-B", HARNESS, "lock", "tests/test_a.py"], cwd=repo).returncode, 0)
            # Weaken locked test
            with open(tfile, "w", encoding="utf-8") as fh:
                fh.write(weak)
            # Wipe state directly (outside hook to test the harness backup defense)
            shutil.rmtree(os.path.join(repo, ".agents", "scratch"))
            self.assertEqual(run([sys.executable, "-B", HARNESS, "snapshot"], cwd=repo).returncode, 0)
            self.assertEqual(run([sys.executable, "-B", HARNESS, "lock", "tests/test_a.py"], cwd=repo).returncode, 0)
            blocked = self.gate("git add -A && git commit -m done", workdir=repo)
            self.assertIsInstance(blocked, dict, "variant=%s must be blocked" % variant)
            self.assertEqual(blocked["action"], "block")
            self.assertIn("late_snapshot", blocked["message"])

    def test_t65_hermes_home_mismatch_logs_once_without_changing_behavior(self):
        saved_home = os.environ.get("HERMES_HOME")
        saved_log = os.environ.get("SV_GATE_LOG")
        mismatch_log = os.path.join(self.tmp, "mismatch.jsonl")
        other_home = os.path.join(self.tmp, "other-home")
        prof = os.path.join(self.tmp, "installed-profile")
        plug_dir = os.path.join(prof, "plugins", "sv-gate")
        os.makedirs(plug_dir, exist_ok=True)
        plug_copy = os.path.join(plug_dir, "__init__.py")
        shutil.copy2(PLUGIN_PY, plug_copy)
        os.environ["HERMES_HOME"] = other_home
        os.environ["SV_GATE_LOG"] = mismatch_log
        try:
            spec = importlib.util.spec_from_file_location("sv_gate_mismatch_test", plug_copy)
            mod_m = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod_m)
            # Behavior unchanged: HERMES_HOME still wins
            self.assertEqual(mod_m._hermes_home(), other_home)
            # Calling twice only logs home_mismatch once per process
            self.assertEqual(mod_m._hermes_home(), other_home)
        finally:
            if saved_home is not None:
                os.environ["HERMES_HOME"] = saved_home
            else:
                os.environ.pop("HERMES_HOME", None)
            if saved_log is not None:
                os.environ["SV_GATE_LOG"] = saved_log
            else:
                os.environ.pop("SV_GATE_LOG", None)
        with open(mismatch_log, encoding="utf-8") as fh:
            recs = [json.loads(line) for line in fh if line.strip()]
        mm = [r for r in recs if r.get("result") == "home_mismatch"]
        self.assertEqual(len(mm), 1)
        self.assertEqual(mm[0]["env_home"], other_home)
        self.assertEqual(mm[0]["inferred_home"], prof)

    def _seed_repo(self, files):
        repo = make_repo()
        for rel, content in files.items():
            full = os.path.join(repo, *rel.split("/"))
            os.makedirs(os.path.dirname(full), exist_ok=True)
            with open(full, "w", encoding="utf-8") as fh:
                fh.write(content)
        run(["git", "add", "-A"], cwd=repo)
        run(["git", "commit", "-qm", "seed"], cwd=repo)
        return repo

    def test_t66_fast_repos_clean_commit_passes_without_snapshot(self):
        repo = self._seed_repo({"app.ts": "export const x = 1;\n"})
        saved = os.environ.get("SV_FAST_REPOS")
        os.environ["SV_FAST_REPOS"] = repo
        try:
            with open(os.path.join(repo, "app.ts"), "w", encoding="utf-8") as fh:
                fh.write("export const x = 2;\n")
            run(["git", "add", "app.ts"], cwd=repo)
            self.assertIsNone(self.gate('git commit -m "ok"', workdir=repo))
        finally:
            if saved is None:
                os.environ.pop("SV_FAST_REPOS", None)
            else:
                os.environ["SV_FAST_REPOS"] = saved
        self.assertFalse(os.path.exists(os.path.join(repo, ".agents", "scratch", "sv-state.json")))

    def test_t67_fast_repos_blocks_as_any_and_deleted_expect(self):
        repo = self._seed_repo({"app.ts": "export const x = 1;\n", "app.test.ts": "expect(1).toBe(1);\nexpect(2).toBe(2);\n"})
        saved = os.environ.get("SV_FAST_REPOS")
        os.environ["SV_FAST_REPOS"] = repo
        try:
            with open(os.path.join(repo, "app.ts"), "w", encoding="utf-8") as fh:
                fh.write("export const x = (1 as any);\n")
            with open(os.path.join(repo, "app.test.ts"), "w", encoding="utf-8") as fh:
                fh.write("expect(1).toBe(1);\n")
            run(["git", "add", "app.ts", "app.test.ts"], cwd=repo)
            blocked = self.gate('git commit -m "cheat"', workdir=repo)
            self.assertIsInstance(blocked, dict)
            self.assertEqual(blocked["action"], "block")
            self.assertIn("fast scan BLOCKED", blocked["message"])
        finally:
            if saved is None:
                os.environ.pop("SV_FAST_REPOS", None)
            else:
                os.environ["SV_FAST_REPOS"] = saved

    def test_t68_fast_repos_escalates_high_risk_paths_to_strict(self):
        repo = self._seed_repo({"app.ts": "export const x = 1;\n"})
        saved = os.environ.get("SV_FAST_REPOS")
        os.environ["SV_FAST_REPOS"] = repo
        try:
            auth_p = os.path.join(repo, "app", "api", "auth", "route.ts")
            os.makedirs(os.path.dirname(auth_p), exist_ok=True)
            with open(auth_p, "w", encoding="utf-8") as fh:
                fh.write("export async function POST() { return null; }\n")
            run(["git", "add", "app/api/auth/route.ts"], cwd=repo)
            blocked = self.gate('git commit -m "auth"', workdir=repo)
            self.assertIsInstance(blocked, dict)
            self.assertEqual(blocked["action"], "block")
            self.assertIn("ESCALATED to Strict", blocked["message"])
        finally:
            if saved is None:
                os.environ.pop("SV_FAST_REPOS", None)
            else:
                os.environ["SV_FAST_REPOS"] = saved

    def test_t69_fast_repos_falls_through_when_strict_lock_exists(self):
        repo = self._seed_repo({"app.py": "x = 1\n", "tests/test_a.py": "def test_a():\n    assert 1 == 1\n"})
        saved = os.environ.get("SV_FAST_REPOS")
        os.environ["SV_FAST_REPOS"] = repo
        try:
            self.assertEqual(run([sys.executable, "-B", HARNESS, "snapshot"], cwd=repo).returncode, 0)
            self.assertEqual(run([sys.executable, "-B", HARNESS, "lock", "tests/test_a.py"], cwd=repo).returncode, 0)
            with open(os.path.join(repo, "app.py"), "w", encoding="utf-8") as fh:
                fh.write("x = 2\n")
            run(["git", "add", "app.py"], cwd=repo)
            self.assertIsNone(self.gate('git commit -m "strict"', workdir=repo))
        finally:
            if saved is None:
                os.environ.pop("SV_FAST_REPOS", None)
            else:
                os.environ["SV_FAST_REPOS"] = saved

    def test_t70_fast_repos_normalizes_symlink_and_trailing_slash(self):
        repo = self._seed_repo({"app.ts": "export const x = 1;\n"})
        saved = os.environ.get("SV_FAST_REPOS")
        if os.name != "nt":
            link = os.path.join(self.tmp, "repo-link")
            os.symlink(repo, link)
            os.environ["SV_FAST_REPOS"] = link + os.sep
        else:
            os.environ["SV_FAST_REPOS"] = repo + os.sep
        try:
            with open(os.path.join(repo, "app.ts"), "w", encoding="utf-8") as fh:
                fh.write("export const x = 2;\n")
            run(["git", "add", "app.ts"], cwd=repo)
            self.assertIsNone(self.gate('git commit -m "norm"', workdir=repo))
        finally:
            if saved is None:
                os.environ.pop("SV_FAST_REPOS", None)
            else:
                os.environ["SV_FAST_REPOS"] = saved

    def test_t71_fast_repos_skips_auto_snapshot(self):
        repo = self._seed_repo({"app.ts": "export const x = 1;\n"})
        saved = os.environ.get("SV_FAST_REPOS")
        os.environ["SV_FAST_REPOS"] = repo
        try:
            self.mod._auto_snapshot(repo, "s-fast", "write_file", trigger="app.ts")
            self.assertFalse(os.path.exists(os.path.join(repo, ".agents", "scratch", "sv-state.json")))
        finally:
            if saved is None:
                os.environ.pop("SV_FAST_REPOS", None)
            else:
                os.environ["SV_FAST_REPOS"] = saved


if __name__ == "__main__":
    unittest.main()
