"""Anti-cheat scans over the agent's own changes: added escape hatches and net-removed assertions.

One `git diff -U0` + one `git cat-file --batch` + one `ls-files` for the whole worktree, instead of three Python
processes that each re-run `git diff`. Rules carry names so every hit says why it fired.
"""
import difflib
import fnmatch
import os
import re
from concurrent.futures import ThreadPoolExecutor

from . import gitio, langs

# ---------------------------------------------------------------------------------------------------------- rules
CODE_RULES = [  # matched against the `code` view: strings emptied, comments blanked
    ("any-cast", r"\bas\s+any\b"),
    ("unknown-cast", r"\bas\s+unknown\s+as\b"),
    ("angle-any", r"(?:^|[^.\w])<\s*any\s*>\s*[\w($\[{'\"]"),
    ("cast-any", r"\bcast\s*\(\s*(?:typing\.|t\.)?Any\b"),
    ("tautology", r"\bassert\s+True\b|\bassert(?:True)?\s*\(\s*True\s*\)"
                  r"|\bexpect\s*\(\s*true\s*\)\s*\.\s*to(?:Be|Equal|StrictEqual)\s*\(\s*true\s*\)"),
]
DIRECTIVE_RULES = [  # matched against the `nostr` view: strings emptied, comments kept
    ("skip", r"(?:@|\b(?:pytest|unittest|mark|test|it|describe|context|suite|this)\.)skip(?:If|Unless|if)?\b"
             r"|\b(?:pytest\.)?importorskip\s*\(|\.\s*skipTest\s*\(|(?:^|[^.\w])skip\s*\(\s*(?:['\")]|reason\s*=)"
             r"|\bSkipTest\b|\bx(?:it|test|describe)\s*\(|\b(?:[tb]\.Skip|Skip(?:Now|f))\s*\(|\bSkip\s*=\s*\""),
    ("xfail", r"\b(?:xfail|expectedFailure)\b|\b(?:test|it|describe)\.(?:failing|fixme)\b"),
    ("focus-or-todo", r"\.(?:only|todo)\s*\("),
    ("type-ignore", r"#\s*type:\s*ignore|pyright:\s*ignore|#\s*mypy:\s*(?:ignore-errors|disable-error-code)"
                    r"|\bts-(?:ignore|nocheck|expect-error)\b"),
    ("lint-disable", r"eslint-disable|biome-ignore|oxlint-disable|deno-lint-ignore"
                     r"|#(?:\s*(?:ruff|flake8)\s*:)?\s*noqa\b|//\s*(?:nolint|lint:ignore)\b|/\*\s*nolint\b"
                     r"|\bNOLINT(?:NEXTLINE|BEGIN)?\b|pylint:\s*disable|rubocop:\s*disable|swiftlint:\s*disable"
                     r"|#\s*nosec\b|#\s*pragma\s+warning\s+disable\b"),
    ("no-cover", r"pragma:\s*no\s*(?:cover|branch)"),
    ("rust-attr", r"#!?\[\s*(?:ignore\b|allow\s*\(|expect\s*\(|cfg_attr\s*\([^\]]*\b(?:allow|expect)\s*\()"),
    ("annotation", r"@(?:Disabled|Ignore)\b|@SuppressWarnings\b|@Suppress\s*\("),
]
CONFIG_RULES = [  # matched against raw lines of config files (keys are strings there)
    ("config-weakened", r"\"(?:strict|noImplicitAny|strictNullChecks)\"\s*:\s*false"
                        r"|\bignore_errors\s*=\s*[Tt]rue\b|no-explicit-any\"\s*:\s*(?:\"off\"|0)"),
]
ASSERTION = re.compile(
    r"\bassert(?:_[A-Za-z0-9_]+|[A-Z][A-Za-z0-9_]*)?\b|\bdebug_assert\w*!|\bAssert\.\w+\s*\(|\bexpect\s*\("
    r"|\.should\b|\.(?:toBe|toEqual|toStrictEqual|toMatch|toContain|toThrow|toHave)\w*\s*\("
    r"|\b(?:require|assert)\.[A-Z]\w*\s*\(|\b[tb]\.(?:Fatal|Error)f?\s*\(|\bpytest\.raises\s*\(")


def _union(rules):
    return re.compile("|".join("(?P<r%d>%s)" % (i, rx) for i, (_, rx) in enumerate(rules)))


_CODE, _DIRECTIVE, _CONFIG = _union(CODE_RULES), _union(DIRECTIVE_RULES), _union(CONFIG_RULES)
# Cheap raw prefilter: a line with none of these words cannot hit any rule, so its file is never tokenised.
_ADD_PRE = re.compile(r"(?i)any|true|skip|only|todo|ignore|noqa|lint|pragma|disable|suppress|xfail|xit|xtest"
                      r"|xdescribe|fixme|failing|expected|allow|expect|nosec|strict|implicit|unknown|nocheck|\[ignore")
