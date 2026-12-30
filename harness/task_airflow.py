"""Static Airflow DAG checks for the task harness.

``run(root, paths, config)`` returns a list of ``{"name", "status", "detail"}`` records with
``status`` in ``pass / fail / warn / skip``. ``paths`` are relative to ``root``; ``config`` is the
``airflow`` configuration subsection (see references/task-airflow.md). Python 3.8+, stdlib only.
Static checks use ``ast``; the optional DagBag check runs a trusted local interpreter in an
isolated temporary AIRFLOW_HOME on dummy DAGs only and never parses project files.
"""
import ast
import datetime
import json
import os
import pathlib
import re
import subprocess
import sys
import tempfile

DEFAULT_DAGBAG_PYTHON = os.environ.get("SV_TASK_AIRFLOW_PYTHON", sys.executable)
DEFAULT_MAX_CATCHUP_DAYS = 366
DEFAULT_DAGBAG_TIMEOUT = 120
STATUSES = ("pass", "fail", "warn", "skip")
CHECK_ORDER = (
    "paths",
    "syntax",
    "start_date",
    "dag_cycle",
    "task_ids",
    "interval_risk",
    "idempotency",
    "backfill",
    "dagbag",
)

_DYN = object()
_PARAM = object()

_DATETIME_CTORS = {
    "datetime.datetime",
    "datetime.date",
    "pendulum.datetime",
    "pendulum.date",
}
_PARSE_CALLS = {
    "pendulum.parse",
    "dateutil.parser.parse",
    "dateutil.parser.isoparse",
    "datetime.datetime.fromisoformat",
}
_TIMEDELTA_CALLS = {"datetime.timedelta", "pendulum.duration"}
_NOW_CALLS = {"time.time"}
_WRITE_KEYWORDS = ("mode", "if_exists", "write_disposition", "operation", "write_mode", "save_mode")
_WRITE_CALL_TOKENS = (
    "write",
    "insert",
    "upsert",
    "merge",
    "delete",
    "to_sql",
    "save",
    "load_table",
    "append",
    "copy_into",
    "copy_from",
)
_TMPL_RE = re.compile(
    r"\{\{\s*(?:ds|ds_nodash|ts|ts_nodash|data_interval_start|data_interval_end|logical_date"
    r"|execution_date|prev_ds|next_ds|prev_data_interval_start_success|macros\.ds\w*)\b"
    r"|\bdata_interval_start\b|\bdata_interval_end\b|\blogical_date\b|\bexecution_date\b"
)
_DATE_LIT_RE = re.compile(r"\b(?:19|20)\d{2}-\d{2}-\d{2}\b")
_ISO_PREFIX_RE = re.compile(r"^\s*(\d{4})-(\d{2})-(\d{2})")
_AFTER_OFFSET_RE = re.compile(r"(Z|[+-]\d{2}:?\d{2})\s*$", re.IGNORECASE)

_DUMMY_DAG_ID = "sv_harness_dummy"
_DUMMY_DAG_SOURCE = '''from datetime import datetime, timezone

from airflow import DAG

try:
    from airflow.providers.standard.operators.python import PythonOperator
except ImportError:
    from airflow.operators.python import PythonOperator


def _noop():
    return "ok"


with DAG(
    dag_id="sv_harness_dummy",
    start_date=datetime(2026, 1, 1, tzinfo=timezone.utc),
    schedule="@daily",
    catchup=False,
    max_active_runs=1,
) as dag:
    PythonOperator(task_id="noop", python_callable=_noop)
'''
_BROKEN_DAG_SOURCE = 'from airflow import DAG\nraise RuntimeError("sv harness dagbag broken control")\n'
_PROBE_SOURCE = r'''import json
import sys

DUMMY_ID = "sv_harness_dummy"
MARKER = "SV_AIRFLOW_DAGBAG_JSON="


def load(folder):
    from airflow.models.dagbag import DagBag
    return DagBag(dag_folder=folder, include_examples=False)


def main():
    import airflow
    out = {"airflow_version": str(getattr(airflow, "__version__", "unknown"))}
    dummy_dir, broken_dir = sys.argv[1], sys.argv[2]
    try:
        bag = load(dummy_dir)
        dag = bag.dags.get(DUMMY_ID)
        out["dummy_dags"] = sorted(str(k) for k in bag.dags.keys())
        out["dummy_errors"] = sorted(str(v) for v in bag.import_errors.values())
        out["dummy_task_ids"] = sorted(str(t.task_id) for t in dag.tasks) if dag is not None else []
        out["dummy_catchup"] = bool(dag.catchup) if dag is not None else None
        out["dummy_schedule"] = str(dag.schedule) if dag is not None and getattr(dag, "schedule", None) is not None else ""
    except Exception as exc:
        out["dummy_probe_error"] = "%s: %s" % (type(exc).__name__, exc)
    try:
        bad = load(broken_dir)
        out["broken_dags"] = sorted(str(k) for k in bad.dags.keys())
        out["broken_errors"] = sorted(str(k) for k in bad.import_errors.keys())
    except Exception as exc:
        out["broken_probe_error"] = "%s: %s" % (type(exc).__name__, exc)
    print(MARKER + json.dumps(out, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
'''


class _Date(object):
    __slots__ = ("kind", "reason", "date", "aware")

    def __init__(self, kind, reason, date=None, aware=None):
        self.kind = kind
        self.reason = reason
        self.date = date
        self.aware = aware


def _result(name, status, detail):
    if status not in STATUSES:
        status = "fail"
    text = str(detail) if detail else "no detail recorded"
    if len(text) > 1600:
        text = text[:1597] + "..."
    return {"name": name, "status": status, "detail": text}


def _lit_str(node):
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def _lit_bool(node):
    if isinstance(node, ast.Constant) and isinstance(node.value, bool):
        return node.value
    return None


def _lit_int(node):
    if isinstance(node, ast.Constant) and isinstance(node.value, int) and not isinstance(node.value, bool):
        return node.value
    return None


def _kw_node(call, name):
    for kw in call.keywords:
        if kw.arg == name:
            return kw.value
    return None


def _kw_const(call, name, typ):
    node = _kw_node(call, name)
    if isinstance(node, ast.Constant) and isinstance(node.value, typ) and not isinstance(node.value, bool):
        return node.value
    return None


def _int_lit(node):
    return _lit_int(node)


def _snip(node, source):
    text = None
    try:
        text = ast.get_source_segment(source, node)
    except Exception:
        text = None
    if not text:
        text = getattr(node, "id", None) or getattr(node, "attr", None) or node.__class__.__name__
    text = " ".join(str(text).split())
    return text if len(text) <= 60 else text[:57] + "..."


def _dotted(node):
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        base = _dotted(node.value)
        return (base + "." + node.attr) if base else None
    return None


def _collect_imports(tree):
    imports = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.asname:
                    imports[alias.asname] = (alias.name, None)
                else:
                    head = alias.name.split(".")[0]
                    imports[head] = (head, None)
        elif isinstance(node, ast.ImportFrom):
            if node.module:
                mod = ("." * node.level) + node.module
            else:
                mod = "." * node.level
            for alias in node.names:
                if alias.name == "*":
                    continue
                key = alias.asname or alias.name
                imports[key] = (mod, alias.name)
    return imports


def _full_name(node, imports):
    if isinstance(node, ast.Name):
        hit = imports.get(node.id)
        if hit is not None:
            mod, orig = hit
            return mod + ("." + orig if orig else "")
        return node.id
    if isinstance(node, ast.Attribute):
        base = _full_name(node.value, imports)
        return (base + "." + node.attr) if base else None
    if isinstance(node, ast.Call):
        inner = _full_name(node.func, imports)
        return (inner + "()") if inner else None
    if isinstance(node, ast.Subscript):
        return _full_name(node.value, imports)
    return None


