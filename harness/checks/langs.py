"""Language-aware views of a source file, preserving line numbers.

``views(text, path)`` returns two line lists of the same length as ``gitio.lines_of(text)``:

- ``code``:  string contents emptied to ``""`` and comments blanked — for code-token rules (``as any``, ``assert True``)
- ``nostr``: string contents emptied, comments kept — for directive rules (``# type: ignore``, ``@skip``)

Whole-file tokenising is what fixes the line-by-line blind spots of the v3.5.1 one-liners: multi-line block comments
and docstrings, template literals, ``#private`` fields in TypeScript and ``//`` floor division in Python.
Unknown extensions fall back to the v3.5.1 line-level stripper.
"""
import os
import re

from . import gitio

_DQ = r'"(?:\\.|[^"\\\n])*"'
_SQ = r"'(?:\\.|[^'\\\n])*'"
_RUST_CHAR = r"'(?:\\.[^'\n]{0,9}|[^'\\\n])'"
_BLOCK = r"/\*[\s\S]*?(?:\*/|\Z)"
_TEMPLATE = r"`(?:\\[\s\S]|\$\{(?:[^{}`]|\{[^{}`]*\})*\}|[^`\\$]|\$(?!\{))*(?:`|\Z)"
_RAW_BACKTICK = r"`[^`]*(?:`|\Z)"

_TOKENS = {
    "js": re.compile(r"(?P<c>//[^\n]*|%s)|(?P<t>%s)|(?P<s>%s|%s)" % (_BLOCK, _TEMPLATE, _DQ, _SQ)),
    "go": re.compile(r"(?P<c>//[^\n]*|%s)|(?P<s>%s|%s|%s)" % (_BLOCK, _RAW_BACKTICK, _DQ, _SQ)),
    "rust": re.compile(r"(?P<c>//[^\n]*|%s)|(?P<s>%s|%s)" % (_BLOCK, _DQ, _RUST_CHAR)),
    "c": re.compile(r"(?P<c>//[^\n]*|%s)|(?P<s>%s|%s)" % (_BLOCK, _DQ, _SQ)),
    "py": re.compile(r"(?P<c>#[^\n]*)|(?P<s>[rRbBuUfF]{0,2}(?:\"\"\"[\s\S]*?(?:\"\"\"|\Z)|'''[\s\S]*?(?:'''|\Z))|%s|%s)"
                     % (_DQ, _SQ)),
    "hash": re.compile(r"(?P<c>#[^\n]*)|(?P<s>%s|%s)" % (_DQ, _SQ)),
    "dash": re.compile(r"(?P<c>--[^\n]*|%s)|(?P<s>'(?:''|[^'])*'|%s)" % (_BLOCK, _DQ)),
}

_EXT = {}
for _lang, _exts in {
    "js": ".js .jsx .mjs .cjs .ts .tsx .mts .cts .vue .svelte .astro",
    "go": ".go",
    "rust": ".rs",
    "c": ".c .h .cc .cpp .cxx .hpp .hh .cs .java .kt .kts .scala .swift .dart .php .groovy .gradle .m .mm .sol "
         ".proto .json .jsonc .json5 .css .scss .less .zig",
    "py": ".py .pyi .pyw",
    "hash": ".rb .sh .bash .zsh .yaml .yml .toml .ini .cfg .conf .r .pl .pm .ps1 .psm1 .tf .hcl .ex .exs .jl .nim "
            ".cmake .mk",
    "dash": ".sql .lua .hs",
}.items():
    for _e in _exts.split():
        _EXT[_e] = _lang
_NAMES = {"makefile": "hash", "dockerfile": "hash", "cmakelists.txt": "hash", "gemfile": "hash", "rakefile": "hash"}

DOC_EXT = {".md", ".markdown", ".mdx", ".rst", ".txt", ".adoc", ".asciidoc", ".org"}

