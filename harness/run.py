#!/usr/bin/env python3
"""scientific-verification harness: the machine-decidable half of the skill, as exit codes.

    python <skill>/harness/run.py snapshot                 # Gate 0A step 1: BASE / PRE_STATUS / PRE_HASHES
    python <skill>/harness/run.py lock <acceptance files>  # Gate 0A step 3: LOCK (prints the digest for the card)
    python <skill>/harness/run.py check [--json]           # before delivery: lock, worktree, scans, manifest
    python <skill>/harness/run.py selftest [--meta]        # prove the harness still catches its frozen defects

Exit codes: 0 = pass, 1 = a check failed, 2 = usage or environment error (missing path, no snapshot, no git).
Run from the project directory (or pass --repo). Python 3.8+, stdlib only.
"""
import argparse
import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from checks import gitio, lock, manifest, scanners  # noqa: E402

def _skill_version(default="unversioned"):
    """Single source of truth: the skill's own SKILL.md frontmatter `version:`.

    The harness ships next to SKILL.md, so reading it beats a hand-bumped constant that can drift
    (v3.6.0's constant survived into v3.7.0 and made every report claim the wrong version). A
    standalone copy with no SKILL.md beside it says "unversioned" rather than guessing.
    """
    try:
        with open(os.path.join(os.path.dirname(HERE), "SKILL.md"), encoding="utf-8") as f:
            for line in f:
                if line.startswith("version:"):
                    v = line.split(":", 1)[1].strip().strip('"').strip("'")
                    return v or default
    except OSError:
        pass
    return default


VERSION = _skill_version()
NOT_COVERED = [
    "Gate 1: whether the two paths are truly independent (common-source bias)",
    "Gate 2: which invariants are the right ones",
    "Gate 0B: choosing and applying the mutation (manual; see SKILL.md)",
    "scoped tiering: dependency walk and doubt escalation",
    "metric definitions, non-decidable claims and every HITL decision",
    "scan rules are regex heuristics over tokenised lines, not a parser: every hit needs a reason, every miss is possible",
]


def _ms(t0):
    return round((time.perf_counter() - t0) * 1000, 1)


def _root(args):
    repo = os.path.abspath(args.repo)
    if not os.path.isdir(repo):
        raise SystemExit(_die("not a directory: %s" % repo))
    top = gitio.toplevel(repo)
    return (top, True) if top else (repo, False)


def _die(msg):
    sys.stderr.write("harness: %s\n" % msg)
    return 2


def cmd_snapshot(args):
    root, is_git = _root(args)
    st = lock.snapshot(root, is_git)
    st["manifest"] = manifest.snapshot_view(root, is_git)
    lock.save(root, st)
    out = dict(base=st["base"] or "N/A", base_kind=st.get("base_kind", "N/A"), pre_status=len(st["pre_status"]),
               pre_hashes=len(st["pre_hashes"]), scratch_excluded=st["excluded"],
               manifest=st["manifest"]["state"], state_file=lock.STATE_REL)
    _emit(args, out, "BASE=%s (%s) | PRE_STATUS=%d (PRE_HASHES %d) | scratch excluded=%s | manifest=%s"
          % (out["base"][:12], out["base_kind"], out["pre_status"], out["pre_hashes"], out["scratch_excluded"],
             out["manifest"]))
    return 0


def cmd_lock(args):
    root, is_git = _root(args)
    st = lock.load(root)
    if st is None:
        return _die("no snapshot: run `snapshot` first (Gate 0A step 1 comes before the lock)")
    files = [os.path.relpath(os.path.abspath(f), root) for f in args.files]
    dig, missing = lock.lock(root, st, files)
    if missing:
        return _die("path not found: %s" % ", ".join(missing))
    _emit(args, dict(lock=dig, files=st["lock"]), "LOCK=%s over %d file(s): %s" % (
        dig, len(st["lock"]), ", ".join("%s %s" % (v[:12], k) for k, v in sorted(st["lock"].items()))))
    return 0


def cmd_check(args):
    t_all = time.perf_counter()
    root, is_git = _root(args)
    st = lock.load(root)
    checks = {}

    t0 = time.perf_counter()
    checks["lock"] = lock.verify_lock(root, st)
    checks["lock"]["ms"] = _ms(t0)

    t0 = time.perf_counter()
    if args.paths:
        missing = [p for p in args.paths if not os.path.exists(p)]
        if missing:
            return _die("path not found: %s" % ", ".join(missing))
        res = scanners.scan_paths(args.paths, include_docs=args.include_docs)
    elif is_git:
        if args.base:
            base, pre = args.base, {}
        elif st is not None:
            base, pre = st.get("base"), st.get("pre_hashes") or {}
        else:
            return _die("no snapshot and no --base: run `snapshot` before starting, or pass --base <rev>")
        try:
            res = scanners.scan(root, base, pre_hashes=pre, include_docs=args.include_docs, exclude=args.exclude)
        except gitio.GitError as e:
            return _die(str(e))
    else:
        return _die("not a git repository: pass --paths <files or dirs> to scan them whole")
    scan_ms = _ms(t0)
    checks["scan_added"] = dict(status="fail" if res["added"]["hits"] else "pass", hits=res["added"]["hits"],
                                skipped_binary=res["skipped_binary"], skipped_docs=res["skipped_docs"],
                                excluded=res["excluded"], ms=scan_ms)
    checks["scan_removed"] = dict(status="fail" if res["removed"]["hits"] else "pass",
                                  removed_assertion_lines=len(res["removed"]["hits"]), hits=res["removed"]["hits"])

    t0 = time.perf_counter()
    wt = lock.verify_pre(root, st) if not args.paths else dict(status="skip", reason="--paths mode")
    wt["changed"] = res["changed"]
    wt["new_untracked"] = res["new_untracked"]
    wt["ms"] = _ms(t0)
    checks["worktree"] = wt

    t0 = time.perf_counter()
    checks["manifest"] = manifest.check(root, is_git, st, res["changed"], res["renamed"])
    checks["manifest"]["ms"] = _ms(t0)

    failed = [k for k, v in checks.items() if v["status"] == "fail"]
    report = dict(harness=VERSION, repo=root, base=(args.base or (st or {}).get("base") or "N/A"),
                  verdict="fail" if failed else "pass", failed=failed, checks=checks, not_covered=NOT_COVERED,
                  ms=_ms(t_all))
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=1))
    else:
        _human(report)
    return 1 if failed else 0


