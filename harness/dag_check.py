#!/usr/bin/env python3
"""Lean stateless AST checker for Airflow DAG files (<100ms, Python 3.8+, stdlib only).

Does not import project code or run a dummy DagBag probe. Run real DAG import tests via pytest.
"""
import ast
import datetime
import json
import os
import re
import time
from pathlib import Path

_NOW_SUFFIXES = (".now", ".today", ".utcnow", ".fromtimestamp", ".utcfromtimestamp", "days_ago")
_DATETIME_CTORS = {"datetime.datetime", "datetime.date", "pendulum.datetime", "pendulum.date"}
_PARSE_CALLS = {"pendulum.parse", "dateutil.parser.parse", "dateutil.parser.isoparse", "datetime.datetime.fromisoformat"}
_WRITE_KWS = {"mode", "if_exists", "write_disposition", "operation", "write_mode", "save_mode"}
_DATE_LIT_RE = re.compile(r"\b(?:19|20)\d{2}-\d{2}-\d{2}\b")
_TMPL_RE = re.compile(
    r"\{\{\s*(?:ds|ds_nodash|ts|ts_nodash|data_interval_start|data_interval_end|logical_date|execution_date|macros\.ds\w*)\b"
    r"|\bdata_interval_start\b|\bdata_interval_end\b|\blogical_date\b"
)


def _result(name, status, detail):
    return {"name": str(name), "status": status, "detail": str(detail)}


def _collect_imports(tree):
    imports = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                head = alias.asname or alias.name.split(".")[0]
                imports[head] = alias.asname and alias.name or alias.name.split(".")[0]
        elif isinstance(node, ast.ImportFrom) and node.module:
            for alias in node.names:
                if alias.name != "*":
                    imports[alias.asname or alias.name] = node.module + "." + alias.name
    return imports


def _full_name(node, imports):
    if isinstance(node, ast.Name):
        return imports.get(node.id, node.id)
    if isinstance(node, ast.Attribute):
        base = _full_name(node.value, imports)
        return (base + "." + node.attr) if base else None
    return None


def _kw(call, name):
    for kw in call.keywords:
        if kw.arg == name:
            return kw.value
    return None


def _lit_str(node):
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


def _lit_int(node):
    if isinstance(node, ast.Constant) and isinstance(node.value, int) and not isinstance(node.value, bool):
        return node.value
    return None


def _lit_bool(node):
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, bool) else None


def _docstring_ids(tree):
    ids = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            body = getattr(node, "body", None)
            if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant) and isinstance(body[0].value.value, str):
                ids.add(id(body[0].value))
    return ids


def _date_info(node, bindings, imports, seen=()):
    """Return (kind, date_or_none, aware_or_none, reason). kind in {'static','dynamic','missing','unknown'}."""
    if node is None:
        return "missing", None, None, "missing"
    if isinstance(node, ast.Constant):
        if node.value is None:
            return "missing", None, None, "None"
        return "dynamic", None, None, "literal %r" % (node.value,)
    if isinstance(node, ast.Name):
        if node.id in seen:
            return "dynamic", None, None, "recursive %s" % node.id
        if node.id in bindings:
            return _date_info(bindings[node.id], bindings, imports, seen + (node.id,))
        return "unknown", None, None, "unresolved name %s" % node.id
    if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.Sub)):
        return _date_info(node.left, bindings, imports, seen)
    if isinstance(node, ast.Call):
        fn = _full_name(node.func, imports) or ""
        if fn.endswith(_NOW_SUFFIXES) or fn == "time.time":
            return "dynamic", None, None, "now-relative %s()" % fn
        if fn in _DATETIME_CTORS and len(node.args) >= 3:
            ymd = [_lit_int(a) for a in node.args[:3]]
            if all(v is not None for v in ymd):
                try:
                    d = datetime.date(*ymd)
                except ValueError as exc:
                    return "dynamic", None, None, str(exc)
                aware = fn.startswith("pendulum.") or any(
                    kw.arg in ("tzinfo", "tz") and not (isinstance(kw.value, ast.Constant) and kw.value.value is None)
                    for kw in node.keywords
                )
                return "static", d, aware, fn
        if fn in _PARSE_CALLS and node.args:
            s = _lit_str(node.args[0])
            if s:
                try:
                    d = datetime.date.fromisoformat(s.strip()[:10])
                except ValueError:
                    d = None
                aware = fn.startswith("pendulum.") or bool(re.search(r"(Z|[+-]\d{2}:?\d{2})\s*$", s.strip(), re.I))
                return "static", d, aware, fn
        return "dynamic", None, None, "non-static call %s()" % (fn or "<expr>")
    return "unknown", None, None, "non-literal expr"