def _scope_bindings(body, extra_names=()):
    bindings = {}
    for name in extra_names:
        bindings.setdefault(name, []).append(_PARAM)

    def add(name, value):
        bindings.setdefault(name, []).append(value)

    def bind_target(target, value):
        if isinstance(target, ast.Name):
            add(target.id, value)
        elif isinstance(target, (ast.Tuple, ast.List)):
            for elt in target.elts:
                bind_target(elt, _DYN)
        elif isinstance(target, ast.Starred):
            bind_target(target.value, _DYN)
        elif isinstance(target, ast.Attribute):
            key = _dotted(target)
            if key:
                add(key, _DYN)

    try_nodes = (ast.Try, ast.TryStar) if hasattr(ast, "TryStar") else (ast.Try,)

    def scan(stmts):
        for stmt in stmts:
            if isinstance(stmt, ast.Assign):
                for target in stmt.targets:
                    bind_target(target, stmt.value)
            elif isinstance(stmt, ast.AnnAssign):
                if stmt.value is not None:
                    bind_target(stmt.target, stmt.value)
            elif isinstance(stmt, ast.AugAssign):
                bind_target(stmt.target, _DYN)
            elif isinstance(stmt, (ast.For, ast.AsyncFor)):
                bind_target(stmt.target, _DYN)
                scan(stmt.body)
                scan(stmt.orelse)
            elif isinstance(stmt, (ast.With, ast.AsyncWith)):
                for item in stmt.items:
                    if item.optional_vars is not None:
                        bind_target(item.optional_vars, _DYN)
                scan(stmt.body)
            elif isinstance(stmt, ast.If):
                scan(stmt.body)
                scan(stmt.orelse)
            elif isinstance(stmt, try_nodes):
                scan(stmt.body)
                scan(stmt.orelse)
                for handler in stmt.handlers:
                    scan(handler.body)
                scan(stmt.finalbody)
            elif isinstance(stmt, ast.While):
                scan(stmt.body)
                scan(stmt.orelse)
            elif isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                add(stmt.name, _DYN)
            elif isinstance(stmt, ast.Import):
                for alias in stmt.names:
                    add(alias.asname or alias.name.split(".")[0], _DYN)
            elif isinstance(stmt, ast.ImportFrom):
                for alias in stmt.names:
                    if alias.name != "*":
                        add(alias.asname or alias.name, _DYN)

    scan(body)
    return bindings


def _iso_date(text):
    text = text.strip()
    try:
        return datetime.date.fromisoformat(text[:10])
    except ValueError:
        return None


def _tz_aware(node, fname):
    if fname.startswith("pendulum."):
        return True
    for kw in node.keywords:
        if kw.arg in ("tzinfo", "tz"):
            if isinstance(kw.value, ast.Constant) and kw.value.value is None:
                continue
            return True
    return False


def _is_timedelta(node, envs, imports, seen=()):
    if isinstance(node, ast.Call):
        fname = _full_name(node.func, imports)
        if fname not in _TIMEDELTA_CALLS:
            return False
        if any(isinstance(a, ast.Starred) for a in node.args) or any(kw.arg is None for kw in node.keywords):
            return False
        for arg in node.args:
            if not isinstance(arg, ast.Constant) or isinstance(arg.value, bool) or not isinstance(arg.value, (int, float)):
                return False
        for kw in node.keywords:
            if not isinstance(kw.value, ast.Constant) or isinstance(kw.value.value, bool):
                return False
        return True
    if isinstance(node, ast.Name):
        for scope_b in envs:
            if node.id in scope_b:
                if node.id in seen:
                    return False
                vals = scope_b[node.id]
                return bool(vals) and all(
                    v is not _DYN and v is not _PARAM and _is_timedelta(v, envs, imports, seen + (node.id,))
                    for v in vals
                )
        return False
    return False


def _classify(node, envs, imports, seen=()):
    if isinstance(node, ast.Constant):
        if node.value is None:
            return _Date("none", "start_date is None")
        if isinstance(node.value, str):
            return _Date("dynamic", "string literal %r is not a date object" % (node.value[:40],))
        return _Date("dynamic", "non-date constant %r" % (node.value,))
    if isinstance(node, ast.Name):
        for scope_b in envs:
            if node.id in scope_b:
                if node.id in seen:
                    return _Date("dynamic", "recursive binding of %s" % node.id)
                results = []
                for val in scope_b[node.id]:
                    if val is _DYN:
                        results.append(_Date("dynamic", "%s is not statically bound" % node.id))
                    elif val is _PARAM:
                        results.append(_Date("unresolvable", "%s is a function parameter" % node.id))
                    else:
                        results.append(_classify(val, envs, imports, seen + (node.id,)))
                if any(r.kind == "dynamic" for r in results):
                    bad = [r for r in results if r.kind == "dynamic"][0]
                    return _Date("dynamic", "%s <- %s" % (node.id, bad.reason))
                if any(r.kind == "unresolvable" for r in results):
                    bad = [r for r in results if r.kind == "unresolvable"][0]
                    return _Date("unresolvable", "%s <- %s" % (node.id, bad.reason))
                if any(r.kind == "none" for r in results):
                    return _Date("none", "%s is None" % node.id)
                if results and all(r.kind == "static" for r in results):
                    return results[0]
                if results:
                    return results[0]
                return _Date("dynamic", "empty binding for %s" % node.id)
        return _Date("dynamic", "name %s is not statically bound" % node.id)
    if isinstance(node, ast.Call):
        fname = _full_name(node.func, imports)
        if any(isinstance(a, ast.Starred) for a in node.args) or any(kw.arg is None for kw in node.keywords):
            return _Date("dynamic", "starred arguments in %s" % (fname or "call"))
        if fname in _DATETIME_CTORS:
            if len(node.args) < 3 or not all(_int_lit(a) for a in node.args[:3]):
                return _Date("dynamic", "%s(...) needs literal year, month, day" % fname)
            year, month, day = [_int_lit(a) for a in node.args[:3]]
            try:
                value = datetime.date(year, month, day)
            except ValueError as exc:
                return _Date("dynamic", "%s invalid date: %s" % (fname, exc))
            aware = _tz_aware(node, fname)
            return _Date(
                "static",
                "literal %s(%d, %d, %d)%s" % (fname, year, month, day, ", tz-aware" if aware else ""),
                value,
                aware,
            )
        if fname in _PARSE_CALLS:
            if not node.args or isinstance(node.args[0], ast.Starred):
                return _Date("dynamic", "%s needs a string literal" % fname)
            first = node.args[0]
            if not isinstance(first, ast.Constant) or not isinstance(first.value, str):
                return _Date("dynamic", "%s needs a string literal" % fname)
            text = first.value
            value = _iso_date(text)
            aware = fname.startswith("pendulum.") or bool(_AFTER_OFFSET_RE.search(text.strip()))
            return _Date("static", "literal %s(%r)" % (fname, text[:40]), value, aware)
        if fname == "datetime.datetime.strptime":
            if len(node.args) >= 2 and all(isinstance(a, ast.Constant) and isinstance(a.value, str) for a in node.args[:2]):
                return _Date("static", "literal strptime", None, None)
            return _Date("dynamic", "strptime needs string literals")
        if fname == "datetime.datetime.combine":
            if len(node.args) >= 2:
                left = _classify(node.args[0], envs, imports, seen)
                right = _classify(node.args[1], envs, imports, seen)
                if left.kind == "static" and right.kind == "static":
                    return _Date("static", "literal combine", left.date, None)
                return _Date("dynamic", "combine operands are not static")
            return _Date("dynamic", "combine needs two operands")
        if fname and (
            fname.endswith((".now", ".today", ".utcnow", ".fromtimestamp", ".utcfromtimestamp"))
            or fname in _NOW_CALLS
            or fname.endswith("days_ago")
        ):
            return _Date("dynamic", "now-relative call %s()" % fname)
        return _Date("dynamic", "unrecognised call %s()" % (fname or "<expr>"))
    if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.Sub)):
        left = _classify(node.left, envs, imports, seen)
        if left.kind != "static":
            if left.kind == "none":
                return _Date("dynamic", "arithmetic on None")
            return left
        if _is_timedelta(node.right, envs, imports, seen):
            return _Date("static", "literal date arithmetic", left.date, left.aware)
        return _Date("dynamic", "arithmetic with non-literal operand")
    if isinstance(node, ast.IfExp):
        a = _classify(node.body, envs, imports, seen)
        b = _classify(node.orelse, envs, imports, seen)
        if a.kind == "static" and b.kind == "static":
            return a
        return _Date("dynamic", "conditional start_date")
    return _Date("dynamic", "expression is not a static date")


