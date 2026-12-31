#!/usr/bin/env python3
"""Stateless data reconciliation, fast SQL hazard lint, and CSV contract checker.

Modes:
  run.py data --compare LEFT.csv RIGHT.csv [--key COL,...] [--sum COL,...] [--date-col COL] [--tol NUM] [--top N]
  run.py data --sql FILE.sql [...] [--strict-sql]
  run.py data --config CONTRACT.json

Python 3.8+, stdlib only. Exact Decimal arithmetic, zero network/writes.
"""
import csv
import json
import os
import re
import time
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path

NULL_TOKENS = ("", "NULL", "null", "\\N")
TYPE_NAMES = ("int", "float", "decimal", "date", "timestamp", "string")
ISO_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

# SQL rules split into hard hazards (fail) vs informational notices (warn; fail with --strict-sql).
SQL_HARD_RULES = (
    ("sql_null", "compare-with-null", re.compile(r"(?:=|<>|!=)\s*NULL\b|\bNULL\s*(?:=|<>|!=)", re.I)),
    ("sql_null", "not-in-subquery-drops-null", re.compile(r"\bNOT\s+IN\s*\(\s*SELECT\b", re.I)),
    ("sql_timezone", "floating-time", re.compile(
        r"\bCURRENT_DATE\b|\bCURRENT_TIMESTAMP\b|\bCURRENT_TIME\b|\bNOW\s*\(\s*\)"
        r"|\bGETDATE\s*\(|\bSYSDATE\b|\bLOCALTIMESTAMP\b|\bTODAY\s*\(\s*\)", re.I)),
)
SQL_NOTICE_RULES = (
    ("sql_null", "not-equal-drops-null", re.compile(r"!=")),
    ("sql_null", "not-equal-drops-null", re.compile(r"<>")),
    ("sql_null", "count-column-skips-null", re.compile(r"\bCOUNT\s*\(\s*(?!\s*\*)[^)\s]", re.I)),
)
DATE_TRUNC = re.compile(r"::\s*DATE\b|\bDATE\s*\(|\bCAST\s*\([^()]*\bAS\s+DATE\b|\bDATE_TRUNC\s*\(", re.I)
TZ_MARKERS = re.compile(r"\bAT\s+TIME\s+ZONE\b|\bCONVERT_TZ\b|\bCONVERT_TIMEZONE\b|\bTO_UTC\b", re.I)
JOIN_RE = re.compile(r"\b((?:CROSS|NATURAL)\s+(?:(?:LEFT|RIGHT|FULL)\s+(?:OUTER\s+)?)?)?JOIN\b", re.I)
ON_OR_USING_RE = re.compile(r"\b(?:ON|USING)\b", re.I)


class ConfigError(Exception):
    pass


def _result(name, status, detail):
    return {"name": str(name), "status": status, "detail": str(detail)}


