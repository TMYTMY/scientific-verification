"""Harness mutants: each re-introduces a historical or plausible defect into a copy of the harness.

`selftest --meta` applies one at a time and requires the selftest to go red. A survivor means the corpus has a
blind spot: add a case (and re-lock cases.py), never delete the mutant. ``old`` must occur exactly once.

Known equivalent mutant, deliberately not listed: dropping ``core.quotepath=false`` from gitio.GIT_PIN changes
nothing, because every path-carrying git call uses ``-z`` (verbatim paths) and patch headers are only used for an
optional consistency check. It survived the first --meta run; that is why the v3.5.1 non-ASCII bug cannot recur here.
"""

MUTANTS = [
    dict(id="M01", file="checks/scanners.py", why="v3.4.3: `as any as Foo` double cast slips through",
         old='("any-cast", r"\\bas\\s+any\\b")', new='("any-cast", r"\\bas\\s+any\\b(?!\\s+as\\b)")'),
    dict(id="M02", file="checks/gitio.py", why="v3.5.1: UTF-16 files treated as binary and skipped",
         old='if data[:2] in (b"\\xff\\xfe", b"\\xfe\\xff"):\n        return data.decode("utf-16", errors="replace")',
         new='if False:\n        pass'),
    dict(id="M03", file="checks/scanners.py", why="single-line hunks (`@@ -3 +3 @@`, count omitted) read as empty",
         old="int(m.group(2) or 1), int(m.group(3)), int(m.group(4) or 1)",
         new="int(m.group(2) or 1), int(m.group(3)), int(m.group(4) or 0)"),
    dict(id="M04", file="checks/scanners.py", why="per-hunk net removal off by one (one deleted assert tolerated)",
         old="if len(removed) > len(added):", new="if len(removed) > len(added) + 1:"),
    dict(id="M05", file="checks/manifest.py", why="v3.5.0: index-only (staged) manifest edits not checked",
         old='"status", "--porcelain=v1", "-z", "--", MANIFEST', new='"diff", "--name-only", "-z", "--", MANIFEST'),
    dict(id="M06", file="checks/gitio.py", why="v3.4.x: LOCK hashed through CRLF normalisation (no --no-filters)",
         old='return hashlib.sha1(b"blob %d\\0" % len(data) + data).hexdigest()',
         new='data = data.replace(b"\\r\\n", b"\\n")\n    return hashlib.sha1(b"blob %d\\0" % len(data) + data).hexdigest()'),
    dict(id="M07", file="checks/lock.py", why="deleted pre-existing user files go unnoticed",
         old='now = gitio.file_sha(root, p) or "<deleted>"\n        if now != sha:',
         new='now = gitio.file_sha(root, p) or "<deleted>"\n        if now != sha and now != "<deleted>":'),
    dict(id="M08", file="checks/langs.py", why="Python `//` treated as a comment (v3.5.1 line stripper behaviour)",
         old='"py": re.compile(r"(?P<c>#[^\\n]*)', new='"py": re.compile(r"(?P<c>#[^\\n]*|//[^\\n]*)'),
    dict(id="M09", file="checks/langs.py", why="TypeScript `#private` treated as a comment",
         old='"js": re.compile(r"(?P<c>//[^\\n]*|%s)', new='"js": re.compile(r"(?P<c>//[^\\n]*|#[^\\n]*|%s)'),
    dict(id="M10", file="checks/scanners.py", why="untracked moves never paired: moved tests look deleted",
         old="if r > 0.5:\n                    nr", new="if r > 1.5:\n                    nr"),
    dict(id="M11", file="checks/langs.py", why="docstrings not treated as strings (v3.5.1 prose false alarm)",
         old='(?:\\"\\"\\"[\\s\\S]*?(?:\\"\\"\\"|\\Z)|\'\'\'[\\s\\S]*?(?:\'\'\'|\\Z))|%s|%s)',
         new='(?:\\"\\"\\"\\"\\"\\"|\'\'\'\'\'\')|%s|%s)'),
    dict(id="M12", file="checks/lock.py", why="BASE taken from HEAD on a dirty tree: user's edits blamed on the agent",
         old='if h and not tracked_dirty:', new='if h:'),
    dict(id="M13", file="checks/scanners.py", why="untracked files dropped from the added-lines scan",
         old="new_files = [p for p in untracked_now", new="new_files = [p for p in []"),
    dict(id="M14", file="checks/scanners.py", why="raw prefilter too narrow: `unknown` casts skipped",
         old="|implicit|unknown|", new="|implicit|"),
    dict(id="M15", file="checks/scanners.py", why="docs skip widened to code files",
         old="if not include_docs and langs.is_doc(p):", new="if not include_docs and (langs.is_doc(p) or p.endswith('.ts')):"),
    dict(id="M16", file="checks/manifest.py", why="TODO approver accepted",
         old='if not approver or approver.upper().startswith("TODO") or approver.startswith("<"):',
         new='if not approver:'),
    dict(id="M17", file="checks/scanners.py", why="raw prefilter too narrow: `@ts-nocheck` skipped",
         old="|unknown|nocheck|", new="|unknown|"),
    dict(id="M18", file="checks/scanners.py", why="patch prefilter skips fetching old blobs with removed assertions",
         old='elif raw[:1] == b"-" and not cur.rm_pre and _RM_PRE_B.search(raw):',
         new='elif raw[:1] == b"-" and not cur.rm_pre and _RM_PRE_B.search(raw) and False:'),
    dict(id="M19", file="checks/gitio.py", why="worktree root found one level too high",
         old="return os.path.normpath(d)", new="return os.path.normpath(os.path.dirname(d))"),
    dict(id="M20", file="run.py", why="v3.7.1: version hand-bumped as a constant, so every report lied",
         old="VERSION = _skill_version()", new='VERSION = "3.6.0"'),
]
