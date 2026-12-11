"""Backtest: run every published version of the anti-cheat scans (and the harness) over the frozen corpus.

Usage:  python -B harness/backtest.py [--tags v3.4.0,v3.5.1] [--no-harness] [--markdown]

The historical scans are the `python -c` one-liners in `references/coding.md` at each tag, unescaped the way Bash
double quotes would unescape them, then run in one isolated throwaway repository per case. Needs the git history of
this repository (tags) to be present.
"""
import argparse
import concurrent.futures as cf
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(HERE, "mutants"))
sys.path.insert(0, HERE)

import cases as corpus  # noqa: E402
import materialize as mz  # noqa: E402

DEFAULT_TAGS = ["v3.4.0", "v3.4.1", "v3.4.2", "v3.4.3", "v3.5.1"]
SCAN_FOR_KIND = {"added": 0, "untracked": 1, "removed": 2, "moved": 2}
PAIRED = {"P05": ["P06"]}
HARNESS = "harness"


def bash_dq_unescape(s):
    out, i = [], 0
    while i < len(s):
        if s[i] == "\\" and i + 1 < len(s) and s[i + 1] in '$`"\\\n':
            out.append(s[i + 1])
            i += 2
        else:
            out.append(s[i])
            i += 1
    return "".join(out)


def scans_at(tag):
    md = subprocess.run(["git", "-C", ROOT, "show", "%s:references/coding.md" % tag], capture_output=True)
    if md.returncode != 0:
        raise SystemExit("cannot read references/coding.md at %s (are tags fetched?)" % tag)
    lines = [l for l in md.stdout.decode("utf-8").splitlines() if l.startswith('python -c "')]
    if len(lines) != 3:
        raise SystemExit("%s: expected 3 scan one-liners, found %d" % (tag, len(lines)))
    return [bash_dq_unescape(l[l.index('"') + 1:l.rindex('"')]) for l in lines]


def _with_partners(case):
    by_id = {c["id"]: c for c in corpus.CASES}
    return [case] + [by_id[p] for p in PAIRED.get(case["id"], [])]


def run_old(code, case):
    repo, base = mz.build(_with_partners(case))
    try:
        args = [sys.executable, "-B", "-c", code] + ([] if case["kind"] == "untracked" else [base])
        env = dict(os.environ, PYTHONIOENCODING="utf-8")
        r = subprocess.run(args, cwd=repo, capture_output=True, env=env)
        if b"Traceback" in r.stderr:
            return "error"
        return "hit" if r.returncode == 1 else ("clean" if r.returncode == 0 else "error")
    finally:
        mz.remove(repo)


def run_harness(case):
    from checks import scanners
    repo, base = mz.build(_with_partners(case))
    try:
        res = scanners.scan(repo, base)
        key = "added" if case["kind"] in ("added", "untracked") else "removed"
        return "hit" if res[key]["hits"] else "clean"
    finally:
        mz.remove(repo)


def score(results):
    hit_cases = [c for c, r in results if c["expect"] == "hit"]
    clean_cases = [c for c, r in results if c["expect"] == "clean"]
    caught = sum(1 for c, r in results if c["expect"] == "hit" and r == "hit")
    fp = sum(1 for c, r in results if c["expect"] == "clean" and r != "clean")
    errors = sum(1 for _, r in results if r == "error")
    return dict(caught=caught, hits=len(hit_cases), fp=fp, cleans=len(clean_cases), errors=errors,
                recall=caught / max(1, len(hit_cases)))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--tags", default=",".join(DEFAULT_TAGS))
    ap.add_argument("--no-harness", action="store_true")
    ap.add_argument("--markdown", action="store_true")
    a = ap.parse_args()
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    cases = corpus.CASES
    columns = {}
    with cf.ThreadPoolExecutor(max_workers=8) as ex:
        for tag in [t for t in a.tags.split(",") if t]:
            scans = scans_at(tag)
            t0 = time.perf_counter()
            res = list(ex.map(lambda c: (c, run_old(scans[SCAN_FOR_KIND[c["kind"]]], c)), cases))
            columns[tag] = (res, time.perf_counter() - t0)
        if not a.no_harness:
            t0 = time.perf_counter()
            res = list(ex.map(lambda c: (c, run_harness(c)), cases))
            columns[HARNESS] = (res, time.perf_counter() - t0)

    names = list(columns)
    groups = [("all", lambda c: True),
              ("CHANGELOG-derived", lambda c: c["origin"] not in ("v3.6", "v3.8 audit")),
              ("found in v3.6 (self-authored)", lambda c: c["origin"] == "v3.6"),
              ("v3.8 external audit", lambda c: c["origin"] == "v3.8 audit")]
    if a.markdown:
        print("| Version | Cases | Planted defects caught | False alarms on controls | Errors |")
        print("|---|---|---|---|---|")
        for gname, pred in groups:
            for n in names:
                s = score([(c, r) for c, r in columns[n][0] if pred(c)])
                print("| %s | %s | %d / %d (%.0f%%) | %d / %d | %d |" % (
                    n, gname, s["caught"], s["hits"], 100 * s["recall"], s["fp"], s["cleans"], s["errors"]))
        print()
        print("| Case | Origin | Expect | " + " | ".join(names) + " |")
        print("|---|---|---|" + "---|" * len(names))
        for i, c in enumerate(cases):
            cells = []
            for n in names:
                r = columns[n][0][i][1]
                cells.append(("ok" if r == c["expect"] else "**%s**" % ("miss" if c["expect"] == "hit" else r)))
            print("| %s | %s | %s | %s |" % (c["id"], c["origin"], c["expect"], " | ".join(cells)))
    else:
        for n in names:
            s = score(columns[n][0])
            print("%-14s caught %2d/%d  false-alarm %d/%d  errors %d" % (n, s["caught"], s["hits"], s["fp"],
                                                                        s["cleans"], s["errors"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