def _simple_bindings(tree):
    bindings = {}
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            bindings[node.targets[0].id] = node.value
    return bindings


def _dict_lookup(node, bindings):
    if isinstance(node, ast.Name) and node.id in bindings:
        node = bindings[node.id]
    if isinstance(node, ast.Dict):
        return {k.value: v for k, v in zip(node.keys, node.values) if isinstance(k, ast.Constant) and isinstance(k.value, str)}
    return {}


def _find_cycles(edges):
    adj = {}
    for u, v in edges:
        adj.setdefault(u, set()).add(v)
        adj.setdefault(v, set())
    color = {}
    stack = []
    cycles = []

    def dfs(u):
        color[u] = 1
        stack.append(u)
        for v in sorted(adj[u]):
            st = color.get(v, 0)
            if st == 0:
                dfs(v)
            elif st == 1:
                cycles.append(stack[stack.index(v):] + [v])
        stack.pop()
        color[u] = 2

    for u in sorted(adj):
        if color.get(u, 0) == 0:
            dfs(u)
    return cycles


def _expand_exprs(node, opcls=None):
    if opcls and isinstance(node, ast.BinOp) and isinstance(node.op, opcls):
        return _expand_exprs(node.left, opcls) + _expand_exprs(node.right, opcls)
    if isinstance(node, (ast.List, ast.Tuple)):
        out = []
        for elt in node.elts:
            out.extend(_expand_exprs(elt, opcls))
        return out
    return [node]


def _node_label(node, task_vars):
    if isinstance(node, ast.Name):
        return task_vars.get(node.id, node.id)
    if isinstance(node, ast.Call):
        tid = _lit_str(_kw(node, "task_id"))
        if tid:
            return tid
        if isinstance(node.func, ast.Name):
            return node.func.id
    if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
        if node.attr in ("output", "outputs"):
            return task_vars.get(node.value.id, node.value.id)
    return None


