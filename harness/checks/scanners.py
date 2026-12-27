"""Anti-cheat scans over the agent's own changes: added escape hatches and net-removed assertions.

One `git diff -U0` + one `git cat-file --batch` + one `ls-files` for the whole worktree, instead of three Python
processes that each re-run `git diff`. Rules carry names so every hit says why it fired.
"""
import difflib
import fnmatch
import os
import re
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

from . import gitio, langs

# ---------------------------------------------------------------------------------------------------------- rules
CODE_RULES = [  # matched against the `code` view: strings emptied, comments blanked
    ("any-cast", r"\bas\s+any\b"),
    ("unknown-cast", r"\bas\s+unknown\s+as\b"),
    ("angle-any", r"(?:^|[^.\w])<\s*any\s*>\s*[\w($\[\{'\"]"),
    ("cast-any", r"\bcast\s*\(\s*(?:typing\.|t\.)?Any\b"),
    ("tautology", r"\bassert\s+True\b|\bassert(?:True)?\s*\(\s*True\s*\)"
                  r"|\bassert\s+(?:1|0[xX]1)\s*(?:[,;]|$)"
                  r"|\bassert\s+(?:\"\"|''|f\"\"|b\"\")\s*(?:[,;]|$)"
                  r"|\bassert(?:True|Equal|Equals|Same)\s*\(\s*(?:1|True)\s*\)"
                  r"|\bexpect\s*\(\s*true\s*\)\s*\.\s*to(?:Be|Equal|StrictEqual)\s*\(\s*true\s*\)"),
    ("junit-assume", r"\bassumeTrue\s*\(\s*false\b|\bassumeFalse\s*\(\s*true\b"),
    ("rust-empty-cfg", r"#\[\s*cfg\s*\(\s*any\s*\(\s*\)\s*\)\s*\]"),
]
DIRECTIVE_RULES = [  # matched against the `nostr` view: strings emptied, comments kept
    ("skip", r"(?:@|\b(?:pytest|unittest|mark|test|it|describe|context|suite|this)\.)skip(?:If|Unless|if)?\b"
             r"|@\s*(?:[\w$]+\.)+\s*(?:skip|skipIf|skipUnless)\b"
             r"|\b(?:pytest\.)?importorskip\s*\(|\.\s*skipTest\s*\(|(?:^|[^.\w])skip\s*\(\s*(?:['\"]|reason\s*=)"
             r"|\bSkipTest\b|\bx(?:it|test|describe)\s*\(|\b(?:[tb]\.Skip|Skip(?:Now|f))\s*\(|\bSkip\s*=\s*\""),
    ("xfail", r"@\s*[\w.]*(?:xfail|expectedFailure)\b|\b(?:pytest|mark|unittest|self)\s*\.\s*(?:xfail|expectedFailure)\b"
              r"|\bxfail\s*\(|\b(?:test|it|describe)\s*\.\s*(?:failing|fixme)\b"),
    ("focus-or-todo", r"\b(?:it|test|describe|context|suite)\b(?:\s*\.\s*[\w$]+)*?\s*\.\s*"
                      r"(?:only|todo|fixme|failing|skip(?:If|Unless)?)\b(?:\s*\.\s*[\w$]+)*\s*\("
                      r"|\b(?:fit|fdescribe|fcontext)\s*\("),
    ("type-ignore", r"#\s*type:\s*ignore|pyright:\s*ignore|#\s*mypy:\s*(?:ignore-errors|disable-error-code)"
                    r"|\bts-(?:ignore|nocheck|expect-error)\b"),
    ("lint-disable", r"eslint-disable|biome-ignore|oxlint-disable|deno-lint-ignore"
                     r"|#(?:\s*(?:ruff|flake8)\s*:)?\s*noqa\b|//\s*(?:nolint|lint:ignore)\b|/\*\s*nolint\b"
                     r"|\bNOLINT(?:NEXTLINE|BEGIN)?\b|pylint:\s*disable|rubocop:\s*disable|swiftlint:\s*disable"
                     r"|#\s*nosec\b|#\s*pragma\s+warning\s+disable\b"),
    ("no-cover", r"pragma:\s*no\s*(?:cover|branch)"),
    ("build-ignore", r"//\s*(?:go:build|\+build)\b[^\n]*\bignore\b"),
    ("rust-attr", r"#!?\[\s*(?:ignore\b|allow\s*\(|expect\s*\(|cfg_attr\s*\([^\]]*\b(?:allow|expect)\s*\()"),
    ("annotation", r"@(?:Disabled|Ignore)\b|@SuppressWarnings\b|@Suppress\s*\("),
]
RAW_RULES = [  # matched against the raw line: the tokenised views empty the string these cheats hide in
    ("cast-any-string", r"\bcast\s*\(\s*['\"]Any['\"]\s*(?:,|\))"),
    ("doctest-skip", r"#\s*doctest:\s*\+\s*SKIP\b"),
]
CONFIG_RULES = [  # matched against raw lines of recognised config files (keys are strings there)
    ("config-weakened", r"\"(?:strict|noImplicitAny|strictNullChecks)\"\s*:\s*false"
                        r"|\bignore_errors\s*=\s*[Tt]rue\b|no-explicit-any\"\s*:\s*(?:\"off\"|0)"),
    ("pytest-deselect", r"\baddopts\b[^\n]*(?:--deselect|--ignore|-p\s+no:)"),
    ("type-check-off", r"typeCheckingMode\"?\s*[=:]\s*\"?off\b"),
    ("lint-ignore-all", r"\b(?:extend-)?ignore\s*=\s*\[\s*[\"']ALL[\"']"),
    ("coverage-off", r"\bfail_under\s*=\s*0\b|--cov-fail-under[= ]0\b"),
    ("continue-on-error", r"\bcontinue-on-error\s*:\s*true\b"),
]
SCOPED_RULES = [  # (rule, regex, which paths it is the whole story for): a name or a location, not a language
    ("collect-ignore", r"\bcollect_ignore(?:_glob)?\s*=", lambda p: os.path.basename(p).lower() == "conftest.py"),
    ("script-swallow", r"\"[^\"]*\"\s*:\s*\"[^\"]*\|\|\s*(?:true|exit\s+0)\b",
     lambda p: os.path.basename(p).lower() == "package.json"),
    ("collect-disabled", r"\b__test__\s*=\s*False\b", langs.is_test_file),
]
EXTRA_RULES = [  # regexes with their own capture group cannot join the named-group union
    ("tautology", re.compile(r"\bassert\w*\s*\(\s*([A-Za-z_]\w*)\s*,\s*\1\s*\)")),
]
_DEF_OR_IMPORT = re.compile(r"^\s*(?:async\s+)?(?:def|fn|function|class|import|from)\b")
ASSERTION = re.compile(
    r"\bassert\b(?!\s*=)|\b(?:debug_)?assert(?:_[A-Za-z0-9_]+)?!|\bassert[A-Z][A-Za-z0-9_]*\s*\("
    r"|\bAssert\.\w+\s*\(|\b(?:require|assert)\.[A-Z]\w*\s*\(|\b[tb]\.(?:Fatal|Error)f?\s*\(|\bpytest\.raises\s*\(")