# Config rules must only ever see files whose whole purpose is project config: a test fixture called x.json, or a
# data snapshot, is not a place where `"strict": false` weakens anything.
CONFIG_NAMES = {
    "package.json", "tsconfig.json", "jsconfig.json", "pyproject.toml", "setup.cfg", "tox.ini", "pytest.ini",
    "mypy.ini", ".mypy.ini", "pyrightconfig.json", "ruff.toml", ".ruff.toml", ".coveragerc", "biome.json",
    "biome.jsonc", ".eslintrc", ".eslintrc.js", ".eslintrc.cjs", ".eslintrc.json", ".eslintrc.yml",
    ".eslintrc.yaml", ".babelrc", ".gitlab-ci.yml"}
CONFIG_PREFIX = ("tsconfig.", "jsconfig.", ".eslintrc", "eslint.config.", "biome.", "ruff.")

_TEST_NAME = re.compile(r"^(?:test_.*\.py|.*_test\.(?:py|go|rb|exs)|.*\.[cm]?(?:test|spec)\.[cm]?[jt]sx?)$")
_TEST_DIRS = {"test", "tests", "__tests__", "spec", "specs"}


def lang_of(path):
    base = os.path.basename(path).lower()
    return _NAMES.get(base) or _EXT.get(os.path.splitext(base)[1])


def is_doc(path):
    return os.path.splitext(path.lower())[1] in DOC_EXT and lang_of(path) is None


def is_config(path):
    p = path.replace(os.sep, "/")
    base = p.rsplit("/", 1)[-1].lower()
    if base in CONFIG_NAMES or base.startswith(CONFIG_PREFIX):
        return True
    return "/.github/workflows/" in "/" + p and base.endswith((".yml", ".yaml"))


def is_test_file(path):
    """Collectable test module by name: `test_x.py`, `x_test.go`, `x.test.tsx`, or test* inside a test directory."""
    p = path.replace(os.sep, "/")
    parts = p.split("/")
    base = parts[-1].lower()
    if _TEST_NAME.match(base):
        return True
    return base.startswith("test") and any(d.lower() in _TEST_DIRS for d in parts[:-1])


_NOT_NL = re.compile(r"[^\n]")


def _keep_newlines(s):
    return _NOT_NL.sub("", s)


def _template(s):
    """Keep only ``${...}`` expression text and newlines from a template literal."""
    out, depth, i = [], 0, 1
    while i < len(s):
        ch = s[i]
        if depth == 0:
            if ch == "\\":
                if i + 1 < len(s) and s[i + 1] == "\n":
                    out.append("\n")
                i += 2
                continue
            if ch == "$" and s.startswith("${", i):
                depth, i = 1, i + 2
                out.append(" ")
                continue
            if ch == "\n":
                out.append("\n")
            i += 1
            continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                out.append(" ")
                i += 1
                continue
        out.append(ch)
        i += 1
    return '""' + "".join(out)


_SC_STR = re.compile(r"(\"(?:\\.|[^\"\\])*\"|'(?:\\.|[^'\\])*')|(?://|#).*")
_SC_STAR = re.compile(r"^\s*\*+\s+[A-Za-z].*")


def _fallback_code(line):
    return _SC_STAR.sub("", _SC_STR.sub(lambda m: '""' if m.group(1) else "", line))


def views(text, path):
    lines = gitio.lines_of(text)
    lang = lang_of(path)
    tok = _TOKENS.get(lang)
    if tok is None:
        return [_fallback_code(l) for l in lines], lines
    code, nostr, pos = [], [], 0
    for m in tok.finditer(text):
        chunk = text[pos:m.start()]
        code.append(chunk)
        nostr.append(chunk)
        s = m.group(0)
        if m.lastgroup == "c":
            code.append(" " + _keep_newlines(s))
            nostr.append(s)
        elif m.lastgroup == "t":
            t = _template(s)
            code.append(t)
            nostr.append(t)
        else:
            k = '""' + _keep_newlines(s)
            code.append(k)
            nostr.append(k)
        pos = m.end()
    code.append(text[pos:])
    nostr.append(text[pos:])
    c, n = gitio.lines_of("".join(code)), gitio.lines_of("".join(nostr))
    if len(c) != len(lines) or len(n) != len(lines):  # never mis-number a hit: fall back rather than guess
        return [_fallback_code(l) for l in lines], lines
    return c, n
