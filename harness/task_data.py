import csv
import json
import re
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path

NULL_TOKENS = ("", "NULL", "null", "\\N")
TYPE_NAMES = ("int", "float", "decimal", "date", "timestamp", "string")
TOP_KEYS = (
    "sql_files",
    "null_tokens",
    "tables",
    "uniqueness",
    "fanout",
    "missing_dates",
    "null_loss",
    "sum",
    "tz_boundary",
)
SQL_FAMILIES = (
    ("sql_null", "null"),
    ("sql_timezone", "timezone"),
    ("sql_join", "join"),
)
SQL_NULL_RULES = (
    ("not-in-subquery-drops-null", re.compile(r"\bNOT\s+IN\s*\(\s*SELECT\b", re.I)),
    ("not-equal-drops-null", re.compile(r"!=")),
    ("not-equal-drops-null", re.compile(r"<>")),
    (
        "count-column-skips-null",
        re.compile(r"\bCOUNT\s*\(\s*(?!\s*\*)[^)\s]", re.I),
    ),
    (
        "compare-with-null",
        re.compile(r"(?:=|<>|!=)\s*NULL\b|\bNULL\s*(?:=|<>|!=)", re.I),
    ),
)
FLOATING_TIME = re.compile(
    r"\bCURRENT_DATE\b|\bCURRENT_TIMESTAMP\b|\bCURRENT_TIME\b|\bNOW\s*\(\s*\)"
    r"|\bGETDATE\s*\(|\bSYSDATE\b|\bLOCALTIMESTAMP\b|\bTODAY\s*\(\s*\)",
    re.I,
)
DATE_TRUNC = re.compile(
    r"::\s*DATE\b|\bDATE\s*\(|\bCAST\s*\([^()]*\bAS\s+DATE\b|\bDATE_TRUNC\s*\(",
    re.I,
)
TZ_MARKERS = re.compile(
    r"\bAT\s+TIME\s+ZONE\b|\bCONVERT_TZ\b|\bCONVERT_TIMEZONE\b|\bTO_UTC\b", re.I
)
JOIN_RE = re.compile(r"\bJOIN\b", re.I)
ON_RE = re.compile(r"\bON\b", re.I)
ISO_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class ConfigError(Exception):
    pass


def _result(name, status, detail):
    if status not in ("pass", "fail", "warn", "skip"):
        raise ValueError("invalid status " + str(status))
    return {"name": name, "status": status, "detail": detail}


def _add(results, name, status, detail):
    taken = set(item["name"] for item in results)
    out = name
    counter = 2
    while out in taken:
        out = name + ":" + str(counter)
        counter += 1
    results.append(_result(out, status, detail))


def _fmt(value):
    text = format(value, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    if text in ("", "-0"):
        text = "0"
    return text


def _check_keys(obj, allowed, label):
    if not isinstance(obj, dict):
        raise ConfigError(label + " must be an object")
    unknown = sorted(set(obj) - set(allowed))
    if unknown:
        raise ConfigError(label + " has unknown keys: " + ", ".join(unknown))


def _as_name(value, label):
    if not isinstance(value, str) or not value.strip():
        raise ConfigError(label + " must be a non-empty string")
    return value


def _check_path(value, label):
    if not isinstance(value, str) or not value.strip():
        raise ConfigError(label + " must be a non-empty relative path")
    text = value.strip()
    if "://" in text or text.startswith("//") or text.startswith("\\\\"):
        raise ConfigError(label + " must be a local relative path")
    if re.match(r"^[A-Za-z]:[\\/]", text) or text.startswith("/") or text.startswith("\\"):
        raise ConfigError(label + " must be relative")
    if ".." in re.split(r"[\\/]+", text):
        raise ConfigError(label + " must not contain ..")
    return text


def _validate_paths(paths):
    if not isinstance(paths, (list, tuple)):
        raise ConfigError("paths must be a list of relative strings")
    return [_check_path(entry, "paths entry") for entry in paths]


def _iso_date(text):
    if not isinstance(text, str) or ISO_DATE.match(text) is None:
        return None
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None


def _as_date(value, label):
    text = _as_name(value, label)
    result = _iso_date(text)
    if result is None:
        raise ConfigError(label + " must be YYYY-MM-DD")
    return result


def _as_offset(value, label):
    if isinstance(value, bool) or not isinstance(value, int):
        raise ConfigError(label + " must be an integer offset in hours")
    if value < -12 or value > 14:
        raise ConfigError(label + " must be between -12 and 14")
    return value


def _as_decimal(value, label, minimum=None):
    if isinstance(value, bool) or not isinstance(value, (int, float, Decimal)):
        raise ConfigError(label + " must be a number")
    number = Decimal(str(value))
    if not number.is_finite():
        raise ConfigError(label + " must be finite")
    if minimum is not None and number < minimum:
        raise ConfigError(label + " must be >= " + _fmt(minimum))
    return number


def _need_table(value, tables, label):
    name = _as_name(value, label)
    if name not in tables:
        raise ConfigError(label + " references unknown table " + name)
    return name


def _check_known_column(col, table_spec, label):
    if table_spec["schema"] is not None and col not in table_spec["schema"]:
        raise ConfigError(label + " references unknown column " + col)


def _single_column(value, table_spec, label):
    name = _as_name(value, label)
    _check_known_column(name, table_spec, label)
    return name


def _columns(value, table_spec, label):
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list) or not value:
        raise ConfigError(label + " must be a non-empty list of column names")
    cols = []
    for col in value:
        name = _as_name(col, label + " column")
        _check_known_column(name, table_spec, label + " column")
        cols.append(name)
    if len(set(cols)) != len(cols):
        raise ConfigError(label + " has duplicate columns")
    return cols