def _fmt(value):
    text = format(value, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return "0" if text in ("", "-0") else text


def _is_null(value, null_tokens):
    if value is None:
        return True
    text = value.strip()
    return text == "" or text in null_tokens


def _parse_decimal(value):
    if value is None:
        return None
    text = value.strip()
    if not text:
        return None
    try:
        num = Decimal(text)
    except InvalidOperation:
        return None
    return num if num.is_finite() else None


def _iso_date(text):
    if not isinstance(text, str) or ISO_DATE.match(text.strip()) is None:
        return None
    try:
        return date.fromisoformat(text.strip())
    except ValueError:
        return None


def _parse_ts(value):
    if value is None:
        return None
    text = value.strip()
    if len(text) <= 10:
        return None
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    if re.search(r"[+-]\d{4}$", text):
        text = text[:-2] + ":" + text[-2:]
    try:
        stamp = datetime.fromisoformat(text)
    except ValueError:
        return None
    if stamp.tzinfo is None:
        return stamp
    return stamp.astimezone(timezone.utc).replace(tzinfo=None)


def _row_date(value, offset_hours=0):
    if value is None:
        return None
    text = value.strip()
    if not text:
        return None
    d = _iso_date(text)
    if d is not None:
        return d
    ts = _parse_ts(text)
    if ts is None:
        return None
    if offset_hours:
        ts = ts + timedelta(hours=offset_hours)
    return ts.date()


def _safe_csv_path(root, raw, allow_abs=False):
    text = str(raw).strip()
    if not text:
        raise ConfigError("empty CSV path")
    if "://" in text or text.startswith("//") or text.startswith("\\\\"):
        raise ConfigError("URL/UNC paths are not allowed: " + text)
    if allow_abs and os.path.isabs(text):
        p = Path(text).resolve()
    else:
        if re.match(r"^[A-Za-z]:[\\/]", text) or text.startswith(("/", "\\")):
            raise ConfigError("path must be relative: " + text)
        if ".." in re.split(r"[\\/]+", text):
            raise ConfigError("path must not contain ..: " + text)
        p = (root / Path(text)).resolve()
        try:
            p.relative_to(root.resolve())
        except ValueError:
            raise ConfigError("path escapes root: " + text)
    if not p.is_file():
        raise ConfigError("missing file: " + text)
    return p


def _load_csv(path, label):
    try:
        with path.open("r", encoding="utf-8-sig", newline="") as fh:
            reader = csv.reader(fh)
            try:
                header = next(reader)
            except StopIteration:
                return {"label": label, "header": [], "rows": [], "ragged": 0, "error": "empty file: " + label}
            if len(set(header)) != len(header):
                return {"label": label, "header": header, "rows": [], "ragged": 0, "error": "duplicate header in " + label}
            rows = []
            ragged = 0
            for raw in reader:
                if not raw:
                    continue
                if len(raw) != len(header):
                    ragged += 1
                    if len(raw) < len(header):
                        raw = raw + [""] * (len(header) - len(raw))
                rows.append(dict(zip(header, raw)))
    except (OSError, UnicodeDecodeError, csv.Error) as exc:
        return {"label": label, "header": [], "rows": [], "ragged": 0, "error": "unreadable %s: %s" % (label, exc.__class__.__name__)}
    return {"label": label, "header": header, "rows": rows, "ragged": ragged, "error": None}


def _split_csv_arg(values):
    out = []
    for v in values or []:
        for part in str(v).split(","):
            s = part.strip()
            if s and s not in out:
                out.append(s)
    return out


# -------------------------------------------------------------------------------------- Mode 1: --compare (Tableau vs SQL)
def compare_csv(root, left_raw, right_raw, keys=None, sum_cols=None, date_col=None,
                tol=Decimal("0"), null_tokens=NULL_TOKENS, top=10):
    results = []
    try:
        lp = _safe_csv_path(root, left_raw, allow_abs=True)
        rp = _safe_csv_path(root, right_raw, allow_abs=True)
    except ConfigError as exc:
        return [_result("input_load", "fail", str(exc))], 2

    left = _load_csv(lp, str(left_raw))
    right = _load_csv(rp, str(right_raw))
    errs = [t["error"] for t in (left, right) if t["error"]]
    if errs:
        return [_result("input_load", "fail", "; ".join(errs))], 1
    results.append(_result("input_load", "pass", "left=%d rows, right=%d rows" % (len(left["rows"]), len(right["rows"]))))

    missing_r = [c for c in left["header"] if c not in right["header"]]
    missing_l = [c for c in right["header"] if c not in left["header"]]
    row_diff = len(left["rows"]) - len(right["rows"])
    sr_problems = []
    if missing_r:
        sr_problems.append("missing in right: " + ",".join(missing_r))
    if missing_l:
        sr_problems.append("missing in left: " + ",".join(missing_l))
    if left["ragged"] or right["ragged"]:
        sr_problems.append("ragged rows left=%d right=%d" % (left["ragged"], right["ragged"]))
    if row_diff != 0:
        sr_problems.append("row_count diff=%+d (left=%d right=%d)" % (row_diff, len(left["rows"]), len(right["rows"])))
    results.append(_result(
        "schema_and_rows",
        "fail" if sr_problems else "pass",
        "; ".join(sr_problems) if sr_problems else "columns=%d rows=%d match" % (len(left["header"]), len(left["rows"])),
    ))

    keys = list(keys or [])
    sum_cols = list(sum_cols or [])
    for col in keys + sum_cols + ([date_col] if date_col else []):
        if col not in left["header"] or col not in right["header"]:
            results.append(_result("columns", "fail", "column %r not present in both CSVs" % col))
            return results, 1

    # Date coverage (explicit --date-col or auto-detected YYYY-MM-DD key)
    dc = date_col
    if not dc:
        for k in keys:
            sample = [r.get(k, "") for r in left["rows"][:20] if not _is_null(r.get(k), null_tokens)]
            if sample and all(_row_date(v) is not None for v in sample):
                dc = k
                break
    if dc:
        ld = {_row_date(r.get(dc)) for r in left["rows"] if not _is_null(r.get(dc), null_tokens)} - {None}
        rd = {_row_date(r.get(dc)) for r in right["rows"] if not _is_null(r.get(dc), null_tokens)} - {None}
        if not ld and not rd:
            results.append(_result("date_coverage", "warn", "no parsable dates in %s" % dc))
        else:
            only_l = sorted(d.isoformat() for d in ld - rd)
            only_r = sorted(d.isoformat() for d in rd - ld)
            lrange = "%s..%s" % (min(ld).isoformat(), max(ld).isoformat()) if ld else "empty"
            rrange = "%s..%s" % (min(rd).isoformat(), max(rd).isoformat()) if rd else "empty"
            if only_l or only_r:
                parts = ["%s left=[%s] right=[%s]" % (dc, lrange, rrange)]
                if only_l:
                    parts.append("only_left=%d %s" % (len(only_l), json.dumps(only_l[:5])))
                if only_r:
                    parts.append("only_right=%d %s" % (len(only_r), json.dumps(only_r[:5])))
                results.append(_result("date_coverage", "fail", "; ".join(parts)))
            else:
                results.append(_result("date_coverage", "pass", "%s [%s] (%d days) match" % (dc, lrange, len(ld))))

    # Key integrity
    def index_rows(table):
        counts = {}
        null_cnt = 0
        for row in table["rows"]:
            key = tuple(row.get(c, "").strip() for c in keys)
            if any(_is_null(v, null_tokens) for v in key):
                null_cnt += 1
                continue
            counts[key] = counts.get(key, 0) + 1
        dups = sorted(k for k, n in counts.items() if n > 1)
        return counts, dups, null_cnt

    if keys:
        lc, ldups, lnull = index_rows(left)
        rc, rdups, rnull = index_rows(right)
        only_lk = sorted(set(lc) - set(rc))
        only_rk = sorted(set(rc) - set(lc))
        kprobs = []
        if ldups or rdups:
            kprobs.append("duplicate_keys left=%d right=%d" % (len(ldups), len(rdups)))
        if lnull or rnull:
            kprobs.append("null_keys left=%d right=%d" % (lnull, rnull))
        if only_lk:
            kprobs.append("only_left_keys=%d %s" % (len(only_lk), json.dumps(["|".join(k) for k in only_lk[:5]])))
        if only_rk:
            kprobs.append("only_right_keys=%d %s" % (len(only_rk), json.dumps(["|".join(k) for k in only_rk[:5]])))
        results.append(_result(
            "key_integrity",
            "fail" if kprobs else "pass",
            "; ".join(kprobs) if kprobs else "%d distinct key(s) match exactly" % len(lc),
        ))

    # Sum reconciliation (overall + top N mismatched groups)
    for col in sum_cols:
        lt, rt = Decimal("0"), Decimal("0")
        lbad = rbad = 0
        lg, rg = {}, {}
        for row in left["rows"]:
            raw = row.get(col)
            val = None if _is_null(raw, null_tokens) else _parse_decimal(raw)
            if val is None:
                lbad += 1
                continue
            lt += val
            if keys:
                k = tuple(row.get(c, "").strip() for c in keys)
                lg[k] = lg.get(k, Decimal("0")) + val
        for row in right["rows"]:
            raw = row.get(col)
            val = None if _is_null(raw, null_tokens) else _parse_decimal(raw)
            if val is None:
                rbad += 1
                continue
            rt += val
            if keys:
                k = tuple(row.get(c, "").strip() for c in keys)
                rg[k] = rg.get(k, Decimal("0")) + val
        diff = lt - rt
        pct = ("%.4f%%" % (abs(diff) / abs(rt) * 100)) if rt != 0 else "N/A"
        problems = []
        if lbad or rbad:
            problems.append("non-numeric/null left=%d right=%d" % (lbad, rbad))
        if abs(diff) > tol:
            problems.append("left=%s right=%s diff=%s (%s > tol=%s)" % (_fmt(lt), _fmt(rt), _fmt(diff), pct, _fmt(tol)))
        group_diffs = []
        if keys:
            for k in set(lg) | set(rg):
                lv = lg.get(k, Decimal("0"))
                rv = rg.get(k, Decimal("0"))
                gd = lv - rv
                if abs(gd) > tol:
                    group_diffs.append((abs(gd), "|".join(k), lv, rv, gd))
            group_diffs.sort(key=lambda item: (-item[0], item[1]))
            if group_diffs:
                sample = ["%s: %s vs %s (diff=%s)" % (k, _fmt(lv), _fmt(rv), _fmt(gd))
                          for _, k, lv, rv, gd in group_diffs[:top]]
                problems.append("mismatched_groups=%d [%s]" % (len(group_diffs), "; ".join(sample)))
        if problems:
            results.append(_result("sum:" + col, "fail", "; ".join(problems)))
        else:
            results.append(_result("sum:" + col, "pass", "left=%s right=%s diff=%s (tol=%s)" % (_fmt(lt), _fmt(rt), _fmt(diff), _fmt(tol))))

    exit_code = 1 if any(r["status"] == "fail" for r in results) else 0
    return results, exit_code


# -------------------------------------------------------------------------------------- Mode 2: --sql fast lint
def _strip_sql(text):
    out = []
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch == "'":
            j = i + 1
            while j < n:
                if text[j] == "'":
                    if j + 1 < n and text[j + 1] == "'":
                        j += 2
                        continue
                    j += 1
                    break
                j += 1
            out.append("''")
            out.append("\n" * text.count("\n", i, j))
            i = j
        elif ch == "-" and i + 1 < n and text[i + 1] == "-":
            j = text.find("\n", i)
            j = n if j == -1 else j
            out.append(" " * (j - i))
            i = j
        elif ch == "/" and i + 1 < n and text[i + 1] == "*":
            j = text.find("*/", i + 2)
            j = n if j == -1 else j + 2
            out.append("".join("\n" if c == "\n" else " " for c in text[i:j]))
            i = j
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def _split_statements(clean):
    out = []
    start = 0
    for i, ch in enumerate(clean):
        if ch == ";":
            chunk = clean[start:i]
            if chunk.strip():
                out.append((1 + clean.count("\n", 0, start), chunk))
            start = i + 1
    chunk = clean[start:]
    if chunk.strip():
        out.append((1 + clean.count("\n", 0, start), chunk))
    return out


def scan_sql(root, sql_paths, strict_sql=False):
    hard = []
    notices = []
    errors = []
    for raw in sql_paths:
        try:
            p = _safe_csv_path(root, raw, allow_abs=True)
            text = p.read_text(encoding="utf-8")
        except (ConfigError, OSError, UnicodeDecodeError) as exc:
            errors.append("%s: %s" % (raw, exc))
            continue
        clean = _strip_sql(text)
        for lineno, line in enumerate(clean.split("\n"), start=1):
            for fam, rule, rx in SQL_HARD_RULES:
                if rx.search(line):
                    hard.append((fam, "%s:%d:%s" % (raw, lineno, rule)))
            for fam, rule, rx in SQL_NOTICE_RULES:
                if rx.search(line):
                    notices.append((fam, "%s:%d:%s" % (raw, lineno, rule)))
            if DATE_TRUNC.search(line) and not TZ_MARKERS.search(line):
                notices.append(("sql_timezone", "%s:%d:date-truncation-without-timezone" % (raw, lineno)))
        for start_line, stmt in _split_statements(clean):
            for m in JOIN_RE.finditer(stmt):
                prefix = (m.group(1) or "").upper()
                if "CROSS" in prefix or "NATURAL" in prefix:
                    continue
                lineno = start_line + stmt.count("\n", 0, m.start())
                if ON_OR_USING_RE.search(stmt):
                    notices.append(("sql_join", "%s:%d:join-verify-key-uniqueness" % (raw, lineno)))
                else:
                    hard.append(("sql_join", "%s:%d:join-without-on" % (raw, lineno)))
    if errors:
        return [_result("sql_input", "fail", "; ".join(errors[:5]))], 2
    results = []
    for fam in ("sql_null", "sql_timezone", "sql_join"):
        fh = sorted(set(x for f, x in hard if f == fam))
        fn = sorted(set(x for f, x in notices if f == fam))
        if fh:
            detail = "hard=%d %s" % (len(fh), " | ".join(fh[:6]))
            if fn:
                detail += " (notice=%d)" % len(fn)
            results.append(_result(fam, "fail", detail))
        elif fn:
            status = "fail" if strict_sql else "warn"
            results.append(_result(fam, status, "notice=%d %s" % (len(fn), " | ".join(fn[:6]))))
        else:
            results.append(_result(fam, "pass", "clean (%d file(s))" % len(sql_paths)))
    code = 1 if any(r["status"] == "fail" for r in results) else 0
    return results, code


# -------------------------------------------------------------------------------------- Mode 3: --config contracts
def _matches_type(value, kind):
    text = value.strip()
    if kind == "string":
        return True
    if kind == "int":
        return re.match(r"^[+-]?\d+$", text) is not None
    if kind in ("float", "decimal"):
        return _parse_decimal(text) is not None
    if kind == "date":
        return _iso_date(text) is not None
    if kind == "timestamp":
        return _parse_ts(value) is not None
    return False


def run_config(root, cfg):
    if not isinstance(cfg, dict):
        return [_result("config", "fail", "config must be a JSON object")], 2
    allowed = {"tables", "sql_files", "null_tokens", "uniqueness", "fanout",
               "missing_dates", "null_loss", "sum", "tz_boundary", "strict_sql"}
    unknown = sorted(set(cfg) - allowed)
    if unknown:
        return [_result("config", "fail", "unknown keys: " + ", ".join(unknown))], 2
    null_tokens = tuple(cfg.get("null_tokens") or NULL_TOKENS)
    tables_cfg = cfg.get("tables") or {}
    if not isinstance(tables_cfg, dict):
        return [_result("config", "fail", "tables must be an object")], 2
    tables = {}
    results = []
    for name in sorted(tables_cfg):
        spec = tables_cfg[name]
        if not isinstance(spec, dict) or not isinstance(spec.get("path"), str):
            return [_result("config", "fail", "tables.%s needs string path" % name)], 2
        rel = Path(spec["path"]).as_posix()
        try:
            p = _safe_csv_path(root, rel, allow_abs=False)
        except ConfigError as exc:
            tables[name] = {"header": [], "rows": [], "ragged": 0, "error": str(exc)}
            results.append(_result("input:" + name, "fail", str(exc)))
            continue
        t = _load_csv(p, rel)
        tables[name] = t
        if t["error"]:
            results.append(_result("input:" + name, "fail", t["error"]))

    def bad_table(name):
        t = tables.get(name)
        if not t:
            return "unknown table " + str(name)
        if t["error"]:
            return t["error"]
        if not t["rows"]:
            return "no data rows"
        return None

    # schema & types
    for name in sorted(tables_cfg):
        spec = tables_cfg[name]
        if "schema" not in spec and "types" not in spec:
            continue
        err = bad_table(name)
        if err:
            results.append(_result("schema:" + name, "fail", err))
            continue
        t = tables[name]
        probs = []
        expected = spec.get("schema")
        if expected is not None:
            miss = [c for c in expected if c not in t["header"]]
            extra = [c for c in t["header"] if c not in expected]
            if miss:
                probs.append("missing=" + ",".join(miss))
            if extra:
                probs.append("extra=" + ",".join(extra))
            if not miss and not extra and t["header"] != expected:
                probs.append("column order differs")
        if t["ragged"]:
            probs.append("ragged=%d" % t["ragged"])
        for col, kind in (spec.get("types") or {}).items():
            if kind not in TYPE_NAMES:
                probs.append("unknown type %s.%s=%s" % (name, col, kind))
            elif col not in t["header"]:
                probs.append("missing type col " + col)
            else:
                bad = sum(1 for r in t["rows"] if not _is_null(r.get(col), null_tokens) and not _matches_type(r.get(col, ""), kind))
                if bad:
                    probs.append("%s:%s bad=%d" % (col, kind, bad))
        results.append(_result("schema:" + name, "fail" if probs else "pass", "; ".join(probs) if probs else "columns=%d rows=%d" % (len(t["header"]), len(t["rows"]))))

    # uniqueness
    for spec in cfg.get("uniqueness") or []:
        tname = spec["table"]
        cols = [spec["columns"]] if isinstance(spec["columns"], str) else list(spec["columns"])
        err = bad_table(tname)
        if err:
            results.append(_result("uniqueness:" + tname, "fail", err))
            continue
        seen = {}
        nulls = 0
        for r in tables[tname]["rows"]:
            k = tuple(r.get(c) for c in cols)
            if any(_is_null(v, null_tokens) for v in k):
                nulls += 1
            else:
                seen[k] = seen.get(k, 0) + 1
        dups = [k for k, n in seen.items() if n > 1]
        if dups or nulls:
            results.append(_result("uniqueness:%s.%s" % (tname, "+".join(cols)), "fail", "duplicates=%d null_keys=%d" % (len(dups), nulls)))
        else:
            results.append(_result("uniqueness:%s.%s" % (tname, "+".join(cols)), "pass", "rows=%d distinct=%d" % (len(tables[tname]["rows"]), len(seen))))

    # fanout
    fanout_statuses = []
    for spec in cfg.get("fanout") or []:
        ln, rn = spec["left"], spec["right"]
        lcols = [spec["left_columns"]] if isinstance(spec["left_columns"], str) else list(spec["left_columns"])
        rcols = [spec["right_columns"]] if isinstance(spec["right_columns"], str) else list(spec["right_columns"])
        join = spec.get("join", "left")
        err = bad_table(ln) or bad_table(rn)
        if err:
            results.append(_result("fanout:%s->%s" % (ln, rn), "fail", err))
            fanout_statuses.append("fail")
            continue
        rcounts = {}
        rnull = 0
        for r in tables[rn]["rows"]:
            k = tuple(r.get(c) for c in rcols)
            if any(_is_null(v, null_tokens) for v in k):
                rnull += 1
            else:
                rcounts[k] = rcounts.get(k, 0) + 1
        extra = unmatched = 0
        for r in tables[ln]["rows"]:
            k = tuple(r.get(c) for c in lcols)
            if any(_is_null(v, null_tokens) for v in k):
                unmatched += 1
            else:
                m = rcounts.get(k, 0)
                if m == 0:
                    unmatched += 1
                elif m > 1:
                    extra += m - 1
        status = "fail" if (extra or (join == "inner" and unmatched)) else ("warn" if (unmatched or rnull) else "pass")
        fanout_statuses.append(status)
        results.append(_result("fanout:%s->%s" % (ln, rn), status, "extra=%d unmatched=%d right_null=%d" % (extra, unmatched, rnull)))

    # missing_dates
    for spec in cfg.get("missing_dates") or []:
        tname, col = spec["table"], spec["column"]
        err = bad_table(tname)
        if err:
            results.append(_result("missing_dates:" + tname, "fail", err))
            continue
        start, end = _iso_date(spec["start"]), _iso_date(spec["end"])
        off = int(spec.get("offset_hours", 0))
        if not start or not end or start > end:
            results.append(_result("missing_dates:" + tname, "fail", "invalid date range"))
            continue
        seen = set()
        bad = 0
        for r in tables[tname]["rows"]:
            d = None if _is_null(r.get(col), null_tokens) else _row_date(r.get(col), off)
            if d is None:
                bad += 1
            elif start <= d <= end:
                seen.add(d)
        missing = []
        cur = start
        while cur <= end:
            if cur not in seen:
                missing.append(cur.isoformat())
            cur += timedelta(days=1)
        if missing or bad:
            results.append(_result("missing_dates:%s.%s" % (tname, col), "fail", "missing=%d bad=%d sample=%s" % (len(missing), bad, json.dumps(missing[:5]))))
        else:
            results.append(_result("missing_dates:%s.%s" % (tname, col), "pass", "days=%d complete" % len(seen)))

    # null_loss
    for spec in cfg.get("null_loss") or []:
        tname, col, allow = spec["table"], spec["column"], int(spec.get("allow", 0))
        err = bad_table(tname)
        if err:
            results.append(_result("null_loss:" + tname, "fail", err))
            continue
        nulls = sum(1 for r in tables[tname]["rows"] if _is_null(r.get(col), null_tokens))
        total = len(tables[tname]["rows"])
        st = "fail" if nulls > allow else "pass"
        results.append(_result("null_loss:%s.%s" % (tname, col), st, "nulls=%d allow=%d ratio=%.4f" % (nulls, allow, nulls / float(total))))

    # sum
    for spec in cfg.get("sum") or []:
        tname, col = spec["table"], spec["column"]
        err = bad_table(tname)
        if err:
            results.append(_result("sum:" + tname, "fail", err))
            continue
        expected = Decimal(str(spec["equals"]))
        tol = Decimal(str(spec.get("tolerance", 0)))
        total = Decimal("0")
        bad = 0
        for r in tables[tname]["rows"]:
            v = None if _is_null(r.get(col), null_tokens) else _parse_decimal(r.get(col))
            if v is None:
                bad += 1
            else:
                total += v
        diff = abs(total - expected)
        st = "fail" if (bad or diff > tol) else "pass"
        results.append(_result("sum:%s.%s" % (tname, col), st, "sum=%s expected=%s diff=%s bad=%d" % (_fmt(total), _fmt(expected), _fmt(diff), bad)))

    # tz_boundary
    for spec in cfg.get("tz_boundary") or []:
        tname, col = spec["table"], spec["column"]
        err = bad_table(tname)
        if err:
            results.append(_result("tz_boundary:" + tname, "fail", err))
            continue
        day = _iso_date(spec["date"])
        off = int(spec["offset_hours"])
        win_start = datetime.combine(day, datetime.min.time()) - timedelta(hours=off)
        win_end = win_start + timedelta(days=1)
        outside = invalid = 0
        for r in tables[tname]["rows"]:
            ts = None if _is_null(r.get(col), null_tokens) else _parse_ts(r.get(col))
            if ts is None:
                invalid += 1
            elif not (win_start <= ts < win_end):
                outside += 1
        st = "fail" if (outside or invalid) else "pass"
        results.append(_result("tz_boundary:%s.%s@%s" % (tname, col, day.isoformat()), st, "outside=%d invalid=%d" % (outside, invalid)))

    # Optional SQL scan with fanout-backed clearance of join-verify-key-uniqueness
    sql_files = cfg.get("sql_files") or []
    if sql_files:
        sql_res, _ = scan_sql(root, sql_files, strict_sql=bool(cfg.get("strict_sql")))
        fanout_ok = bool(fanout_statuses) and all(s == "pass" for s in fanout_statuses)
        for item in sql_res:
            if item["name"] == "sql_join" and item["status"] == "warn" and fanout_ok and "join-verify-key-uniqueness" in item["detail"]:
                item = _result("sql_join", "pass", "verified by passing fanout contract (%s)" % item["detail"])
            results.append(item)

    if not results:
        return [_result("config", "skip", "no checks configured")], 0
    return results, (1 if any(r["status"] == "fail" for r in results) else 0)


def register(sub):
    p = sub.add_parser("data", help="Tableau CSV reconciliation (--compare), fast SQL lint (--sql), or contract (--config)")
    p.add_argument("--compare", nargs=2, metavar=("LEFT.csv", "RIGHT.csv"), help="reconcile two CSVs (e.g. Tableau vs SQL)")
    p.add_argument("--key", action="append", default=[], help="key/group column(s), comma-separated or repeatable")
    p.add_argument("--sum", dest="sum_cols", action="append", default=[], help="numeric column(s) to sum and diff")
    p.add_argument("--date-col", help="date column for coverage check (auto-detected from --key if omitted)")
    p.add_argument("--tol", default="0", help="numeric tolerance (Decimal, default: 0)")
    p.add_argument("--null-tokens", help="comma-separated null tokens")
    p.add_argument("--top", type=int, default=10, help="top N mismatched groups to display")
    p.add_argument("--sql", nargs="+", metavar="FILE.sql", help="fast static SQL hazard check")
    p.add_argument("--strict-sql", action="store_true", help="treat SQL informational notices as failures")
    p.add_argument("--config", type=Path, help="JSON contract file for formal reports")
    p.add_argument("--json", action="store_true")


def _emit(args, verdict, checks, ms):
    report = {"verdict": verdict, "checks": checks, "ms": round(ms, 1)}
    if args.json:
        print(json.dumps(report, ensure_ascii=True, indent=1))
    else:
        for c in checks:
            print("%-4s %-28s %s" % (c["status"].upper(), c["name"], c["detail"]))
        print("%s in %.0f ms" % (verdict.upper(), ms))


def main(args):
    t0 = time.perf_counter()
    root = Path(os.path.abspath(args.repo)).resolve()
    modes = sum(bool(x) for x in (args.compare, args.sql, args.config))
    if modes != 1:
        _emit(args, "error", [_result("usage", "fail", "pass exactly one of --compare, --sql, or --config")], (time.perf_counter() - t0) * 1000)
        return 2
    if args.compare:
        try:
            tol = Decimal(str(args.tol))
            if not tol.is_finite() or tol < 0:
                raise InvalidOperation()
        except InvalidOperation:
            _emit(args, "error", [_result("config", "fail", "invalid --tol: %r" % (args.tol,))], (time.perf_counter() - t0) * 1000)
            return 2
        nt = tuple(x.strip() for x in args.null_tokens.split(",")) if args.null_tokens is not None else NULL_TOKENS
        checks, code = compare_csv(
            root, args.compare[0], args.compare[1],
            keys=_split_csv_arg(args.key),
            sum_cols=_split_csv_arg(args.sum_cols),
            date_col=args.date_col,
            tol=tol,
            null_tokens=nt,
            top=max(1, args.top),
        )
    elif args.sql:
        checks, code = scan_sql(root, args.sql, strict_sql=args.strict_sql)
    else:
        try:
            cfg = json.loads(args.config.read_text(encoding="utf-8"))
        except Exception as exc:
            _emit(args, "error", [_result("config", "fail", str(exc))], (time.perf_counter() - t0) * 1000)
            return 2
        checks, code = run_config(root, cfg)
    verdict = "error" if code == 2 else ("fail" if code == 1 else "pass")
    _emit(args, verdict, checks, (time.perf_counter() - t0) * 1000)
    return code
