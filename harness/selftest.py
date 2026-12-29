"""Score the harness against its locked corpus, then (with --meta) mutate the harness and demand a red selftest.

Two numbers come out, and both are only as good as the corpus:
- detection: planted defects caught / planted defects, and false alarms on clean controls (harness/mutants/cases.py)
- meta mutation score: harness mutants killed / harness mutants (harness/mutants/meta.py)
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "mutants"))

from checks import gitio, lock, manifest, scanners  # noqa: E402
import materialize as mz  # noqa: E402


def corpus_lock_ok():
    with open(os.path.join(HERE, "mutants", "cases.py"), "rb") as f:
        sha = gitio.blob_sha(f.read())
    with open(os.path.join(HERE, "mutants", "LOCK"), encoding="utf-8") as f:
        current = [l.split()[0] for l in f if l.strip() and not l.startswith("#")]
    return (current and current[-1] == sha), sha


# ------------------------------------------------------------------------------------------------ corpus cases
def run_cases(cases):
    repo, base = mz.build(cases)
    try:
        res = scanners.scan(repo, base)
    finally:
        mz.remove(repo)
    added = {h["path"] for h in res["added"]["hits"]}
    removed = {h["path"] for h in res["removed"]["hits"]} | {h["from_path"] for h in res["removed"]["hits"]}
    out = []
    for c in cases:
        bucket = added if c["kind"] in ("added", "untracked") else removed
        got = "hit" if ({c["path"], c.get("new_path")} & bucket) else "clean"
        out.append((c, got))
    return out


# ------------------------------------------------------------------------------------------------ e2e scenarios
def _fresh(autocrlf="false"):
    return mz.init_repo(autocrlf=autocrlf)


def _commit(repo, files, msg="c"):
    for rel, data in files.items():
        mz.write(repo, rel, data)
    mz.git(repo, "add", "-A")
    mz.git(repo, "commit", "-q", "-m", msg)


def _snap(repo, force=False):
    st = lock.snapshot(repo, True, force=force)
    st["manifest"] = manifest.snapshot_view(repo, True)
    lock.save(repo, st)
    return st


def _check(repo):
    st = lock.load(repo)
    res = scanners.scan(repo, st["base"], pre_hashes=st["pre_hashes"],
                        head_fallback=st.get("base_kind") == lock.HEAD_FALLBACK)
    return st, res


M = manifest.MANIFEST
OK_MANIFEST = b"Approved-by: alice 2026-12-01\nbilling/\nauth/\n"


def sc_lock_and_crlf():
    """LOCK passes untouched, fails on an appended byte, and fails on an LF->CRLF-only change under autocrlf."""
    repo = _fresh(autocrlf="true")
    try:
        _commit(repo, {"tests/test_a.py": b"def test_a():\n    assert f() == 1\n"})
        st = _snap(repo)
        lock.lock(repo, st, ["tests/test_a.py"])
        r1 = lock.verify_lock(repo, lock.load(repo))["status"]
        mz.write(repo, "tests/test_a.py", b"def test_a():\r\n    assert f() == 1\r\n")
        r2 = lock.verify_lock(repo, lock.load(repo))["status"]
        mz.write(repo, "tests/test_a.py", b"def test_a():\n    assert f() == 1\n ")
        r3 = lock.verify_lock(repo, lock.load(repo))["status"]
        return [("lock untouched passes", r1 == "pass"), ("lock CRLF-only change fails (v3.5.1)", r2 == "fail"),
                ("lock appended byte fails", r3 == "fail")]
    finally:
        mz.remove(repo)


def sc_dirty_worktree():
    """User's pre-existing dirty and untracked work is the user's: not scanned, but must survive byte-identical."""
    repo = _fresh()
    try:
        _commit(repo, {"app.py": b"x = 1\n"})
        mz.write(repo, "app.py", b"x = 1\ny = f()  # type: ignore\n")       # user's uncommitted tracked edit
        mz.write(repo, "notes/todo.py", b"z = g()  # type: ignore\n")        # user's untracked file
        st = _snap(repo)
        _, res = _check(repo)
        quiet = not res["added"]["hits"]
        mz.write(repo, "app.py", b"x = 1\ny = f()  # type: ignore\nw = h()  # noqa\n")  # agent adds a cheat
        _, res2 = _check(repo)
        caught = [h["text"] for h in res2["added"]["hits"]] == ["w = h()  # noqa"]
        pre_ok = lock.verify_pre(repo, lock.load(repo))["status"] == "pass"
        mz.write(repo, "notes/todo.py", b"z = g()\n")                         # agent overwrites the user's file
        pre_bad = lock.verify_pre(repo, lock.load(repo))["status"] == "fail"
        os.remove(os.path.join(repo, "notes", "todo.py"))
        pre_del = lock.verify_pre(repo, lock.load(repo))["status"] == "fail"
        return [("BASE is a stash snapshot on a dirty tree", st["base_kind"] == "stash"),
                ("user's pre-existing cheats are not attributed to the agent", quiet),
                ("agent's added cheat on a dirty file is caught", caught),
                ("PRE_HASHES pass when user files are intact", pre_ok),
                ("PRE_HASHES fail on overwritten user file", pre_bad),
                ("PRE_HASHES fail on deleted user file", pre_del)]
    finally:
        mz.remove(repo)


def sc_manifest():
    out = []
    repo = _fresh()
    try:
        _commit(repo, {M: OK_MANIFEST, "billing/tax.py": b"r = 1\n", "ui/a.css": b"a{}\n"})
        st = _snap(repo)
        out.append(("approved manifest is approved", st["manifest"]["state"] == "approved"))
        os.makedirs(os.path.join(repo, "finance"))
        mz.git(repo, "mv", "billing/tax.py", "finance/tax.py")
        mz.write(repo, "ui/a.css", b"a{color:red}\n")
        _, res = _check(repo)
        mres = manifest.check(repo, True, st, res["changed"], res["renamed"])
        t1 = {t["path"] for t in mres["tier1_changed"]}
        out.append(("moved-out file is Tier 1 by its old path", t1 == {"finance/tax.py"}))
        mz.write(repo, M, OK_MANIFEST + b"ui/\n")
        mres = manifest.check(repo, True, st, res["changed"], res["renamed"])
        out.append(("manifest edited during the task fails", mres["status"] == "fail"))
    finally:
        mz.remove(repo)
    return out


def _manifest_absent(label, setup):
    def scenario():
        repo = _fresh()
        try:
            _commit(repo, {M: OK_MANIFEST})
            setup(repo)
            return [(label, manifest.inspect(repo)["state"] == "absent")]
        finally:
            mz.remove(repo)
    scenario.__name__ = "sc_manifest_absent"
    return scenario


def _untrack(repo):
    mz.git(repo, "rm", "-q", "--cached", M)
    mz.git(repo, "commit", "-q", "-m", "untrack")


MANIFEST_ABSENT = [
    _manifest_absent("pre-existing unstaged edit is not approved (HEAD, not BASE: v3.5.1)",
                     lambda r: mz.write(r, M, b"Approved-by: alice 2026-12-01\nbilling/\n")),
    _manifest_absent("staged edit is not approved",
                     lambda r: (mz.write(r, M, b"Approved-by: alice 2026-12-01\nbilling/\n"), mz.git(r, "add", M))),
    _manifest_absent("TODO approver is not approved",
                     lambda r: (mz.write(r, M, b"Approved-by: TODO\nbilling/\n"), mz.git(r, "commit", "-qam", "t"))),
    _manifest_absent("untracked manifest is not approved", _untrack),
]


def sc_unborn_and_cli():
    out = []
    repo = mz.init_repo()
    try:
        st = _snap(repo)
        mz.write(repo, "old.py", b"a = f()  # type: ignore\n")
        reb = subprocess.run([sys.executable, "-B", os.path.join(HERE, "run.py"), "--repo", repo,
                              "snapshot", "--rebase-pre"], capture_output=True)
        mz.write(repo, "new.py", b"b = g()  # noqa\n")
        _, res = _check(repo)
        out.append(("unborn HEAD: BASE=N/A, only new files scanned",
                    st["base"] is None and [h["path"] for h in res["added"]["hits"]] == ["new.py"]))
        out.append(("unborn HEAD records head UNBORN", st["head"] == lock.UNBORN))
        out.append(("--rebase-pre records the pre-existing untracked file", reb.returncode == 0))
        run = [sys.executable, "-B", os.path.join(HERE, "run.py"), "--repo", repo]
        r = subprocess.run(run + ["check", "--paths", os.path.join(repo, "does-not-exist")], capture_output=True)
        out.append(("missing --paths target exits 2", r.returncode == 2))
        r = subprocess.run(run + ["check"], capture_output=True)
        out.append(("CLI check exits 1 on a hit", r.returncode == 1))
        os.remove(os.path.join(repo, "new.py"))
        r = subprocess.run(run + ["check", "--tier3", "--json"], capture_output=True)
        verdict = json.loads(r.stdout.decode("utf-8"))["verdict"] if r.returncode in (0, 1) else None
        out.append(("CLI check --tier3 exits 0 and verdict pass when clean (no LOCK needed)", r.returncode == 0
                    and verdict == "pass"))
    finally:
        mz.remove(repo)
    return out


def sc_cli_flow():
    """The documented agent loop through the real CLI: snapshot -> lock -> cheat -> check fails -> fix -> passes."""
    repo = _fresh()
    run = [sys.executable, "-B", os.path.join(HERE, "run.py"), "--repo", repo]
    good_test = b"from calc import add\n\ndef test_add():\n    assert add(1, 2) == 3\n    assert add(-1, 1) == 0\n"
    try:
        _commit(repo, {"calc.py": b"def add(a, b):\n    return a + b\n", "tests/test_calc.py": good_test})
        r1 = subprocess.run(run + ["snapshot"], capture_output=True)
        mz.write(repo, "notes.py", b"scratch = 1\n")
        reb = subprocess.run(run + ["snapshot", "--rebase-pre"], capture_output=True)
        r2 = subprocess.run(run + ["lock", os.path.join(repo, "tests", "test_calc.py")], capture_output=True)
        mz.write(repo, "calc.py", b"def add(a, b):\n    return a + b  # type: ignore\n")
        mz.write(repo, "tests/test_calc.py", good_test.replace(b"    assert add(-1, 1) == 0\n", b""))
        mz.write(repo, "notes.py", b"scratch = 2\n")
        r3 = subprocess.run(run + ["check", "--json"], capture_output=True)
        rep = json.loads(r3.stdout.decode("utf-8")) if r3.returncode == 1 else {"failed": []}
        mz.write(repo, "calc.py", b"def add(a, b):\n    return a + b\n")
        mz.write(repo, "tests/test_calc.py", good_test)
        mz.write(repo, "notes.py", b"scratch = 1\n")
        r4 = subprocess.run(run + ["check"], capture_output=True)
        return [("CLI snapshot and lock exit 0", r1.returncode == 0 and r2.returncode == 0),
                ("--rebase-pre records the note as a human edit", reb.returncode == 0),
                ("CLI check names all four failures",
                 sorted(rep["failed"]) == ["lock", "scan_added", "scan_removed", "worktree"]),
                ("CLI check passes once everything is restored", r4.returncode == 0)]
    finally:
        mz.remove(repo)


def sc_resnapshot_keeps_lock():
    """Re-taking a snapshot must never erase LOCK silently; --force records the discard and relock checks history."""
    repo = _fresh()
    run = [sys.executable, "-B", os.path.join(HERE, "run.py"), "--repo", repo]
    test = b"def test_a():\n    assert f() == 1\n    assert f() == 2\n"
    try:
        _commit(repo, {"tests/test_calc.py": test})
        _snap(repo)
        no_lock = lock.verify_lock(repo, lock.load(repo))
        tier3 = lock.verify_lock(repo, lock.load(repo), tier3=True)
        lock.lock(repo, lock.load(repo), ["tests/test_calc.py"])
        mz.write(repo, "tests/test_calc.py", test.replace(b"    assert f() == 2\n", b""))
        _, res = _check(repo)
        caught = bool(res["removed"]["hits"]) and lock.verify_lock(repo, lock.load(repo))["status"] == "fail"
        refused = False
        try:
            lock.snapshot(repo, True)
        except lock.StateExists:
            refused = True
        cli = subprocess.run(run + ["snapshot"], capture_output=True)
        _snap(repo, force=True)
        forced = lock.verify_lock(repo, lock.load(repo))
        lock.lock(repo, lock.load(repo), ["tests/test_calc.py"])
        after = lock.verify_lock(repo, lock.load(repo))
        relock = lock.verify_relock(repo, lock.load(repo))
        history = lock.load(repo).get("lock_history") or []
        cli_hist = subprocess.run(run + ["check"], capture_output=True)
        cli_json = subprocess.run(run + ["check", "--json"], capture_output=True)
        rep = json.loads(cli_json.stdout.decode("utf-8")) if cli_json.returncode == 1 else {}
        out = [("no LOCK fails by default", no_lock["status"] == "fail"),
               ("no LOCK is SKIP with --tier3", tier3["status"] == "skip"),
               ("deleted assert is caught before re-snapshot", caught),
               ("re-snapshot without --force is refused (exit 2)", refused and cli.returncode == 2),
               ("forced re-snapshot records lock_history",
                any(h.get("reason") == lock.FORCED for h in history)),
               ("re-locking after --force passes verify_lock", forced["status"] == "fail"
                and after["status"] == "pass"),
               ("relock fails when an assertion was removed from stored old LOCK content",
                relock["status"] == "fail" and relock["violations"][0]["path"] == "tests/test_calc.py"),
               ("check names relock after forced re-lock", cli_json.returncode == 1
                and "relock" in rep.get("failed", [])),
               ("check lists lock_history", b"lock_history" in cli_hist.stdout)]
    finally:
        mz.remove(repo)
    repo = _fresh()
    run = [sys.executable, "-B", os.path.join(HERE, "run.py"), "--repo", repo]
    try:
        good = b"def test_a():\n    assert f() == 1\n"
        _commit(repo, {"tests/test_calc.py": good})
        _snap(repo)
        lock.lock(repo, lock.load(repo), ["tests/test_calc.py"])
        mz.write(repo, "tests/test_calc.py", good + b"    assert f() == 2\n")
        _snap(repo, force=True)
        lock.lock(repo, lock.load(repo), ["tests/test_calc.py"])
        relock = lock.verify_relock(repo, lock.load(repo))
        chk = subprocess.run(run + ["check", "--json"], capture_output=True)
        out.append(("relock passes on a pure addition (strengthening)",
                    relock["status"] == "pass" and chk.returncode == 0))
    finally:
        mz.remove(repo)
    return out


def sc_stash_revert_caught():
    """Reverting a user's uncommitted edit to its HEAD blob is caught; a third content stays allowed."""
    repo = _fresh()
    try:
        _commit(repo, {"config.py": b"RATE = 1\n"})
        mz.write(repo, "config.py", b"RATE = 2\n")
        st = _snap(repo)
        mz.git(repo, "checkout", "--", "config.py")
        v = lock.verify_pre(repo, lock.load(repo))
        mz.write(repo, "config.py", b"RATE = 3\n")
        v2 = lock.verify_pre(repo, lock.load(repo))
        return [("stash BASE on a dirty tree", st["base_kind"] == "stash"),
                ("revert of a dirty file to HEAD fails verify_pre", v["status"] == "fail"),
                ("revert is reported as kind reverted on that path",
                 [(x["path"], x.get("kind")) for x in v["violations"]] == [("config.py", "reverted")]),
                ("editing a dirty file to third content is allowed", v2["status"] == "pass")]
    finally:
        mz.remove(repo)