def _resolve_dict(node, envs, imports, seen=()):
    if isinstance(node, ast.Dict):
        out = {}
        for key, value in zip(node.keys, node.values):
            if key is None:
                return None
            if isinstance(key, ast.Constant) and isinstance(key.value, str):
                out[key.value] = value
        return out
    if isinstance(node, ast.Name):
        for scope_b in envs:
            if node.id in scope_b:
                if node.id in seen:
                    return None
                resolved = []
                for val in scope_b[node.id]:
                    if val is _DYN or val is _PARAM:
                        return None
                    d = _resolve_dict(val, envs, imports, seen + (node.id,))
                    if d is None:
                        return None
                    resolved.append(d)
                return resolved[-1] if resolved else None
        return None
    if isinstance(node, ast.Call):
        fname = _full_name(node.func, imports)
        if fname in ("dict", "builtins.dict") and not node.args:
            if any(kw.arg is None for kw in node.keywords):
                return None
            return dict((kw.arg, kw.value) for kw in node.keywords)
    return None


def _schedule_kind(node, envs, imports, seen=()):
    if isinstance(node, ast.Constant):
        if node.value is None:
            return "none"
        if isinstance(node.value, str):
            return "static"
        return "dynamic"
    if isinstance(node, ast.Call):
        fname = _full_name(node.func, imports)
        if fname in _TIMEDELTA_CALLS:
            if any(isinstance(a, ast.Starred) for a in node.args) or any(kw.arg is None for kw in node.keywords):
                return "dynamic"
            for arg in node.args:
                if not isinstance(arg, ast.Constant):
                    return "dynamic"
            for kw in node.keywords:
                if not isinstance(kw.value, ast.Constant):
                    return "dynamic"
            return "static"
        return "dynamic"
    if isinstance(node, ast.Name):
        for scope_b in envs:
            if node.id in scope_b:
                if node.id in seen:
                    return "dynamic"
                kinds = []
                for val in scope_b[node.id]:
                    if val is _DYN or val is _PARAM:
                        return "dynamic"
                    kinds.append(_schedule_kind(val, envs, imports, seen + (node.id,)))
                if kinds and all(k == "static" for k in kinds):
                    return "static"
                if kinds and all(k == "none" for k in kinds):
                    return "none"
                return "dynamic"
        return "dynamic"
    return "dynamic"


def _operand_exprs(node, opcls):
    if opcls is not None and isinstance(node, ast.BinOp) and isinstance(node.op, opcls):
        return _operand_exprs(node.left, opcls) + _operand_exprs(node.right, opcls)
    if isinstance(node, (ast.List, ast.Tuple)):
        out = []
        for elt in node.elts:
            out.extend(_operand_exprs(elt, opcls))
        return out
    return [node]


def _arg_exprs(node):
    if isinstance(node, (ast.List, ast.Tuple)):
        out = []
        for elt in node.elts:
            out.extend(_arg_exprs(elt))
        return out
    return [node]


class _Frame(object):
    __slots__ = ("key", "env", "vars", "aliases", "task_fns", "parent")

    def __init__(self, key, env, parent=None):
        self.key = key
        self.env = env
        self.vars = {}
        self.aliases = {}
        self.task_fns = {}
        self.parent = parent


