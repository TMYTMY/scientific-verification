#!/usr/bin/env python3
"""Escaped-bug learning loop with hard 15-lesson cap (anti-Context-Rot) and bi-weekly stats.

Stores local-only records in:
  .agents/sv-ledger.jsonl   append-only outcome log
  .agents/lessons.md        compact active lessons (<= 15 entries)

Python 3.8+, stdlib only. Zero telemetry.
"""
import datetime
import json
import os
import re
import subprocess
import time
from collections import Counter
from pathlib import Path

DOMAINS = ("web", "data", "dag", "code")
BLINDSPOTS = (
    "browser-only",
    "mock-drift",
    "reload-lost",
    "integration-seam",
    "sql-def",
    "env-build",
    "legal-gaming",
    "edge-case",
)
MAX_ACTIVE_LESSONS = 15
LEDGER_REL = os.path.join(".agents", "sv-ledger.jsonl")
LESSONS_REL = os.path.join(".agents", "lessons.md")
_LESSON_RE = re.compile(r"^- `?(L\d+)`?\s+\[([^/\]]+)/([^\]]+)\]\s+\((\d{4}-\d{2}-\d{2})\)\s+(.*)$")


def _root_for(repo_arg):
    base = Path(os.path.abspath(repo_arg)).resolve()
    try:
        top = subprocess.check_output(
            ["git", "rev-parse", "--show-toplevel"],
            cwd=str(base), stderr=subprocess.DEVNULL, timeout=5,
        ).decode("utf-8", errors="replace").strip()
        if top:
            return Path(top).resolve()
    except Exception:
        pass
    return base


def _head_short(root):
    try:
        return subprocess.check_output(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=str(root), stderr=subprocess.DEVNULL, timeout=5,
        ).decode("utf-8", errors="replace").strip() or None
    except Exception:
        return None


def _today():
    return datetime.date.today().isoformat()


def _now_iso():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _append_ledger(root, entry):
    path = root / LEDGER_REL
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry, ensure_ascii=False) + "\n")


def _read_ledger(root):
    path = root / LEDGER_REL
    if not path.is_file():
        return []
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            out.append(json.loads(line))
        except ValueError:
            continue
    return out


def _read_lessons(root):
    path = root / LESSONS_REL
    if not path.is_file():
        return []
    lessons = []
    for line in path.read_text(encoding="utf-8").splitlines():
        m = _LESSON_RE.match(line.strip())
        if not m:
            continue
        lid, dom, bs, dt, rest = m.groups()
        guard = None
        if " | guard: " in rest:
            text, guard_part = rest.split(" | guard: ", 1)
            guard = guard_part.strip().strip("`")
        else:
            text = rest
        lessons.append({"id": lid, "domain": dom, "blindspot": bs, "date": dt, "text": text.strip(), "guard": guard})
    return lessons


def _write_lessons(root, lessons):
    path = root / LESSONS_REL
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = ["# Active Lessons (%d/%d)" % (len(lessons), MAX_ACTIVE_LESSONS), ""]
    for item in lessons:
        tail = (" | guard: `%s`" % item["guard"]) if item.get("guard") else ""
        lines.append("- `%s` [%s/%s] (%s) %s%s" % (item["id"], item["domain"], item["blindspot"], item["date"], item["text"], tail))
    if not lessons:
        lines.append("_No active lessons yet._")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _next_lesson_id(root, active):
    used = {int(x["id"][1:]) for x in active if x["id"].startswith("L") and x["id"][1:].isdigit()}
    for entry in _read_ledger(root):
        lid = entry.get("lesson_id")
        if isinstance(lid, str) and lid.startswith("L") and lid[1:].isdigit():
            used.add(int(lid[1:]))
    return "L%02d" % (max(used) + 1 if used else 1)


def _emit(args, obj, text):
    if args.json:
        print(json.dumps(obj, ensure_ascii=True, indent=1))
    else:
        print(text)


