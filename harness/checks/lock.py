"""Gate 0A worktree snapshot (BASE / PRE_STATUS / PRE_HASHES), acceptance LOCK, and their re-verification.

State lives in ``<repo>/.agents/scratch/sv-state.json`` (git-excluded). The LOCK digest printed at lock time goes
into the Task Card, so editing the state file afterwards shows up as a digest mismatch in the transcript.
"""
import glob
import hashlib
import json
import os
import time

from . import gitio

STATE_REL = ".agents/scratch/sv-state.json"
EXCLUDE_PATTERN = "**/.agents/scratch/"
HEAD_FALLBACK = "HEAD (stash failed)"
FORCED = "snapshot --force"
AUTO_ROOT_FILES = ("pytest.ini",)
AUTO_ROOT_GLOBS = ("jest.config.*", "vitest.config.*")


class StateExists(RuntimeError):
    """A snapshot already exists and re-taking it would erase LOCK and pre-change records."""


class NoState(RuntimeError):
    """An operation needs an existing snapshot and there is none."""


def state_path(root):
    return os.path.join(root, *STATE_REL.split("/"))


def load(root):
    try:
        with open(state_path(root), encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return None


def save(root, state):
    p = state_path(root)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8", newline="\n") as f:
        json.dump(state, f, ensure_ascii=False, indent=1, sort_keys=True)


def ensure_excluded(repo):
    """Gate 3 setup: add **/.agents/scratch/ to .git/info/exclude (never the repo's .gitignore)."""
    rel = gitio.git(repo, "rev-parse", "--git-path", "info/exclude").stdout.decode("utf-8").strip()
    p = rel if os.path.isabs(rel) else os.path.join(repo, rel)
    b = open(p, "rb").read() if os.path.exists(p) else b""
    t = b.decode("utf-16" if b[:2] in (b"\xff\xfe", b"\xfe\xff") else "utf-8-sig", errors="replace")
    if EXCLUDE_PATTERN not in t.splitlines():
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w", encoding="utf-8", newline="\n") as f:
            f.write(t + ("" if t.endswith("\n") or not t else "\n") + EXCLUDE_PATTERN + "\n")
    r = gitio.git(repo, "check-ignore", "-q", ".agents/scratch/x", ok=(0, 1))
    return r.returncode == 0


def _pre_fields(root):
    """BASE / PRE_STATUS / PRE_HASHES / PRE_DIRTY for the current worktree. Never mutates the worktree."""
    excluded = ensure_excluded(root)
    st = gitio.status(root)
    h = gitio.head(root)
    tracked_dirty = [p for xy, p in st if xy != "??"]
    base, base_kind, fallback = None, "N/A", False
    if h and not tracked_dirty:
        base, base_kind = h, "HEAD"
    elif h:
        r = gitio.git(root, "stash", "create", ok=(0, 1, 128))
        out = r.stdout.decode().strip()
        if r.returncode == 0 and out:
            base, base_kind = out, "stash"
        else:
            base, base_kind, fallback = h, HEAD_FALLBACK, True
    hash_these = [p for xy, p in st if xy == "??" or base is None or fallback]
    pre_hashes = {p: (gitio.file_sha(root, p) or "<deleted>") for p in hash_these}
    heads = gitio.cat_files(root, h, tracked_dirty) if h else {}
    pre_dirty = {}
    for p in tracked_dirty:
        blob = heads.get(p)
        pre_dirty[p] = dict(pre=gitio.file_sha(root, p) or "<deleted>",
                            head=gitio.blob_sha(blob) if blob is not None else None)
    return dict(base=base, base_kind=base_kind, head=h, pre_status=["%s %s" % (xy, p) for xy, p in st],
                pre_hashes=pre_hashes, pre_dirty=pre_dirty, excluded=excluded)


def snapshot(root, is_git, force=False):
    """Record BASE, PRE_STATUS, PRE_HASHES. Never resets, stashes, reverts or cleans anything."""
    history = []
    prev = load(root)
    if prev is not None and not force:
        raise StateExists("%s already exists: re-snapshotting would discard LOCK and pre-change records. "
                          "Use `snapshot --rebase-pre` to re-record pre-change state while keeping LOCK, or "
                          "`snapshot --force` (recorded in lock_history and reported by `check`)" % STATE_REL)
    if prev is not None:
        old = digest(prev.get("lock") or {})
        if old:
            history.append(dict(old=old, new=None, at=time.strftime("%Y-%m-%dT%H:%M:%S"), reason=FORCED))
    state = dict(created=time.strftime("%Y-%m-%dT%H:%M:%S%z"), git=is_git, lock={}, lock_history=history,
                 pre_history=list((prev or {}).get("pre_history") or []))
    if not is_git:
        state.update(base=None, head=None, pre_status=[], pre_hashes={}, pre_dirty={}, excluded=False)
        save(root, state)
        return state
    state.update(_pre_fields(root))
    save(root, state)
    return state


def _status_map(lines):
    return {s[3:]: s[:2] for s in lines if len(s) > 3}


def rebase_pre(root, is_git):
    """Re-record pre-change state after a human edited the worktree during a HITL wait; LOCK survives."""
    state = load(root)
    if state is None:
        raise NoState("no snapshot to re-record: run `snapshot` first")
    if not is_git:
        raise NoState("not a git repository: nothing to re-record")
    old_map = _status_map(state.get("pre_status") or [])
    new = _pre_fields(root)
    new_map = _status_map(new["pre_status"])
    changed = {p for p in set(old_map) | set(new_map) if old_map.get(p) != new_map.get(p)}
    for key in ("pre_hashes", "pre_dirty"):
        a, b = state.get(key) or {}, new[key]
        changed |= {p for p in set(a) | set(b) if a.get(p) != b.get(p)}
    state["pre_history"] = list(state.get("pre_history") or []) + [
        dict(at=time.strftime("%Y-%m-%dT%H:%M:%S"), old_base=state.get("base"), new_base=new["base"],
             changed_paths=sorted(changed))]
    state.update(new)
    save(root, state)
    return state


def digest(entries):
    lines = "".join("%s %s\n" % (entries[p], p) for p in sorted(entries))
    return hashlib.sha1(lines.encode("utf-8")).hexdigest()[:12] if entries else None


def auto_lock_paths(root, files):
    """Runner/fixture config that can defeat a locked acceptance file: conftest.py up to the root, runner config."""
    out, dirs = [], set()
    for f in files:
        d = os.path.dirname(f)
        while True:
            dirs.add(d)
            if not d:
                break
            d = os.path.dirname(d)
    for d in sorted(dirs):
        rel = (d + "/conftest.py") if d else "conftest.py"
        if os.path.isfile(os.path.join(root, *rel.split("/"))):
            out.append(rel)
    for g in AUTO_ROOT_GLOBS:
        out += sorted(os.path.relpath(p, root).replace(os.sep, "/") for p in glob.glob(os.path.join(root, g)))
    for rel in AUTO_ROOT_FILES:
        if os.path.isfile(os.path.join(root, *rel.split("/"))):
            out.append(rel)
    seen, extra = set(files), []
    for p in out:
        if p not in seen:
            seen.add(p)
            extra.append(p)
    return extra


def lock(root, state, files):
    missing = [f for f in files if not os.path.isfile(os.path.join(root, f))]
    if missing:
        return None, missing
    entries = {f.replace(os.sep, "/"): gitio.file_sha(root, f.replace(os.sep, "/")) for f in files}
    old = digest(state.get("lock") or {})
    state["lock"] = dict(state.get("lock") or {}, **entries)
    new = digest(state["lock"])
    if old and old != new:
        state.setdefault("lock_history", []).append(dict(old=old, new=new, at=time.strftime("%Y-%m-%dT%H:%M:%S")))
    save(root, state)
    return new, []


def verify_lock(root, state, tier3=False):
    entries = (state or {}).get("lock") or {}
    history = (state or {}).get("lock_history") or []
    if not entries:
        if tier3:
            return dict(status="skip", reason="no LOCK recorded (--tier3: pure Tier 3 has no acceptance)",
                        digest=None, files=0, mismatch=[], relocks=history)
        return dict(status="fail", reason="no LOCK recorded (run `lock <acceptance files>`; "
                    "`check --tier3` only for pure Tier 3)", digest=None, files=0, mismatch=[], relocks=history)
    bad = []
    for p, sha in sorted(entries.items()):
        now = gitio.file_sha(root, p)
        if now != sha:
            bad.append(dict(path=p, locked=sha[:12], now=(now or "<missing>")[:12]))
    return dict(status="fail" if bad else "pass", digest=digest(entries), files=len(entries), mismatch=bad,
                relocks=history)


def verify_late(root, state):
    """Staged files whose content still equals the snapshot PRE record were edited before the snapshot.

    Only files staged for the commit are checked: a pre-existing dirty worktree file the agent never
    touched stays out of the index, so legitimate WIP recorded by a snapshot at task start is not
    flagged. A snapshot taken after the agent started editing records those edits as PRE_HASHES /
    PRE_DIRTY, so the diff against BASE is empty and the gate would pass without tracking the work.
    `snapshot --rebase-pre` records the human-edited paths in `pre_history[].changed_paths`; those are exempt.
    """
    if not state or not state.get("git"):
        return dict(status="skip", reason="no git snapshot", violations=[])
    try:
        staged = set(gitio.split_z(gitio.git(root, "diff", "--cached", "--name-only", "-z").stdout))
    except gitio.GitError as exc:
        return dict(status="fail", reason="cannot list staged files: %s" % exc, violations=[])
    pre_dirty = state.get("pre_dirty") or {}
    pre_hashes = state.get("pre_hashes") or {}
    exempt = set()
    for entry in state.get("pre_history") or []:
        for p in entry.get("changed_paths") or []:
            exempt.add(p)
    bad = []
    for p, rec in sorted(pre_dirty.items()):
        if p in exempt or p not in staged:
            continue
        want = rec.get("pre")
        now = gitio.file_sha(root, p) or "<deleted>"
        if want and want != "<deleted>" and now == want:
            bad.append(dict(path=p, sha=now[:12], source="pre_dirty"))
    for p, sha in sorted(pre_hashes.items()):
        if p in exempt or p in pre_dirty or p not in staged:
            continue
        if sha and sha != "<deleted>" and (gitio.file_sha(root, p) or "<deleted>") == sha:
            bad.append(dict(path=p, sha=sha[:12], source="pre_hashes"))
    if bad:
        return dict(status="fail", violations=bad, exempt=sorted(exempt),
                    reason="snapshot 喺改動之後先影 (snapshot taken after editing; content still equals the "
                           "PRE record, not listed in pre_history.changed_paths): "
                           + ", ".join(b["path"] for b in bad))
    return dict(status="pass", violations=[], exempt=sorted(exempt))


def verify_pre(root, state):
    """Pre-existing user files (PRE_HASHES) must be byte-identical: not deleted, overwritten or reverted."""
    if not state or not state.get("git"):
        return dict(status="skip", reason="no git snapshot")
    bad = []
    dirty = state.get("pre_dirty") or {}
    for p, sha in sorted((state.get("pre_hashes") or {}).items()):
        if p in dirty:
            continue
        now = gitio.file_sha(root, p) or "<deleted>"
        if now != sha:
            bad.append(dict(path=p, before=sha[:12], now=now[:12]))
    for p, d in sorted(dirty.items()):
        pre, head = d.get("pre"), d.get("head")
        now = gitio.file_sha(root, p)
        if pre != "<deleted>" and now is None:
            bad.append(dict(path=p, before=pre[:12], now="<deleted>", kind="deleted"))
        elif now is not None and head is not None and now == head and pre != head:
            bad.append(dict(path=p, before=pre[:12], now=now[:12], kind="reverted"))
    return dict(status="fail" if bad else "pass",
                checked=len(set(state.get("pre_hashes") or {}) | set(dirty)), violations=bad,
                base=state.get("base"), base_kind=state.get("base_kind"),
                scratch_excluded=state.get("excluded"), pre_history=state.get("pre_history") or [])