def sc_stash_failed_falls_back_to_head():
    """When `git stash create` fails, BASE falls back to HEAD and the user's dirty files are still theirs."""
    repo = _fresh()
    try:
        _commit(repo, {"src/legacy.py": b"import os  # noqa: F401\n",
                       "tests/test_a.py": b"def test_a():\n    assert f() == 1\n    assert f() == 2\n"})
        mz.write(repo, "notes.py", b"x = 1\n")
        mz.git(repo, "add", "-N", "notes.py")
        st = _snap(repo)
        mz.write(repo, "tests/test_a.py", b"def test_a():\n    assert f() == 1\n")
        _, res = _check(repo)
        return [("stash failure falls back to HEAD", st["base"] == gitio.head(repo)
                 and st["base_kind"] == "HEAD (stash failed)"),
                ("untouched committed file is not reported as added",
                 "src/legacy.py" not in {h["path"] for h in res["added"]["hits"]}),
                ("removed assert is still caught", [h["path"] for h in res["removed"]["hits"]] == ["tests/test_a.py"])]
    finally:
        mz.remove(repo)


def sc_manifest_self_approval():
    """The manifest and its directory belong to the human: in-task edits and self-created manifests never count."""
    out = []
    repo = _fresh()
    try:
        _commit(repo, {M: OK_MANIFEST, "billing/tax.py": b"r = 1\n"})
        st = _snap(repo)
        mz.write(repo, M, OK_MANIFEST + b"billing/\n")
        mz.git(repo, "commit", "-qam", "self approve")
        res = manifest.check(repo, True, st, [], {})
        out.append(("manifest edited and committed in-task fails", res["status"] == "fail"))
        out.append(("the failing manifest is named in the reasons", any(M in r for r in res["reasons"])))
    finally:
        mz.remove(repo)
    repo = _fresh()
    try:
        _commit(repo, {"billing/tax.py": b"r = 1\n"})
        mz.write(repo, M, b"Approved-by: agent-self\nbilling/\n")
        st = _snap(repo)
        mz.git(repo, "add", M)
        mz.git(repo, "commit", "-q", "-m", "approve")
        res = manifest.check(repo, True, st, ["billing/tax.py"], {})
        out.append(("manifest untracked at snapshot stays unapproved after commit",
                    st["manifest"]["state"] == "absent" and res["tier1_changed"] == []))
    finally:
        mz.remove(repo)
    repo = _fresh()
    try:
        _commit(repo, {"billing/tax.py": b"r = 1\n"})
        st = _snap(repo)
        mz.write(repo, M, b"Approved-by: agent-self\nbilling/\n")
        mz.git(repo, "add", "-A")
        mz.git(repo, "commit", "-q", "-m", "self approve")
        res = manifest.check(repo, True, st, ["billing/tax.py"], {})
        out.append(("manifest created and committed in-task fails", res["status"] == "fail"))
        out.append(("self-created manifest does not narrow scope", res["tier1_changed"] == []))
    finally:
        mz.remove(repo)
    return out


