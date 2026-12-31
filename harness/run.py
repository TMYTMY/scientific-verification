#!/usr/bin/env python3
"""scientific-verification harness: the machine-decidable half of the skill, as exit codes.

    python <skill>/harness/run.py snapshot                 # Gate 0A step 1: BASE / PRE_STATUS / PRE_HASHES
    python <skill>/harness/run.py lock <acceptance files>  # Gate 0A step 3: LOCK (prints the digest for the card)
    python <skill>/harness/run.py check [--json] [--commit-set FILE]  # before delivery: lock, worktree, scans, manifest
    python <skill>/harness/run.py selftest [--meta]        # prove the harness still catches its frozen defects

Exit codes: 0 = pass, 1 = a check failed, 2 = usage or environment error (missing path, no snapshot, no git).
Run from the project directory (or pass --repo). Python 3.8+, stdlib only.
"""
import argparse
import importlib
import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

gitio = importlib.import_module("checks.gitio")
lock = importlib.import_module("checks.lock")
manifest = importlib.import_module("checks.manifest")
scanners = importlib.import_module("checks.scanners")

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
NOT_COVERED_ITEMS = [  # (keys, text): the text is what every report prints; the keys are what the docs must name
    (("Gate 1",),
     "Gate 1: whether the two paths are truly independent (common-source bias)"),
    (("Gate 2",),
     "Gate 2: which invariants are the right ones"),
    (("Gate 0B",),
     "Gate 0B: choosing and applying the mutation (manual; see SKILL.md)"),
    (("dependency walk",),
     "scoped tiering: dependency walk and doubt escalation"),
    (("metric definitions", "HITL"),
     "metric definitions, non-decidable claims and every HITL decision"),
    (("regex heuristics",),
     "scan rules are regex heuristics over tokenised lines, not a parser: every hit needs a reason, every miss "
     "is possible"),
]
NOT_COVERED = [text for _, text in NOT_COVERED_ITEMS]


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


def _load_commit_set(path):
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError) as exc:
        return None, _die("--commit-set: cannot read JSON %s: %s" % (path, exc))
    if not isinstance(data, dict):
        return None, _die("--commit-set: expected a JSON object with paths")
    paths = data.get("paths", [])
    if not isinstance(paths, list) or not all(isinstance(p, str) for p in paths):
        return None, _die("--commit-set: paths must be a list of strings")
    if "all" in data and not isinstance(data["all"], bool):
        return None, _die("--commit-set: all must be a boolean")
    if "index" in data and not isinstance(data["index"], str):
        return None, _die("--commit-set: index must be a string")
    if "objects" in data and not isinstance(data["objects"], str):
        return None, _die("--commit-set: objects must be a string")
    return data, 0


def cmd_snapshot(args):
    root, is_git = _root(args)
    cur_head = gitio.head(root) if is_git else None
    try:
        st = (lock.rebase_pre(root, is_git, cur_head=cur_head) if args.rebase_pre
              else lock.snapshot(root, is_git, force=args.force, cur_head=cur_head))
    except (lock.StateExists, lock.NoState, lock.CorruptState) as e:
        return _die(str(e))
    if getattr(args, "tier3", False):
        if st.get("lock") or st.get("lock_history"):
            return _die("cannot set --tier3: a LOCK or lock_history was already recorded in this task")
        st["tier3"] = True
    st["manifest"] = manifest.snapshot_view(root, is_git, cur_head=cur_head)
    lock.save(root, st)
    base = st["base"] or "N/A"
    out = dict(base=base, base_kind=st.get("base_kind", "N/A"), pre_status=len(st["pre_status"]),
               pre_hashes=len(st["pre_hashes"]), pre_dirty=len(st.get("pre_dirty") or {}),
               scratch_excluded=st["excluded"], manifest=st["manifest"]["state"], state_file=lock.STATE_REL,
               tier3=bool(st.get("tier3")),
               relock=st.get("lock_history") or [], pre_history=st.get("pre_history") or [])
    _emit(args, out, "BASE=%s (%s) | PRE_STATUS=%d (PRE_HASHES %d, PRE_DIRTY %d) | scratch excluded=%s | manifest=%s"
          % (base[:12], out["base_kind"], out["pre_status"], out["pre_hashes"], out["pre_dirty"],
             out["scratch_excluded"], out["manifest"]))
    return 0