def _analyze_file(rel, source, tree):
    imports = _collect_imports(tree)
    bindings = _simple_bindings(tree)
    doc_ids = _docstring_ids(tree)
    dags = []
    task_ids = []  # (scope, task_id, lineno)
    edges = []     # (src, dst)
    task_vars = {}
    task_fns = set()
    date_arg_ids = set()

    def record_dag(call, lineno):
        kw_map = {k.arg: k.value for k in call.keywords if k.arg}
        dag_id = _lit_str(kw_map.get("dag_id")) or "<dynamic>"
        if "start_date" in kw_map:
            start_node = kw_map["start_date"]
        elif "default_args" in kw_map:
            start_node = _dict_lookup(kw_map["default_args"], bindings).get("start_date")
        else:
            start_node = None
        for key in ("start_date", "end_date"):
            if key in kw_map:
                for sub in ast.walk(kw_map[key]):
                    date_arg_ids.add(id(sub))
        if "default_args" in kw_map:
            d = _dict_lookup(kw_map["default_args"], bindings)
            for key in ("start_date", "end_date"):
                if key in d:
                    for sub in ast.walk(d[key]):
                        date_arg_ids.add(id(sub))
        start = _date_info(start_node, bindings, imports)
        end = _date_info(kw_map["end_date"], bindings, imports) if "end_date" in kw_map else None
        sched_keys = [k for k in ("schedule", "schedule_interval", "timetable") if k in kw_map]
        catchup = _lit_bool(kw_map["catchup"]) if "catchup" in kw_map else None
        max_runs = _lit_int(kw_map["max_active_runs"]) if "max_active_runs" in kw_map else None
        dags.append({
            "file": rel, "line": lineno, "dag_id": dag_id,
            "start": start, "end": end, "sched_keys": sched_keys,
            "catchup": catchup, "catchup_explicit": "catchup" in kw_map,
            "max_active_runs": max_runs, "max_active_runs_explicit": "max_active_runs" in kw_map,
        })

    # Collect @dag / @task decorators and DAG(...) calls
    scope_stack = ["<module>"]

    class _V(ast.NodeVisitor):
        def visit_FunctionDef(self, node):
            for dec in node.decorator_list:
                target = dec.func if isinstance(dec, ast.Call) else dec
                fn = _full_name(target, imports) or ""
                last = fn.rsplit(".", 1)[-1]
                if last == "dag" and isinstance(dec, ast.Call):
                    record_dag(dec, node.lineno)
                if last == "task":
                    task_fns.add(node.name)
                    task_ids.append((scope_stack[-1], node.name, node.lineno))
            scope_stack.append("fn:" + node.name)
            self.generic_visit(node)
            scope_stack.pop()

        visit_AsyncFunctionDef = visit_FunctionDef

        def visit_With(self, node):
            pushed = False
            for item in node.items:
                if isinstance(item.context_expr, ast.Call):
                    fn = (_full_name(item.context_expr.func, imports) or "").rsplit(".", 1)[-1]
                    if fn == "DAG":
                        scope_stack.append("with:%d" % node.lineno)
                        pushed = True
                        break
            self.generic_visit(node)
            if pushed:
                scope_stack.pop()

        def visit_Assign(self, node):
            if isinstance(node.value, ast.Call):
                tid = _lit_str(_kw(node.value, "task_id"))
                if tid:
                    task_ids.append((scope_stack[-1], tid, node.lineno))
                    for t in node.targets:
                        if isinstance(t, ast.Name):
                            task_vars[t.id] = tid
                elif isinstance(node.value.func, ast.Name) and node.value.func.id in task_fns:
                    for t in node.targets:
                        if isinstance(t, ast.Name):
                            task_vars[t.id] = node.value.func.id
            self.generic_visit(node)

        def visit_BinOp(self, node):
            if isinstance(node.op, (ast.RShift, ast.LShift)):
                lefts = _expand_exprs(node.left, type(node.op))
                rights = _expand_exprs(node.right, type(node.op))
                pairs = [(a, b) for a in lefts for b in rights] if isinstance(node.op, ast.RShift) else [(b, a) for a in lefts for b in rights]
                for a, b in pairs:
                    sa, sb = _node_label(a, task_vars), _node_label(b, task_vars)
                    if sa and sb:
                        edges.append((sa, sb))
            self.generic_visit(node)

        def visit_Call(self, node):
            fn = (_full_name(node.func, imports) or "").rsplit(".", 1)[-1]
            if fn == "DAG":
                record_dag(node, node.lineno)
            elif isinstance(node.func, ast.Attribute) and node.func.attr in ("set_downstream", "set_upstream"):
                base = _node_label(node.func.value, task_vars)
                for arg in node.args:
                    for tgt in _expand_exprs(arg):
                        t = _node_label(tgt, task_vars)
                        if base and t:
                            edges.append((base, t) if node.func.attr == "set_downstream" else (t, base))
            elif fn == "chain":
                groups = [_expand_exprs(a) for a in node.args]
                for lg, rg in zip(groups, groups[1:]):
                    for a in lg:
                        for b in rg:
                            sa, sb = _node_label(a, task_vars), _node_label(b, task_vars)
                            if sa and sb:
                                edges.append((sa, sb))
            elif fn == "cross_downstream" and len(node.args) == 2:
                for a in _expand_exprs(node.args[0]):
                    for b in _expand_exprs(node.args[1]):
                        sa, sb = _node_label(a, task_vars), _node_label(b, task_vars)
                        if sa and sb:
                            edges.append((sa, sb))
            elif isinstance(node.func, ast.Name) and node.func.id in task_fns:
                for arg in list(node.args) + [k.value for k in node.keywords if k.arg]:
                    for sub in _expand_exprs(arg):
                        src = _node_label(sub, task_vars)
                        if src and src != node.func.id:
                            edges.append((src, node.func.id))
            self.generic_visit(node)

    _V().visit(tree)

    # Scan non-docstring strings for write idempotency & hard-coded dates
    strings = []
    date_strings = []
    write_kws = []
    for node in ast.walk(tree):
        if id(node) in doc_ids:
            continue
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            strings.append(node.value)
            if id(node) not in date_arg_ids:
                date_strings.append(node.value)
        elif isinstance(node, ast.Call):
            for kw in node.keywords:
                if kw.arg in _WRITE_KWS and isinstance(kw.value, ast.Constant) and isinstance(kw.value.value, str):
                    write_kws.append((kw.arg, kw.value.value.lower()))

    blob = "\n".join(strings).lower()
    idem_markers = []
    for pat, label in (
        (r"insert\s+overwrite", "INSERT OVERWRITE"),
        (r"write_truncate|write_overwrite", "WRITE_TRUNCATE"),
        (r"\bmerge\s+into\b", "MERGE INTO"),
        (r"\breplace\s+into\b|\binsert\s+or\s+replace\b", "INSERT OR REPLACE"),
        (r"\bon\s+conflict\b|\bon\s+duplicate\s+key\b", "ON CONFLICT"),
        (r"\btruncate\s+table\b", "TRUNCATE TABLE"),
    ):
        if re.search(pat, blob):
            idem_markers.append(label)
    for k, v in write_kws:
        if v in ("overwrite", "replace", "truncate") or v.endswith(("_truncate", "_overwrite")):
            idem_markers.append("%s=%s" % (k, v))
    has_delete = bool(re.search(r"\bdelete\s+from\b", blob))
    bare_insert = bool(re.search(r"\binsert\s+into\b", blob))
    append_kw = any(v == "append" or v.endswith("_append") for _, v in write_kws) or bool(re.search(r"write_append", blob))

    has_tmpl = bool(_TMPL_RE.search("\n".join(date_strings)))
    hard_dates = sorted(set(_DATE_LIT_RE.findall("\n".join(date_strings)))) if not has_tmpl else []

    return {
        "rel": rel, "dags": dags, "task_ids": task_ids, "edges": edges,
        "idem": {"markers": idem_markers, "has_delete": has_delete, "bare_insert": bare_insert, "append_kw": append_kw},
        "has_tmpl": has_tmpl, "hard_dates": hard_dates,
    }