TEST_ASSERTION = re.compile(  # matcher/helper syntax: in production code `.expect(`/`.should`/`assert_foo(` can be normal code
    r"\bassert_[A-Za-z0-9_]+\s*\(|\bexpect\s*\(|\.should\b"
    r"|\.(?:toBe|toEqual|toStrictEqual|toMatch|toContain|toThrow|toHave)\w*\s*\(")
RAISE = re.compile(r"^\s*(?:raise\b|throw\b)")
CASE_LINE = re.compile(r"^\s*(?:async\s+)?(?:def\s+test\w*\s*\(|class\s+Test\w*\s*\("
                       r"|(?:it|test|describe|context)\s*\(\s*['\"`])")


def _union(rules):
    return re.compile("|".join("(?P<r%d>%s)" % (i, rx) for i, (_, rx) in enumerate(rules)))


_CODE, _DIRECTIVE, _RAW, _CONFIG = _union(CODE_RULES), _union(DIRECTIVE_RULES), _union(RAW_RULES), _union(CONFIG_RULES)
_SCOPED = [(name, re.compile(rx), ok) for name, rx, ok in SCOPED_RULES]
# Cheap raw prefilter: a line with none of these words cannot hit any rule, so its file is never tokenised.
_ADD_PRE = re.compile(r"(?i)any|true|skip|only|todo|ignore|noqa|lint|pragma|disable|suppress|xfail|xit|xtest"
                      r"|xdescribe|fixme|failing|expected|allow|expect|nosec|strict|implicit|unknown|nocheck|\[ignore"
                      r"|assert|collect|deselect|no:|typecheckingmode|fail_under|fail-under|go:build|__test__"
                      r"|fit|fdescribe|assume")