def _human(r):
    c = r["checks"]
    tag = lambda s: {"pass": "PASS", "fail": "FAIL", "skip": "SKIP"}[s]
    lk = c["lock"]
    print("%s lock          %s" % (tag(lk["status"]), lk.get("reason") or "LOCK=%s, %d file(s)" % (lk["digest"],
                                                                                              lk["files"])))
    for m in lk.get("mismatch", []):
        print("     %s locked %s now %s" % (m["path"], m["locked"], m["now"]))
    wt = c["worktree"]
    print("%s worktree      %s" % (tag(wt["status"]), wt.get("reason") or "PRE_HASHES %d checked, BASE=%s; %d changed, "
                                    "%d new/modified untracked" % (wt["checked"], (wt["base"] or "N/A")[:12],
                                                                   len(wt["changed"]), len(wt["new_untracked"]))))
    for v in wt.get("violations", []):
        print("     %s was %s now %s" % (v["path"], v["before"], v["now"]))
    sa = c["scan_added"]
    print("%s scan_added    %d hit(s)%s" % (tag(sa["status"]), len(sa["hits"]),
                                            ", docs skipped: %d" % len(sa["skipped_docs"]) if sa["skipped_docs"] else ""))
    for h in sa["hits"]:
        print("     %s:%d [%s] %s" % (h["path"], h["line"], h["rule"], h["text"]))
    sr = c["scan_removed"]
    print("%s scan_removed  removed_assertion_lines=%d" % (tag(sr["status"]), sr["removed_assertion_lines"]))
    for h in sr["hits"]:
        print("     %s:%d %s" % (h["from_path"], h["old_line"], h["text"]))
    mf = c["manifest"]
    print("%s manifest      %s%s" % (tag(mf["status"]), mf["state"],
                                     " (%s)" % "; ".join(mf["reasons"]) if mf["reasons"] else ""))
    for t in mf.get("tier1_changed", []):
        print("     T1 %s [manifest: %s, via %s]" % (t["path"], t["prefix"], t["via"]))
    print("%s in %.0f ms (harness %s)" % (r["verdict"].upper(), r["ms"], r["harness"]))


def _emit(args, obj, line):
    print(json.dumps(obj, ensure_ascii=False, indent=1) if getattr(args, "json", False) else line)


def main(argv=None):
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8", errors="replace")
        except AttributeError:
            pass
    ap = argparse.ArgumentParser(prog="harness", description=__doc__.split("\n\n")[0])
    ap.add_argument("--repo", default=".", help="project directory (default: current directory)")
    ap.add_argument("--version", action="version", version=VERSION)
    sub = ap.add_subparsers(dest="cmd")
    p = sub.add_parser("snapshot", help="record BASE / PRE_STATUS / PRE_HASHES before any work")
    p.add_argument("--json", action="store_true")
    p = sub.add_parser("lock", help="fingerprint acceptance files (Gate 0A LOCK)")
    p.add_argument("files", nargs="+")
    p.add_argument("--json", action="store_true")
    p = sub.add_parser("check", help="run every decidable delivery check")
    p.add_argument("--json", action="store_true")
    p.add_argument("--base", help="compare against this revision instead of the snapshot BASE")
    p.add_argument("--paths", nargs="+", help="scan these files/dirs whole (no-git or explicit mode)")
    p.add_argument("--include-docs", action="store_true", help="also scan .md/.rst/.txt prose files")
    p.add_argument("--exclude", action="append", default=[], metavar="GLOB",
                   help="skip paths matching GLOB (reported in the output; every exclusion needs a reason)")
    p = sub.add_parser("selftest", help="score the harness against its locked defect corpus")
    p.add_argument("--json", action="store_true")
    p.add_argument("--meta", action="store_true", help="also mutate the harness itself and require selftest to fail")
    args = ap.parse_args(argv)
    if args.cmd == "snapshot":
        return cmd_snapshot(args)
    if args.cmd == "lock":
        return cmd_lock(args)
    if args.cmd == "check":
        return cmd_check(args)
    if args.cmd == "selftest":
        import selftest
        return selftest.main(json_out=args.json, meta=args.meta)
    ap.print_help()
    return 2


if __name__ == "__main__":
    sys.exit(main())