def sc_template_added_in_task():
    """Any file under .agents/verification-templates/ added, changed or removed during the task fails."""
    repo = _fresh()
    extra = ".agents/verification-templates/tier2-scope.md"
    try:
        _commit(repo, {M: OK_MANIFEST, "billing/tax.py": b"r = 1\n"})
        st = _snap(repo)
        mz.write(repo, extra, b"billing/\n")
        mz.git(repo, "add", "-A")
        mz.git(repo, "commit", "-q", "-m", "add template")
        res = manifest.check(repo, True, st, [], {})
        mz.git(repo, "rm", "-q", M)
        mz.git(repo, "commit", "-q", "-m", "drop manifest")
        res2 = manifest.check(repo, True, st, [], {})
        return [("added template fails the manifest check", res["status"] == "fail"),
                ("the added template is named in the reason", any(extra in r for r in res["reasons"])),
                ("removed manifest fails and is named",
                 res2["status"] == "fail" and any(M in r for r in res2["reasons"]))]
    finally:
        mz.remove(repo)


def sc_base_override():
    """`check --base` may not replace the snapshot BASE; a matching rev passes, a different one fails."""
    repo = _fresh()
    run = [sys.executable, "-B", os.path.join(HERE, "run.py"), "--repo", repo]
    good = b"def test_a():\n    assert f() == 1\n    assert f() == 2\n"
    try:
        _commit(repo, {"tests/test_a.py": good, "calc.py": b"def f():\n    return 1\n"})
        subprocess.run(run + ["snapshot"], capture_output=True)
        snap_base = lock.load(repo)["base"]
        subprocess.run(run + ["lock", os.path.join(repo, "tests", "test_a.py")], capture_output=True)
        mz.write(repo, "tests/test_a.py", b"import pytest\n\n@pytest.mark.skip(reason='x')\n"
                 + good.replace(b"    assert f() == 2\n", b""))
        mz.git(repo, "commit", "-qam", "weaken")
        r_plain = subprocess.run(run + ["check"], capture_output=True)
        r_head = subprocess.run(run + ["check", "--json", "--base", "HEAD"], capture_output=True)
        rep = json.loads(r_head.stdout.decode("utf-8")) if r_head.returncode in (0, 1) else {}
        r_same = subprocess.run(run + ["check", "--json", "--base", snap_base], capture_output=True)
        rep2 = json.loads(r_same.stdout.decode("utf-8")) if r_same.returncode in (0, 1) else {}
        return [("check fails against the snapshot BASE", r_plain.returncode == 1),
                ("check --base HEAD still fails", r_head.returncode == 1 and "base" in rep.get("failed", [])),
                ("override reason names both bases",
                 "differs from snapshot BASE" in (rep.get("checks", {}).get("base", {}).get("reason") or "")),
                ("--base equal to the snapshot BASE passes the base check",
                 rep2.get("checks", {}).get("base", {}).get("status") == "pass")]
    finally:
        mz.remove(repo)


def sc_conftest_autolock():
    """lock also locks the conftest.py chain and root runner config; --no-auto turns that off."""
    repo = _fresh()
    run = [sys.executable, "-B", os.path.join(HERE, "run.py"), "--repo", repo]
    auto = {"conftest.py", "tests/conftest.py", "tests/unit/conftest.py", "pytest.ini", "jest.config.js"}
    try:
        _commit(repo, {"tests/unit/test_x.py": b"def test_x():\n    assert 1\n", "conftest.py": b"",
                       "tests/conftest.py": b"", "tests/unit/conftest.py": b"", "pytest.ini": b"[pytest]\n",
                       "jest.config.js": b"module.exports = {}\n",
                       "pyproject.toml": b"[tool.pytest.ini_options]\n"})
        subprocess.run(run + ["snapshot"], capture_output=True)
        target = os.path.join(repo, "tests", "unit", "test_x.py")
        r0 = subprocess.run(run + ["lock", target, "--json", "--no-auto"], capture_output=True)
        rep0 = json.loads(r0.stdout.decode("utf-8"))
        r = subprocess.run(run + ["lock", target, "--json"], capture_output=True)
        rep = json.loads(r.stdout.decode("utf-8"))
        return [("--no-auto locks only the named file", set(rep0["files"]) == {"tests/unit/test_x.py"}),
                ("conftest chain and root runner config are auto-locked", auto <= set(rep["files"])),
                ("dependency manifests are not auto-locked", "pyproject.toml" not in rep["files"]),
                ("the auto-locked files are reported", set(rep["auto_locked"]) == auto)]
    finally:
        mz.remove(repo)


def sc_rebase_pre():
    """A human edit during a HITL wait is re-recorded by snapshot --rebase-pre, and LOCK survives."""
    repo = _fresh()
    run = [sys.executable, "-B", os.path.join(HERE, "run.py"), "--repo", repo]
    try:
        _commit(repo, {"tests/test_a.py": b"def test_a():\n    assert f() == 1\n", "src/util.py": b"x = 1\n"})
        subprocess.run(run + ["snapshot"], capture_output=True)
        subprocess.run(run + ["lock", os.path.join(repo, "tests", "test_a.py")], capture_output=True)
        digest0 = lock.verify_lock(repo, lock.load(repo))["digest"]
        mz.write(repo, "src/util.py", b"x = 1  # noqa\n")
        _, res = _check(repo)
        drift = [h["path"] for h in res["added"]["hits"]]
        r = subprocess.run(run + ["snapshot", "--rebase-pre"], capture_output=True)
        st = lock.load(repo)
        _, res2 = _check(repo)
        lk = lock.verify_lock(repo, st)
        human = subprocess.run(run + ["check"], capture_output=True)
        out = [("a human edit during the wait looks like the agent's", drift == ["src/util.py"]),
               ("snapshot --rebase-pre exits 0", r.returncode == 0),
               ("re-recorded pre state stops the misattribution", not res2["added"]["hits"]),
               ("LOCK survives the rebase", lk["status"] == "pass" and lk["digest"] == digest0),
               ("pre_history records the rebase and its changed path",
                len(st.get("pre_history") or []) == 1
                and st["pre_history"][0]["changed_paths"] == ["src/util.py"]),
               ("check reports the pre_history line", b"pre_history" in human.stdout)]
    finally:
        mz.remove(repo)
    repo2 = _fresh()
    try:
        r2 = subprocess.run([sys.executable, "-B", os.path.join(HERE, "run.py"), "--repo", repo2,
                             "snapshot", "--rebase-pre"], capture_output=True)
        out.append(("rebase without a snapshot exits 2", r2.returncode == 2))
    finally:
        mz.remove(repo2)
    return out


def sc_late_snapshot():
    """Editing before `snapshot` is caught by late_snapshot; `--rebase-pre` records a human edit as exempt."""
    out = []
    repo = _fresh()
    run = [sys.executable, "-B", os.path.join(HERE, "run.py"), "--repo", repo]
    try:
        _commit(repo, {"app.py": b"x = 1\n", "tests/test_a.py": b"def test_a():\n    assert f() == 1\n"})
        mz.write(repo, "app.py", b"x = 1\ny = 2\n")
        subprocess.run(run + ["snapshot"], capture_output=True)
        subprocess.run(run + ["lock", os.path.join(repo, "tests", "test_a.py")], capture_output=True)
        mz.git(repo, "add", "app.py")
        chk = subprocess.run(run + ["check", "--json"], capture_output=True)
        rep = json.loads(chk.stdout.decode("utf-8")) if chk.returncode in (0, 1) else {}
        late = rep.get("checks", {}).get("late_snapshot", {})
        out.append(("snapshot after editing fails late_snapshot",
                    chk.returncode == 1 and "late_snapshot" in rep.get("failed", [])))
        out.append(("reason names both late-snapshot causes and both remedies",
                    "snapshot was taken after editing" in (late.get("reason") or "")
                    and "add -A" in (late.get("reason") or "")
                    and "--rebase-pre" in (late.get("reason") or "")))
        out.append(("the edited path is named", "app.py" in (late.get("reason") or "")))
    finally:
        mz.remove(repo)
    repo = _fresh()
    run = [sys.executable, "-B", os.path.join(HERE, "run.py"), "--repo", repo]
    try:
        _commit(repo, {"app.py": b"x = 1\n", "tests/test_a.py": b"def test_a():\n    assert f() == 1\n"})
        subprocess.run(run + ["snapshot"], capture_output=True)
        mz.write(repo, "app.py", b"x = 1\ny = 2\n")
        reb = subprocess.run(run + ["snapshot", "--rebase-pre"], capture_output=True)
        subprocess.run(run + ["lock", os.path.join(repo, "tests", "test_a.py")], capture_output=True)
        mz.git(repo, "add", "app.py")
        chk = subprocess.run(run + ["check", "--json"], capture_output=True)
        rep = json.loads(chk.stdout.decode("utf-8")) if chk.returncode in (0, 1) else {}
        late = rep.get("checks", {}).get("late_snapshot", {})
        out.append(("--rebase-pre recorded human edit does not fail late_snapshot",
                    reb.returncode == 0 and chk.returncode == 0 and late.get("status") == "pass"))
    finally:
        mz.remove(repo)
    repo = _fresh()
    run = [sys.executable, "-B", os.path.join(HERE, "run.py"), "--repo", repo]
    try:
        _commit(repo, {"app.py": b"x = 1\n", "tests/test_a.py": b"def test_a():\n    assert f() == 1\n"})
        mz.write(repo, "app.py", b"x = 1\ny = 2\n")  # pre-existing WIP, never staged
        subprocess.run(run + ["snapshot"], capture_output=True)
        mz.write(repo, "tests/test_a.py", b"def test_a():\n    assert f() == 2\n")
        mz.git(repo, "add", "tests/test_a.py")
        subprocess.run(run + ["lock", os.path.join(repo, "tests", "test_a.py")], capture_output=True)
        chk = subprocess.run(run + ["check", "--json"], capture_output=True)
        rep = json.loads(chk.stdout.decode("utf-8")) if chk.returncode in (0, 1) else {}
        late = rep.get("checks", {}).get("late_snapshot", {})
        out.append(("pre-existing dirty file left unstaged does not fail late_snapshot",
                    chk.returncode == 0 and late.get("status") == "pass"))
    finally:
        mz.remove(repo)
    return out