def _collect_py(root, paths):
    files = []
    errors = []
    for raw in paths:
        p = Path(raw)
        if p.is_absolute():
            errors.append("%s: path must be relative" % raw)
            continue
        target = (root / p).resolve()
        try:
            target.relative_to(root.resolve())
        except ValueError:
            errors.append("%s: escapes root" % raw)
            continue
        if not target.exists():
            errors.append("%s: not found" % raw)
            continue
        if target.is_dir():
            for dp, dns, fns in os.walk(target):
                dns[:] = sorted(d for d in dns if d != "__pycache__" and not d.startswith("."))
                for fn in sorted(fns):
                    if fn.endswith(".py"):
                        files.append((Path(dp) / fn).relative_to(root.resolve()).as_posix())
        elif target.suffix.lower() == ".py":
            files.append(target.relative_to(root.resolve()).as_posix())
    return sorted(set(files)), errors


def run(root, paths, reference_date=None, max_catchup_days=366):
    files, path_errors = _collect_py(root, paths)
    if path_errors:
        return [_result("paths_and_syntax", "fail", "; ".join(path_errors[:5]))], 2
    if not files:
        return [_result("paths_and_syntax", "skip", "no .py files found")], 0

    syntax_errs = []
    infos = []
    for rel in files:
        try:
            src = (root / rel).read_bytes().decode("utf-8")
            tree = ast.parse(src, filename=rel)
        except (OSError, UnicodeDecodeError, SyntaxError, ValueError) as exc:
            syntax_errs.append("%s: %s" % (rel, exc))
            continue
        infos.append(_analyze_file(rel, src, tree))
    if syntax_errs:
        return [_result("paths_and_syntax", "fail", "; ".join(syntax_errs[:4]))], 1

    results = [_result("paths_and_syntax", "pass", "%d Python file(s) parsed" % len(files))]
    dags = [d for info in infos for d in info["dags"]]
    ref = datetime.date.fromisoformat(reference_date) if reference_date else None

    # 1. start_date
    sd_fails, sd_warns = [], []
    for d in dags:
        kind, _dt, aware, reason = d["start"]
        lbl = "%s:%d(%s)" % (d["file"], d["line"], d["dag_id"])
        if kind == "dynamic":
            sd_fails.append("%s dynamic start_date (%s)" % (lbl, reason))
        elif kind in ("missing", "unknown"):
            sd_warns.append("%s %s (%s)" % (lbl, kind, reason))
        elif aware is False:
            sd_warns.append("%s naive start_date (%s)" % (lbl, reason))
    if not dags:
        results.append(_result("start_date", "skip", "no DAG definitions (helper module)"))
    elif sd_fails:
        results.append(_result("start_date", "fail", "; ".join(sd_fails[:4])))
    elif sd_warns:
        results.append(_result("start_date", "warn", "; ".join(sd_warns[:4])))
    else:
        results.append(_result("start_date", "pass", "%d DAG(s) have static tz-aware start_date" % len(dags)))

    # 2. dag_cycle
    edges = [e for info in infos for e in info["edges"]]
    if not edges:
        results.append(_result("dag_cycle", "skip", "no static dependency edges"))
    else:
        cycles = _find_cycles(edges)
        if cycles:
            results.append(_result("dag_cycle", "fail", "cycle: " + " -> ".join(cycles[0])))
        else:
            results.append(_result("dag_cycle", "pass", "%d edge(s) acyclic" % len(edges)))

    # 3. task_ids
    groups = {}
    all_tids = 0
    for info in infos:
        for scope, tid, lineno in info["task_ids"]:
            all_tids += 1
            groups.setdefault((info["rel"], scope, tid), []).append(lineno)
    dups = ["%s %s (lines %s)" % (r, t, ",".join(str(x) for x in ls)) for (r, _s, t), ls in groups.items() if len(ls) > 1]
    if not all_tids:
        results.append(_result("task_ids", "skip", "no literal task_id/@task found"))
    elif dups:
        results.append(_result("task_ids", "fail", "duplicate task_id: " + "; ".join(dups[:4])))
    else:
        results.append(_result("task_ids", "pass", "%d unique task_id(s)" % all_tids))

    # 4. schedule_and_catchup
    sc_fails, sc_warns = [], []
    for d in dags:
        lbl = "%s:%d(%s)" % (d["file"], d["line"], d["dag_id"])
        keys = d["sched_keys"]
        if "schedule" in keys and "schedule_interval" in keys:
            sc_fails.append("%s sets both schedule and schedule_interval" % lbl)
        if "timetable" in keys and ("schedule" in keys or "schedule_interval" in keys):
            sc_fails.append("%s combines timetable with schedule/schedule_interval" % lbl)
        if d["end"] is not None:
            ek, ed, _ea, _er = d["end"]
            sk, sd, _sa, _sr = d["start"]
            if ek == "static" and sk == "static" and ed and sd and ed <= sd:
                sc_fails.append("%s end_date %s <= start_date %s" % (lbl, ed.isoformat(), sd.isoformat()))
        if d["max_active_runs_explicit"] and d["max_active_runs"] is not None and d["max_active_runs"] < 1:
            sc_fails.append("%s max_active_runs=%d must be >= 1" % (lbl, d["max_active_runs"]))
        if d["catchup"] is True:
            has_static_end = d["end"] is not None and d["end"][0] == "static"
            if not has_static_end:
                sc_warns.append("%s catchup=True with no static end_date" % lbl)
            if not d["max_active_runs_explicit"]:
                sc_warns.append("%s catchup=True without max_active_runs=1" % lbl)
            if ref and d["start"][0] == "static" and d["start"][1] and (ref - d["start"][1]).days > max_catchup_days:
                sc_warns.append("%s catchup spans %d days (> %d)" % (lbl, (ref - d["start"][1]).days, max_catchup_days))
    if not dags:
        results.append(_result("schedule_and_catchup", "skip", "no DAG definitions"))
    elif sc_fails:
        results.append(_result("schedule_and_catchup", "fail", "; ".join(sc_fails[:4])))
    elif sc_warns:
        results.append(_result("schedule_and_catchup", "warn", "; ".join(sc_warns[:4])))
    else:
        results.append(_result("schedule_and_catchup", "pass", "%d DAG(s) schedule/catchup clean" % len(dags)))

    # 5. idempotency
    id_fails, id_passes = [], []
    for info in infos:
        im = info["idem"]
        if im["bare_insert"] and not im["markers"] and not im["has_delete"]:
            id_fails.append("%s: bare INSERT INTO without MERGE/OVERWRITE/REPLACE/TRUNCATE/DELETE" % info["rel"])
        elif im["append_kw"] and not im["markers"]:
            id_fails.append("%s: append write without idempotent rewrite marker" % info["rel"])
        elif im["markers"] or (im["has_delete"] and im["bare_insert"]):
            id_passes.append("%s (%s)" % (info["rel"], ", ".join(im["markers"] or ["DELETE+INSERT"])))
    if id_fails:
        results.append(_result("idempotency", "fail", "; ".join(id_fails[:4])))
    elif id_passes:
        results.append(_result("idempotency", "pass", "; ".join(id_passes[:4])))
    else:
        results.append(_result("idempotency", "skip", "no SQL write evidence"))

    # 6. backfill
    bf_warns = ["%s: hard-coded date(s) %s without template" % (i["rel"], ",".join(i["hard_dates"][:3])) for i in infos if i["hard_dates"]]
    if bf_warns:
        results.append(_result("backfill", "warn", "; ".join(bf_warns[:4])))
    elif any(i["has_tmpl"] for i in infos):
        results.append(_result("backfill", "pass", "run-date templating present"))
    else:
        results.append(_result("backfill", "skip", "no hard-coded dates or templates"))

    return results, (1 if any(r["status"] == "fail" for r in results) else 0)