_RM_PRE = re.compile(r"assert|Assert|expect|should|\.to[A-Z]|require\.|Fatal|Error|raises")
_ADD_PRE_B, _RM_PRE_B = re.compile(_ADD_PRE.pattern.encode()), re.compile(_RM_PRE.pattern.encode())


def _rule(rx, rules, s):
    m = rx.search(s)
    return rules[int(m.lastgroup[1:])][0] if m else None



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


def _diff(repo, rev):
    """Every tracked change vs ``rev`` with -U0 hunk line numbers, from ONE `git diff` process."""
    out = gitio.git(repo, "diff", "-U0", "-M", "--no-ext-diff", "--no-textconv", "--src-prefix=a/",
                    "--dst-prefix=b/", rev).stdout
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


def _name_status(repo, rev):
    """Fallback file list if the patch cannot be parsed; every entry then goes through per-file difflib."""
    out = gitio.git(repo, "diff", "--name-status", "-z", "-M", "--no-ext-diff", rev).stdout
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
    hits = []
    for n in cand:
        rule = (_rule(_CODE, CODE_RULES, code[n - 1]) or _rule(_DIRECTIVE, DIRECTIVE_RULES, nostr[n - 1])
                or (cfg and _rule(_CONFIG, CONFIG_RULES, raw[n - 1])))
        if rule:
            hits.append(dict(path=doc.path, line=n, rule=rule, text=raw[n - 1].strip()[:200]))
    return hits


def _assert_lines(doc, linenos):
    raw = doc.raw
    if not linenos or not any(_RM_PRE.search(raw[n - 1]) for n in linenos if 0 < n <= len(raw)):
        return []
    code, _ = doc.views()
    return [n for n in linenos if 0 < n <= len(code) and ASSERTION.search(code[n - 1])]


def _net_removed(path, old, new, hunks):
    hits = []
    for old_ln, new_ln in hunks:
        removed = _assert_lines(old, old_ln)
        if not removed:
            continue
        added = _assert_lines(new, new_ln)
        if len(removed) > len(added):
            for n in removed[:len(removed) - len(added)]:
                hits.append(dict(path=path, from_path=old.path, old_line=n, rule="removed-assertion",
                                 text=old.raw[n - 1].strip()[:200]))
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
def scan(repo, base, pre_hashes=None, include_docs=False, exclude=(), head_fallback=False):
    """Scan the worktree against ``base`` (a commit, a `git stash create` snapshot, or None for an empty tree).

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

    added, removed, deleted = [], [], []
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
        t = gitio.decode(gitio.read_bytes(repo, c.path))
        if t is None:
            skipped.append(c.path)
            continue
        new = Doc(c.path, t)
        hunks = c.hunks
        if c.binary:  # git said binary: UTF-16 text, or a forced fallback; real binaries never decode
            if old is None and c.status != "A":
                skipped.append(c.path)
                continue
            hunks = _difflib_hunks(old or EMPTY, new)
        added += _added_hits(new, [n for _, new_ln in hunks for n in new_ln])
        if old is not None:
            removed += _net_removed(c.path, old, new, hunks)

    new_docs = []
    for p in new_files:
        if not keep(p):
            continue
        t = gitio.decode(gitio.read_bytes(repo, p))
        if t is None:
            skipped.append(p)
            continue
        d = Doc(p, t)
        new_docs.append(d)
        added += _added_hits(d, range(1, len(d.raw) + 1))

    pairs = _pair_moves(deleted, new_docs)
    for old in deleted:
        if old.path in pairs:
            _, new = pairs[old.path]
            removed += _net_removed(new.path, old, new, _difflib_hunks(old, new))
        else:
            removed += _net_removed(old.path, old, EMPTY, [(list(range(1, len(old.raw) + 1)), [])])

    changed = sorted({c.path for c in changes} | set(new_files))
    renamed = {c.path: c.old_path for c in changes if c.old_path != c.path}
    renamed.update({new.path: op for op, (_, new) in pairs.items()})
    return dict(
        added=dict(hits=added),
        removed=dict(hits=removed),
        changed=changed, renamed=renamed, new_untracked=sorted(new_files),
        skipped_binary=sorted(set(skipped)), skipped_docs=sorted(set(docs)), excluded=list(exclude),
    )


def scan_paths(paths, include_docs=False):
    """No-git / explicit mode: every line of every file under ``paths`` counts as added."""
    hits, skipped, docs, files = [], [], [], []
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
            t = gitio.decode(fh.read())
        if t is None:
            skipped.append(rel)
            continue
        d = Doc(rel, t)
        hits += _added_hits(d, range(1, len(d.raw) + 1))
    return dict(added=dict(hits=hits), removed=dict(hits=[]), changed=sorted(f.replace(os.sep, "/") for f in files),
                renamed={}, new_untracked=[], skipped_binary=skipped, skipped_docs=docs, excluded=[])