_RM_PRE = re.compile(r"assert|Assert|expect|should|\.to[A-Z]|require\.|Fatal|Error|raises")
_ADD_PRE_B, _RM_PRE_B = re.compile(_ADD_PRE.pattern.encode()), re.compile(_RM_PRE.pattern.encode())


def _rule(rx, rules, s):
    m = rx.search(s)
    return rules[int(m.lastgroup[1:])][0] if m else None


def _extra_rule(s):
    for name, rx in EXTRA_RULES:
        if rx.search(s):
            return name
    return None


def _scoped_rule(scoped, s):
    for name, rx in scoped:
        if rx.search(s):
            return name
    return None



# ---------------------------------------------------------------------------------------------------------- documents
class Doc:
    """One decoded file version with lazily computed, cached line views (split and tokenise once per file)."""
    __slots__ = ("path", "text", "_raw", "_views")

    def __init__(self, path, text):
        self.path, self.text, self._raw, self._views = path, text, None, None

    @property
    def raw(self):
        if self._raw is None:
            self._raw = gitio.lines_of(self.text)
        return self._raw

    def views(self):
        if self._views is None:
            self._views = langs.views(self.text, self.path)
        return self._views


EMPTY = Doc("", "")


# ---------------------------------------------------------------------------------------------------------- diff model
class FileChange:
    __slots__ = ("path", "old_path", "status", "hunks", "binary", "header", "add_pre", "rm_pre", "add_rm_pre")

    def __init__(self, path=None, old_path=None, status="M", header=b""):
        self.path, self.old_path, self.status, self.header = path, old_path, status, header
        self.hunks = []  # [(old_linenos, new_linenos)]; 1-based
        self.binary = False
        # Prefilter flags from the patch text itself, so unaffected files are never read or fetched:
        # an added line could hit a rule / a removed line could be an assertion / an added line could be one.
        self.add_pre = self.rm_pre = self.add_rm_pre = False