class _FileAnalyzer(ast.NodeVisitor):
    def __init__(self, rel, source, tree):
        self.rel = rel
        self.source = source
        self.imports = _collect_imports(tree)
        self.frames = [_Frame(rel + ":<module>", _scope_bindings(tree.body))]
        self.with_stack = []
        self.nodes = {}
        self.edges = []
        self.edge_seen = set()
        self.unresolved = []
        self.dag_defs = []
        self.scopes = set()
        self.scope_count = 0

    @property
    def frame(self):
        return self.frames[-1]

    def envs(self):
        return [f.env for f in reversed(self.frames)]

    def analyze_tree(self, tree):
        self.source_tree = tree
        self.visit(tree)

    def visit_Lambda(self, node):
        return

    def visit_ClassDef(self, node):
        return

    def visit_FunctionDef(self, node):
        self._visit_func(node)

    def visit_AsyncFunctionDef(self, node):
        self._visit_func(node)

    def _visit_func(self, node):
        is_task = False
        for dec in node.decorator_list:
            target = dec.func if isinstance(dec, ast.Call) else dec
            fname = _full_name(target, self.imports) or ""
            parts = [p for p in fname.split(".") if p]
            if parts and parts[-1] == "dag" and isinstance(dec, ast.Call):
                self._record_dag(dec, self.envs())
            elif parts and parts[-1] == "dag" and isinstance(dec, ast.Name):
                self._record_dag(dec, self.envs(), bare=True)
            if "task" in parts and "task_group" not in parts:
                is_task = True
        args = node.args
        extra = []
        for arg in list(getattr(args, "posonlyargs", [])) + list(args.args) + list(args.kwonlyargs):
            extra.append(arg.arg)
        if args.vararg is not None:
            extra.append(args.vararg.arg)
        if args.kwarg is not None:
            extra.append(args.kwarg.arg)
        key = "%s:%s@%d" % (self.rel, node.name, node.lineno)
        if is_task:
            nkey = (self.frame.key, "taskfn:" + node.name)
            self.nodes[nkey] = {
                "label": node.name,
                "task_id": node.name,
                "file": self.rel,
                "line": node.lineno,
                "kind": "taskflow",
            }
            self.frame.task_fns[node.name] = nkey
        frame = _Frame(key, _scope_bindings(node.body, extra), self.frame)
        self.frames.append(frame)
        self.scope_count += 1
        for stmt in node.body:
            self.visit(stmt)
        self.frames.pop()

    def visit_With(self, node):
        self._visit_with(node, node.body, node.items)

    def visit_AsyncWith(self, node):
        self._visit_with(node, node.body, node.items)

    def _visit_with(self, node, body, items):
        dag_ctx = any(self._is_dag_call(item.context_expr) for item in items)
        key = None
        if dag_ctx:
            key = "%s:with:%d" % (self.rel, node.lineno)
            self.with_stack.append(key)
        for item in items:
            self.visit(item.context_expr)
            if item.optional_vars is not None:
                self.visit(item.optional_vars)
        for stmt in body:
            self.visit(stmt)
        if key is not None:
            self.with_stack.pop()

    def visit_Assign(self, node):
        self.visit(node.value)
        for target in node.targets:
            self._bind_target(target, node.value, node.lineno)

    def visit_AnnAssign(self, node):
        if node.value is not None:
            self.visit(node.value)
            self._bind_target(node.target, node.value, node.lineno)

    def visit_AugAssign(self, node):
        self.visit(node.value)

    def _bind_target(self, target, value, line):
        if isinstance(target, ast.Name):
            self._register_var(target.id, value, line)
        elif isinstance(target, ast.Attribute):
            key = _dotted(target)
            if key:
                self._register_var(key, value, line)
        elif isinstance(target, (ast.Tuple, ast.List)):
            for elt in target.elts:
                self._bind_target(elt, None, line)

    def _owner_for(self, value):
        if self.with_stack:
            return self.with_stack[-1]
        if isinstance(value, ast.Call):
            dag_kw = _kw_node(value, "dag")
            if isinstance(dag_kw, ast.Name):
                return self.frame.key + "#dag:" + dag_kw.id
        return self.frame.key

    def _register_var(self, name, value, line):
        frame = self.frame
        owner = self._owner_for(value)
        frame.vars[name] = owner
        if isinstance(value, ast.Call):
            task_id = _kw_const(value, "task_id", str)
            if task_id is not None:
                key = (owner, name)
                self.nodes[key] = {
                    "label": name,
                    "task_id": task_id,
                    "file": self.rel,
                    "line": line,
                    "kind": "operator",
                }
                return
            tfn = self._lookup_taskfn(value.func)
            if tfn is not None:
                frame.aliases[name] = tfn

    def _lookup_taskfn(self, func_expr):
        if isinstance(func_expr, ast.Name):
            for frame in reversed(self.frames):
                if func_expr.id in frame.task_fns:
                    return frame.task_fns[func_expr.id]
        return None

    def _name_key(self, name, hint):
        for frame in reversed(self.frames):
            if name in frame.aliases:
                return frame.aliases[name]
        for frame in reversed(self.frames):
            if name in frame.vars:
                return (frame.vars[name], name)
        owner = hint or self.frame.key
        key = (owner, name)
        self.nodes.setdefault(
            key,
            {"label": name, "task_id": None, "file": self.rel, "line": 0, "kind": "ref"},
        )
        return key

    def _node_for(self, expr, line):
        hint = self.with_stack[-1] if self.with_stack else self.frame.key
        if isinstance(expr, ast.Call):
            task_id = _kw_const(expr, "task_id", str)
            if task_id is not None:
                owner = "inline:" + hint
                key = (owner, "task_id:%s@%d" % (task_id, line))
                self.nodes.setdefault(
                    key,
                    {"label": task_id, "task_id": task_id, "file": self.rel, "line": line, "kind": "inline"},
                )
                return key
            tfn = self._lookup_taskfn(expr.func)
            if tfn is not None:
                return tfn
            self.unresolved.append((self.rel, line, _snip(expr, self.source)))
            return None
        if isinstance(expr, ast.Name):
            return self._name_key(expr.id, hint)
        if isinstance(expr, ast.Attribute):
            if expr.attr in ("output", "outputs") and isinstance(expr.value, ast.Name):
                return self._name_key(expr.value.id, hint)
            dotted = _dotted(expr)
            if dotted:
                return self._name_key(dotted, hint)
            self.unresolved.append((self.rel, line, _snip(expr, self.source)))
            return None
        self.unresolved.append((self.rel, line, _snip(expr, self.source)))
        return None

    def _add_edge(self, src_expr, dst_expr, line):
        src = self._node_for(src_expr, line)
        dst = self._node_for(dst_expr, line)
        if src is None or dst is None:
            return
        self._add_edge_keys(src, dst, line)

    def _add_edge_keys(self, src, dst, line):
        sig = (src, dst)
        if sig in self.edge_seen:
            return
        self.edge_seen.add(sig)
        self.edges.append((src, dst, self.rel, line))

    def visit_BinOp(self, node):
        if isinstance(node.op, (ast.RShift, ast.LShift)):
            opcls = type(node.op)
            lefts = _operand_exprs(node.left, opcls)
            rights = _operand_exprs(node.right, opcls)
            if isinstance(node.op, ast.RShift):
                pairs = [(left, right) for left in lefts for right in rights]
            else:
                pairs = [(right, left) for left in lefts for right in rights]
            for src, dst in pairs:
                self._add_edge(src, dst, node.lineno)
        self.generic_visit(node)

    def _is_dag_call(self, expr):
        if not isinstance(expr, ast.Call):
            return False
        fname = _full_name(expr.func, self.imports) or ""
        return fname.split(".")[-1] == "DAG"

    def _taskflow_dep(self, expr, consumer, line):
        if isinstance(expr, (ast.List, ast.Tuple)):
            for elt in expr.elts:
                self._taskflow_dep(elt, consumer, line)
        elif isinstance(expr, ast.Attribute) and expr.attr in ("output", "outputs") and isinstance(expr.value, ast.Name):
            key = self._name_key(expr.value.id, None)
            self._add_edge_keys(key, consumer, line)
        elif isinstance(expr, ast.Call):
            tfn = self._lookup_taskfn(expr.func)
            if tfn is not None:
                self._add_edge_keys(tfn, consumer, line)
                for arg in list(expr.args) + [kw.value for kw in expr.keywords if kw.arg]:
                    self._taskflow_dep(arg, tfn, line)
        elif isinstance(expr, ast.Name):
            for frame in reversed(self.frames):
                if expr.id in frame.aliases:
                    self._add_edge_keys(frame.aliases[expr.id], consumer, line)
                    break

    def _handle_chain(self, node, last):
        groups = [_arg_exprs(arg) for arg in node.args]
        if last == "chain":
            for left_group, right_group in zip(groups, groups[1:]):
                for left in left_group:
                    for right in right_group:
                        self._add_edge(left, right, node.lineno)
        elif len(groups) == 2:
            for left in groups[0]:
                for right in groups[1]:
                    self._add_edge(left, right, node.lineno)
        else:
            self.unresolved.append((self.rel, node.lineno, "cross_downstream with %d arguments" % len(groups)))

    def visit_Call(self, node):
        fname = _full_name(node.func, self.imports) or ""
        last = fname.rsplit(".", 1)[-1] if fname else ""
        if last == "DAG" and isinstance(node.func, (ast.Name, ast.Attribute)):
            self._record_dag(node, self.envs())
        elif isinstance(node.func, ast.Attribute) and node.func.attr in ("set_downstream", "set_upstream"):
            targets = []
            for arg in node.args:
                targets.extend(_arg_exprs(arg))
            base = node.func.value
            if node.func.attr == "set_downstream":
                for target in targets:
                    self._add_edge(base, target, node.lineno)
            else:
                for target in targets:
                    self._add_edge(target, base, node.lineno)
        elif last in ("chain", "cross_downstream"):
            self._handle_chain(node, last)
        else:
            tfn = self._lookup_taskfn(node.func)
            if tfn is not None:
                for arg in list(node.args) + [kw.value for kw in node.keywords if kw.arg]:
                    self._taskflow_dep(arg, tfn, node.lineno)
        self.generic_visit(node)

    def _record_dag(self, node, envs, bare=False):
        kwargs = {}
        star = False
        if not bare:
            for kw in node.keywords:
                if kw.arg is None:
                    star = True
                else:
                    kwargs[kw.arg] = kw.value
        line = getattr(node, "lineno", 0)
        dag_id = _lit_str(kwargs.get("dag_id")) if "dag_id" in kwargs else None
        if "start_date" in kwargs:
            start = _classify(kwargs["start_date"], envs, self.imports)
            start_snip = _snip(kwargs["start_date"], self.source)
        elif "default_args" in kwargs:
            resolved = _resolve_dict(kwargs["default_args"], envs, self.imports)
            if resolved is None:
                start = _Date("unresolvable", "start_date not given and default_args is not statically resolvable")
                start_snip = _snip(kwargs["default_args"], self.source)
            elif "start_date" in resolved:
                start = _classify(resolved["start_date"], envs, self.imports)
                start_snip = _snip(resolved["start_date"], self.source)
            else:
                start = _Date("missing", "no start_date in DAG kwargs or default_args")
                start_snip = _snip(kwargs["default_args"], self.source)
        elif star:
            start = _Date("unresolvable", "start_date may come from **kwargs")
            start_snip = "**kwargs"
        else:
            start = _Date("missing", "no start_date or default_args")
            start_snip = "missing"
        if start.kind == "none":
            start = _Date("missing", "start_date is None")
        end = _classify(kwargs["end_date"], envs, self.imports) if "end_date" in kwargs else None
        if end is not None and end.kind == "none":
            end = None
        schedule_keys = [k for k in ("schedule", "schedule_interval", "timetable") if k in kwargs]
        sched_node = None
        if "schedule" in kwargs:
            sched_node = kwargs["schedule"]
        elif "schedule_interval" in kwargs:
            sched_node = kwargs["schedule_interval"]
        if "timetable" in kwargs:
            schedule_kind = "timetable"
        elif sched_node is not None:
            schedule_kind = _schedule_kind(sched_node, envs, self.imports)
        elif "schedule" in kwargs or "schedule_interval" in kwargs:
            schedule_kind = "none"
        else:
            schedule_kind = "unset"
        schedule_snip = _snip(sched_node, self.source) if sched_node is not None else ""
        catchup = _lit_bool(kwargs["catchup"]) if "catchup" in kwargs else None
        max_active_runs = _lit_int(kwargs["max_active_runs"]) if "max_active_runs" in kwargs else None
        self.dag_defs.append(
            {
                "file": self.rel,
                "line": line,
                "dag_id": dag_id,
                "start": start,
                "start_snippet": start_snip,
                "end": end,
                "schedule_keys": schedule_keys,
                "schedule_kind": schedule_kind,
                "schedule_snippet": schedule_snip,
                "catchup": catchup,
                "catchup_explicit": "catchup" in kwargs,
                "max_active_runs": max_active_runs,
                "max_active_runs_explicit": "max_active_runs" in kwargs,
                "star": star,
            }
        )


