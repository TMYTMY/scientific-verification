"""Speed benchmark: v3.5.1 one-liner scans (3 processes) vs `run.py check` on one synthetic repository.

Usage: python -B harness/bench.py [--files 400] [--changed 200] [--untracked 50] [--repeat 5] [--tag v3.5.1]
The repository is generated with a fixed seed, so runs are comparable across machines and versions.
"""
import argparse
import os
import random
import statistics
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "mutants"))

import backtest  # noqa: E402
import materialize as mz  # noqa: E402

PY = ["import os", "def f{i}(x):", "    y = x * {i}", "    return y + 1", "", "def test_f{i}():",
      "    assert f{i}(1) == {j}", "    # comment line {i}", ""]
TS = ["export function g{i}(x: number): number {{", "  const y = x * {i};", "  return y + 1;", "}}",
      "test('g{i}', () => {{", "  expect(g{i}(1)).toBe({j});", "}});", "// note {i}", ""]


def body(ext, n, rnd):
    tpl = PY if ext == ".py" else TS
    out = []
    for i in range(n // len(tpl)):
        out += [l.format(i=i, j=i + 1) for l in tpl]
        if rnd.random() < 0.02:
            out.append("value = 'as any'  # string, not a cast" if ext == ".py" else "const s = 'as any';")
    return "\n".join(out) + "\n"


def build(files, changed, untracked, lines=300):
    rnd = random.Random(42)
    repo = mz.init_repo(prefix="sv-bench-")
    paths = ["pkg%02d/mod%03d%s" % (k % 20, k, ".py" if k % 2 else ".ts") for k in range(files)]
    for p in paths:
        mz.write(repo, p, body(os.path.splitext(p)[1], lines, rnd).encode())
    mz.git(repo, "add", "-A")
    mz.git(repo, "commit", "-q", "-m", "base")
    base = mz.git(repo, "rev-parse", "HEAD").stdout.decode().strip()
    for p in rnd.sample(paths, changed):
        with open(os.path.join(repo, p), encoding="utf-8") as f:
            ls = f.read().split("\n")
        for _ in range(10):
            ls.insert(rnd.randrange(len(ls)), "x_%d = %d" % (rnd.randrange(1000), rnd.randrange(1000))
                      if p.endswith(".py") else "const x%d = %d;" % (rnd.randrange(1000), rnd.randrange(1000)))
        del ls[rnd.randrange(len(ls))]
        mz.write(repo, p, "\n".join(ls).encode())
    for k in range(untracked):
        mz.write(repo, "new/n%03d.py" % k, body(".py", lines, rnd).encode())
    return repo, base


def timed(cmds, cwd):
    t0 = time.perf_counter()
    codes = [subprocess.run(c, cwd=cwd, capture_output=True).returncode for c in cmds]
    return time.perf_counter() - t0, codes


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--files", type=int, default=400)
    ap.add_argument("--changed", type=int, default=200)
    ap.add_argument("--untracked", type=int, default=50)
    ap.add_argument("--repeat", type=int, default=5)
    ap.add_argument("--tag", default="v3.5.1")
    a = ap.parse_args()
    repo, base = build(a.files, a.changed, a.untracked)
    try:
        s1, s2, s3 = backtest.scans_at(a.tag)
        py = [sys.executable, "-B"]
        old = [py + ["-c", s1, base], py + ["-c", s2], py + ["-c", s3, base]]
        new = [py + [os.path.join(HERE, "run.py"), "check", "--base", base]]
        to, tn = [], []
        for i in range(a.repeat):  # interleaved A/B so drift hits both sides
            for which in ((old, to), (new, tn)) if i % 2 == 0 else ((new, tn), (old, to)):
                dt, codes = timed(which[0], repo)
                which[1].append(dt)
        mo, mn = statistics.median(to), statistics.median(tn)
        print("repo: %d files, %d changed, %d untracked (%d lines each)" % (a.files, a.changed, a.untracked, 300))
        print("%s scans (3 processes): median %.0f ms  (min %.0f, max %.0f)" % (a.tag, mo * 1e3, min(to) * 1e3,
                                                                             max(to) * 1e3))
        print("harness check (1 process): median %.0f ms  (min %.0f, max %.0f)" % (mn * 1e3, min(tn) * 1e3,
                                                                                 max(tn) * 1e3))
        print("speed-up: %.1fx" % (mo / mn))
    finally:
        mz.remove(repo)
    return 0


if __name__ == "__main__":
    sys.exit(main())