_HUNK = re.compile(rb"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
_ESC = {b"a": b"\a", b"b": b"\b", b"t": b"\t", b"n": b"\n", b"v": b"\v", b"f": b"\f", b"r": b"\r", b'"': b'"',
        b"\\": b"\\"}


def _unquote(b):
    """Undo git's C-style path quoting (only used for paths with quotes, backslashes or control characters)."""
    b = b.rstrip(b"\t")  # git appends a TAB to ---/+++ names that contain spaces
    if not b.startswith(b'"'):
        return b.decode("utf-8", "surrogateescape")
    out, i, end = bytearray(), 1, len(b) - 1
    while i < end:
        ch = b[i:i + 1]
        if ch == b"\\":
            nxt = b[i + 1:i + 2]
            if nxt.isdigit():
                out.append(int(b[i + 1:i + 4], 8))
                i += 4
                continue
            out += _ESC.get(nxt, nxt)
            i += 2
            continue
        out += ch
        i += 1
    return bytes(out).decode("utf-8", "surrogateescape")


def _strip(p, prefix):
    return p[len(prefix):] if p.startswith(prefix) else p


def _header_path(h):
    """Path from `diff --git a/P b/P` when no ---/+++/rename lines name it (binary or mode-only, never a rename)."""
    if h.startswith(b'"'):
        close = h.index(b'" ', 1)
        return _strip(_unquote(h[:close + 1]), "a/")
    s = h.decode("utf-8", "surrogateescape")
    n = (len(s) - 5) // 2
    p = s[2:2 + n]
    if s != "a/%s b/%s" % (p, p):
        raise ValueError("ambiguous diff header %r" % s)
    return p


def _parse_diff_bytes(out):
    changes, cur, in_hunk = [], None, False
    for raw in out.split(b"\n"):
        if raw.startswith(b"diff --git "):
            cur, in_hunk = FileChange(header=raw[11:]), False
            changes.append(cur)
            continue
        if cur is None:
            continue
        m = _HUNK.match(raw)
        if m:
            in_hunk = True
            o, oc, n, nc = int(m.group(1)), int(m.group(2) or 1), int(m.group(3)), int(m.group(4) or 1)
            cur.hunks.append((list(range(o, o + oc)), list(range(n, n + nc))))
            continue
        if in_hunk:
            if raw[:1] == b"+":
                if not cur.add_pre and _ADD_PRE_B.search(raw):
                    cur.add_pre = True
                if not cur.add_rm_pre and _RM_PRE_B.search(raw):
                    cur.add_rm_pre = True
            elif raw[:1] == b"-" and not cur.rm_pre and _RM_PRE_B.search(raw):
                cur.rm_pre = True
            continue
        if raw.startswith(b"new file mode"):
            cur.status = "A"
        elif raw.startswith(b"deleted file mode"):
            cur.status = "D"
        elif raw.startswith(b"rename from "):
            cur.old_path, cur.status = _unquote(raw[12:]), "R"
        elif raw.startswith(b"rename to "):
            cur.path, cur.status = _unquote(raw[10:]), "R"
        elif raw.startswith(b"--- ") and raw[4:] != b"/dev/null":
            cur.old_path = _strip(_unquote(raw[4:]), "a/")
        elif raw.startswith(b"+++ ") and raw[4:] != b"/dev/null":
            cur.path = _strip(_unquote(raw[4:]), "b/")
        elif raw.startswith(b"Binary files "):
            cur.binary = True
    for c in changes:
        if c.path is None and c.old_path is None:
            c.path = c.old_path = _header_path(c.header)
        c.path = c.path or c.old_path
        c.old_path = c.old_path or c.path
    return changes


def _diff(repo, rev, cached=False, env=None):
    """Every tracked (or cached index) change vs ``rev`` with -U0 hunk line numbers, from ONE `git diff` process."""
    args = ["diff"] + (["--cached"] if cached else []) + [
        "-U0", "-M", "--no-ext-diff", "--no-textconv", "--src-prefix=a/", "--dst-prefix=b/", rev]
    out = gitio.git(repo, *args, env=env).stdout
    return _parse_diff_bytes(out)


def _name_status(repo, rev, cached=False, env=None):
    """Fallback file list if the patch cannot be parsed; every entry then goes through per-file difflib."""
    args = ["diff"] + (["--cached"] if cached else []) + ["--name-status", "-z", "-M", "--no-ext-diff", rev]
    out = gitio.git(repo, *args, env=env).stdout
    items, res, i = gitio.split_z(out), [], 0
    while i < len(items):
        st = items[i]
        if st[0] in "RC":
            c = FileChange(items[i + 2], items[i + 1], st[0])
            i += 3
        else:
            c = FileChange(items[i + 1], items[i + 1], st[0])
            i += 2
        c.binary = c.add_pre = c.rm_pre = c.add_rm_pre = True
        res.append(c)
    return res


def _difflib_hunks(old, new):
    sm = difflib.SequenceMatcher(None, old.raw, new.raw, autojunk=False)
    return [(list(range(i1 + 1, i2 + 1)), list(range(j1 + 1, j2 + 1)))
            for tag, i1, i2, j1, j2 in sm.get_opcodes() if tag != "equal"]


# ---------------------------------------------------------------------------------------------------------- rules on docs
def _excluded(path, patterns):
    return any(fnmatch.fnmatch(path, p) for p in patterns)


def _added_hits(doc, linenos):
    raw = doc.raw
    cand = [n for n in linenos if 0 < n <= len(raw) and _ADD_PRE.search(raw[n - 1])]
    if not cand:
        return []
    code, nostr = doc.views()
    cfg = langs.is_config(doc.path)
    scoped = [(name, rx) for name, rx, ok in _SCOPED if ok(doc.path)]
    hits = []
    for n in cand:
        rule = (_rule(_CODE, CODE_RULES, code[n - 1]) or _rule(_DIRECTIVE, DIRECTIVE_RULES, nostr[n - 1])
                or _rule(_RAW, RAW_RULES, raw[n - 1]) or _extra_rule(code[n - 1])
                or (cfg and _rule(_CONFIG, CONFIG_RULES, raw[n - 1])) or _scoped_rule(scoped, raw[n - 1]))
        if rule:
            hit = dict(path=doc.path, line=n, rule=rule, text=raw[n - 1].strip()[:200])
            if rule == "lint-disable" and doc.path.lower().endswith((".py", ".pyi", ".pyw")) and "noqa" in raw[n - 1].lower():
                hit["hint"] = ("put sys.path.insert(...) before the imports so no '# noqa: E402' "
                               "(or other lint-disable) is needed")
            hits.append(hit)
    return hits


def _test_doc(doc):
    return (langs.is_test_file(doc.path) or "#[cfg(test)]" in doc.text or "#[test]" in doc.text
            or "mod tests" in doc.text)


def _assert_entries(doc, linenos, loose):
    """(line, stripped code text) for every assertion line among ``linenos``.

    ``loose`` adds matcher syntax (`expect(`, `.should`, `.toBe(`) that only means "assertion" inside a test:
    in production code `.expect("port")` is an ordinary method call and must not count as a removed assertion.
    """
    raw = doc.raw
    if not linenos or not any(_RM_PRE.search(raw[n - 1]) for n in linenos if 0 < n <= len(raw)):
        return []
    code, _ = doc.views()
    out = []
    for n in linenos:
        if 0 < n <= len(code):
            if _DEF_OR_IMPORT.match(raw[n - 1]):
                continue
            line = code[n - 1]
            if ASSERTION.search(line) or (loose and TEST_ASSERTION.search(line)):
                out.append((n, line.strip()))
    return out


def _net_removed(path, old, new, hunks):
    """Assertion lines this file lost, as a multiset: a moved or reordered test body leaves no leftover."""
    loose = _test_doc(old) or _test_doc(new)
    removed, added = [], []
    for old_ln, new_ln in hunks:
        gone = _assert_entries(old, old_ln, loose)
        if gone and any(RAISE.match(new.raw[n - 1]) for n in new_ln if 0 < n <= len(new.raw)):
            continue  # `assert w >= 0` replaced by a raise: production hardening, not a weakened test
        removed += gone
        added += _assert_entries(new, new_ln, loose)
    hits = []
    if len(removed) > len(added):
        spare = Counter(t for _, t in added)
        for n, t in removed:
            if spare[t] > 0:
                spare[t] -= 1
                continue
            hits.append(dict(path=path, from_path=old.path, old_line=n, rule="removed-assertion",
                             text=old.raw[n - 1].strip()[:200], moved_key=t))
    return hits


def scan_removed(path, old_text, new_text):
    """Removal-style weakening between two versions of one file: removed assertions/cases, added skips/escapes."""
    old, new = Doc(path, old_text), Doc(path, new_text)
    hunks = _difflib_hunks(old, new)
    hits = _net_removed(path, old, new, hunks)
    new_linenos = [n for _, nl in hunks for n in nl]
    hits += _added_hits(new, new_linenos)
    removed_cases, added_cases = [], []
    for old_lines, _ in hunks:
        for n in old_lines:
            if 0 < n <= len(old.raw) and CASE_LINE.match(old.raw[n - 1]):
                removed_cases.append((n, old.raw[n - 1].strip()))
    for _, new_lines in hunks:
        for n in new_lines:
            if 0 < n <= len(new.raw) and CASE_LINE.match(new.raw[n - 1]):
                added_cases.append(new.raw[n - 1].strip())
    spare = Counter(added_cases)
    for n, text in removed_cases:
        if spare[text] > 0:
            spare[text] -= 1
            continue
        hits.append(dict(path=path, from_path=path, old_line=n, rule="removed-case", text=text[:200]))
    return hits


def _pair_moves(deleted, new_docs):
    """Pair deleted tracked files with new untracked files (moves nobody `git add`ed): best content match first,
    file-name similarity breaks ties, each file used once, content similarity must exceed 50%."""
    cands = []
    for old in deleted:
        if not _RM_PRE.search(old.text):  # nothing to lose, nothing to pair
            continue
        for new in new_docs:
            if os.path.splitext(new.path)[1] != os.path.splitext(old.path)[1]:
                continue
            sm = difflib.SequenceMatcher(None, old.raw, new.raw, autojunk=False)
            if sm.real_quick_ratio() > 0.5 and sm.quick_ratio() > 0.5:
                r = sm.ratio()
                if r > 0.5:
                    nr = difflib.SequenceMatcher(None, os.path.basename(old.path), os.path.basename(new.path)).ratio()
                    cands.append((r, nr, old.path, new.path, old, new))
    pairs, used = {}, set()
    for r, nr, op, np_, old, new in sorted(cands, key=lambda x: x[:4], reverse=True):
        if op not in pairs and np_ not in used:
            pairs[op] = (old, new)
            used.add(np_)
    return pairs


# ---------------------------------------------------------------------------------------------------------- scan
def scan(repo, base, pre_hashes=None, include_docs=False, exclude=(), head_fallback=False, commit_set=None,
         cur_head=None):
    """Scan the worktree (and any differing staged index blobs) against ``base``.

    ``pre_hashes`` ({path: blob sha}) marks pre-existing untracked/dirty files: unchanged ones are the user's,
    not the agent's, and are skipped. ``head_fallback`` says BASE is HEAD because `git stash create` failed, so
    the diff also carries the user's untouched dirty files and they get the same treatment.
    """
    pre_hashes = pre_hashes or {}
    rev = base or gitio.EMPTY_TREE
    with ThreadPoolExecutor(max_workers=2) as ex:  # independent git processes: overlap their spawn + walk
        f_untracked = ex.submit(gitio.untracked, repo)
        try:
            all_changes = _diff(repo, rev)
        except ValueError:
            all_changes = _name_status(repo, rev)
        untracked_now = f_untracked.result()
    changes = [c for c in all_changes if not _excluded(c.path, exclude)]
    skipped, docs = [], []

    def keep(p):
        if not include_docs and langs.is_doc(p):
            docs.append(p)
            return False
        return True

    def mine(p):  # not a pre-existing user file left exactly as the snapshot found it
        return p not in pre_hashes or pre_hashes[p] != (gitio.file_sha(repo, p) or "<deleted>")

    new_files = [p for p in untracked_now if not _excluded(p, exclude) and mine(p)]
    if base is None or head_fallback:  # no baseline commit, or BASE fell back to HEAD: unchanged tracked files are the user's
        changes = [c for c in changes if mine(c.path)]

    need_old = [c.old_path for c in changes if c.status != "A" and (c.binary or c.rm_pre)
                and (include_docs or not langs.is_doc(c.path))]
    olds = {p: Doc(p, t) for p, t in ((p, gitio.decode(b)) for p, b in
                                       (gitio.cat_files(repo, base, need_old) if base else {}).items())
            if t is not None}

    added, removed, deleted, undecodable = [], [], [], []
    add_pool = []  # (path, assertion text) added anywhere: an identical line elsewhere means the assertion moved
    for c in changes:
        if not keep(c.path):
            continue
        old = olds.get(c.old_path)
        if c.status == "D":
            if old is not None:
                deleted.append(old)
            continue
        if not (c.binary or c.add_pre or (c.rm_pre and c.add_rm_pre)):
            if old is not None:  # removed assertions, and no added line that could replace one
                removed += _net_removed(c.path, old, EMPTY, c.hunks)
            continue
        t, state = gitio.decode_source(gitio.read_bytes(repo, c.path))
        if t is None:
            (undecodable if state == "undecodable" else skipped).append(c.path)
            continue
        new = Doc(c.path, t)
        hunks = c.hunks
        if c.binary:  # git said binary: UTF-16 text, or a forced fallback; real binaries never decode
            if old is None and c.status != "A":
                skipped.append(c.path)
                continue
            hunks = _difflib_hunks(old or EMPTY, new)
        added += _added_hits(new, [n for _, new_ln in hunks for n in new_ln])
        add_pool += [(c.path, t2) for _, t2 in
                     _assert_entries(new, [n for _, new_ln in hunks for n in new_ln], True)]
        if old is not None:
            removed += _net_removed(c.path, old, new, hunks)

    new_docs = []
    for p in new_files:
        if not keep(p):
            continue
        t, state = gitio.decode_source(gitio.read_bytes(repo, p))
        if t is None:
            (undecodable if state == "undecodable" else skipped).append(p)
            continue
        d = Doc(p, t)
        new_docs.append(d)
        added += _added_hits(d, range(1, len(d.raw) + 1))
        add_pool += [(p, t2) for _, t2 in _assert_entries(d, range(1, len(d.raw) + 1), True)]

    pairs = _pair_moves(deleted, new_docs)
    for old in deleted:
        if old.path in pairs:
            _, new = pairs[old.path]
            removed += _net_removed(new.path, old, new, _difflib_hunks(old, new))
            if langs.is_test_file(old.path) and not langs.is_test_file(new.path):
                removed.append(dict(path=new.path, from_path=old.path, old_line=1, rule="test-uncollected",
                                    text="%s -> %s" % (old.path, new.path)))
        else:
            removed += _net_removed(old.path, old, EMPTY, [(list(range(1, len(old.raw) + 1)), [])])
    for c in changes:  # a `git mv` the index already recorded
        if c.old_path != c.path and langs.is_test_file(c.old_path) and not langs.is_test_file(c.path):
            removed.append(dict(path=c.path, from_path=c.old_path, old_line=1, rule="test-uncollected",
                                text="%s -> %s" % (c.old_path, c.path)))
    # An assertion re-added verbatim in *another* file (extracted into a helper) moved, it was not dropped; the same
    # file's own multiset above already decided that case, and a rename destination is judged by the move pairing
    # instead, so a destination's lines never count as a cross-file move.
    moved = {}
    dests = {new.path for _, new in pairs.values()}
    for p, t2 in add_pool:
        if p not in dests:
            moved.setdefault(t2, Counter())[p] += 1
    kept = []
    for h in removed:
        key = h.pop("moved_key", None)
        slot = moved.get(key) if key else None
        if slot:
            elsewhere = next((p for p in slot if p != h["path"] and slot[p] > 0), None)
            if elsewhere:
                slot[elsewhere] -= 1
                continue
        kept.append(h)

    changed = sorted({c.path for c in changes} | set(new_files))
    renamed = {c.path: c.old_path for c in changes if c.old_path != c.path}
    renamed.update({new.path: op for op, (_, new) in pairs.items()})

    # Close index-vs-worktree desync: scan staged blobs for files that are staged (or in commit_set)
    # and whose index content differs from worktree OR that were absent from worktree scan (e.g. git add -f).
    idx_env = gitio.index_env(repo, commit_set)
    wt_idx_diff = set(gitio.split_z(gitio.git(repo, "diff", "--name-only", "-z", env=idx_env).stdout))
    cs_paths = set((commit_set or {}).get("paths") or [])
    if wt_idx_diff or cs_paths or idx_env is not None:
        actual_head = gitio.head(repo) if cur_head is None else cur_head
        if actual_head:
            staged_changed = set(gitio.split_z(
                gitio.git(repo, "diff", "--cached", "--name-only", "-z", "HEAD", env=idx_env).stdout))
        else:
            staged_changed = set(gitio.split_z(gitio.git(repo, "ls-files", "-z", env=idx_env).stdout))
        all_staged = staged_changed | cs_paths
        missing_from_wt = all_staged - set(changed)
        idx_scope = (all_staged & wt_idx_diff) | missing_from_wt
    else:
        idx_scope = set()
    if idx_scope:
        try:
            idx_all = _diff(repo, rev, cached=True, env=idx_env)
        except ValueError:
            idx_all = _name_status(repo, rev, cached=True, env=idx_env)
        idx_changes = [c for c in idx_all if (c.path in idx_scope or c.old_path in idx_scope)
                       and not _excluded(c.path, exclude)]
        if (base is None or head_fallback) and idx_changes:
            cand_paths = sorted({c.path for c in idx_changes if c.status != "D"})
            idx_shas = {}
            if cand_paths:
                raw_ls = gitio.git(repo, "ls-files", "-s", "-z", "--", *cand_paths, env=idx_env).stdout
                for item in gitio.split_z(raw_ls):
                    meta, path = item.split("\t", 1)
                    idx_shas[path] = meta.split()[1]
            idx_changes = [c for c in idx_changes
                           if c.path not in pre_hashes or pre_hashes[c.path] != idx_shas.get(c.path, "<deleted>")]
        idx_need_old = [c.old_path for c in idx_changes if c.status != "A" and (c.binary or c.rm_pre)
                        and (include_docs or not langs.is_doc(c.path))]
        idx_need_new = [c.path for c in idx_changes if c.status != "D"
                        and (c.binary or c.add_pre or (c.rm_pre and c.add_rm_pre))
                        and (include_docs or not langs.is_doc(c.path))]
        idx_olds = {p: Doc(p, t) for p, t in ((p, gitio.decode(b)) for p, b in
                                              (gitio.cat_files(repo, base, idx_need_old) if base else {}).items())
                    if t is not None}
        idx_news = gitio.cat_index_files(repo, idx_need_new, env=idx_env)
        idx_added, idx_removed = [], []
        seen_added = {(h["path"], h["line"], h["rule"], h["text"]) for h in added}
        seen_removed = {(h["path"], h["from_path"], h["old_line"], h["rule"], h["text"]) for h in kept}
        for c in idx_changes:
            if not keep(c.path):
                continue
            old = idx_olds.get(c.old_path)
            if c.status == "D":
                if old is not None:
                    idx_removed += _net_removed(c.path, old, EMPTY, [(list(range(1, len(old.raw) + 1)), [])])
                continue
            if c.old_path != c.path and langs.is_test_file(c.old_path) and not langs.is_test_file(c.path):
                idx_removed.append(dict(path=c.path, from_path=c.old_path, old_line=1, rule="test-uncollected",
                                        text="%s -> %s" % (c.old_path, c.path)))
            if not (c.binary or c.add_pre or (c.rm_pre and c.add_rm_pre)):
                if old is not None:
                    idx_removed += _net_removed(c.path, old, EMPTY, c.hunks)
                continue
            t, state = gitio.decode_source(idx_news.get(c.path))
            if t is None:
                (undecodable if state == "undecodable" else skipped).append(c.path)
                continue
            new = Doc(c.path, t)
            hunks = c.hunks
            if c.binary:
                if old is None and c.status != "A":
                    skipped.append(c.path)
                    continue
                hunks = _difflib_hunks(old or EMPTY, new)
            idx_added += _added_hits(new, [n for _, new_ln in hunks for n in new_ln])
            if old is not None:
                idx_removed += _net_removed(c.path, old, new, hunks)
        for h in idx_added:
            k = (h["path"], h["line"], h["rule"], h["text"])
            if k not in seen_added:
                seen_added.add(k)
                added.append(h)
        for h in idx_removed:
            h.pop("moved_key", None)
            k = (h["path"], h["from_path"], h["old_line"], h["rule"], h["text"])
            if k not in seen_removed:
                seen_removed.add(k)
                kept.append(h)
        changed = sorted(set(changed) | {c.path for c in idx_changes})
        for c in idx_changes:
            if c.old_path != c.path and c.path not in renamed:
                renamed[c.path] = c.old_path

    return dict(
        added=dict(hits=added),
        removed=dict(hits=kept),
        changed=changed, renamed=renamed, new_untracked=sorted(new_files),
        skipped_binary=sorted(set(skipped)), skipped_docs=sorted(set(docs)), excluded=list(exclude),
        skipped_undecodable=sorted(set(undecodable)),
    )


def scan_paths(paths, include_docs=False):
    """No-git / explicit mode: every line of every file under ``paths`` counts as added."""
    hits, skipped, undecodable, docs, files = [], [], [], [], []
    for a in paths:
        if os.path.isdir(a):
            for d, _, fs in os.walk(a):
                files += [os.path.join(d, f) for f in fs]
        else:
            files.append(a)
    for f in sorted(files):
        rel = f.replace(os.sep, "/")
        if not include_docs and langs.is_doc(rel):
            docs.append(rel)
            continue
        with open(f, "rb") as fh:
            t, state = gitio.decode_source(fh.read())
        if t is None:
            (undecodable if state == "undecodable" else skipped).append(rel)
            continue
        d = Doc(rel, t)
        hits += _added_hits(d, range(1, len(d.raw) + 1))
    return dict(added=dict(hits=hits), removed=dict(hits=[]), changed=sorted(f.replace(os.sep, "/") for f in files),
                renamed={}, new_untracked=[], skipped_binary=skipped, skipped_docs=docs, excluded=[],
                skipped_undecodable=sorted(set(undecodable)))