def _read_source(path):
    with open(path, "rb") as handle:
        raw = handle.read()
    return raw.decode("utf-8")


def _analyze_files(root_abs, files):
    records = []
    for rel in files:
        rec = {
            "rel": rel,
            "ok": False,
            "syntax_error": None,
            "read_error": None,
            "analysis_error": None,
            "analyzer": None,
            "source": None,
            "tree": None,
        }
        try:
            source = _read_source(str(root_abs / rel))
        except UnicodeDecodeError as exc:
            rec["read_error"] = "%s: not UTF-8 (%s)" % (rel, exc)
            records.append(rec)
            continue
        except OSError as exc:
            rec["read_error"] = "%s: cannot read (%s)" % (rel, exc)
            records.append(rec)
            continue
        try:
            tree = ast.parse(source, filename=rel)
        except (SyntaxError, ValueError) as exc:
            if isinstance(exc, SyntaxError):
                rec["syntax_error"] = "%s:%s:%s %s" % (rel, exc.lineno, exc.offset, exc.msg)
            else:
                rec["syntax_error"] = "%s: %s" % (rel, exc)
            records.append(rec)
            continue
        rec["ok"] = True
        rec["source"] = source
        rec["tree"] = tree
        try:
            analyzer = _FileAnalyzer(rel, source, tree)
            analyzer.analyze_tree(tree)
            rec["analyzer"] = analyzer
        except Exception as exc:
            rec["analysis_error"] = "%s: %s: %s" % (rel, type(exc).__name__, exc)
        records.append(rec)
    return records


def _collect_files(root_p, paths):
    root_abs = root_p.resolve()
    base = str(root_abs)
    files = []
    seen = set()
    errors = []
    non_python = []

    def add_file(rel):
        rel = rel.replace(os.sep, "/")
        if rel not in seen:
            seen.add(rel)
            files.append(rel)

    if paths is None:
        return [], _result("paths", "skip", "no paths provided")
    if not isinstance(paths, (list, tuple)):
        return [], _result("paths", "fail", "paths must be a list of relative strings, got %s" % type(paths).__name__)
    if not paths:
        return [], _result("paths", "skip", "no paths provided")
    for rel in paths:
        if not isinstance(rel, str) or not rel.strip():
            errors.append("%r is not a relative path string" % (rel,))
            continue
        if os.path.isabs(rel) or pathlib.PureWindowsPath(rel).is_absolute():
            errors.append("%s (absolute path)" % rel)
            continue
        candidate = root_p / rel
        try:
            resolved = candidate.resolve()
        except OSError as exc:
            errors.append("%s (cannot resolve: %s)" % (rel, exc))
            continue
        try:
            common = os.path.commonpath([str(resolved), base])
        except ValueError:
            common = None
        if common != base:
            errors.append("%s (escapes root)" % rel)
            continue
        if not candidate.exists():
            errors.append("%s (not found)" % rel)
            continue
        if candidate.is_dir():
            before = len(files)
            for dirpath, dirnames, filenames in os.walk(str(candidate)):
                dirnames[:] = sorted(d for d in dirnames if d != "__pycache__" and not d.startswith("."))
                for name in sorted(filenames):
                    if name.endswith(".py"):
                        add_file(os.path.relpath(os.path.join(dirpath, name), base))
            if len(files) == before:
                non_python.append(rel + "/ (no .py files)")
        elif candidate.suffix.lower() == ".py":
            add_file(os.path.relpath(str(resolved), base))
        else:
            non_python.append(rel)
    if errors and not files:
        return [], _result("paths", "fail", "no usable Python files; rejected: " + "; ".join(errors))
    if errors:
        return files, _result(
            "paths",
            "fail",
            "%d Python file(s) usable but rejected: %s" % (len(files), "; ".join(errors)),
        )
    if not files:
        if non_python:
            return [], _result("paths", "warn", "no Python files; skipped non-Python: " + ", ".join(non_python))
        return [], _result("paths", "skip", "no paths provided")
    if non_python:
        return files, _result(
            "paths",
            "warn",
            "%d Python file(s) usable; skipped non-Python: %s" % (len(files), ", ".join(non_python)),
        )
    return files, _result("paths", "pass", "%d Python file(s) from %d path(s)" % (len(files), len(paths)))


def _analysers(records):
    return [r["analyzer"] for r in records if r["ok"] and r["analyzer"] is not None]


def _analysis_errors(records):
    return [r["analysis_error"] for r in records if r["analysis_error"]]


def _syntax_errors(records):
    return [r["syntax_error"] or r["read_error"] for r in records if not r["ok"]]


def _all_dags(records):
    dags = []
    for analyzer in _analysers(records):
        dags.extend(analyzer.dag_defs)
    return dags


def _dag_label(dag):
    name = dag.get("dag_id") or "<dynamic dag_id>"
    return "%s:%d dag %s" % (dag["file"], dag["line"], name)


def _check_syntax(records):
    if not records:
        return _result("syntax", "skip", "no Python files to parse")
    bad = _syntax_errors(records)
    if bad:
        return _result("syntax", "fail", "%d of %d file(s) failed to parse: %s" % (len(bad), len(records), "; ".join(bad)))
    return _result("syntax", "pass", "all %d file(s) parsed with ast.parse" % len(records))


def _check_start_date(records):
    if not records:
        return _result("start_date", "skip", "no Python files to analyse")
    problems = list(_analysis_errors(records))
    if problems:
        return _result("start_date", "fail", "analysis error: " + "; ".join(problems))
    dags = _all_dags(records)
    if not dags:
        unparsed = len(_syntax_errors(records))
        note = "; %d file(s) failed syntax and were not analysed" % unparsed if unparsed else ""
        return _result(
            "start_date",
            "skip",
            "no DAG(...) or @dag definitions found in %d parsed file(s)%s" % (len(records) - unparsed, note),
        )
    fails = list(problems)
    warns = []
    static = 0
    for dag in dags:
        start = dag["start"]
        label = _dag_label(dag)
        if start.kind == "static":
            static += 1
        elif start.kind == "dynamic":
            fails.append("%s: dynamic start_date=%s (%s)" % (label, dag["start_snippet"], start.reason))
        elif start.kind == "missing":
            warns.append("%s: %s" % (label, start.reason))
        else:
            warns.append("%s: start_date not statically confirmed (%s: %s)" % (label, dag["start_snippet"], start.reason))
    unparsed = len(_syntax_errors(records))
    tail = "; %d unparsable file(s) not analysed" % unparsed if unparsed else ""
    if fails:
        return _result(
            "start_date",
            "fail",
            "%d dynamic/invalid start_date(s); %d static: %s%s" % (
                len(fails),
                static,
                "; ".join(fails[:4]),
                tail,
            ),
        )
    if warns:
        return _result(
            "start_date",
            "warn",
            "%d static start_date(s); %d DAG(s) not statically confirmed: %s%s" % (
                static,
                len(warns),
                "; ".join(warns[:4]),
                tail,
            ),
        )
    status = "warn" if unparsed else "pass"
    return _result(
        "start_date",
        status,
        "%d DAG(s) have a statically resolvable start_date%s" % (static, tail),
    )


def _find_cycles(edges):
    adj = {}
    for src, dst in edges:
        adj.setdefault(src, []).append(dst)
        adj.setdefault(dst, [])
    color = {}
    stack = []
    index = {}
    cycles = []

    def dfs(node):
        color[node] = 1
        index[node] = len(stack)
        stack.append(node)
        for nxt in sorted(set(adj.get(node, []))):
            state = color.get(nxt, 0)
            if state == 0:
                dfs(nxt)
            elif state == 1:
                cycles.append(stack[index[nxt]:] + [nxt])
        stack.pop()
        index.pop(node, None)
        color[node] = 2

    for node in sorted(adj.keys()):
        if color.get(node, 0) == 0:
            dfs(node)
    unique = []
    seen = set()
    for cycle in cycles:
        sig = frozenset(cycle[:-1])
        if sig not in seen:
            seen.add(sig)
            unique.append(cycle)
    return unique