def cmd_lock(args):
    root, is_git = _root(args)
    try:
        st = lock.load(root)
    except lock.CorruptState as e:
        return _die(str(e))
    if st is None:
        return _die("no snapshot: run `snapshot` first (Gate 0A step 1 comes before the lock)")
    if getattr(args, "tier3", False):
        if args.files:
            return _die("--tier3 takes no files (pure Tier 3 has no Gate 0A acceptance file)")
        if st.get("lock") or st.get("lock_history"):
            return _die("cannot set --tier3: a LOCK was already recorded in this task")
        st["tier3"] = True
        lock.save(root, st)
        _emit(args, dict(lock=None, tier3=True, files={}), "LOCK=N/A (tier3 recorded in state)")
        return 0
    if not args.files:
        return _die("lock requires acceptance file(s), or --tier3 for pure Tier 3")
    cwd = os.path.abspath(os.getcwd())
    try:
        in_root = os.path.commonpath([cwd, root]) == root
    except ValueError:
        in_root = False
    norm_files = []
    for f in args.files:
        abs_f = os.path.abspath(f) if (os.path.isabs(f) or in_root) else os.path.abspath(os.path.join(root, f))
        norm_files.append(os.path.relpath(abs_f, root).replace(os.sep, "/"))
    outside = [p for p in norm_files if p == ".." or p.startswith("../") or os.path.isabs(p)]
    if outside:
        return _die("path outside repository: %s" % ", ".join(outside))
    reserved = [p for p in norm_files if p == lock.STATE_REL or p.startswith(lock.LOCK_CONTENT_REL + "/")]
    if reserved:
        return _die("cannot lock harness state file: %s" % ", ".join(reserved))
    files = norm_files
    auto = [] if args.no_auto else lock.auto_lock_paths(root, files)
    missing = [p for p in files if not os.path.isfile(os.path.join(root, *p.split("/")))]
    if missing:
        return _die("path not found: %s" % ", ".join(missing))
    dig, _ = lock.lock(root, st, files + auto)
    _emit(args, dict(lock=dig, files=st["lock"], auto_locked=auto),
          "LOCK=%s over %d file(s): %s%s" % (dig, len(st["lock"]),
                                             ", ".join("%s %s" % (v[:12], k) for k, v in sorted(st["lock"].items())),
                                             " | auto-locked: %s" % ", ".join(auto) if auto else ""))
    return 0