def register(sub):
    p = sub.add_parser("dag", help="fast stateless Airflow DAG AST check (<100ms)")
    p.add_argument("paths", nargs="+", help="DAG file(s) or dir(s)")
    p.add_argument("--reference-date", help="frozen ISO YYYY-MM-DD for catchup span check")
    p.add_argument("--max-catchup-days", type=int, default=366)
    p.add_argument("--json", action="store_true")


def main(args):
    t0 = time.perf_counter()
    root = Path(os.path.abspath(args.repo)).resolve()
    if args.reference_date:
        try:
            datetime.date.fromisoformat(args.reference_date)
        except ValueError:
            print(json.dumps({"verdict": "error", "checks": [_result("config", "fail", "invalid --reference-date")], "ms": 0}, ensure_ascii=True))
            return 2
    checks, code = run(root, args.paths, reference_date=args.reference_date, max_catchup_days=args.max_catchup_days)
    ms = (time.perf_counter() - t0) * 1000
    verdict = "error" if code == 2 else ("fail" if code == 1 else "pass")
    if args.json:
        print(json.dumps({"verdict": verdict, "checks": checks, "ms": round(ms, 1)}, ensure_ascii=True, indent=1))
    else:
        for c in checks:
            print("%-4s %-22s %s" % (c["status"].upper(), c["name"], c["detail"]))
        print("%s in %.0f ms" % (verdict.upper(), ms))
    return code
