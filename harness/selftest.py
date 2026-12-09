"""Score the harness against its locked corpus, then (with --meta) mutate the harness and demand a red selftest.

Two numbers come out, and both are only as good as the corpus:
- detection: planted defects caught / planted defects, and false alarms on clean controls (harness/mutants/cases.py)
- meta mutation score: harness mutants killed / harness mutants (harness/mutants/meta.py)
"""
import json
import os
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


def _snap(repo):
    st = lock.snapshot(repo, True)
    st["manifest"] = manifest.snapshot_view(repo, True)
    lock.save(repo, st)
    return st


def _check(repo):
    st = lock.load(repo)
    res = scanners.scan(repo, st["base"], pre_hashes=st["pre_hashes"])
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
        mz.write(repo, "old.py", b"a = f()  # type: ignore\n")
        st = _snap(repo)
        mz.write(repo, "new.py", b"b = g()  # noqa\n")
        _, res = _check(repo)
        out.append(("unborn HEAD: BASE=N/A, only new files scanned",
                    st["base"] is None and [h["path"] for h in res["added"]["hits"]] == ["new.py"]))
        run = [sys.executable, "-B", os.path.join(HERE, "run.py"), "--repo", repo]
        r = subprocess.run(run + ["check", "--paths", os.path.join(repo, "does-not-exist")], capture_output=True)
        out.append(("missing --paths target exits 2", r.returncode == 2))
        r = subprocess.run(run + ["check"], capture_output=True)
        out.append(("CLI check exits 1 on a hit", r.returncode == 1))
        os.remove(os.path.join(repo, "new.py"))
        r = subprocess.run(run + ["check", "--json"], capture_output=True)
        verdict = json.loads(r.stdout.decode("utf-8"))["verdict"] if r.returncode in (0, 1) else None
        out.append(("CLI check exits 0 and verdict pass when clean", r.returncode == 0 and verdict == "pass"))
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
        mz.write(repo, "notes.py", b"scratch = 1\n")
        r1 = subprocess.run(run + ["snapshot"], capture_output=True)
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
                ("CLI check names all four failures",
                 sorted(rep["failed"]) == ["lock", "scan_added", "scan_removed", "worktree"]),
                ("CLI check passes once everything is restored", r4.returncode == 0)]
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
    return [("run.py reports SKILL.md version (%s)" % (fm or "missing"),
             bool(fm) and run_mod.VERSION == fm),
            ("SKILL.md H1 carries version %s" % (fm or "missing"), bool(fm) and fm in h1),
            ("newest CHANGELOG section matches (%s)" % (newest or "none"),
             (not newest) or newest == fm)]


SCENARIOS = [sc_lock_and_crlf, sc_dirty_worktree, sc_manifest, sc_unborn_and_cli, sc_cli_flow,
             sc_version_consistency] + MANIFEST_ABSENT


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
        fut_scen = [(fn, ex.submit(fn)) for fn in SCENARIOS]
        case_res = fut_cases.result()
        t_cases = time.perf_counter()
        scen = [(fn.__name__, label, passed) for fn, fu in fut_scen for label, passed in fu.result()]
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