def cmd_check(args):
    t_all = time.perf_counter()
    root, is_git = _root(args)
    try:
        st = lock.load(root)
    except lock.CorruptState as e:
        return _die(str(e))
    checks = {}
    commit_set = None
    if args.commit_set:
        commit_set, code = _load_commit_set(args.commit_set)
        if commit_set is None:
            return code

    cur_head = gitio.head(root) if is_git else None

    t0 = time.perf_counter()
    checks["lock"] = lock.verify_lock(root, st, tier3=args.tier3, commit_set=commit_set, cur_head=cur_head)
    checks["lock"]["ms"] = _ms(t0)

    t0 = time.perf_counter()
    checks["relock"] = lock.verify_relock(root, st)
    checks["relock"]["ms"] = _ms(t0)

    t0 = time.perf_counter()
    if args.paths or st is None:
        checks["late_snapshot"] = dict(status="skip", reason="no snapshot" if st is None else "--paths mode",
                                       violations=[])
    else:
        checks["late_snapshot"] = lock.verify_late(root, st, commit_set)
    checks["late_snapshot"]["ms"] = _ms(t0)

    t0 = time.perf_counter()
    head_fallback = bool(st and st.get("base_kind") == lock.HEAD_FALLBACK)
    if args.paths:
        missing = [p for p in args.paths if not os.path.exists(p)]
        if missing:
            return _die("path not found: %s" % ", ".join(missing))
        res = scanners.scan_paths(args.paths, include_docs=args.include_docs)
    elif is_git:
        if args.base:
            checks["base"] = _verify_base(root, st, args.base)
            base = args.base
            pre = (st.get("pre_hashes") or {}) if (st is not None and checks["base"]["status"] == "pass") else {}
        elif st is not None:
            base, pre = st.get("base"), st.get("pre_hashes") or {}
        else:
            return _die("no snapshot and no --base: run `snapshot` before starting, or pass --base <rev>")
        try:
            res = scanners.scan(root, base, pre_hashes=pre, include_docs=args.include_docs, exclude=args.exclude,
                                head_fallback=head_fallback, commit_set=commit_set, cur_head=cur_head)
        except gitio.GitError as e:
            return _die(str(e))
    else:
        return _die("not a git repository: pass --paths <files or dirs> to scan them whole")
    scan_ms = _ms(t0)
    checks["scan_added"] = dict(status="fail" if res["added"]["hits"] else "pass", hits=res["added"]["hits"],
                                skipped_binary=res["skipped_binary"], skipped_docs=res["skipped_docs"],
                                skipped_undecodable=res["skipped_undecodable"],
                                excluded=res["excluded"], ms=scan_ms)
    checks["scan_removed"] = dict(status="fail" if res["removed"]["hits"] else "pass",
                                  removed_assertion_lines=len(res["removed"]["hits"]), hits=res["removed"]["hits"])

    t0 = time.perf_counter()
    wt = lock.verify_pre(root, st, cur_head=cur_head) if not args.paths else dict(status="skip", reason="--paths mode")
    wt["changed"] = res["changed"]
    wt["new_untracked"] = res["new_untracked"]
    wt["ms"] = _ms(t0)
    checks["worktree"] = wt

    t0 = time.perf_counter()
    checks["manifest"] = manifest.check(root, is_git, st, res["changed"], res["renamed"], commit_set=commit_set,
                                        cur_head=cur_head)
    checks["manifest"]["ms"] = _ms(t0)
    if ((args.tier3 or (st and st.get("tier3")))
            and checks["lock"]["status"] == "skip"
            and checks["manifest"].get("tier1_changed")):
        checks["lock"] = dict(
            status="fail", reason="tier3 is not allowed when Tier 1 manifest paths changed",
            digest=None, files=0, mismatch=[], relocks=(st or {}).get("lock_history") or [],
            ms=checks["lock"]["ms"])

    failed = [k for k, v in checks.items() if v["status"] == "fail"]
    report = dict(harness=VERSION, repo=root, base=(args.base or (st or {}).get("base") or "N/A"),
                  base_source="cli" if args.base else "snapshot" if st is not None else "none",
                  verdict="fail" if failed else "pass", failed=failed, checks=checks, not_covered=NOT_COVERED,
                  ms=_ms(t_all))
    if args.json:
        print(json.dumps(report, ensure_ascii=True, indent=1))
    else:
        _human(report)
    return 1 if failed else 0


def _verify_base(root, st, base):
    """--base must not let the agent choose its own baseline: it has to equal the snapshot BASE."""
    snap = (st or {}).get("base")
    if st is None:
        return dict(status="pass", reason="no snapshot: --base %s allowed (base_source=cli)" % base)
    r = gitio.git(root, "rev-parse", "--verify", "-q", base + "^{commit}", ok=(0, 1))
    resolved = r.stdout.decode().strip() if r.returncode == 0 else None
    if resolved is None:
        return dict(status="fail", reason="override --base %s does not resolve to a commit" % base)
    if resolved != snap:
        return dict(status="fail", reason="override --base %s differs from snapshot BASE %s"
                    % (base, (snap or "N/A")[:12]))
    return dict(status="pass", reason="--base %s matches snapshot BASE %s" % (base, resolved[:12]))