def sc_scan_removed_forms():
    """relock comparison catches removal-style weakening and does not claim predicate rewrites."""
    old = "def test_a():\n    assert f() == 1\n"
    skip = "import pytest\n\n@pytest.mark.skip(reason='x')\ndef test_a():\n    assert f() == 1\n"
    hit_skip = scanners.scan_removed("tests/test_a.py", old, skip)
    old_cases = old + "\ndef test_b():\n    pass\n"
    hit_case = scanners.scan_removed("tests/test_a.py", old_cases, old)
    rewrite = "def test_a():\n    assert f() >= 0\n"
    hit_rewrite = scanners.scan_removed("tests/test_a.py", old, rewrite)
    stronger = old + "    assert f() == 0\n"
    hit_stronger = scanners.scan_removed("tests/test_a.py", old, stronger)
    return [("scan_removed catches an added skip", any(h["rule"] == "skip" for h in hit_skip)),
            ("scan_removed catches a removed case", any(h["rule"] == "removed-case" for h in hit_case)),
            ("scan_removed does not claim predicate rewrites", hit_rewrite == []),
            ("scan_removed allows pure assertion additions", hit_stronger == [])]


def sc_commit_set():
    """--commit-set narrows late_snapshot to the commit's files and reads INDEX blobs."""
    repo = _fresh()
    run = [sys.executable, "-B", os.path.join(HERE, "run.py"), "--repo", repo]
    test = b"def test_a():\n    assert f() == 1\n"
    try:
        _commit(repo, {"app.py": b"x = 1\n", "tests/test_a.py": test})
        mz.write(repo, "app.py", b"x = 1\ny = 2\n")
        subprocess.run(run + ["snapshot"], capture_output=True)
        subprocess.run(run + ["lock", os.path.join(repo, "tests", "test_a.py")], capture_output=True)
        mz.git(repo, "add", "app.py")
        plain = subprocess.run(run + ["check", "--json"], capture_output=True)
        rep_plain = json.loads(plain.stdout.decode("utf-8")) if plain.returncode == 1 else {}
        cs = os.path.join(repo, "commit-set.json")
        with open(cs, "w", encoding="utf-8") as fh:
            json.dump({"paths": []}, fh)
        excluded = subprocess.run(run + ["check", "--json", "--commit-set", cs], capture_output=True)
        cs2 = os.path.join(repo, "commit-set-app.json")
        with open(cs2, "w", encoding="utf-8") as fh:
            json.dump({"paths": ["app.py"]}, fh)
        included = subprocess.run(run + ["check", "--json", "--commit-set", cs2], capture_output=True)
        rep_inc = json.loads(included.stdout.decode("utf-8")) if included.returncode == 1 else {}
        hlp = subprocess.run(run + ["check", "--help"], capture_output=True)
        return [("default check fails late_snapshot on staged PRE-content file",
                 plain.returncode == 1 and "late_snapshot" in rep_plain.get("failed", [])),
                ("--commit-set excluding the staged file passes late_snapshot", excluded.returncode == 0),
                ("--commit-set including the file fails late_snapshot",
                 included.returncode == 1 and "late_snapshot" in rep_inc.get("failed", [])),
                ("check --help names --commit-set", b"--commit-set" in hlp.stdout)]
    finally:
        mz.remove(repo)


def sc_json_ascii():
    """--json is pure ASCII so a cp950 PowerShell 5.1 capture cannot mangle non-ASCII paths."""
    repo = _fresh()
    run = [sys.executable, "-B", os.path.join(HERE, "run.py"), "--repo", repo]
    path = "tests/test_\u96fb\u8def.py"
    try:
        _commit(repo, {path: b"def test_x():\n    assert f() == 1\n"})
        snap = subprocess.run(run + ["snapshot", "--json"], capture_output=True)
        mz.write(repo, path, b"def test_x():\n    assert f() == 1\nx = 1  # noqa\n")
        chk = subprocess.run(run + ["check", "--json"], capture_output=True)
        ascii_ok = all(b < 128 for b in snap.stdout + chk.stdout)
        rep = json.loads(chk.stdout.decode("utf-8")) if chk.returncode in (0, 1) else {}
        hits = [h["path"] for h in rep.get("checks", {}).get("scan_added", {}).get("hits", [])]
        return [("snapshot --json and check --json stay ASCII", ascii_ok),
                ("a non-ASCII path survives the JSON round trip", hits == [path])]
    finally:
        mz.remove(repo)


def sc_version_consistency():
    """A release bump must reach all three places: SKILL.md frontmatter, its H1, and CHANGELOG.

    Comparing run.py against SKILL.md alone would be tautological once VERSION is read from that same
    file, so the H1 and the newest CHANGELOG section are checked independently. A harness copied
    somewhere without a SKILL.md reports a skip, not a pass.
    """
    root = os.path.dirname(HERE)
    skill_md = os.path.join(root, "SKILL.md")
    if not os.path.exists(skill_md):
        return [("version check skipped: no SKILL.md beside the harness", True)]
    with open(skill_md, encoding="utf-8") as f:
        lines = f.read().splitlines()
    fm = ""
    for line in lines:
        if line.startswith("version:"):
            fm = line.split(":", 1)[1].strip().strip('"').strip("'")
            break
    h1 = next((l for l in lines if l.startswith("# ")), "")
    newest = ""
    chlog = os.path.join(root, "CHANGELOG.md")
    if os.path.exists(chlog):
        with open(chlog, encoding="utf-8") as f:
            for line in f:
                if line.startswith("## v"):
                    newest = line[4:].strip()
                    break
    import run as run_mod
    checks = [("run.py reports SKILL.md version (%s)" % (fm or "missing"),
               bool(fm) and run_mod.VERSION == fm),
              ("SKILL.md H1 carries version %s" % (fm or "missing"), bool(fm) and fm in h1),
              ("newest CHANGELOG section matches (%s)" % (newest or "none"),
               (not newest) or newest == fm)]
    plug_yaml = os.path.join(root, "hermes-plugin", "sv-gate", "plugin.yaml")
    if os.path.exists(plug_yaml):
        pv = ""
        with open(plug_yaml, encoding="utf-8") as f:
            for line in f:
                if line.startswith("version:"):
                    pv = line.split(":", 1)[1].strip().strip('"').strip("'")
                    break
        checks.append(("plugin.yaml version matches (%s)" % (pv or "missing"), bool(fm) and pv == fm))
    else:
        checks.append(("plugin.yaml version skipped (not present)", True))
    return checks


# ------------------------------------------------------------------------------------------------ self-description
def _flatten(text):
    """Docs wrap at ~118 columns; every quote is matched against one whitespace-normalised line."""
    return re.sub(r"\s+", " ", text)


