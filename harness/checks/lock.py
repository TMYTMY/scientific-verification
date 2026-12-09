"""Gate 0A worktree snapshot (BASE / PRE_STATUS / PRE_HASHES), acceptance LOCK, and their re-verification.

State lives in ``<repo>/.agents/scratch/sv-state.json`` (git-excluded). The LOCK digest printed at lock time goes
into the Task Card, so editing the state file afterwards shows up as a digest mismatch in the transcript.
"""
import hashlib
import json
import os
import time

from . import gitio

STATE_REL = ".agents/scratch/sv-state.json"
EXCLUDE_PATTERN = "**/.agents/scratch/"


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


def snapshot(root, is_git):
    """Record BASE, PRE_STATUS and PRE_HASHES. Never resets, stashes, reverts or cleans anything."""
    state = dict(created=time.strftime("%Y-%m-%dT%H:%M:%S%z"), git=is_git, lock={}, lock_history=[])
    if not is_git:
        state.update(base=None, head=None, pre_status=[], pre_hashes={}, excluded=False)
        save(root, state)
        return state
    excluded = ensure_excluded(root)
    st = gitio.status(root)
    h = gitio.head(root)
    tracked_dirty = [p for xy, p in st if xy != "??"]
    base, base_kind = None, "N/A"
    if h and not tracked_dirty:
        base, base_kind = h, "HEAD"
    elif h:
        r = gitio.git(root, "stash", "create", ok=(0, 1, 128))
        out = r.stdout.decode().strip()
        if r.returncode == 0 and out:
            base, base_kind = out, "stash"
        elif r.returncode == 0:
            base, base_kind = h, "HEAD"
    hash_these = [p for xy, p in st if xy == "??" or base is None]
    pre_hashes = {p: (gitio.file_sha(root, p) or "<deleted>") for p in hash_these}
    state.update(base=base, base_kind=base_kind, head=h, pre_status=["%s %s" % (xy, p) for xy, p in st],
                 pre_hashes=pre_hashes, excluded=excluded)
    save(root, state)
    return state


def digest(entries):
    lines = "".join("%s %s\n" % (entries[p], p) for p in sorted(entries))
    return hashlib.sha1(lines.encode("utf-8")).hexdigest()[:12] if entries else None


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


def verify_lock(root, state):
    entries = (state or {}).get("lock") or {}
    if not entries:
        return dict(status="skip", reason="no LOCK recorded (run `lock <acceptance files>`; N/A only on pure Tier 3)")
    bad = []
    for p, sha in sorted(entries.items()):
        now = gitio.file_sha(root, p)
        if now != sha:
            bad.append(dict(path=p, locked=sha[:12], now=(now or "<missing>")[:12]))
    return dict(status="fail" if bad else "pass", digest=digest(entries), files=len(entries), mismatch=bad,
                relocks=state.get("lock_history", []))


def verify_pre(root, state):
    """Pre-existing user files (PRE_HASHES) must be byte-identical: not deleted, overwritten or reverted."""
    if not state or not state.get("git"):
        return dict(status="skip", reason="no git snapshot")
    bad = []
    for p, sha in sorted((state.get("pre_hashes") or {}).items()):
        now = gitio.file_sha(root, p) or "<deleted>"
        if now != sha:
            bad.append(dict(path=p, before=sha[:12], now=now[:12]))
    return dict(status="fail" if bad else "pass", checked=len(state.get("pre_hashes") or {}), violations=bad,
                base=state.get("base"), base_kind=state.get("base_kind"), scratch_excluded=state.get("excluded"))