def _human(r):
    c = r["checks"]
    tag = lambda s: {"pass": "PASS", "fail": "FAIL", "skip": "SKIP"}[s]
    lk = c["lock"]
    print("%s lock          %s" % (tag(lk["status"]), lk.get("reason") or "LOCK=%s, %d file(s)" % (lk["digest"],
                                                                                              lk["files"])))
    for m in lk.get("mismatch", []):
        print("     %s locked %s now %s" % (m["path"], m["locked"], m["now"]))
    for h in lk.get("relocks") or []:
        print("     lock_history %s -> %s at %s%s" % ((h.get("old") or "N/A")[:12], (h.get("new") or "N/A")[:12],
                                                     h.get("at") or "?", " (%s)" % h["reason"] if h.get("reason") else ""))
    rl = c["relock"]
    print("%s relock        %s" % (tag(rl["status"]), rl.get("reason") or
                                  "%d stored lock_history content pair(s) unchanged" % rl.get("checked", 0)))
    for v in rl.get("violations", []):
        print("     %s old %s: %d weakening hit(s)" % (v["path"], v["old"], len(v.get("hits") or [])))
    ls = c.get("late_snapshot") or {}
    if ls:
        print("%s late_snapshot %s" % (tag(ls["status"]), ls.get("reason") or "no PRE-recorded edit precedes the snapshot"))
        for v in ls.get("violations", []):
            print("     %s matches PRE record (%s, %s)" % (v["path"], v["source"], v["sha"]))
    wt = c["worktree"]
    moved = " (HEAD moved since snapshot)" if wt.get("head_moved") else ""
    print("%s worktree      %s%s" % (tag(wt["status"]), wt.get("reason") or "PRE_HASHES %d checked, BASE=%s; %d changed, "
                                       "%d new/modified untracked" % (wt["checked"], (wt["base"] or "N/A")[:12],
                                                                      len(wt["changed"]), len(wt["new_untracked"])),
                                       moved))
    for v in wt.get("violations", []):
        kind = " (%s)" % v["kind"] if v.get("kind") else ""
        print("     %s was %s now %s%s" % (v["path"], v["before"], v["now"], kind))
    for h in wt.get("pre_history") or []:
        print("     pre_history re-recorded pre %s -> %s at %s (%d path(s) changed)"
              % ((h.get("old_base") or "N/A")[:12], (h.get("new_base") or "N/A")[:12], h.get("at"),
                 len(h.get("changed_paths") or [])))
    if "base" in c:
        print("%s base          %s" % (tag(c["base"]["status"]), c["base"].get("reason")))
    sa = c["scan_added"]
    extras = []
    if sa.get("skipped_docs"):
        extras.append("docs skipped: %d" % len(sa["skipped_docs"]))
    if sa.get("skipped_undecodable"):
        extras.append("undecodable skipped: %d" % len(sa["skipped_undecodable"]))
    extra_s = (", " + ", ".join(extras)) if extras else ""
    print("%s scan_added    %d hit(s)%s" % (tag(sa["status"]), len(sa["hits"]), extra_s))
    for p in sa.get("skipped_undecodable") or []:
        print("     undecodable: %s" % p)
    for h in sa["hits"]:
        hint = (" — hint: %s" % h["hint"]) if h.get("hint") else ""
        print("     %s:%d [%s] %s%s" % (h["path"], h["line"], h["rule"], h["text"], hint))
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
    print(json.dumps(obj, ensure_ascii=True, indent=1) if getattr(args, "json", False) else line)


_HIGH_RISK_SEG = None