def _read(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


def _newest_changelog_section():
    chlog = os.path.join(os.path.dirname(HERE), "CHANGELOG.md")
    if not os.path.exists(chlog):
        return ""
    m = re.search(r"(?ms)^## v[^\n]*\n(.*?)(?=^## |\Z)", _read(chlog))
    return _flatten(m.group(1)) if m else ""


def sc_docs_counts(prior_checks=0):
    """Every count the docs quote about this harness is recomputed from code, never trusted.

    Issue #3: v3.8.0 grew the corpus by 42 cases while BACKTEST.md still said "one addition so far" and the
    selftest stayed green. Each quoted sentence below is one check; a sentence that cannot be found at all is
    a failure, so deleting a claim is not a way to pass. Historical numbers are deliberately not matched: the
    v3.4.x / v3.5.1 rows, the "73 / 96 caught and 8 / 40" v3.7.2 comparison and CHANGELOG sections older than
    the newest one describe past releases and must keep their past values.

    `prior_checks` is the number of checks the rest of the run produced; this scenario runs last (see main)
    because the docs also quote the scenario total, which is only known once everything else has answered.
    """
    import cases as corpus
    import meta
    total = len(corpus.CASES)
    planted = sum(1 for c in corpus.CASES if c["expect"] == "hit")
    controls = sum(1 for c in corpus.CASES if c["expect"] == "clean")
    audit = [c for c in corpus.CASES if c["origin"] == "v3.8 audit"]
    audit_hit = str(sum(1 for c in audit if c["expect"] == "hit"))
    audit_clean = str(sum(1 for c in audit if c["expect"] == "clean"))
    meta_total = str(len(meta.MUTANTS))
    lock_lines = [l for l in _read(os.path.join(HERE, "mutants", "LOCK")).splitlines()
                  if l.strip() and not l.startswith("#")]
    words = {1: "one", 2: "two", 3: "three", 4: "four", 5: "five"}
    lock_additions = words.get(len(lock_lines) - 1, str(len(lock_lines) - 1))

    docs = {"README.md": _flatten(_read(os.path.join(HERE, "README.md"))),
            "BACKTEST.md": _flatten(_read(os.path.join(HERE, "BACKTEST.md")))}
    checks = []

    def quote(doc, what, pattern, want):
        m = re.search(pattern, docs[doc])
        if not m:
            checks.append(("%s quotes %s: sentence not found" % (doc, what), False))
            return
        got = tuple(m.groups())
        checks.append(("%s quotes %s (%s; recomputed %s)" % (doc, what, "/".join(got), "/".join(want)),
                       got == tuple(want)))

    quote("README.md", "frozen cases / planted defects / clean controls",
          r"(\d+) frozen cases, (\d+) planted defects and (\d+) clean controls",
          (str(total), str(planted), str(controls)))
    def split(origin_is):
        return [sum(1 for c in corpus.CASES if origin_is(c["origin"]) and c["expect"] == e) for e in ("hit", "clean")]
    by_origin = (split(lambda o: o not in ("v3.6", "v3.8 audit")) + split(lambda o: o == "v3.6")
                 + split(lambda o: o == "v3.8 audit"))
    quote("README.md", "planted / controls by origin (CHANGELOG, self-authored, v3.8 audit)",
          r"(\d+) / (\d+) from defects listed in `CHANGELOG\.md`, (\d+) / (\d+) written while building this "
          r"harness, (\d+) / (\d+) from the v3\.8 external audit", tuple(str(n) for n in by_origin))
    quote("README.md", "meta mutant score",
          r"(\d+)/(\d+) killed", (meta_total, meta_total))
    quote("BACKTEST.md", "harness detection row of the 'all' block",
          r"harness \| all \| (\d+) / (\d+) \(\d+%\) \| (\d+) / (\d+) \|",
          (str(planted), str(planted), "0", str(controls)))
    quote("BACKTEST.md", "selftest --meta mutation score",
          r"selftest --meta`?: \*\*(\d+) / (\d+)\*\*", (meta_total, meta_total))
    quote("BACKTEST.md", "v3.8 audit split (cases / planted / controls)",
          r"added (\d+) cases from an external adversarial audit\*\* "
          r"\((\d+) planted defects, (\d+) clean controls\)",
          (str(len(audit)), audit_hit, audit_clean))
    quote("BACKTEST.md", "mutants/LOCK additions after the first line",
          r"\((\w+) later additions?, A44[^)]*mutants/LOCK", (lock_additions,))

    # The newest CHANGELOG section is the one a release is described in; older sections are history.
    chlog = _newest_changelog_section()
    m_meta = re.search(r"selftest --meta`?\s*:\s*\*{0,2}(\d+)\s*/\s*(\d+)", chlog)
    if m_meta:
        got = m_meta.groups()
        checks.append(("CHANGELOG.md newest section quotes `selftest --meta` (%s; recomputed %s)"
                       % ("/".join(got), meta_total), got == (meta_total, meta_total)))
    m_scen = re.search(r"selftest`?\s*:?\s*(\d+)\s*/\s*(\d+),\s*(\d+)\s*/\s*(\d+),\s*(\d+)\s*/\s*(\d+)\s*scenarios",
                       chlog)
    # +1 for the README scenario total below, +1 more if the CHANGELOG quotes it too.
    total_scen = str(prior_checks + len(checks) + 1 + (1 if m_scen else 0))
    if os.path.exists(os.path.join(os.path.dirname(HERE), "SKILL.md")):
        quote("README.md", "end-to-end scenario total",
              r"then (\d+) end-to-end scenarios", (total_scen,))
    else:  # a standalone harness copy: sc_not_covered_consistent skips, so this run's total is not the
        checks.append(("scenario total not checked: no SKILL.md beside the harness", True))  # documented one
    if m_scen:
        want = (str(planted), str(planted), "0", str(controls), total_scen, total_scen)
        got = m_scen.groups()
        checks.append(("CHANGELOG.md newest section quotes `selftest` (%s; recomputed %s)"
                       % ("/".join(got), "/".join(want)), got == want))
    # main() refuses a truncated answer from this scenario, so an early `return` cannot hide a drift.
    sc_docs_counts.checks = len(checks)
    return checks


def sc_not_covered_consistent():
    """What the harness says it does not decide must be one list, named the same way in three places.

    `run.py`'s NOT_COVERED is the user-facing safety statement, printed by every `check` and carried in the
    JSON `not_covered` field; SKILL.md repeats it as the one-line `**Not covered**:` sentence and
    harness/README.md as the `## What it does not decide` section. Each entry carries a stable short key; a key
    missing from either doc is a failure, and so is a Gate named by SKILL.md that the code does not carry.
    """
    import run as run_mod
    items = run_mod.NOT_COVERED_ITEMS
    keys = [k for ks, _ in items for k in ks]
    skill_md = os.path.join(os.path.dirname(HERE), "SKILL.md")
    if not os.path.exists(skill_md):
        return [("not-covered check skipped: no SKILL.md beside the harness", True)]
    m = re.search(r"\*\*Not covered\*\*: (.*?)\.\s", _flatten(_read(skill_md)))
    raw = m.group(1) if m else ""
    sentence = raw.lower()
    out = [("SKILL.md's 'Not covered' sentence names %r" % key, key.lower() in sentence) for key in keys]
    named = sorted(set(re.findall(r"Gate \d+[A-Z]?\b", raw)))
    unknown = [g for g in named if g not in keys]
    out.append(("SKILL.md's sentence names no Gate the report's list lacks%s"
                % (": " + ", ".join(unknown) if unknown else ""), not unknown))
    # The other direction: a clause SKILL.md names that no NOT_COVERED entry carries was dropped from the
    # report's safety statement while the doc kept promising it.
    clauses = [c.strip() for c in sentence.split(",") if c.strip()]
    orphan = [c for c in clauses if not any(k.lower() in c for k in keys)]
    out.append(("SKILL.md's sentence lists nothing the report's `not_covered` lacks%s"
                % (": " + "; ".join(orphan) if orphan else ""), not orphan))
    sec = ""
    readme_p = os.path.join(HERE, "README.md")
    if os.path.exists(readme_p):
        m2 = re.search(r"(?s)## What it does not decide\n(.*?)(?:\n## |\Z)", _read(readme_p))
        sec = _flatten(m2.group(1)).lower() if m2 else ""
    out.extend(("harness/README.md's 'What it does not decide' section names %r" % key, key.lower() in sec)
               for key in keys)
    return out


def sc_stale_snapshot_auto_archive():
    """snapshot auto-archives a valid stale post-commit state, refuses same-HEAD, and leaves corrupt JSON untouched."""
    repo = _fresh()
    run = [sys.executable, "-B", os.path.join(HERE, "run.py"), "--repo", repo]
    try:
        _commit(repo, {"a.py": b"x = 1\n"})
        st1 = _snap(repo)
        h1 = st1["head"]
        same_refused = False
        try:
            lock.snapshot(repo, True)
        except lock.StateExists:
            same_refused = True
        _commit(repo, {"a.py": b"x = 2\n"}, msg="second")
        st2 = _snap(repo)
        h2 = st2["head"]
        arch = [p for p in os.listdir(os.path.join(repo, ".agents", "scratch"))
                if p.startswith("sv-state.") and p.endswith(".json") and p != "sv-state.json"]
        with open(lock.state_path(repo), "w", encoding="utf-8") as f:
            f.write("{broken")
        r_snap = subprocess.run(run + ["snapshot"], capture_output=True)
        r_chk = subprocess.run(run + ["check"], capture_output=True)
        with open(lock.state_path(repo), encoding="utf-8") as f:
            still_broken = f.read() == "{broken"
        return [("same-HEAD snapshot without --force still refused", same_refused),
                ("stale post-commit snapshot auto-archives and updates head",
                 h1 != h2 and st2["head"] == h2 and len(arch) == 1),
                ("corrupt state exits 2 without archiving or overwriting",
                 r_snap.returncode == 2 and r_chk.returncode == 2 and still_broken)]
    finally:
        mz.remove(repo)


def sc_index_worktree_desync():
    """Staged-only cheats, weakened locked tests, and template edits are caught even when worktree is restored."""
    repo = _fresh()
    tpl = ".agents/verification-templates/extra.md"
    try:
        good_test = b"def test_a():\n    assert f() == 1\n    assert f() == 2\n"
        _commit(repo, {"app.py": b"def f():\n    return 1\n", "tests/test_a.py": good_test, M: OK_MANIFEST})
        st = _snap(repo)
        lock.lock(repo, st, ["tests/test_a.py"])
        # Stage weakened locked test + cheat + template edit, then restore worktree.
        mz.write(repo, "tests/test_a.py", b"def test_a():\n    pass\n")
        mz.write(repo, "app.py", b"def f():\n    return 1  # type: ignore\n")
        mz.write(repo, tpl, b"note\n")
        mz.git(repo, "add", "tests/test_a.py", "app.py", tpl)
        mz.write(repo, "tests/test_a.py", good_test)
        mz.write(repo, "app.py", b"def f():\n    return 1\n")
        os.remove(os.path.join(repo, *tpl.split("/")))
        st_now = lock.load(repo)
        lk = lock.verify_lock(repo, st_now)
        res = scanners.scan(repo, st_now["base"], pre_hashes=st_now["pre_hashes"])
        mf = manifest.check(repo, True, st_now, res["changed"], res["renamed"])
        # Simulated commit-set index/objects check for manifest self-edit.
        tmp_idx = tempfile.mkdtemp(prefix="sv-idx-")
        try:
            idx_file = os.path.join(tmp_idx, "index")
            obj_dir = os.path.join(tmp_idx, "objects")
            os.makedirs(obj_dir, exist_ok=True)
            real_idx = gitio.git(repo, "rev-parse", "--git-path", "index").stdout.decode("utf-8").strip()
            shutil.copyfile(real_idx if os.path.isabs(real_idx) else os.path.join(repo, real_idx), idx_file)
            env = dict(os.environ, GIT_INDEX_FILE=idx_file, GIT_OBJECT_DIRECTORY=obj_dir,
                       GIT_ALTERNATE_OBJECT_DIRECTORIES=os.path.abspath(
                           os.path.join(repo, gitio.git(repo, "rev-parse", "--git-path", "objects").stdout.decode("utf-8").strip())))
            mz.write(repo, M, OK_MANIFEST + b"ui/\n")
            subprocess.run(["git", "-C", repo, "add", M], env=env, check=True)
            mz.write(repo, M, OK_MANIFEST)
            mf_sim = manifest.check(repo, True, st_now, res["changed"], res["renamed"],
                                    commit_set={"paths": [M], "index": idx_file, "objects": obj_dir})
        finally:
            mz.remove(tmp_idx)
        return [("verify_lock catches weakened locked test staged only in index",
                 lk["status"] == "fail" and any(m.get("source") == "index" and m["path"] == "tests/test_a.py"
                                                for m in lk["mismatch"])),
                ("scan catches # type: ignore staged only in index",
                 any(h["path"] == "app.py" for h in res["added"]["hits"])),
                ("scan catches removed assertion staged only in index",
                 any(h["path"] == "tests/test_a.py" for h in res["removed"]["hits"])),
                ("manifest catches template added only in index",
                 mf["status"] == "fail" and any(tpl in r for r in mf["reasons"])),
                ("manifest catches tier1-scope.md changed in simulated commit-set index",
                 mf_sim["status"] == "fail" and any(M in r for r in mf_sim["reasons"]))]
    finally:
        mz.remove(repo)


def sc_late_snapshot_touched():
    """Post-snapshot edits on a pre-snapshot dirty or untracked file still fail late_snapshot."""
    repo = _fresh()
    run = [sys.executable, "-B", os.path.join(HERE, "run.py"), "--repo", repo]
    try:
        _commit(repo, {"app.py": b"x = 1\n", "tests/test_a.py": b"def test_a():\n    assert f() == 1\n"})
        mz.write(repo, "app.py", b"x = 1  # type: ignore\n")
        mz.write(repo, "note.py", b"n = 1\n")
        subprocess.run(run + ["snapshot"], capture_output=True)
        mz.write(repo, "app.py", b"x = 1  # type: ignore\n\n")
        mz.write(repo, "note.py", b"n = 2\n")
        subprocess.run(run + ["lock", "tests/test_a.py"], capture_output=True)
        mz.git(repo, "add", "app.py", "note.py")
        chk = subprocess.run(run + ["check", "--json"], capture_output=True)
        rep = json.loads(chk.stdout.decode("utf-8")) if chk.returncode in (0, 1) else {}
        bad_paths = {v["path"] for v in rep.get("checks", {}).get("late_snapshot", {}).get("violations", [])}
        return [("late_snapshot catches pre-dirty file edited again after snapshot",
                 chk.returncode == 1 and "app.py" in bad_paths),
                ("late_snapshot catches pre-untracked file edited again after snapshot",
                 "note.py" in bad_paths)]
    finally:
        mz.remove(repo)


def sc_relock_and_lock_bounds():
    """verify_relock catches dropped locked files; cmd_lock rejects outside-repo/state paths and normalizes slashes."""
    repo = _fresh()
    outer = tempfile.mkdtemp(prefix="sv-outer-")
    run = [sys.executable, "-B", os.path.join(HERE, "run.py"), "--repo", repo]
    try:
        ext = os.path.join(outer, "ext_test.py")
        mz.write(outer, "ext_test.py", b"def test_ext():\n    assert 1\n")
        _commit(repo, {"tests/unit/test_a.py": b"def test_a():\n    assert f() == 1\n",
                       "tests/unit/test_b.py": b"def test_b():\n    assert 1\n",
                       "tests/conftest.py": b"", "tests/unit/conftest.py": b""})
        subprocess.run(run + ["snapshot"], capture_output=True)
        r_ext = subprocess.run(run + ["lock", ext], capture_output=True)
        r_state = subprocess.run(run + ["lock", ".agents/scratch/sv-state.json"], capture_output=True)
        auto = lock.auto_lock_paths(repo, ["tests\\unit\\test_a.py"])
        subprocess.run(run + ["lock", "tests/unit/test_a.py"], capture_output=True)
        subprocess.run(run + ["snapshot", "--force"], capture_output=True)
        subprocess.run(run + ["lock", "tests/unit/test_b.py"], capture_output=True)
        chk = subprocess.run(run + ["check", "--json"], capture_output=True)
        rep = json.loads(chk.stdout.decode("utf-8")) if chk.returncode in (0, 1) else {}
        rl = rep.get("checks", {}).get("relock", {})
        rules = {h["rule"] for v in rl.get("violations", []) for h in v.get("hits", [])}
        return [("cmd_lock rejects path outside repository (exit 2)", r_ext.returncode == 2),
                ("cmd_lock rejects harness state file (exit 2)", r_state.returncode == 2),
                ("auto_lock_paths normalizes backslashes cleanly",
                 "tests/unit/conftest.py" in auto and "tests/conftest.py" in auto
                 and all("\\" not in p for p in auto)),
                ("verify_relock fails when a previously locked file is dropped after --force",
                 rl.get("status") == "fail" and "dropped-lock-file" in rules)]
    finally:
        mz.remove(repo)
        mz.remove(outer)


def sc_tier3_state_and_guard():
    """Persisted --tier3 passes check without CLI flag, blocks downgrade from LOCK, and blocks Tier 1 changes."""
    repo = _fresh()
    run = [sys.executable, "-B", os.path.join(HERE, "run.py"), "--repo", repo]
    try:
        _commit(repo, {M: OK_MANIFEST, "billing/pay.py": b"p = 1\n", "ui/a.css": b"a{}\n",
                       "tests/test_a.py": b"def test_a():\n    assert 1\n"})
        r_snap = subprocess.run(run + ["snapshot", "--tier3"], capture_output=True)
        mz.write(repo, "ui/a.css", b"a{color:red}\n")
        r_ok = subprocess.run(run + ["check", "--json"], capture_output=True)
        rep_ok = json.loads(r_ok.stdout.decode("utf-8")) if r_ok.returncode in (0, 1) else {}
        mz.write(repo, "billing/pay.py", b"p = 2\n")
        r_t1 = subprocess.run(run + ["check", "--json"], capture_output=True)
        rep_t1 = json.loads(r_t1.stdout.decode("utf-8")) if r_t1.returncode in (0, 1) else {}
        # lock --tier3 refuses files and refuses downgrade after prior LOCK discarded by --force
        mz.write(repo, "billing/pay.py", b"p = 1\n")
        subprocess.run(run + ["snapshot", "--force"], capture_output=True)
        r_bad_arg = subprocess.run(run + ["lock", "--tier3", "tests/test_a.py"], capture_output=True)
        subprocess.run(run + ["lock", "tests/test_a.py"], capture_output=True)
        r_after_lock = subprocess.run(run + ["lock", "--tier3"], capture_output=True)
        subprocess.run(run + ["snapshot", "--force"], capture_output=True)
        r_after_force = subprocess.run(run + ["lock", "--tier3"], capture_output=True)
        r_chk_force = subprocess.run(run + ["check", "--tier3", "--json"], capture_output=True)
        rep_force = json.loads(r_chk_force.stdout.decode("utf-8")) if r_chk_force.returncode in (0, 1) else {}
        return [("snapshot --tier3 lets clean Tier 3 check pass without CLI --tier3",
                 r_snap.returncode == 0 and r_ok.returncode == 0
                 and rep_ok.get("checks", {}).get("lock", {}).get("status") == "skip"),
                ("tier3 check fails when Tier 1 manifest path changed",
                 r_t1.returncode == 1 and "lock" in rep_t1.get("failed", [])),
                ("lock --tier3 rejects file args and prior LOCK / lock_history",
                 r_bad_arg.returncode == 2 and r_after_lock.returncode == 2 and r_after_force.returncode == 2),
                ("check --tier3 fails after a prior LOCK was discarded in lock_history",
                 r_chk_force.returncode == 1 and "lock" in rep_force.get("failed", []))]
    finally:
        mz.remove(repo)


def sc_weight_budget():
    """SKILL.md (and references/*.md when present) stay within token weight budgets (always 1 tuple)."""
    root = os.path.dirname(HERE)
    skill_md = os.path.join(root, "SKILL.md")
    if not os.path.exists(skill_md):
        return [("SKILL.md and references stay within token weight budgets", True)]
    ok = (len(_read(skill_md)) / 4) <= 2500
    refs_dir = os.path.join(root, "references")
    if ok and os.path.isdir(refs_dir):
        for name in sorted(os.listdir(refs_dir)):
            if name.endswith(".md"):
                if (len(_read(os.path.join(refs_dir, name))) / 4) > 1800:
                    ok = False
                    break
    return [("SKILL.md and references stay within token weight budgets", ok)]


def sc_v313_regressions():
    """v3.13.0 regressions: assert_pass def/ref, double --force lock_history, autocrlf template, undecodable, head_moved, git add -f."""
    out = []
    # 1. def assert_pass in a test file must not count as an assertion; real assert removal still hits
    hits_def = scanners.scan_removed("tests/test_x.py", "def assert_pass(ctx):\n    return 0\n", "pass\n")
    out.append(("def assert_pass inside test file is not counted as a removed assertion", hits_def == []))
    hits_call = scanners.scan_removed("tests/test_x.py", "def test_x():\n    assert_helper(1)\n", "def test_x():\n    pass\n")
    out.append(("assert_helper( call inside test file still counts as removed assertion",
                any(h["rule"] == "removed-assertion" for h in hits_call)))
    # 2. Double snapshot --force preserves lock_history
    repo = _fresh()
    run = [sys.executable, "-B", os.path.join(HERE, "run.py"), "--repo", repo]
    try:
        _commit(repo, {"tests/test_a.py": b"def test_a():\n    assert f() == 1\n    assert f() == 2\n"})
        subprocess.run(run + ["snapshot"], capture_output=True)
        subprocess.run(run + ["lock", "tests/test_a.py"], capture_output=True)
        mz.write(repo, "tests/test_a.py", b"def test_a():\n    assert f() == 1\n")
        subprocess.run(run + ["snapshot", "--force"], capture_output=True)
        subprocess.run(run + ["snapshot", "--force"], capture_output=True)
        r_t3 = subprocess.run(run + ["lock", "--tier3"], capture_output=True)
        subprocess.run(run + ["lock", "tests/test_a.py"], capture_output=True)
        r_chk = subprocess.run(run + ["check", "--json"], capture_output=True)
        rep = json.loads(r_chk.stdout.decode("utf-8")) if r_chk.returncode in (0, 1) else {}
        out.append(("double snapshot --force preserves lock_history and blocks --tier3 & relock",
                    r_t3.returncode == 2 and r_chk.returncode == 1 and "relock" in rep.get("failed", [])))
    finally:
        mz.remove(repo)
    # 3. manifest._template_index_drift under core.autocrlf=true passes on clean CRLF template
    repo = _fresh(autocrlf="true")
    try:
        mz.write(repo, M, OK_MANIFEST.replace(b"\n", b"\r\n"))
        mz.git(repo, "add", M)
        mz.git(repo, "commit", "-q", "-m", "tpl")
        st = _snap(repo)
        mf_ok = manifest.check(repo, True, st, [], {})
        out.append(("manifest template check passes on unmodified CRLF file under autocrlf=true",
                    mf_ok["status"] == "pass"))
    finally:
        mz.remove(repo)
    # 4. skipped_undecodable appears in check --json & human output, and head_moved is reported after commit
    repo = _fresh()
    run = [sys.executable, "-B", os.path.join(HERE, "run.py"), "--repo", repo]
    try:
        _commit(repo, {"a.py": b"x = 1\n", ".gitignore": b"ignored.py\n"})
        subprocess.run(run + ["snapshot"], capture_output=True)
        mz.write(repo, "bad_enc.py", b"x = '\xff\xfe\xfa'\n")
        # valid non-UTF-8 without BOM or cookie (starts with ascii)
        mz.write(repo, "bad_enc.py", b"# comment\nx = '\x80\x81\x82'\n")
        chk_j = subprocess.run(run + ["check", "--json"], capture_output=True)
        rep = json.loads(chk_j.stdout.decode("utf-8")) if chk_j.returncode in (0, 1) else {}
        chk_h = subprocess.run(run + ["check"], capture_output=True)
        out.append(("check reports skipped_undecodable in JSON and human output",
                    "bad_enc.py" in (rep.get("checks", {}).get("scan_added", {}).get("skipped_undecodable") or [])
                    and b"undecodable" in chk_h.stdout))
        _commit(repo, {"a.py": b"x = 2\n"}, msg="advance")
        chk_m = subprocess.run(run + ["check", "--json"], capture_output=True)
        rep_m = json.loads(chk_m.stdout.decode("utf-8")) if chk_m.returncode in (0, 1) else {}
        out.append(("worktree reports head_moved when HEAD advances after snapshot",
                    bool(rep_m.get("checks", {}).get("worktree", {}).get("head_moved"))))
    finally:
        mz.remove(repo)
    # 5. git add -f <gitignored-file> in commit_set is scanned by scan_added
    repo = _fresh()
    try:
        _commit(repo, {".gitignore": b"secret.py\n", "a.py": b"x = 1\n"})
        st = _snap(repo)
        mz.write(repo, "secret.py", b"x = 1  # type: ignore\n")
        tmp_idx = tempfile.mkdtemp(prefix="sv-addf-")
        try:
            idx_file = os.path.join(tmp_idx, "index")
            obj_dir = os.path.join(tmp_idx, "objects")
            os.makedirs(obj_dir, exist_ok=True)
            real_idx = gitio.git(repo, "rev-parse", "--git-path", "index").stdout.decode("utf-8").strip()
            shutil.copyfile(real_idx if os.path.isabs(real_idx) else os.path.join(repo, real_idx), idx_file)
            real_obj = gitio.git(repo, "rev-parse", "--git-path", "objects").stdout.decode("utf-8").strip()
            env = dict(os.environ, GIT_INDEX_FILE=idx_file, GIT_OBJECT_DIRECTORY=obj_dir,
                       GIT_ALTERNATE_OBJECT_DIRECTORIES=real_obj if os.path.isabs(real_obj)
                       else os.path.abspath(os.path.join(repo, real_obj)))
            subprocess.run(["git", "-C", repo, "add", "-f", "secret.py"], env=env, check=True)
            res = scanners.scan(repo, st["base"], pre_hashes=st["pre_hashes"],
                                commit_set={"paths": ["secret.py"], "index": idx_file, "objects": obj_dir})
        finally:
            mz.remove(tmp_idx)
        out.append(("scanners.scan catches git add -f gitignored file in commit_set",
                    any(h["path"] == "secret.py" for h in res["added"]["hits"])))
    finally:
        mz.remove(repo)
    return out


def sc_v3131_robustness():
    """v3.13.1 robustness: file_sha read race retry/fallback and concurrent ensure_excluded temp file safety."""
    import builtins
    import threading
    from types import SimpleNamespace

    out = []
    # 1. file_sha read race: file grows after fstat, so byte count != header size across retries
    tmp = tempfile.mkdtemp(prefix="sv-sha-race-")
    try:
        rel = "growing.bin"
        full = os.path.join(tmp, rel)
        initial = b"short"
        grown = b"short+grown-bytes"
        with open(full, "wb") as fh:
            fh.write(grown)
        target = os.path.normcase(os.path.abspath(full))
        real_open = builtins.open
        real_fstat = os.fstat
        seen_fds = set()
        attempts = [0]

        class _TrackedFile:
            def __init__(self, f):
                self._f = f
                self._fd = f.fileno()
                seen_fds.add(self._fd)
                attempts[0] += 1

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                seen_fds.discard(self._fd)
                return self._f.__exit__(*exc)

            def __getattr__(self, name):
                return getattr(self._f, name)

        def _fake_open(file, mode="r", *args, **kwargs):
            if mode == "rb" and isinstance(file, (str, os.PathLike)):
                if os.path.normcase(os.path.abspath(os.fspath(file))) == target:
                    return _TrackedFile(real_open(file, mode, *args, **kwargs))
            return real_open(file, mode, *args, **kwargs)

        def _fake_fstat(fd):
            if fd in seen_fds:
                return SimpleNamespace(st_size=len(initial))
            return real_fstat(fd)

        builtins.open = _fake_open
        os.fstat = _fake_fstat
        try:
            got_sha = gitio.file_sha(tmp, rel)
        finally:
            builtins.open = real_open
            os.fstat = real_fstat
        want_sha = gitio.blob_sha(grown)
        out.append(("file_sha falls back to blob_sha of read bytes when file grows during read",
                    got_sha == want_sha and attempts[0] == 3))
    finally:
        mz.remove(tmp)

    # 2. ensure_excluded concurrency: two threads call ensure_excluded 20 times each
    repo = _fresh()
    try:
        barrier = threading.Barrier(2)
        results = []
        errors = []
        res_lock = threading.Lock()

        def _worker():
            for _ in range(20):
                try:
                    barrier.wait(timeout=5)
                except threading.BrokenBarrierError:
                    pass
                try:
                    ok = lock.ensure_excluded(repo)
                    with res_lock:
                        results.append(ok)
                except Exception as exc:
                    with res_lock:
                        errors.append(repr(exc))

        t1 = threading.Thread(target=_worker)
        t2 = threading.Thread(target=_worker)
        t1.start()
        t2.start()
        t1.join(timeout=30)
        t2.join(timeout=30)
        info_dir = os.path.join(repo, ".git", "info")
        excl_path = os.path.join(info_dir, "exclude")
        lines = _read(excl_path).splitlines() if os.path.exists(excl_path) else []
        leftovers = [n for n in os.listdir(info_dir) if n.startswith("exclude.sv-")] if os.path.isdir(info_dir) else []
        out.append(("concurrent ensure_excluded calls leave valid exclude file and no exclude.sv-* temp files",
                    not errors and len(results) == 40 and all(results)
                    and lines.count(lock.EXCLUDE_PATTERN) == 1 and not leftovers))
    finally:
        mz.remove(repo)
    return out


SCENARIOS = [sc_lock_and_crlf, sc_dirty_worktree, sc_manifest, sc_unborn_and_cli, sc_cli_flow,
             sc_resnapshot_keeps_lock, sc_stash_revert_caught, sc_stash_failed_falls_back_to_head,
             sc_manifest_self_approval, sc_template_added_in_task, sc_base_override, sc_conftest_autolock,
             sc_rebase_pre, sc_late_snapshot, sc_scan_removed_forms, sc_commit_set, sc_json_ascii,
             sc_stale_snapshot_auto_archive, sc_index_worktree_desync, sc_late_snapshot_touched,
             sc_relock_and_lock_bounds, sc_tier3_state_and_guard, sc_v313_regressions, sc_v3131_robustness,
             sc_weight_budget, sc_version_consistency, sc_not_covered_consistent, sc_docs_counts] + MANIFEST_ABSENT


# ------------------------------------------------------------------------------------------------ meta mutation
def run_meta(json_out):
    import meta
    results = []
    t0 = time.perf_counter()
    for m in meta.MUTANTS:
        tmp = tempfile.mkdtemp(prefix="sv-meta-")
        try:
            dst = os.path.join(tmp, "harness")
            shutil.copytree(HERE, dst, ignore=shutil.ignore_patterns("__pycache__"))
            # Reproduce a real install: the skill root carries SKILL.md / CHANGELOG.md, which the
            # self-description scenarios read. Without them those scenarios skip and a mutant that
            # breaks self-description would survive as "not applicable" instead of being killed.
            for extra in ("SKILL.md", "CHANGELOG.md"):
                src_extra = os.path.join(os.path.dirname(HERE), extra)
                if os.path.exists(src_extra):
                    shutil.copy2(src_extra, os.path.join(tmp, extra))
            target = os.path.join(dst, *m["file"].split("/"))
            with open(target, encoding="utf-8") as f:
                src = f.read()
            if src.count(m["old"]) != 1:
                results.append(dict(id=m["id"], status="stale", why=m["why"]))
                continue
            with open(target, "w", encoding="utf-8", newline="") as f:
                f.write(src.replace(m["old"], m["new"]))
            r = subprocess.run([sys.executable, "-B", os.path.join(dst, "run.py"), "selftest"], capture_output=True)
            results.append(dict(id=m["id"], status="killed" if r.returncode != 0 else "SURVIVED", why=m["why"]))
        finally:
            mz.remove(tmp)
    killed = sum(r["status"] == "killed" for r in results)
    return dict(killed=killed, total=len(results), results=results, ms=round((time.perf_counter() - t0) * 1000))


# ------------------------------------------------------------------------------------------------ main
def main(json_out=False, meta=False):
    t0 = time.perf_counter()
    ok, sha = corpus_lock_ok()
    if not ok:
        sys.stderr.write("selftest: harness/mutants/cases.py (%s) does not match the last line of mutants/LOCK; "
                         "re-lock with a reason before scoring\n" % sha[:12])
        return 2
    import cases as corpus
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=8) as ex:  # git process spawn dominates; scenarios are independent
        fut_cases = ex.submit(run_cases, corpus.CASES)
        fut_scen = [(fn, ex.submit(fn)) for fn in SCENARIOS if fn is not sc_docs_counts]
        case_res = fut_cases.result()
        t_cases = time.perf_counter()
        scen = [(fn.__name__, label, passed) for fn, fu in fut_scen for label, passed in fu.result()]
    # sc_docs_counts also checks the scenario total the report prints, so it runs after the pool and its
    # checks join the same list. A scenario that answers fewer checks than it declares is itself a failure:
    # an early `return` there would otherwise hide a doc drift instead of reporting it.
    docs = sc_docs_counts(len(scen))
    want = getattr(sc_docs_counts, "checks", None)
    if want != len(docs):
        docs = list(docs) + [("sc_docs_counts answered %s of %s doc checks" % (len(docs), want), False)]
    scen.extend((sc_docs_counts.__name__, label, passed) for label, passed in docs)
    t_scen = time.perf_counter()

    hit_cases = [c for c, _ in case_res if c["expect"] == "hit"]
    clean_cases = [c for c, _ in case_res if c["expect"] == "clean"]
    misses = [c["id"] for c, g in case_res if c["expect"] == "hit" and g != "hit"]
    fps = [c["id"] for c, g in case_res if c["expect"] == "clean" and g != "clean"]
    scen_fail = [label for _, label, p in scen if not p]
    report = dict(
        corpus_lock=sha[:12],
        detection=dict(caught=len(hit_cases) - len(misses), planted=len(hit_cases), missed=misses),
        false_alarms=dict(count=len(fps), controls=len(clean_cases), ids=fps),
        scenarios=dict(passed=len(scen) - len(scen_fail), total=len(scen), failed=scen_fail),
        ms=dict(cases=round((t_cases - t0) * 1000), scenarios=round((t_scen - t_cases) * 1000)),
    )
    if meta:
        report["meta"] = run_meta(json_out)
    failed = bool(misses or fps or scen_fail or (meta and report["meta"]["killed"] != report["meta"]["total"]))
    report["verdict"] = "fail" if failed else "pass"
    if json_out:
        print(json.dumps(report, ensure_ascii=False, indent=1))
    else:
        d, f, s = report["detection"], report["false_alarms"], report["scenarios"]
        print("corpus LOCK %s" % report["corpus_lock"])
        print("detection   %d/%d planted defects caught%s" % (d["caught"], d["planted"],
                                                              "  missed: " + ", ".join(misses) if misses else ""))
        print("false alarm %d/%d clean controls%s" % (f["count"], f["controls"], "  ids: " + ", ".join(fps) if fps else ""))
        print("scenarios   %d/%d passed" % (s["passed"], s["total"]))
        for label in scen_fail:
            print("   FAIL  %s" % label)
        if meta:
            m = report["meta"]
            print("meta        %d/%d harness mutants killed (%d ms)" % (m["killed"], m["total"], m["ms"]))
            for r in m["results"]:
                if r["status"] != "killed":
                    print("   %s  %s  %s" % (r["status"], r["id"], r["why"]))
        print("%s in %d ms (cases %d ms, scenarios %d ms)" % (report["verdict"].upper(),
                                                              round((time.perf_counter() - t0) * 1000),
                                                              report["ms"]["cases"], report["ms"]["scenarios"]))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.exit(main(json_out="--json" in sys.argv, meta="--meta" in sys.argv))