def _check_cycle(records):
    if not records:
        return _result("dag_cycle", "skip", "no Python files to analyse")
    problems = list(_analysis_errors(records))
    analysers = _analysers(records)
    nodes = {}
    edges = []
    unresolved = []
    for analyzer in analysers:
        for key, info in analyzer.nodes.items():
            nodes.setdefault(key, info)
        edges.extend(analyzer.edges)
        unresolved.extend(analyzer.unresolved)
    if problems:
        return _result("dag_cycle", "fail", "analysis error: " + "; ".join(problems))
    if not edges and not unresolved:
        return _result("dag_cycle", "skip", "no task dependency edges found in %d analysed file(s)" % len(analysers))

    def label(key):
        info = nodes.get(key, {})
        name = info.get("label") or key[1]
        task_id = info.get("task_id")
        if task_id and task_id != name:
            return "%s(%s)" % (name, task_id)
        return name

    edge_file = {}
    for src, dst, rel, line in edges:
        edge_file.setdefault((src, dst), rel)
    cycles = _find_cycles([(src, dst) for src, dst, _rel, _line in edges])
    if cycles:
        rendered = []
        for cycle in cycles[:4]:
            file_name = edge_file.get((cycle[0], cycle[1]), nodes.get(cycle[0], {}).get("file", "?"))
            rendered.append("%s: %s" % (file_name, " -> ".join(label(k) for k in cycle)))
        return _result(
            "dag_cycle",
            "fail",
            "%d dependency cycle(s) among %d edge(s): %s" % (len(cycles), len(edges), "; ".join(rendered)),
        )
    if unresolved:
        sample = "; ".join("%s:%d %s" % (rel, line, snip) for rel, line, snip in unresolved[:4])
        return _result(
            "dag_cycle",
            "warn",
            "no cycle among %d edge(s)/%d node(s), but %d operand(s) not statically resolvable: %s" % (
                len(edges),
                len(nodes),
                len(unresolved),
                sample,
            ),
        )
    return _result(
        "dag_cycle",
        "pass",
        "%d edge(s) over %d task node(s) checked; acyclic" % (len(edges), len(nodes)),
    )


def _check_task_ids(records):
    if not records:
        return _result("task_ids", "skip", "no Python files to analyse")
    problems = list(_analysis_errors(records))
    if problems:
        return _result("task_ids", "fail", "analysis error: " + "; ".join(problems))
    analysers = _analysers(records)
    nodes = {}
    for analyzer in analysers:
        for key, info in analyzer.nodes.items():
            nodes.setdefault(key, info)
    groups = {}
    total = 0
    for key, info in nodes.items():
        task_id = info.get("task_id")
        if task_id is None:
            continue
        total += 1
        groups.setdefault((key[0], task_id), []).append((key, info))
    if total == 0:
        return _result("task_ids", "skip", "no task_id literals or @task functions found in %d analysed file(s)" % len(analysers))
    dups = [(grp, items) for grp, items in groups.items() if len(items) > 1]
    if dups:
        rendered = []
        for (owner, task_id), items in dups[:5]:
            where = ", ".join(sorted(set("%s:%d" % (info["file"], info["line"]) for _key, info in items)))
            rendered.append("task_id %r again in %s (%s)" % (task_id, owner, where))
        return _result(
            "task_ids",
            "fail",
            "%d duplicate task_id group(s): %s" % (len(dups), "; ".join(rendered)),
        )
    return _result("task_ids", "pass", "%d task_id(s) unique over %d analysed file(s)" % (total, len(analysers)))


def _parse_reference_date(raw):
    if raw is None:
        return None, None
    if not isinstance(raw, str):
        return None, "reference_date must be an ISO date string, got %s" % type(raw).__name__
    try:
        return datetime.date.fromisoformat(raw.strip()), None
    except ValueError:
        return None, "reference_date %r is not ISO YYYY-MM-DD" % (raw,)


def _check_interval(records, config):
    if not records:
        return _result("interval_risk", "skip", "no Python files to analyse")
    problems = list(_analysis_errors(records))
    if problems:
        return _result("interval_risk", "fail", "analysis error: " + "; ".join(problems))
    config_warns = []
    ref, ref_err = _parse_reference_date(config.get("reference_date"))
    if ref_err:
        config_warns.append(ref_err)
    max_days = config.get("max_catchup_days", DEFAULT_MAX_CATCHUP_DAYS)
    if isinstance(max_days, bool) or not isinstance(max_days, int) or max_days <= 0:
        config_warns.append("max_catchup_days must be a positive int, got %r" % (max_days,))
        max_days = DEFAULT_MAX_CATCHUP_DAYS
    dags = _all_dags(records)
    if not dags:
        return _result("interval_risk", "skip", "no DAG(...) or @dag definitions found in %d parsed file(s)" % len(records))
    fails = []
    warns = list(config_warns)
    for dag in dags:
        label = _dag_label(dag)
        keys = dag["schedule_keys"]
        has_schedule = "schedule" in keys
        has_interval = "schedule_interval" in keys
        has_timetable = "timetable" in keys
        if has_schedule and has_interval:
            fails.append("%s: both schedule and schedule_interval set" % label)
        if has_timetable and (has_schedule or has_interval):
            fails.append("%s: timetable combined with schedule/schedule_interval" % label)
        kind = dag["schedule_kind"]
        if kind == "unset":
            warns.append("%s: no schedule/schedule_interval/timetable (manual-only unless set elsewhere)" % label)
        elif kind == "dynamic":
            warns.append("%s: schedule %s is not a literal; interval not verifiable" % (label, dag["schedule_snippet"]))
        elif kind == "none" and dag["catchup"] is True:
            warns.append("%s: catchup=True with schedule=None (catchup has no effect)" % label)
        start = dag["start"]
        end = dag["end"]
        if start.kind == "static":
            if start.aware is False:
                warns.append("%s: naive start_date (%s); server timezone decides the schedule" % (label, dag["start_snippet"]))
            if end is not None and end.kind == "static" and start.date and end.date:
                if end.date <= start.date:
                    fails.append("%s: end_date %s is not after start_date %s" % (label, end.date.isoformat(), start.date.isoformat()))
        if end is not None and end.kind == "dynamic":
            warns.append("%s: end_date %s is not statically resolvable" % (label, "expression"))
        if dag["catchup"] is True:
            if start.kind == "static" and start.date and ref is not None:
                span = (ref - start.date).days
                if span < 0:
                    warns.append("%s: start_date %s is %d day(s) after reference_date %s" % (
                        label, start.date.isoformat(), -span, ref.isoformat()))
                elif span > max_days:
                    warns.append("%s: catchup=True spans %d day(s) from %s to reference_date %s (max_catchup_days %d)" % (
                        label, span, start.date.isoformat(), ref.isoformat(), max_days))
            elif start.kind == "static" and start.date and ref is None:
                warns.append("%s: catchup=True backfill window not evaluated (reference_date not configured)" % label)
            if not dag["max_active_runs_explicit"]:
                warns.append("%s: catchup=True without max_active_runs=1 (unbounded concurrent backfill)" % label)
        if dag["max_active_runs_explicit"] and dag["max_active_runs"] is not None and dag["max_active_runs"] < 1:
            fails.append("%s: max_active_runs=%d must be >= 1" % (label, dag["max_active_runs"]))
        if dag["max_active_runs_explicit"] and dag["max_active_runs"] is None:
            warns.append("%s: max_active_runs is not a static int" % label)
    if fails:
        suffix = "; %d other warning(s)" % len(warns) if warns else ""
        return _result("interval_risk", "fail", "%d interval problem(s) in %d DAG(s): %s%s" % (
            len(fails), len(dags), "; ".join(fails[:4]), suffix))
    if warns:
        return _result("interval_risk", "warn", "%d DAG(s) checked; %d warning(s): %s" % (
            len(dags), len(warns), "; ".join(warns[:5])))
    return _result("interval_risk", "pass", "%d DAG(s) checked: schedules, end windows and catchup consistent" % len(dags))