def _validate_filter(value, label, table_spec):
    if value is None:
        return None
    if not isinstance(value, dict) or not value:
        raise ConfigError(label + " must be a non-empty object")
    out = {}
    for col, allowed in value.items():
        name = _as_name(col, label + " column")
        _check_known_column(name, table_spec, label + " column")
        if not isinstance(allowed, list) or not allowed:
            raise ConfigError(label + "." + name + " must be a non-empty list")
        for item in allowed:
            _as_name(item, label + "." + name + " value")
        out[name] = list(allowed)
    return out


def _validate_equals(value, tables, label):
    if isinstance(value, bool):
        raise ConfigError(label + " must be a number or a source spec")
    if isinstance(value, (int, float, Decimal)):
        return _as_decimal(value, label)
    specs = value if isinstance(value, list) else [value]
    if not specs:
        raise ConfigError(label + " must not be empty")
    out = []
    for index, spec in enumerate(specs):
        sub = "%s[%d]" % (label, index)
        _check_keys(spec, ("table", "column", "filter"), sub)
        table = _need_table(spec.get("table"), tables, sub + ".table")
        col = _single_column(spec.get("column"), tables[table], sub + ".column")
        filt = _validate_filter(spec.get("filter"), sub + ".filter", tables[table])
        out.append({"table": table, "column": col, "filter": filt})
    return out


def _validate_tables(config):
    tables = config.get("tables", {})
    if not isinstance(tables, dict):
        raise ConfigError("tables must be an object")
    out = {}
    for name, spec in tables.items():
        label = "tables." + str(name)
        if not isinstance(name, str) or not name.strip():
            raise ConfigError("table names must be non-empty strings")
        _check_keys(spec, ("path", "schema", "types"), label)
        if "path" not in spec:
            raise ConfigError(label + " needs path")
        path = _check_path(spec["path"], label + ".path")
        schema = None
        if "schema" in spec:
            cols = spec["schema"]
            if not isinstance(cols, list) or not cols:
                raise ConfigError(label + ".schema must be a non-empty list")
            for col in cols:
                _as_name(col, label + ".schema column")
            if len(set(cols)) != len(cols):
                raise ConfigError(label + ".schema has duplicate columns")
            schema = list(cols)
        types = {}
        if "types" in spec:
            if not isinstance(spec["types"], dict) or not spec["types"]:
                raise ConfigError(label + ".types must be a non-empty object")
            for col, kind in spec["types"].items():
                _as_name(col, label + ".types column")
                if schema is not None and col not in schema:
                    raise ConfigError(label + ".types." + col + " is not in schema")
                if kind not in TYPE_NAMES:
                    raise ConfigError(label + ".types." + col + " has unknown type")
                types[col] = kind
        out[name] = {"path": path, "schema": schema, "types": types}
    return out


