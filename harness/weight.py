#!/usr/bin/env python3
"""Measure loaded-token weight (chars and chars/4) of SKILL.md and references/*.md."""
from pathlib import Path
import re
import sys

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
ROOT = Path(__file__).resolve().parent.parent
SKILL = ROOT / "SKILL.md"
REFS = sorted((ROOT / "references").glob("*.md"))
BUDGET_SKILL = 2500
BUDGET_REF = 1800
total_chars, over = 0, False


def report(p, limit):
    global total_chars, over
    text = p.read_text(encoding="utf-8")
    chars = len(text)
    tok = chars / 4
    total_chars += chars
    flag = " OVER" if tok > limit else ""
    if tok > limit:
        over = True
    print(f"{p.relative_to(ROOT).as_posix()}: {chars} chars ({tok:.1f} tokens, budget <= {limit}){flag}")
    for sec in re.split(r"(?m)^(?=## )", text):
        hdr = sec.splitlines()[0] if sec.strip() else "(empty)"
        print(f"  {len(sec):6d} chars ({len(sec) / 4:6.1f} tok)  {hdr[:60]}")


report(SKILL, BUDGET_SKILL)
for p in REFS:
    report(p, BUDGET_REF)
print(f"TOTAL: {total_chars} chars ({total_chars / 4:.1f} tokens)")
sys.exit(1 if over else 0)