def _scan_writes(tree):
    strings = []
    kw_hits = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            strings.append(node.value)
        elif isinstance(node, ast.Call):
            for kw in node.keywords:
                if kw.arg in _WRITE_KEYWORDS and isinstance(kw.value, ast.Constant) and isinstance(kw.value.value, str):
                    kw_hits.append((kw.arg, kw.value.value))
    blob = "\n".join(strings).lower()
    markers = []
    if re.search(r"insert\s+overwrite", blob):
        markers.append("INSERT OVERWRITE")
    if re.search(r"write_truncate|write_overwrite", blob):
        markers.append("WRITE_TRUNCATE")
    if re.search(r"\bmerge\s+into\b", blob):
        markers.append("MERGE INTO")
    if re.search(r"\breplace\s+into\b|\binsert\s+or\s+replace\b", blob):
        markers.append("INSERT OR REPLACE")
    if re.search(r"\bon\s+conflict\b|\bon\s+duplicate\s+key\b", blob):
        markers.append("upsert ON CONFLICT")
    if re.search(r"\btruncate\s+table\b", blob):
        markers.append("TRUNCATE TABLE")
    for key, value in kw_hits:
        low = value.lower()
        if low in ("overwrite", "replace", "truncate") or low.endswith("_truncate") or low.endswith("_overwrite"):
            markers.append("%s=%s" % (key, value))
    append_kw = any(v.lower() == "append" or v.lower().endswith("_append") for _k, v in kw_hits)
    if re.search(r"write_append", blob):
        append_kw = True
    has_delete = bool(re.search(r"\bdelete\s+from\b", blob))
    bare_insert = bool(re.search(r"\binsert\s+into\b", blob))
    has_insert = bare_insert or bool(re.search(r"insert\s+(?:overwrite|or\s+replace)", blob))
    calls = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            fn = node.func
            name = fn.attr if isinstance(fn, ast.Attribute) else (fn.id if isinstance(fn, ast.Name) else "")
            name = name.lower()
            if any(tok in name for tok in _WRITE_CALL_TOKENS):
                calls.add(name)
    write_sql = bool(re.search(r"\b(insert|update|delete|merge|truncate|create\s+table|copy)\b", blob))
    write_evidence = sorted(calls)
    if write_sql:
        write_evidence.append("sql-write")
    return {
        "markers": sorted(set(markers)),
        "append_kw": append_kw,
        "has_delete": has_delete,
        "bare_insert": bare_insert,
        "has_insert": has_insert,
        "write_evidence": write_evidence,
    }


def _idem_outcome(info):
    markers = info["markers"]
    append_kw = info["append_kw"]
    bare_insert = info["bare_insert"]
    if markers and "upsert ON CONFLICT" in markers:
        if append_kw:
            return "warn", "append write alongside %s" % ", ".join(markers)
        return "pass", "upsert write: " + ", ".join(markers)
    if bare_insert and "TRUNCATE TABLE" in markers and not append_kw:
        return "pass", "truncate+insert rewrite: " + ", ".join(markers)
    if bare_insert:
        if not markers and not info["has_delete"]:
            if append_kw:
                return "fail", "bare INSERT INTO with append mode and no overwrite/replace/merge/upsert marker"
            return "fail", "bare INSERT INTO with no overwrite/replace/merge/upsert/delete marker"
        if markers:
            return "warn", "bare INSERT INTO alongside %s: verify every write is idempotent" % ", ".join(markers)
    if append_kw:
        if markers:
            return "warn", "append write alongside %s" % ", ".join(markers)
        return "fail", "append write mode/statement with no idempotent overwrite/replace/truncate marker"
    if markers:
        return "pass", "idempotent write idiom: " + ", ".join(markers)
    if info["has_delete"] and info["has_insert"]:
        return "pass", "delete+insert rewrite for the same partition"
    if info["write_evidence"]:
        return "warn", "write evidence (%s) with no explicit idempotency idiom" % ", ".join(info["write_evidence"])
    return "skip", "no write/load evidence"


def _check_idempotency(records):
    if not records:
        return _result("idempotency", "skip", "no Python files to analyse")
    fails = list(_analysis_errors(records))
    passes = []
    warns = []
    skips = []
    for rec in records:
        if not rec["ok"]:
            continue
        try:
            info = _scan_writes(rec["tree"])
        except Exception as exc:
            fails.append("%s: write scan failed: %s" % (rec["rel"], exc))
            continue
        status, detail = _idem_outcome(info)
        item = "%s: %s" % (rec["rel"], detail)
        if status == "fail":
            fails.append(item)
        elif status == "warn":
            warns.append(item)
        elif status == "pass":
            passes.append(item)
        else:
            skips.append(item)
    parsed = len(passes) + len(warns) + len(skips) + len(fails)
    if parsed == 0:
        return _result("idempotency", "skip", "no parsable Python files among %d path(s)" % len(records))
    if fails:
        return _result("idempotency", "fail", "%d non-idempotent write risk(s): %s" % (len(fails), "; ".join(fails[:4])))
    if warns:
        extra = "; %d idempotent, %d skipped" % (len(passes), len(skips)) if passes or skips else ""
        return _result("idempotency", "warn", "%d unclassified write(s): %s%s" % (len(warns), "; ".join(warns[:4]), extra))
    if passes:
        extra = "; %d file(s) skipped (%s)" % (len(skips), "no write/load evidence") if skips else ""
        return _result("idempotency", "pass", "%d file(s) with idempotent write evidence: %s%s" % (
            len(passes), "; ".join(passes[:4]), extra))
    return _result("idempotency", "skip", "no write/load evidence in %d file(s)" % len(skips))


def _check_backfill(records):
    if not records:
        return _result("backfill", "skip", "no Python files to analyse")
    dags = _all_dags(records)
    passes = []
    warns = list("analysis error: " + e for e in _analysis_errors(records))
    neutrals = 0
    for dag in dags:
        label = _dag_label(dag)
        kind = dag["schedule_kind"]
        catchup = dag["catchup"]
        end = dag["end"]
        if kind in ("none", "unset"):
            if catchup is True:
                warns.append("%s: catchup=True with no schedule (manual DAG only)" % label)
            else:
                neutrals += 1
            continue
        if catchup is False:
            passes.append("%s: catchup=False" % label)
        elif catchup is True:
            if end is not None and end.kind == "static":
                passes.append("%s: catchup=True bounded by static end_date" % label)
            elif end is not None and end.kind == "dynamic":
                warns.append("%s: catchup=True with dynamic end_date; backfill bound not statically provable" % label)
            else:
                warns.append("%s: catchup=True with no end_date; unbounded backfill window from start_date" % label)
        elif not dag["catchup_explicit"]:
            warns.append("%s: catchup not set explicitly (Airflow default decides)" % label)
        else:
            warns.append("%s: catchup is not a static bool; backfill behaviour not verifiable" % label)
    date_files = 0
    for rec in records:
        if not rec["ok"]:
            continue
        if _TMPL_RE.search(rec["source"]):
            passes.append("%s: run-date templating present" % rec["rel"])
            continue
        strings = [
            node.value
            for node in ast.walk(rec["tree"])
            if isinstance(node, ast.Constant) and isinstance(node.value, str)
        ]
        literals = sorted(set(_DATE_LIT_RE.findall("\n".join(strings))))
        if literals:
            date_files += 1
            warns.append("%s: hard-coded date literal(s) %s without run-date templating" % (
                rec["rel"], ", ".join(literals[:3])))
    parsed_files = len([r for r in records if r["ok"]])
    if warns:
        extra = "; %d explicit backfill-safe signal(s)" % len(passes) if passes else ""
        return _result("backfill", "warn", "%d backfill risk(s): %s%s" % (len(warns), "; ".join(warns[:4]), extra))
    if passes:
        return _result("backfill", "pass", "%d backfill-safe signal(s): %s" % (len(passes), "; ".join(passes[:4])))
    if dags:
        return _result(
            "backfill",
            "pass",
            "%d manual-schedule DAG(s), no backfill window configured; no hard-coded date literals in %d file(s)" % (
                neutrals, parsed_files),
        )
    return _result(
        "backfill",
        "skip",
        "no DAG definitions and no date evidence (templating or literals) in %d parsed file(s)" % parsed_files,
    )


