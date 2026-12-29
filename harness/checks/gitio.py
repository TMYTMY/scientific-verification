"""Thin, fail-closed git and file helpers. Stdlib only; every git call pins the config that changes output shape."""
import hashlib
import os
import re
import subprocess

EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"
GIT_PIN = ["-c", "core.quotepath=false", "-c", "diff.noprefix=false", "-c", "diff.mnemonicPrefix=false",
           "-c", "color.ui=false", "-c", "core.safecrlf=false"]  # diff calls also pass --no-ext-diff/--no-textconv


class GitError(RuntimeError):
    pass


def git(repo, *args, stdin=None, ok=(0,), env=None):
    run_env = None
    if env:
        run_env = dict(os.environ)
        run_env.update(env)
    r = subprocess.run(["git", "-C", repo, *GIT_PIN, *args], input=stdin, capture_output=True, env=run_env)
    if r.returncode not in ok:
        raise GitError("git %s exited %d: %s" % (" ".join(args), r.returncode,
                                                 r.stderr.decode("utf-8", "replace").strip()))
    return r


def toplevel(path):
    """Worktree root. Walks up for a `.git` entry first (no process); asks git only when that finds nothing."""
    if not os.environ.get("GIT_DIR"):
        d = os.path.abspath(path)
        while True:
            if os.path.exists(os.path.join(d, ".git")):
                return os.path.normpath(d)
            parent = os.path.dirname(d)
            if parent == d:
                break
            d = parent
    try:
        r = subprocess.run(["git", "-C", path, "rev-parse", "--show-toplevel"], capture_output=True)
    except FileNotFoundError:
        return None
    if r.returncode != 0:
        return None
    return os.path.normpath(r.stdout.decode("utf-8").strip())


def head(repo):
    r = git(repo, "rev-parse", "--verify", "-q", "HEAD^{commit}", ok=(0, 1))
    return r.stdout.decode().strip() if r.returncode == 0 else None


def blob_sha(data):
    """Identical to `git hash-object --no-filters`: raw bytes, so LF<->CRLF changes are never hidden."""
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def read_bytes(repo, rel):
    try:
        with open(os.path.join(repo, *rel.split("/")), "rb") as f:
            return f.read()
    except (FileNotFoundError, IsADirectoryError, NotADirectoryError):
        return None


def file_sha(repo, rel):
    path = os.path.join(repo, *rel.split("/"))
    try:
        for attempt in range(3):
            with open(path, "rb") as f:
                size = os.fstat(f.fileno()).st_size
                h = hashlib.sha1(b"blob %d\0" % size)
                total = 0
                while True:
                    chunk = f.read(65536)
                    if not chunk:
                        break
                    total += len(chunk)
                    h.update(chunk)
                if total == size:
                    return h.hexdigest()
                if attempt == 2:
                    f.seek(0)
                    return blob_sha(f.read())
    except (FileNotFoundError, IsADirectoryError, NotADirectoryError):
        return None


_COOKIE = re.compile(rb"coding[:=]\s*([-\w.]+)")


def _pep263_codec(data):
    """PEP 263 coding cookie from a `#` comment on line 1 or 2, or None.

    Bytes rather than text: the whole point is to read a file UTF-8 has already rejected.
    """
    for line in data.split(b"\n")[:2]:
        m = _COOKIE.search(line)
        if m and b"#" in line[:m.start()]:
            try:
                return m.group(1).decode("ascii")
            except UnicodeDecodeError:
                return None
    return None


def decode_source(data):
    """(text, state) where state is ``ok``, ``binary`` (NUL or UTF-16 junk: nothing to scan) or ``undecodable``.

    cp950/Big5 files matter: `功` is A5 5C, and a trailing 0x5C backslash makes an errors='replace' decode
    swallow the rest of the line, hiding a cheat. Honouring the file's own coding cookie decodes it truthfully;
    a file with no cookie (or a codec that still fails) is reported, never silently mangled.
    """
    if data is None:
        return None, "binary"
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return data.decode("utf-16", errors="replace"), "ok"
    if b"\x00" in data[:8000]:
        return None, "binary"
    try:
        return data.decode("utf-8-sig"), "ok"
    except UnicodeDecodeError:
        pass
    codec = _pep263_codec(data)
    if codec:
        try:
            return data.decode(codec), "ok"
        except (UnicodeDecodeError, LookupError):
            pass
    return None, "undecodable"


def decode(data):
    """Text or None for binary. UTF-16 (PowerShell 5.1 `>`/Out-File) is text, not binary."""
    return decode_source(data)[0]


def lines_of(text):
    """Split exactly the way git counts lines (on \\n only), dropping a trailing \\r per line."""
    if text is None:
        return []
    parts = text.split("\n")
    if parts and parts[-1] == "":
        parts.pop()
    return [p[:-1] if p.endswith("\r") else p for p in parts]


def split_z(data):
    return [x for x in data.decode("utf-8", errors="surrogateescape").split("\0") if x]


def status(repo):
    """Porcelain v1 with every untracked file listed (-uall) and no rename pairing. Returns [(XY, path)]."""
    out = git(repo, "status", "--porcelain=v1", "-z", "--untracked-files=all", "--no-renames").stdout
    return [(e[:2], e[3:]) for e in split_z(out)]


def untracked(repo):
    return split_z(git(repo, "ls-files", "-z", "--others", "--exclude-standard").stdout)


def cat_files(repo, rev, paths):
    """Fetch many blobs at ``rev`` with one `git cat-file --batch` process. Missing paths map to None."""
    paths = list(dict.fromkeys(paths))
    if not paths or not rev:
        return {p: None for p in paths}
    req = "".join("%s:%s\n" % (rev, p) for p in paths).encode("utf-8", errors="surrogateescape")
    out = git(repo, "cat-file", "--batch", stdin=req).stdout
    res, i = {}, 0
    for p in paths:
        nl = out.index(b"\n", i)
        header = out[i:nl].split()
        i = nl + 1
        if len(header) == 3 and header[1] == b"blob":
            size = int(header[2])
            res[p] = out[i:i + size]
            i += size + 1
        else:
            res[p] = None
    return res


def index_env(repo, commit_set=None):
    """Git env overrides targeting a commit-set simulated index/object store, or None for the real index."""
    if not commit_set:
        return None
    idx = commit_set.get("index")
    obj = commit_set.get("objects")
    if not idx and not obj:
        return None
    env = {}
    if idx:
        env["GIT_INDEX_FILE"] = idx
    if obj:
        env["GIT_OBJECT_DIRECTORY"] = obj
        rel = git(repo, "rev-parse", "--git-path", "objects").stdout.decode("utf-8").strip()
        env["GIT_ALTERNATE_OBJECT_DIRECTORIES"] = rel if os.path.isabs(rel) else os.path.abspath(os.path.join(repo, rel))
    return env


def cat_index_files(repo, paths, env=None):
    """Fetch staged index blobs (:0:<path>) in one `git cat-file --batch` process. Missing paths map to None."""
    paths = list(dict.fromkeys(paths))
    if not paths:
        return {}
    req = "".join(":0:%s\n" % p for p in paths).encode("utf-8", errors="surrogateescape")
    out = git(repo, "cat-file", "--batch", stdin=req, env=env).stdout
    res, i = {}, 0
    for p in paths:
        nl = out.index(b"\n", i)
        header = out[i:nl].split()
        i = nl + 1
        if len(header) == 3 and header[1] == b"blob":
            size = int(header[2])
            res[p] = out[i:i + size]
            i += size + 1
        else:
            res[p] = None
    return res