def _validate_config(config):
    if not isinstance(config, dict):
        raise ConfigError("config must be an object")
    unknown = sorted(key for key in config if key not in TOP_KEYS)
    if unknown:
        raise ConfigError("config has unknown keys: " + ", ".join(unknown))
    cfg = {}
    sql_files = config.get("sql_files", [])
    if not isinstance(sql_files, list):
        raise ConfigError("sql_files must be a list")
    cfg["sql_files"] = [_check_path(item, "sql_files entry") for item in sql_files]
    tokens = config.get("null_tokens", list(NULL_TOKENS))
    if not isinstance(tokens, list) or not tokens:
        raise ConfigError("null_tokens must be a non-empty list")
    for token in tokens:
        if not isinstance(token, str):
            raise ConfigError("null_tokens entries must be strings")
    cfg["null_tokens"] = tuple(tokens)
    cfg["tables"] = _validate_tables(config)

    entries = config.get("uniqueness", [])
    if not isinstance(entries, list):
        raise ConfigError("uniqueness must be a list")
    uniqueness = []
    for index, item in enumerate(entries):
        label = "uniqueness[%d]" % index
        _check_keys(item, ("table", "columns"), label)
        table = _need_table(item.get("table"), cfg["tables"], label + ".table")
        cols = _columns(item.get("columns"), cfg["tables"][table], label + ".columns")
        uniqueness.append({"table": table, "columns": cols})

    cfg["uniqueness"] = uniqueness
    entries = config.get("fanout", [])
    if not isinstance(entries, list):
        raise ConfigError("fanout must be a list")
    fanout = []
    for index, item in enumerate(entries):
        label = "fanout[%d]" % index
        _check_keys(item, ("left", "right", "left_columns", "right_columns", "join"), label)
        left = _need_table(item.get("left"), cfg["tables"], label + ".left")
        right = _need_table(item.get("right"), cfg["tables"], label + ".right")
        lcols = _columns(item.get("left_columns"), cfg["tables"][left], label + ".left_columns")
        rcols = _columns(item.get("right_columns"), cfg["tables"][right], label + ".right_columns")
        if len(lcols) != len(rcols):
            raise ConfigError(label + " needs equal left and right key counts")
        join = item.get("join", "left")
        if join not in ("left", "inner"):
            raise ConfigError(label + ".join must be left or inner")
        fanout.append(
            {"left": left, "right": right, "left_columns": lcols, "right_columns": rcols, "join": join}
        )

    cfg["fanout"] = fanout
    entries = config.get("missing_dates", [])
    if not isinstance(entries, list):
        raise ConfigError("missing_dates must be a list")
    missing_dates = []
    for index, item in enumerate(entries):
        label = "missing_dates[%d]" % index
        _check_keys(item, ("table", "column", "start", "end", "offset_hours"), label)
        table = _need_table(item.get("table"), cfg["tables"], label + ".table")
        col = _single_column(item.get("column"), cfg["tables"][table], label + ".column")
        start = _as_date(item.get("start"), label + ".start")
        end = _as_date(item.get("end"), label + ".end")
        if start > end:
            raise ConfigError(label + " start is after end")
        offset = _as_offset(item.get("offset_hours", 0), label + ".offset_hours")
        missing_dates.append(
            {"table": table, "column": col, "start": start, "end": end, "offset_hours": offset}
        )

    cfg["missing_dates"] = missing_dates
    entries = config.get("null_loss", [])
    if not isinstance(entries, list):
        raise ConfigError("null_loss must be a list")
    null_loss = []
    for index, item in enumerate(entries):
        label = "null_loss[%d]" % index
        _check_keys(item, ("table", "column", "allow"), label)
        table = _need_table(item.get("table"), cfg["tables"], label + ".table")
        col = _single_column(item.get("column"), cfg["tables"][table], label + ".column")
        allow = item.get("allow", 0)
        if isinstance(allow, bool) or not isinstance(allow, int) or allow < 0:
            raise ConfigError(label + ".allow must be a non-negative integer")
        null_loss.append({"table": table, "column": col, "allow": allow})

    cfg["null_loss"] = null_loss
    entries = config.get("sum", [])
    if not isinstance(entries, list):
        raise ConfigError("sum must be a list")
    sums = []
    for index, item in enumerate(entries):
        label = "sum[%d]" % index
        _check_keys(
            item,
            ("table", "column", "equals", "tolerance", "filter", "date_column", "start", "end"),
            label,
        )
        table = _need_table(item.get("table"), cfg["tables"], label + ".table")
        col = _single_column(item.get("column"), cfg["tables"][table], label + ".column")
        if "equals" not in item:
            raise ConfigError(label + " needs equals")
        equals = _validate_equals(item["equals"], cfg["tables"], label + ".equals")
        tolerance = _as_decimal(item.get("tolerance", 0), label + ".tolerance", Decimal("0"))
        filt = _validate_filter(item.get("filter"), label + ".filter", cfg["tables"][table])
        start = None
        end = None
        date_column = None
        if ("start" in item) != ("end" in item):
            raise ConfigError(label + " needs both start and end")
        if "date_column" in item:
            date_column = _single_column(
                item["date_column"], cfg["tables"][table], label + ".date_column"
            )
        if "start" in item:
            if date_column is None:
                raise ConfigError(label + " range needs date_column")
            start = _as_date(item["start"], label + ".start")
            end = _as_date(item["end"], label + ".end")
            if start > end:
                raise ConfigError(label + " start is after end")
        sums.append(
            {
                "table": table,
                "column": col,
                "equals": equals,
                "tolerance": tolerance,
                "filter": filt,
                "date_column": date_column,
                "start": start,
                "end": end,
            }
        )

    cfg["sum"] = sums
    entries = config.get("tz_boundary", [])
    if not isinstance(entries, list):
        raise ConfigError("tz_boundary must be a list")
    tz_boundary = []
    for index, item in enumerate(entries):
        label = "tz_boundary[%d]" % index
        _check_keys(item, ("table", "column", "offset_hours", "date"), label)
        table = _need_table(item.get("table"), cfg["tables"], label + ".table")
        col = _single_column(item.get("column"), cfg["tables"][table], label + ".column")
        offset = _as_offset(item.get("offset_hours"), label + ".offset_hours")
        day = _as_date(item.get("date"), label + ".date")
        tz_boundary.append(
            {"table": table, "column": col, "offset_hours": offset, "date": day}
        )
    cfg["tz_boundary"] = tz_boundary
    return cfg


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
        number = Decimal(text)
    except InvalidOperation:
        return None
    if not number.is_finite():
        return None
    return number


