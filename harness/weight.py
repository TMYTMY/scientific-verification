#!/usr/bin/env python3
"""Measure loaded-token weight (chars and chars/4) of SKILL.md and references/*.md."""
from pathlib import Path
import re
import sys

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
ROOT = Path(__file__).resolve().parent.parent
FILES = [ROOT / "SKILL.md"] + sorted((ROOT / "references").glob("*.md"))
total_chars, over = 0, False
for p in FILES:
    text = p.read_text(encoding="utf-8")
    chars = len(text)
    tok = chars / 4
    total_chars += chars
    if tok > 4000:
        over = True
    print(f"{p.relative_to(ROOT).as_posix()}: {chars} chars ({tok:.1f} tokens)")
    for sec in re.split(r"(?m)^(?=## )", text):
        hdr = sec.splitlines()[0] if sec.strip() else "(empty)"
        print(f"  {len(sec):6d} chars ({len(sec) / 4:6.1f} tok)  {hdr[:60]}")
print(f"TOTAL: {total_chars} chars ({total_chars / 4:.1f} tokens)")
sys.exit(1 if over else 0)