def _check_dagbag(config):
    cfg = config.get("dagbag")
    disabled = _result("dagbag", "skip", "DagBag validation not enabled (set airflow.dagbag.enabled=true to opt in)")
    if cfg is None or cfg is False:
        return disabled
    if cfg is True:
        opts = {"enabled": True}
    elif isinstance(cfg, dict):
        enabled = cfg.get("enabled", False)
        if not isinstance(enabled, bool):
            return _result("dagbag", "fail", "invalid airflow.dagbag.enabled: expected bool, got %r" % (enabled,))
        if not enabled:
            return disabled
        opts = cfg
    else:
        return _result("dagbag", "fail", "invalid airflow.dagbag config: expected bool or object, got %s" % type(cfg).__name__)
    timeout = opts.get("timeout_seconds", DEFAULT_DAGBAG_TIMEOUT)
    if isinstance(timeout, bool) or not isinstance(timeout, int) or timeout <= 0:
        return _result("dagbag", "fail", "invalid airflow.dagbag.timeout_seconds: expected positive int, got %r" % (timeout,))
    raw_python = opts.get("python")
    if raw_python in (None, ""):
        py = DEFAULT_DAGBAG_PYTHON
    elif isinstance(raw_python, str):
        py = raw_python
    else:
        return _result("dagbag", "fail", "invalid airflow.dagbag.python: expected string path, got %s" % type(raw_python).__name__)
    if not os.path.isfile(py):
        return _result("dagbag", "fail", "trusted interpreter not found: %s" % py)
    if not os.access(py, os.X_OK):
        return _result("dagbag", "fail", "trusted interpreter is not executable: %s" % py)
    try:
        trusted_real = os.path.realpath(DEFAULT_DAGBAG_PYTHON)
        candidate_real = os.path.realpath(py)
    except OSError as exc:
        return _result("dagbag", "fail", "cannot resolve interpreter path: %s" % exc)
    if candidate_real != trusted_real or os.path.abspath(py) != os.path.abspath(DEFAULT_DAGBAG_PYTHON):
        return _result(
            "dagbag",
            "fail",
            "untrusted interpreter %s: only %s is trusted for DagBag validation" % (py, DEFAULT_DAGBAG_PYTHON),
        )
    with tempfile.TemporaryDirectory(prefix="sv-task-airflow-dagbag-") as tmp:
        home = os.path.join(tmp, "airflow_home")
        dags_dir = os.path.join(tmp, "dags")
        broken_dir = os.path.join(tmp, "broken")
        for folder in (home, dags_dir, broken_dir):
            os.makedirs(folder)
        with open(os.path.join(dags_dir, "sv_harness_dummy.py"), "w", encoding="utf-8") as handle:
            handle.write(_DUMMY_DAG_SOURCE)
        with open(os.path.join(broken_dir, "sv_harness_broken.py"), "w", encoding="utf-8") as handle:
            handle.write(_BROKEN_DAG_SOURCE)
        probe = os.path.join(tmp, "sv_dagbag_probe.py")
        with open(probe, "w", encoding="utf-8") as handle:
            handle.write(_PROBE_SOURCE)
        env = dict((k, v) for k, v in os.environ.items() if not k.upper().startswith("AIRFLOW_"))
        env.update(
            {
                "AIRFLOW_HOME": home,
                "AIRFLOW__CORE__DAGS_FOLDER": dags_dir,
                "AIRFLOW__CORE__LOAD_EXAMPLES": "False",
                "AIRFLOW__CORE__UNIT_TEST_MODE": "True",
                "PYTHONDONTWRITEBYTECODE": "1",
                "PYTHONNOUSERSITE": "1",
                "HOME": home,
            }
        )
        try:
            proc = subprocess.run(
                [py, probe, dags_dir, broken_dir],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                universal_newlines=True,
                timeout=timeout,
                cwd=tmp,
                env=env,
            )
        except subprocess.TimeoutExpired:
            return _result("dagbag", "fail", "DagBag validation timed out after %d second(s)" % timeout)
        except OSError as exc:
            return _result("dagbag", "fail", "cannot start trusted interpreter: %s" % exc)
    marker = "SV_AIRFLOW_DAGBAG_JSON="
    data = None
    for line in (proc.stdout or "").splitlines():
        if line.startswith(marker):
            try:
                data = json.loads(line[len(marker):])
            except ValueError as exc:
                return _result("dagbag", "fail", "DagBag probe returned invalid JSON: %s" % exc)
    if data is None:
        tail = " ".join(((proc.stderr or "") + " " + (proc.stdout or "")).split())[-300:]
        return _result("dagbag", "fail", "DagBag probe produced no result (exit %s): %s" % (proc.returncode, tail))
    if proc.returncode != 0:
        tail = " ".join((proc.stderr or "").split())[-300:]
        return _result("dagbag", "fail", "DagBag probe exited %s: %s" % (proc.returncode, tail))
    problems = []
    if data.get("dummy_probe_error"):
        problems.append("dummy DAG load raised %s" % data["dummy_probe_error"])
    if data.get("dummy_errors"):
        problems.append("dummy DAG import errors: %s" % "; ".join(data["dummy_errors"][:3]))
    if data.get("dummy_dags") != [_DUMMY_DAG_ID]:
        problems.append("dummy DAG ids %r, expected [%r]" % (data.get("dummy_dags"), _DUMMY_DAG_ID))
    if data.get("dummy_task_ids") != ["noop"]:
        problems.append("dummy task ids %r, expected ['noop']" % (data.get("dummy_task_ids"),))
    if data.get("dummy_catchup") is not False:
        problems.append("dummy catchup %r, expected False" % (data.get("dummy_catchup"),))
    if data.get("broken_probe_error"):
        problems.append("broken control load raised %s" % data["broken_probe_error"])
    if data.get("broken_dags"):
        problems.append("broken control produced DAG(s) %r, expected none" % (data.get("broken_dags"),))
    if len(data.get("broken_errors") or []) < 1:
        problems.append("broken control produced no import error; DagBag validation is not trustworthy")
    if problems:
        return _result("dagbag", "fail", "DagBag control failed: " + "; ".join(problems[:5]))
    return _result(
        "dagbag",
        "pass",
        "airflow %s DagBag loaded dummy %s (1 task, schedule %s, catchup=False, 0 import errors); "
        "broken dummy control reported %d import error(s); temp AIRFLOW_HOME isolated, no project code parsed"
        % (
            data.get("airflow_version", "unknown"),
            _DUMMY_DAG_ID,
            data.get("dummy_schedule") or "?",
            len(data.get("broken_errors") or []),
        ),
    )


def _guard(name, fn, *args):
    try:
        return fn(*args)
    except Exception as exc:
        return _result(name, "fail", "check crashed: %s: %s" % (type(exc).__name__, exc))


def _all_skipped(reason):
    return [_result(name, "skip", reason) for name in CHECK_ORDER]


def run(root, paths, config):
    prefix = []
    if config is None:
        cfg = {}
    elif isinstance(config, dict):
        cfg = config
    else:
        cfg = {}
        prefix.append(_result("config", "fail", "config must be a dict (the airflow subsection), got %s" % type(config).__name__))
    try:
        root_p = pathlib.Path(root)
    except TypeError:
        return prefix + [_result("paths", "fail", "root is not a path: %r" % (root,))] + [
            _result(name, "skip", "root is not a path") for name in CHECK_ORDER[1:]
        ]
    try:
        root_ok = root_p.exists() and root_p.is_dir()
    except OSError:
        root_ok = False
    if not root_ok:
        reason = "root is not a directory: %s" % (root,)
        return prefix + [_result("paths", "fail", reason)] + [
            _result(name, "skip", reason) for name in CHECK_ORDER[1:]
        ]
    files, path_result = _collect_files(root_p, paths)
    records = _analyze_files(root_p.resolve(), files) if files else []
    results = prefix + [path_result]
    results.append(_guard("syntax", _check_syntax, records))
    results.append(_guard("start_date", _check_start_date, records))
    results.append(_guard("dag_cycle", _check_cycle, records))
    results.append(_guard("task_ids", _check_task_ids, records))
    results.append(_guard("interval_risk", _check_interval, records, cfg))
    results.append(_guard("idempotency", _check_idempotency, records))
    results.append(_guard("backfill", _check_backfill, records))
    results.append(_guard("dagbag", _check_dagbag, cfg))
    return results