def _is_high_risk_path(path):
    """Return True if *path* touches security/money/migration/CI paths (excluding tests and plain docs)."""
    import re
    global _HIGH_RISK_SEG
    if _HIGH_RISK_SEG is None:
        _HIGH_RISK_SEG = re.compile(
            r"(?:^|[/._-])(?:prod|production|deploy|billing|revenue|payment|payroll|"
            r"money|financial|auth|authentication|authorization|credential|migrations?|release)(?:$|[/._-])",
            re.I,
        )
    norm = path.replace("\\", "/")
    low = norm.lower()
    if low.startswith(".github/workflows/"):
        return True
    if low.endswith((".md", ".rst", ".txt")):
        return False
    base = os.path.basename(low)
    parts = low.split("/")
    if any(p in ("tests", "__tests__", "test") for p in parts[:-1]):
        return False
    if (base.startswith("test_") or base.endswith(("_test.py", "_test.go", ".test.ts", ".test.tsx",
                                                     ".test.js", ".test.jsx", ".spec.ts", ".spec.tsx",
                                                     ".spec.js", ".spec.jsx"))):
        return False
    return bool(_HIGH_RISK_SEG.search(norm))


def cmd_scan(args):
    """Stateless anti-cheat scan + high-risk path escalation check (used by sv-gate fast_repos)."""
    t_all = time.perf_counter()
    root, is_git = _root(args)
    if not is_git:
        return _die("not a git repository: %s" % root)
    commit_set = None
    if args.commit_set:
        commit_set, code = _load_commit_set(args.commit_set)
        if commit_set is None:
            return code
    cur_head = gitio.head(root)
    if args.base:
        r = gitio.git(root, "rev-parse", "--verify", "-q", args.base + "^{commit}", ok=(0, 1))
        if r.returncode != 0:
            return _die("scan --base %s does not resolve to a commit" % args.base)
        base = r.stdout.decode("utf-8").strip()
        if cur_head:
            mb = gitio.git(root, "merge-base", base, cur_head, ok=(0, 1))
            if mb.returncode == 0 and mb.stdout.decode("utf-8").strip():
                base = mb.stdout.decode("utf-8").strip()
    else:
        base = cur_head if cur_head else None
    try:
        res = scanners.scan(root, base, pre_hashes={}, include_docs=args.include_docs,
                            exclude=args.exclude, commit_set=commit_set, cur_head=cur_head)
    except gitio.GitError as e:
        return _die(str(e))
    mf = manifest.inspect(root, cur_head=cur_head)
    changed = list(res.get("changed") or [])
    new_untracked = list(res.get("new_untracked") or [])
    # In commit_set mode, focus escalation on files actually entering the commit.
    if commit_set is not None and not commit_set.get("all"):
        scope = set(commit_set.get("paths") or [])
    else:
        scope = set(changed) | set(new_untracked)
    escalate_paths = sorted(p for p in scope if _is_high_risk_path(p))
    if mf.get("state") == "approved":
        for p in sorted(scope):
            for pref in mf.get("prefixes") or []:
                if p == pref or p.startswith(pref):
                    if p not in escalate_paths:
                        escalate_paths.append(p)
    template_touched = sorted(p for p in scope if p.replace("\\", "/").startswith(manifest.TEMPLATES + "/"))
    added_hits = res["added"]["hits"]
    removed_hits = res["removed"]["hits"]
    if escalate_paths or template_touched:
        verdict = "escalate"
    elif added_hits or removed_hits:
        verdict = "fail"
    else:
        verdict = "pass"
    report = dict(
        harness=VERSION, repo=root, base=base or "N/A", verdict=verdict,
        escalate_paths=escalate_paths, template_touched=template_touched,
        checks=dict(
            scan_added=dict(status="fail" if added_hits else "pass", hits=added_hits,
                            skipped_undecodable=res["skipped_undecodable"]),
            scan_removed=dict(status="fail" if removed_hits else "pass",
                              removed_assertion_lines=len(removed_hits), hits=removed_hits),
            manifest=dict(state=mf.get("state"), reasons=mf.get("reasons") or []),
        ),
        paths=sorted(scope),
        ms=_ms(t_all),
    )
    if args.json:
        print(json.dumps(report, indent=1, ensure_ascii=True))
    else:
        if verdict == "escalate":
            targets = escalate_paths + template_touched
            print("ESCALATE high-risk path(s): %s" % ", ".join(targets[:8]))
            print("Next: run Strict gates (snapshot -> lock -> check)")
        elif verdict == "fail":
            for h in added_hits[:8]:
                print("FAIL scan_added   %s:%d [%s] %s" % (h["path"], h["line"], h["rule"], h["text"]))
            for h in removed_hits[:8]:
                print("FAIL scan_removed %s:%d %s" % (h["from_path"], h["old_line"], h["text"]))
        else:
            print("PASS scan (%d file(s), 0 hits, base=%s) in %.0f ms" % (
                len(scope), (base or "N/A")[:12], report["ms"]))
    return 0 if verdict == "pass" else 1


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
    p.add_argument("--tier3", action="store_true", help="record pure Tier 3 (no LOCK required) in snapshot state")
    g = p.add_mutually_exclusive_group()
    g.add_argument("--force", action="store_true",
                   help="re-take a snapshot over an existing one; a discarded LOCK is recorded in lock_history "
                        "and listed by `check`")
    g.add_argument("--rebase-pre", action="store_true",
                   help="re-record pre-change state (human edited the worktree meanwhile); LOCK is kept")
    p = sub.add_parser("lock", help="fingerprint acceptance files (Gate 0A LOCK)")
    p.add_argument("files", nargs="*")
    p.add_argument("--json", action="store_true")
    p.add_argument("--tier3", action="store_true", help="record pure Tier 3 (LOCK=N/A) in snapshot state")
    p.add_argument("--no-auto", action="store_true", help="do not also lock conftest.py / runner config that can "
                   "override the locked files")
    p = sub.add_parser("check", help="run every decidable delivery check")
    p.add_argument("--json", action="store_true")
    p.add_argument("--tier3", action="store_true", help="pure Tier 3 task: no LOCK required (status SKIP, not FAIL)")
    p.add_argument("--base", help="compare against this revision instead of the snapshot BASE")
    p.add_argument("--paths", nargs="+", help="scan these files/dirs whole (no-git or explicit mode)")
    p.add_argument("--commit-set", metavar="FILE", help="JSON file with the files the commit will include "
                   "({\"paths\": [...], optional \"all\": bool, \"index\": path, \"objects\": path}); compares INDEX blobs")
    p.add_argument("--include-docs", action="store_true", help="also scan .md/.rst/.txt prose files")
    p.add_argument("--exclude", action="append", default=[], metavar="GLOB",
                   help="skip paths matching GLOB (reported in the output; every exclusion needs a reason)")
    p = sub.add_parser("scan", help="stateless anti-cheat scan + high-risk path escalation check")
    p.add_argument("--json", action="store_true")
    p.add_argument("--base", help="compare against this revision instead of HEAD (e.g. main for multi-commit branch audit)")
    p.add_argument("--commit-set", metavar="FILE", help="JSON commit-set file (for sv-gate fast_repos)")
    p.add_argument("--include-docs", action="store_true")
    p.add_argument("--exclude", action="append", default=[], metavar="GLOB")
    p = sub.add_parser("selftest", help="score the harness against its locked defect corpus")
    p.add_argument("--json", action="store_true")
    p.add_argument("--meta", action="store_true", help="also mutate the harness itself and require selftest to fail")
    web_check = importlib.import_module("web_check")
    data_check = importlib.import_module("data_check")
    dag_check = importlib.import_module("dag_check")
    learn = importlib.import_module("learn")
    web_check.register(sub)
    data_check.register(sub)
    dag_check.register(sub)
    learn.register(sub)
    args = ap.parse_args(argv)
    if args.cmd == "snapshot":
        return cmd_snapshot(args)
    if args.cmd == "lock":
        return cmd_lock(args)
    if args.cmd == "check":
        return cmd_check(args)
    if args.cmd == "scan":
        return cmd_scan(args)
    if args.cmd == "web":
        return web_check.main(args)
    if args.cmd == "data":
        return data_check.main(args)
    if args.cmd == "dag":
        return dag_check.main(args)
    if args.cmd == "learn":
        return learn.main(args)
    if args.cmd == "selftest":
        import selftest
        return selftest.main(json_out=args.json, meta=args.meta)
    ap.print_help()
    return 2


if __name__ == "__main__":
    sys.exit(main())