def _parse_ts(value):
    if value is None:
        return None
    text = value.strip()
    if len(text) <= 10:
        return None
    if text.endswith("Z") or text.endswith("z"):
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


def _row_local_date(value, offset):
    if value is None:
        return None
    text = value.strip()
    if not text:
        return None
    day = _iso_date(text)
    if day is not None:
        return day
    if len(text) == 10:
        return None
    stamp = _parse_ts(text)
    if stamp is None:
        return None
    if offset:
        stamp = stamp + timedelta(hours=offset)
    return stamp.date()


def _has_non_utc_offset(value):
    text = value.strip()
    if len(text) <= 10:
        return False
    if text.endswith("Z") or text.endswith("z"):
        return False
    tail = text[10:]
    if "+" not in tail and "-" not in tail:
        return False
    for marker in ("+00:00", "-00:00", "+0000", "-0000"):
        if tail.endswith(marker):
            return False
    return True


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


def _load_table(root, name, spec, null_tokens):
    entry = {"name": name, "header": [], "rows": [], "error": None, "ragged": 0}
    target = root / spec["path"]
    try:
        resolved = target.resolve()
        resolved.relative_to(root.resolve())
    except (ValueError, OSError):
        entry["error"] = "path escapes root: " + spec["path"]
        return entry
    if not resolved.is_file():
        entry["error"] = "missing file " + spec["path"]
        return entry
    try:
        with resolved.open("r", encoding="utf-8-sig", newline="") as handle:
            reader = csv.reader(handle)
            try:
                header = next(reader)
            except StopIteration:
                entry["error"] = "empty file " + spec["path"]
                return entry
            if len(set(header)) != len(header):
                entry["error"] = "duplicate column names in header of " + spec["path"]
                return entry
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
        entry["error"] = "unreadable file " + spec["path"] + ": " + exc.__class__.__name__
        return entry
    entry["header"] = header
    entry["rows"] = rows
    entry["ragged"] = ragged
    return entry


def _table_problem(entry):
    if entry["error"]:
        return entry["error"]
    if not entry["rows"]:
        return "no data rows"
    return None