def register(sub):
    p = sub.add_parser("learn", help="track one-shot passes, escaped bugs, and capped active lessons (<=15)")
    mode = p.add_mutually_exclusive_group(required=True)
    mode.add_argument("--pass", dest="is_pass", action="store_true", help="record a one-shot pass")
    mode.add_argument("--escaped", action="store_true", help="record a bug caught manually after checks passed")
    mode.add_argument("--graduate", metavar="ID", help="retire an active lesson after automating it")
    mode.add_argument("--list", action="store_true", help="list active lessons")
    mode.add_argument("--stats", action="store_true", help="show pass rate and blindspot summary")
    p.add_argument("--domain", choices=DOMAINS, help="web | data | dag | code")
    p.add_argument("--blindspot", choices=BLINDSPOTS, help="blindspot tag for --escaped")
    p.add_argument("--note", default="", help="short description")
    p.add_argument("--guard", default="", help="regression test file or command added")
    p.add_argument("--lesson", default="", help="compact 1-line rule to add to .agents/lessons.md")
    p.add_argument("--reason", default="", help="reason for --graduate")
    p.add_argument("--days", type=int, default=14, help="window in days for --stats")
    p.add_argument("--json", action="store_true")


def main(args):
    root = _root_for(args.repo)
    if args.is_pass:
        if not args.domain:
            _emit(args, {"verdict": "error", "reason": "--pass requires --domain"}, "error: --pass requires --domain")
            return 2
        entry = {
            "ts": _now_iso(), "event": "outcome", "outcome": "pass",
            "domain": args.domain, "note": args.note, "commit": _head_short(root),
        }
        _append_ledger(root, entry)
        _emit(args, {"verdict": "pass", "entry": entry}, "recorded PASS [%s]%s" % (args.domain, (" — " + args.note) if args.note else ""))
        return 0

    if args.escaped:
        if not args.domain or not args.blindspot:
            _emit(args, {"verdict": "error", "reason": "--escaped requires --domain and --blindspot"},
                  "error: --escaped requires --domain and --blindspot")
            return 2
        active = _read_lessons(root)
        lesson_id = None
        if args.lesson.strip():
            if len(active) >= MAX_ACTIVE_LESSONS:
                oldest = ", ".join("%s(%s)" % (x["id"], x["date"]) for x in active[:3])
                msg = ("lessons cap reached (%d/%d). Graduate an old lesson first with "
                       "`run.py learn --graduate <ID> --reason ...`. Oldest: %s" % (len(active), MAX_ACTIVE_LESSONS, oldest))
                _emit(args, {"verdict": "fail", "reason": msg, "active": len(active), "cap": MAX_ACTIVE_LESSONS}, msg)
                return 1
            lesson_id = _next_lesson_id(root, active)
            active.append({
                "id": lesson_id, "domain": args.domain, "blindspot": args.blindspot,
                "date": _today(), "text": args.lesson.strip(), "guard": args.guard.strip() or None,
            })
            _write_lessons(root, active)
        entry = {
            "ts": _now_iso(), "event": "outcome", "outcome": "escaped",
            "domain": args.domain, "blindspot": args.blindspot,
            "note": args.note, "guard": args.guard or None,
            "lesson_id": lesson_id, "commit": _head_short(root),
        }
        _append_ledger(root, entry)
        msg = "recorded ESCAPED [%s/%s]%s%s" % (
            args.domain, args.blindspot,
            (" lesson=" + lesson_id) if lesson_id else "",
            (" guard=" + args.guard) if args.guard else " (no --guard yet)",
        )
        _emit(args, {"verdict": "pass", "entry": entry, "active_lessons": len(active)}, msg)
        return 0

    if args.graduate:
        target_id = args.graduate.strip().upper()
        active = _read_lessons(root)
        kept = [x for x in active if x["id"].upper() != target_id]
        if len(kept) == len(active):
            msg = "lesson %s not found among active lessons (%d/%d)" % (target_id, len(active), MAX_ACTIVE_LESSONS)
            _emit(args, {"verdict": "error", "reason": msg}, msg)
            return 2
        _write_lessons(root, kept)
        _append_ledger(root, {
            "ts": _now_iso(), "event": "graduate", "lesson_id": target_id,
            "reason": args.reason, "commit": _head_short(root),
        })
        msg = "graduated %s (%d/%d active)%s" % (target_id, len(kept), MAX_ACTIVE_LESSONS, (" — " + args.reason) if args.reason else "")
        _emit(args, {"verdict": "pass", "graduated": target_id, "active_lessons": len(kept)}, msg)
        return 0

    if args.list:
        active = _read_lessons(root)
        lines = ["Active lessons: %d/%d" % (len(active), MAX_ACTIVE_LESSONS)]
        for x in active:
            tail = (" | guard: %s" % x["guard"]) if x.get("guard") else ""
            lines.append("  %s [%s/%s] (%s) %s%s" % (x["id"], x["domain"], x["blindspot"], x["date"], x["text"], tail))
        _emit(args, {"verdict": "pass", "active": len(active), "cap": MAX_ACTIVE_LESSONS, "lessons": active}, "\n".join(lines))
        return 0

    # --stats
    days = max(1, int(args.days))
    cutoff = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")
    entries = [e for e in _read_ledger(root) if e.get("event") == "outcome" and str(e.get("ts", "")) >= cutoff]
    passes = sum(1 for e in entries if e.get("outcome") == "pass")
    escaped = [e for e in entries if e.get("outcome") == "escaped"]
    total = passes + len(escaped)
    rate = (passes / float(total)) if total else None
    by_domain = {}
    for dom in DOMAINS:
        dp = sum(1 for e in entries if e.get("domain") == dom and e.get("outcome") == "pass")
        de = sum(1 for e in entries if e.get("domain") == dom and e.get("outcome") == "escaped")
        if dp or de:
            by_domain[dom] = {"pass": dp, "escaped": de, "rate": round(dp / float(dp + de), 3)}
    bs_counts = Counter(e.get("blindspot") for e in escaped if e.get("blindspot"))
    grad_candidates = [{"blindspot": k, "count": v} for k, v in bs_counts.most_common() if v >= 2]
    unguarded = sum(1 for e in escaped if not e.get("guard"))
    active = _read_lessons(root)
    summary = {
        "verdict": "pass", "window_days": days, "total": total,
        "pass": passes, "escaped": len(escaped),
        "one_shot_rate": round(rate, 3) if rate is not None else None,
        "by_domain": by_domain,
        "blindspots": dict(bs_counts.most_common()),
        "graduation_candidates": grad_candidates,
        "unguarded_escaped": unguarded,
        "active_lessons": len(active),
        "cap": MAX_ACTIVE_LESSONS,
    }
    lines = [
        "Window: last %d day(s) | total=%d pass=%d escaped=%d one-shot=%s" % (
            days, total, passes, len(escaped), ("%.1f%%" % (rate * 100)) if rate is not None else "N/A"),
        "Active lessons: %d/%d | escaped without --guard: %d" % (len(active), MAX_ACTIVE_LESSONS, unguarded),
    ]
    for dom, d in by_domain.items():
        lines.append("  domain %-5s pass=%d escaped=%d (%.1f%%)" % (dom, d["pass"], d["escaped"], d["rate"] * 100))
    if bs_counts:
        lines.append("Blindspots: " + ", ".join("%s=%d" % (k, v) for k, v in bs_counts.most_common()))
    if grad_candidates:
        lines.append("Automate next (>=2 hits): " + ", ".join("%s(%d)" % (x["blindspot"], x["count"]) for x in grad_candidates))
    _emit(args, summary, "\n".join(lines))
    return 0