def _type_drift(entry, types, null_tokens, missing):
    hits = []
    for col in sorted(types):
        if col in missing:
            continue
        kind = types[col]
        if col not in entry["header"]:
            hits.append({"column": col, "type": kind, "bad": "missing_column"})
            continue
        bad = 0
        sample = None
        for index, row in enumerate(entry["rows"], start=2):
            value = row.get(col)
            if value is None or _is_null(value, null_tokens):
                continue
            if not _matches_type(value, kind):
                bad += 1
                if sample is None:
                    sample = {"row": index, "value": value}
        if bad:
            hits.append({"column": col, "type": kind, "bad": bad, "first": sample})
    return hits


def _check_schema(entry, spec, null_tokens):
    problem = _table_problem(entry)
    if problem:
        return "fail", problem
    header = entry["header"]
    expected = spec["schema"]
    missing = []
    extra = []
    problems = []
    if expected is not None:
        missing = [col for col in expected if col not in header]
        extra = [col for col in header if col not in expected]
        if missing:
            problems.append("missing columns " + json.dumps(missing))
        if extra:
            problems.append("extra columns " + json.dumps(extra))
        if not missing and not extra and header != expected:
            problems.append("column order differs")
    if entry["ragged"]:
        problems.append("ragged rows " + str(entry["ragged"]))
    drift = _type_drift(entry, spec["types"], null_tokens, set(missing))
    if drift:
        problems.append("type drift " + json.dumps(drift))
    if problems:
        return "fail", "; ".join(problems)
    return "pass", "columns=%d rows=%d" % (len(header), len(entry["rows"]))


def _check_unique(entry, cols, null_tokens):
    problem = _table_problem(entry)
    if problem:
        return "fail", problem
    counts = {}
    null_rows = 0
    for row in entry["rows"]:
        key = tuple(row.get(col) for col in cols)
        if any(_is_null(value, null_tokens) for value in key):
            null_rows += 1
            continue
        counts[key] = counts.get(key, 0) + 1
    dups = [(key, count) for key, count in counts.items() if count > 1]
    dups.sort(key=lambda item: (-item[1], item[0]))
    detail = "rows=%d distinct=%d duplicates=%d null_keys=%d" % (
        len(entry["rows"]),
        len(counts),
        len(dups),
        null_rows,
    )
    if dups or null_rows:
        if null_rows:
            detail += " null_key_rows=" + str(null_rows)
        if dups:
            detail += " sample=" + json.dumps([list(key) for key, _ in dups[:5]])
        return "fail", detail
    return "pass", detail


def _check_fanout(spec, tables, null_tokens):
    left = tables[spec["left"]]
    right = tables[spec["right"]]
    for entry in (left, right):
        problem = _table_problem(entry)
        if problem:
            return "fail", entry["name"] + ": " + problem
    lcols = spec["left_columns"]
    rcols = spec["right_columns"]
    right_counts = {}
    right_null = 0
    for row in right["rows"]:
        key = tuple(row.get(col) for col in rcols)
        if any(_is_null(value, null_tokens) for value in key):
            right_null += 1
            continue
        right_counts[key] = right_counts.get(key, 0) + 1
    right_dup = sorted([list(key) for key, count in right_counts.items() if count > 1])
    before = len(left["rows"])
    extra = 0
    unmatched = 0
    left_null = 0
    fanout_keys = []
    for row in left["rows"]:
        key = tuple(row.get(col) for col in lcols)
        if any(_is_null(value, null_tokens) for value in key):
            left_null += 1
            unmatched += 1
            continue
        matches = right_counts.get(key, 0)
        if matches == 0:
            unmatched += 1
        elif matches > 1:
            extra += matches - 1
            if len(fanout_keys) < 5:
                fanout_keys.append(list(key))
    if spec["join"] == "inner":
        after = before - unmatched + extra
    else:
        after = before + extra
    detail = (
        "before=%d after=%d extra=%d unmatched=%d left_null_keys=%d "
        "right_null_keys=%d right_duplicate_keys=%d"
        % (before, after, extra, unmatched, left_null, right_null, len(right_dup))
    )
    if extra or (spec["join"] == "inner" and unmatched):
        if fanout_keys:
            detail += " sample=" + json.dumps(fanout_keys)
        return "fail", detail
    if unmatched or right_null:
        return "warn", detail
    if right_dup:
        return "warn", detail + " duplicate_keys=" + json.dumps(right_dup[:5])
    return "pass", detail


def _check_missing_dates(entry, spec, null_tokens):
    problem = _table_problem(entry)
    if problem:
        return "fail", problem
    start = spec["start"]
    end = spec["end"]
    seen = set()
    bad = 0
    bad_sample = []
    out_of_range = 0
    for row in entry["rows"]:
        raw = row.get(spec["column"])
        day = None if _is_null(raw, null_tokens) else _row_local_date(raw, spec["offset_hours"])
        if day is None:
            bad += 1
            if len(bad_sample) < 5:
                bad_sample.append(raw)
            continue
        if start <= day <= end:
            seen.add(day)
        else:
            out_of_range += 1
    expected = (end - start).days + 1
    missing = []
    cursor = start
    while cursor <= end:
        if cursor not in seen:
            missing.append(cursor.isoformat())
        cursor = cursor + timedelta(days=1)
    detail = "expected_dates=%d present=%d missing=%d bad_values=%d out_of_range=%d" % (
        expected,
        len(seen),
        len(missing),
        bad,
        out_of_range,
    )
    if missing:
        detail += " missing_sample=" + json.dumps(missing[:5])
    if bad:
        detail += " bad_sample=" + json.dumps(bad_sample)
    if missing or bad:
        return "fail", detail
    return "pass", detail


def _check_null_loss(entry, column, allow, null_tokens):
    problem = _table_problem(entry)
    if problem:
        return "fail", problem
    total = len(entry["rows"])
    nulls = sum(1 for row in entry["rows"] if _is_null(row.get(column), null_tokens))
    detail = "column=%s rows=%d nulls=%d allow=%d ratio=%.4f" % (
        column,
        total,
        nulls,
        allow,
        nulls / float(total),
    )
    if nulls > allow:
        return "fail", detail
    return "pass", detail


def _filtered_rows(entry, spec_filter):
    if not spec_filter:
        return list(entry["rows"])
    out = []
    for row in entry["rows"]:
        keep = True
        for col in sorted(spec_filter):
            if row.get(col) not in spec_filter[col]:
                keep = False
                break
        if keep:
            out.append(row)
    return out


def _sum_rows(entry, column, spec_filter, date_column, start, end, null_tokens):
    out = {"rows": 0, "total": Decimal("0"), "bad": 0, "bad_dates": 0, "samples": []}
    for row in _filtered_rows(entry, spec_filter):
        if start is not None:
            day = _row_local_date(row.get(date_column), None)
            if day is None:
                out["bad_dates"] += 1
                if len(out["samples"]) < 5:
                    out["samples"].append(row.get(date_column))
                continue
            if day < start or day > end:
                continue
        raw = row.get(column)
        value = None if _is_null(raw, null_tokens) else _parse_decimal(raw)
        if value is None:
            out["bad"] += 1
            if len(out["samples"]) < 5:
                out["samples"].append(raw)
            continue
        out["rows"] += 1
        out["total"] += value
    return out


def _check_sum(entry, spec, tables, null_tokens):
    problem = _table_problem(entry)
    if problem:
        return "fail", problem
    computed = _sum_rows(
        entry,
        spec["column"],
        spec["filter"],
        spec["date_column"],
        spec["start"],
        spec["end"],
        null_tokens,
    )
    if computed["bad"] or computed["bad_dates"]:
        return "fail", "non-numeric=%d bad_dates=%d sample=%s" % (
            computed["bad"],
            computed["bad_dates"],
            json.dumps(computed["samples"]),
        )
    if computed["rows"] == 0:
        return "fail", "no rows matched table/filter"
    if isinstance(spec["equals"], list):
        expected = Decimal("0")
        parts = []
        for source in spec["equals"]:
            source_entry = tables[source["table"]]
            source_problem = _table_problem(source_entry)
            if source_problem:
                return "fail", "source " + source["table"] + ": " + source_problem
            part = _sum_rows(
                source_entry, source["column"], source["filter"], None, None, None, null_tokens
            )
            if part["bad"] or part["rows"] == 0:
                return "fail", "source %s.%s rows=%d non-numeric=%d" % (
                    source["table"],
                    source["column"],
                    part["rows"],
                    part["bad"],
                )
            expected += part["total"]
            parts.append({"table": source["table"], "column": source["column"], "sum": _fmt(part["total"])})
        source_detail = " expected_from=" + json.dumps(parts)
    else:
        expected = spec["equals"]
        source_detail = ""
    total = computed["total"]
    diff = abs(total - expected)
    detail = "sum=%s expected=%s diff=%s tolerance=%s rows=%d%s" % (
        _fmt(total),
        _fmt(expected),
        _fmt(diff),
        _fmt(spec["tolerance"]),
        computed["rows"],
        source_detail,
    )
    if diff > spec["tolerance"]:
        return "fail", detail
    return "pass", detail


def _check_tz(entry, spec, null_tokens):
    problem = _table_problem(entry)
    if problem:
        return "fail", problem
    day = spec["date"]
    start = datetime.combine(day, datetime.min.time()) - timedelta(hours=spec["offset_hours"])
    end = start + timedelta(days=1)
    inside = 0
    outside = 0
    outside_sample = []
    invalid = 0
    invalid_sample = []
    non_utc = 0
    for row in entry["rows"]:
        raw = row.get(spec["column"])
        stamp = None if _is_null(raw, null_tokens) else _parse_ts(raw)
        if stamp is None:
            invalid += 1
            if len(invalid_sample) < 5:
                invalid_sample.append(raw)
            continue
        if _has_non_utc_offset(raw):
            non_utc += 1
        if start <= stamp < end:
            inside += 1
        else:
            outside += 1
            if len(outside_sample) < 5:
                outside_sample.append({"value": raw, "utc": stamp.isoformat()})
    detail = (
        "date=%s offset_hours=%d utc_window=[%s,%s) rows=%d inside=%d outside=%d "
        "invalid=%d non_utc_offsets=%d"
        % (
            day.isoformat(),
            spec["offset_hours"],
            start.strftime("%Y-%m-%dT%H:%M:%SZ"),
            end.strftime("%Y-%m-%dT%H:%M:%SZ"),
            len(entry["rows"]),
            inside,
            outside,
            invalid,
            non_utc,
        )
    )
    if outside_sample:
        detail += " sample=" + json.dumps(outside_sample)
    if invalid:
        detail += " invalid_sample=" + json.dumps(invalid_sample)
    if invalid or outside:
        return "fail", detail
    if non_utc:
        return "warn", detail
    return "pass", detail


def _strip_sql(text):
    out = []
    index = 0
    size = len(text)
    while index < size:
        char = text[index]
        if char == "'":
            cursor = index + 1
            while cursor < size:
                if text[cursor] == "'":
                    if cursor + 1 < size and text[cursor + 1] == "'":
                        cursor += 2
                        continue
                    cursor += 1
                    break
                cursor += 1
            out.append("''")
            out.append("\n" * text.count("\n", index, cursor))
            index = cursor
        elif char == "-" and index + 1 < size and text[index + 1] == "-":
            cursor = text.find("\n", index)
            if cursor == -1:
                cursor = size
            out.append(" " * (cursor - index))
            index = cursor
        elif char == "/" and index + 1 < size and text[index + 1] == "*":
            cursor = text.find("*/", index + 2)
            cursor = size if cursor == -1 else cursor + 2
            out.append("".join("\n" if item == "\n" else " " for item in text[index:cursor]))
            index = cursor
        else:
            out.append(char)
            index += 1
    return "".join(out)


def _split_statements(clean):
    out = []
    start = 0
    for index, char in enumerate(clean):
        if char == ";":
            chunk = clean[start:index]
            if chunk.strip():
                out.append((1 + clean.count("\n", 0, start), chunk))
            start = index + 1
    chunk = clean[start:]
    if chunk.strip():
        out.append((1 + clean.count("\n", 0, start), chunk))
    return out


def _scan_sql(text):
    clean = _strip_sql(text)
    hits = set()
    for number, line in enumerate(clean.split("\n"), start=1):
        for rule, pattern in SQL_NULL_RULES:
            if pattern.search(line):
                hits.add(("null", rule, number))
        if FLOATING_TIME.search(line):
            hits.add(("timezone", "floating-time", number))
        if DATE_TRUNC.search(line) and not TZ_MARKERS.search(line):
            hits.add(("timezone", "date-truncation-without-timezone", number))
    for start_line, statement in _split_statements(clean):
        joins = list(JOIN_RE.finditer(statement))
        if not joins:
            continue
        has_on = ON_RE.search(statement) is not None
        for match in joins:
            line = start_line + statement.count("\n", 0, match.start())
            if has_on:
                hits.add(("join", "join-verify-key-uniqueness", line))
            else:
                hits.add(("join", "join-without-on", line))
    return sorted(hits, key=lambda item: (item[0], item[2], item[1]))


def _sql_results(root, sql_paths):
    results = []
    if not sql_paths:
        for name, _family in SQL_FAMILIES:
            _add(results, name, "skip", "no sql paths supplied")
        return results
    hits = []
    failures = []
    scanned = 0
    for rel in sql_paths:
        target = root / rel
        try:
            text = target.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            failures.append(rel + ": " + exc.__class__.__name__)
            continue
        scanned += 1
        for family, rule, line in _scan_sql(text):
            hits.append({"family": family, "rule": rule, "line": line, "file": rel})
    for name, family in SQL_FAMILIES:
        if failures:
            _add(results, name, "fail", "unreadable sql: " + json.dumps(failures[:5]))
            continue
        family_hits = [item for item in hits if item["family"] == family]
        if not family_hits:
            _add(results, name, "pass", "sql_files=%d" % scanned)
            continue
        shown = ["%s:%d:%s" % (item["file"], item["line"], item["rule"]) for item in family_hits[:8]]
        detail = "hits=%d " % len(family_hits) + " | ".join(shown)
        if len(family_hits) > 8:
            detail += " | +%d more" % (len(family_hits) - 8)
        _add(results, name, "warn", detail)
    return results


def run(root, paths, config):
    try:
        root_path = Path(root)
        if not root_path.is_dir():
            raise ConfigError("root must be an existing directory")
        path_list = _validate_paths(paths)
        cfg = _validate_config(config)
    except ConfigError as exc:
        return [_result("config", "fail", str(exc))]

    null_tokens = cfg["null_tokens"]
    tables = {}
    for name in sorted(cfg["tables"]):
        tables[name] = _load_table(root_path, name, cfg["tables"][name], null_tokens)

    sql_paths = [item for item in path_list if item.lower().endswith(".sql")]
    for extra in cfg["sql_files"]:
        if extra not in sql_paths:
            sql_paths.append(extra)

    results = []
    results.extend(_sql_results(root_path, sql_paths))
    for name in sorted(tables):
        entry = tables[name]
        if entry["error"]:
            _add(results, "input:" + name, "fail", entry["error"])

    declared = sorted(
        name
        for name in cfg["tables"]
        if cfg["tables"][name]["schema"] is not None or cfg["tables"][name]["types"]
    )
    if not declared:
        _add(results, "schema_drift", "skip", "no table declares schema")
    else:
        for name in declared:
            status, detail = _check_schema(tables[name], cfg["tables"][name], null_tokens)
            _add(results, "schema_drift:" + name, status, detail)

    if not cfg["uniqueness"]:
        _add(results, "uniqueness", "skip", "not configured")
    else:
        for item in cfg["uniqueness"]:
            status, detail = _check_unique(tables[item["table"]], item["columns"], null_tokens)
            label = "uniqueness:" + item["table"] + "." + "+".join(item["columns"])
            _add(results, label, status, detail)

    if not cfg["fanout"]:
        _add(results, "fanout", "skip", "not configured")
    else:
        for item in cfg["fanout"]:
            status, detail = _check_fanout(item, tables, null_tokens)
            _add(results, "fanout:" + item["left"] + "->" + item["right"], status, detail)

    if not cfg["missing_dates"]:
        _add(results, "missing_dates", "skip", "not configured")
    else:
        for item in cfg["missing_dates"]:
            status, detail = _check_missing_dates(tables[item["table"]], item, null_tokens)
            _add(
                results,
                "missing_dates:" + item["table"] + "." + item["column"],
                status,
                detail,
            )

    if not cfg["null_loss"]:
        _add(results, "null_loss", "skip", "not configured")
    else:
        for item in cfg["null_loss"]:
            status, detail = _check_null_loss(
                tables[item["table"]], item["column"], item["allow"], null_tokens
            )
            _add(results, "null_loss:" + item["table"] + "." + item["column"], status, detail)

    if not cfg["sum"]:
        _add(results, "sum", "skip", "not configured")
    else:
        for item in cfg["sum"]:
            status, detail = _check_sum(tables[item["table"]], item, tables, null_tokens)
            _add(results, "sum:" + item["table"] + "." + item["column"], status, detail)

    if not cfg["tz_boundary"]:
        _add(results, "tz_boundary", "skip", "not configured")
    else:
        for item in cfg["tz_boundary"]:
            status, detail = _check_tz(tables[item["table"]], item, null_tokens)
            label = "tz_boundary:%s.%s@%s" % (item["table"], item["column"], item["date"].isoformat())
            _add(results, label, status, detail)

    return results
