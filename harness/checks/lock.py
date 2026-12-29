"""Gate 0A worktree snapshot (BASE / PRE_STATUS / PRE_HASHES), acceptance LOCK, and their re-verification.

State lives in ``<repo>/.agents/scratch/sv-state.json`` (git-excluded). The LOCK digest printed at lock time goes
into the Task Card, so editing the state file afterwards shows up as a digest mismatch in the transcript.
"""
import glob
import hashlib
import json
import os
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor

from . import gitio, scanners

_UNSET = object()
STATE_REL = ".agents/scratch/sv-state.json"
LOCK_CONTENT_REL = ".agents/scratch/sv-lock-history"
EXCLUDE_PATTERN = "**/.agents/scratch/"
HEAD_FALLBACK = "HEAD (stash failed)"
UNBORN = "UNBORN"
FORCED = "snapshot --force"
AUTO_ROOT_FILES = ("pytest.ini",)
AUTO_ROOT_GLOBS = ("jest.config.*", "vitest.config.*")


class StateExists(RuntimeError):
    """A snapshot already exists and re-taking it would erase LOCK and pre-change records."""


class NoState(RuntimeError):
    """An operation needs an existing snapshot and there is none."""


class CorruptState(RuntimeError):
    """The state file exists but cannot be parsed as a JSON object."""


def state_path(root):
    return os.path.join(root, *STATE_REL.split("/"))


def archive_state(root):
    """Rename sv-state.json to sv-state.<UTC stamp>.json (with suffix on collision); never deletes."""
    src = state_path(root)
    if not os.path.isfile(src):
        return None
    stamp = time.strftime("%Y%m%dT%H%M%S", time.gmtime())
    folder = os.path.dirname(src)
    dest = os.path.join(folder, "sv-state.%s.json" % stamp)
    counter = 1
    while os.path.exists(dest):
        dest = os.path.join(folder, "sv-state.%s.%d.json" % (stamp, counter))
        counter += 1
    os.replace(src, dest)
    return dest


def load(root):
    try:
        with open(state_path(root), encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        raise CorruptState("%s is unreadable (%s); left in place as evidence" % (STATE_REL, exc))
    if not isinstance(data, dict):
        raise CorruptState("%s is invalid JSON object; left in place as evidence" % STATE_REL)
    return data


def save(root, state):
    p = state_path(root)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8", newline="\n") as f:
        json.dump(state, f, ensure_ascii=False, indent=1, sort_keys=True)


def ensure_excluded(repo):
    """Gate 3 setup: add **/.agents/scratch/ to .git/info/exclude (never the repo's .gitignore)."""
    if os.path.isdir(os.path.join(repo, ".git")):
        p = os.path.join(repo, ".git", "info", "exclude")
        if os.path.exists(p):
            b = open(p, "rb").read()
            t = b.decode("utf-16" if b[:2] in (b"\xff\xfe", b"\xfe\xff") else "utf-8-sig", errors="replace")
            if EXCLUDE_PATTERN in t.splitlines():
                return True
    rel = gitio.git(repo, "rev-parse", "--git-path", "info/exclude").stdout.decode("utf-8").strip()
    p = rel if os.path.isabs(rel) else os.path.join(repo, rel)
    b = open(p, "rb").read() if os.path.exists(p) else b""
    t = b.decode("utf-16" if b[:2] in (b"\xff\xfe", b"\xfe\xff") else "utf-8-sig", errors="replace")
    if EXCLUDE_PATTERN not in t.splitlines():
        info_dir = os.path.dirname(p)
        os.makedirs(info_dir, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=info_dir, prefix="exclude.sv-")
        try:
            try:
                f = os.fdopen(fd, "w", encoding="utf-8", newline="\n")
            except BaseException:
                os.close(fd)
                raise
            with f:
                f.write(t + ("" if t.endswith("\n") or not t else "\n") + EXCLUDE_PATTERN + "\n")
            os.replace(tmp, p)  # atomic: a concurrent git reader sees the old or the new file, never a truncated one
        finally:
            if os.path.exists(tmp):
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
    r = gitio.git(repo, "check-ignore", "-q", ".agents/scratch/x", ok=(0, 1))
    return r.returncode == 0


def _pre_fields(root, cur_head=_UNSET):
    """BASE / PRE_STATUS / PRE_HASHES / PRE_DIRTY for the current worktree. Never mutates the worktree."""
    # ensure_excluded() writes .git/info/exclude, so it must finish BEFORE any git process reads that file:
    # running it in parallel with `git status` let status open the half-written exclude and die with
    # GitError "fatal: cannot use .git/info/exclude as an exclude file" (exit 128 -> harness exit 1).
    excluded = ensure_excluded(root)
    with ThreadPoolExecutor(max_workers=2) as ex:
        f_st = ex.submit(gitio.status, root)
        f_h = ex.submit(gitio.head, root) if cur_head is _UNSET else None
        st = f_st.result()
        h = f_h.result() if f_h is not None else cur_head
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
    if len(hash_these) > 8:
        with ThreadPoolExecutor(max_workers=min(8, len(hash_these))) as ex:
            shas = list(ex.map(lambda p: gitio.file_sha(root, p) or "<deleted>", hash_these))
        pre_hashes = dict(zip(hash_these, shas))
    else:
        pre_hashes = {p: (gitio.file_sha(root, p) or "<deleted>") for p in hash_these}
    heads = gitio.cat_files(root, h, tracked_dirty) if h else {}
    pre_dirty = {}
    for p in tracked_dirty:
        blob = heads.get(p)
        pre_dirty[p] = dict(pre=gitio.file_sha(root, p) or "<deleted>",
                            head=gitio.blob_sha(blob) if blob is not None else None)
    return dict(base=base, base_kind=base_kind, head=h or UNBORN, pre_status=["%s %s" % (xy, p) for xy, p in st],
                pre_hashes=pre_hashes, pre_dirty=pre_dirty, excluded=excluded)


def snapshot(root, is_git, force=False, cur_head=_UNSET):
    """Record BASE, PRE_STATUS, PRE_HASHES. Never resets, stashes, reverts or cleans anything."""
    prev = load(root)
    if prev is not None and not force and is_git and isinstance(prev, dict):
        prev_head = prev.get("head")
        actual_head = (gitio.head(root) if cur_head is _UNSET else cur_head) or UNBORN
        if isinstance(prev_head, str) and prev_head.strip() and prev_head.strip() != actual_head:
            archive_state(root)
            prev = None
    if prev is not None and not force:
        raise StateExists("%s already exists: re-snapshotting would discard LOCK and pre-change records. "
                          "Use `snapshot --rebase-pre` to re-record pre-change state while keeping LOCK, or "
                          "`snapshot --force` (recorded in lock_history and reported by `check`)" % STATE_REL)
    history = list((prev or {}).get("lock_history") or [])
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
    state.update(_pre_fields(root, cur_head=cur_head))
    save(root, state)
    return state


def _status_map(lines):
    return {s[3:]: s[:2] for s in lines if len(s) > 3}


def rebase_pre(root, is_git, cur_head=_UNSET):
    """Re-record pre-change state after a human edited the worktree during a HITL wait; LOCK survives."""
    state = load(root)
    if state is None:
        raise NoState("no snapshot to re-record: run `snapshot` first")
    if not is_git:
        raise NoState("not a git repository: nothing to re-record")
    old_map = _status_map(state.get("pre_status") or [])
    new = _pre_fields(root, cur_head=cur_head)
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
    files = [f.replace("\\", "/").replace(os.sep, "/") for f in files]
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


def _lock_content_dir(root, dig):
    return os.path.join(root, *LOCK_CONTENT_REL.split("/"), dig)


def _store_lock_content(root, entries, dig):
    base = _lock_content_dir(root, dig)
    for rel in sorted(entries):
        rel = rel.replace("\\", "/")
        if rel.startswith("/") or ".." in rel.split("/"):
            continue
        src = os.path.join(root, *rel.split("/"))
        if not os.path.isfile(src):
            continue
        dst = os.path.join(base, *rel.split("/"))
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        with open(src, "rb") as fh:
            data = fh.read()
        with open(dst, "wb") as fh:
            fh.write(data)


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
    _store_lock_content(root, state["lock"], new)
    save(root, state)
    return new, []


def verify_lock(root, state, tier3=False, commit_set=None, cur_head=_UNSET):
    entries = (state or {}).get("lock") or {}
    history = (state or {}).get("lock_history") or []
    is_tier3 = bool(tier3 or (state and state.get("tier3")))
    if not entries:
        if is_tier3:
            if history:
                return dict(status="fail", reason="tier3 is not allowed after a prior LOCK was discarded in lock_history",
                            digest=None, files=0, mismatch=[], relocks=history)
            return dict(status="skip", reason="no LOCK recorded (--tier3: pure Tier 3 has no acceptance)",
                        digest=None, files=0, mismatch=[], relocks=history)
        return dict(status="fail", reason="no LOCK recorded (run `lock <acceptance files>`; "
                    "`lock --tier3` only for pure Tier 3)", digest=None, files=0, mismatch=[], relocks=history)
    bad = []
    for p, sha in sorted(entries.items()):
        now = gitio.file_sha(root, p)
        if now != sha:
            bad.append(dict(path=p, locked=sha[:12], now=(now or "<missing>")[:12]))
    if state and state.get("git"):
        idx_env = gitio.index_env(root, commit_set)
        try:
            actual_head = gitio.head(root) if cur_head is _UNSET else cur_head
            if actual_head:
                staged_changed = set(gitio.split_z(
                    gitio.git(root, "diff", "--cached", "--name-only", "-z", "HEAD", env=idx_env).stdout))
            else:
                staged_changed = set(gitio.split_z(gitio.git(root, "ls-files", "-z", env=idx_env).stdout))
            must_match = (staged_changed | set((commit_set or {}).get("paths") or [])) & set(entries)
            if must_match:
                raw = gitio.git(root, "ls-files", "-s", "-z", "--", *sorted(must_match), env=idx_env).stdout
                idx_shas = {}
                for item in gitio.split_z(raw):
                    meta, path = item.split("\t", 1)
                    idx_shas[path] = meta.split()[1]
                already = {b["path"] for b in bad}
                for p in sorted(must_match):
                    if p in already:
                        continue
                    idx_now = idx_shas.get(p)
                    if idx_now != entries[p]:
                        if idx_now is not None:
                            filtered = gitio.git(root, "hash-object", "--", p).stdout.decode().strip()
                            if idx_now == filtered:
                                continue
                        bad.append(dict(path=p, locked=entries[p][:12], now=(idx_now or "<deleted>")[:12],
                                        source="index"))
        except gitio.GitError as exc:
            return dict(status="fail", reason="cannot verify index LOCK: %s" % exc,
                        digest=digest(entries), files=len(entries), mismatch=bad, relocks=history)
    return dict(status="fail" if bad else "pass", digest=digest(entries), files=len(entries), mismatch=bad,
                relocks=history)


def verify_relock(root, state):
    """Compare stored old LOCK contents in lock_history against the current locked files.

    Deletion-style weakening only (removed assertions/cases, added skips/escape lines, or dropped locked files);
    a predicate rewrite such as ``== 1`` -> ``>= 0`` is not caught. Entries without stored content (pre-v3.11.1
    states) are skipped.
    """
    history = (state or {}).get("lock_history") or []
    current = (state or {}).get("lock") or {}
    checked, skipped, violations, seen = [], [], [], set()
    for entry in history:
        old = entry.get("old")
        if not old or old in seen:
            continue
        seen.add(old)
        base = _lock_content_dir(root, old)
        if not os.path.isdir(base):
            skipped.append(old)
            continue
        for dirpath, _, names in os.walk(base):
            for name in sorted(names):
                full = os.path.join(dirpath, name)
                rel = os.path.relpath(full, base).replace(os.sep, "/")
                if rel not in current:
                    checked.append("%s:%s" % (old, rel))
                    violations.append(dict(path=rel, old=old, hits=[dict(
                        path=rel, from_path=rel, old_line=1, rule="dropped-lock-file",
                        text="previously locked file omitted from current LOCK")]))
                    continue
                with open(full, "rb") as fh:
                    old_text = gitio.decode(fh.read())
                new_text = gitio.decode(gitio.read_bytes(root, rel) or b"")
                if old_text is None or new_text is None:
                    skipped.append("%s:%s" % (old, rel))
                    continue
                checked.append("%s:%s" % (old, rel))
                hits = scanners.scan_removed(rel, old_text, new_text)
                if hits:
                    violations.append(dict(path=rel, old=old, hits=hits))
    if violations:
        return dict(status="fail", checked=len(checked), skipped=skipped, violations=violations,
                    reason="lock_history old content vs current locked file: removal-style weakening in "
                           + ", ".join(v["path"] for v in violations)
                           + " (removed assertions/cases, dropped locked files, or added skips/escape lines; "
                             "predicate rewrites are not detected)")
    if not checked:
        return dict(status="skip", checked=0, skipped=skipped, violations=[],
                    reason="no stored lock_history content to compare")
    return dict(status="pass", checked=len(checked), skipped=skipped, violations=[])


def verify_late(root, state, commit_set=None):
    """Files the commit will include that were already dirty or untracked at snapshot time.

    With no ``commit_set`` only staged files are checked. A ``commit_set`` JSON (``paths``, optional ``all``,
    ``index``, and ``objects``) narrows or widens the set and compares INDEX blobs (``ls-files -s``), not the
    worktree sha. Any non-exempt pre-snapshot dirty or untracked file included in the commit fails even if
    further edited after snapshot, because the pre-snapshot diff was absorbed into BASE.
    """
    if not state or not state.get("git"):
        return dict(status="skip", reason="no git snapshot", violations=[])
    env = gitio.index_env(root, commit_set)
    try:
        if commit_set is None:
            candidates = set(gitio.split_z(gitio.git(root, "diff", "--cached", "--name-only", "-z").stdout))
        else:
            candidates = set(commit_set.get("paths") or [])
            if commit_set.get("all"):
                staged = set(gitio.split_z(
                    gitio.git(root, "diff", "--cached", "--name-only", "-z", env=env).stdout))
                status = gitio.split_z(gitio.git(
                    root, "status", "--porcelain=v1", "-z", "--untracked-files=no", "--no-renames",
                    env=env).stdout)
                dirty = {item[3:] for item in status if len(item) > 3 and item[:2] != "??"}
                candidates |= staged | dirty
    except gitio.GitError as exc:
        return dict(status="fail", reason="cannot list commit files: %s" % exc, violations=[])
    pre_dirty = state.get("pre_dirty") or {}
    pre_hashes = state.get("pre_hashes") or {}
    exempt = set()
    for entry in state.get("pre_history") or []:
        for p in entry.get("changed_paths") or []:
            exempt.add(p)
    relevant = sorted((candidates & (set(pre_dirty) | set(pre_hashes))) - exempt)
    index_shas = {}
    if relevant:
        try:
            raw = gitio.git(root, "ls-files", "-s", "-z", "--", *relevant, env=env).stdout
            for item in gitio.split_z(raw):
                meta, path = item.split("\t", 1)
                index_shas[path] = meta.split()[1]
        except gitio.GitError as exc:
            return dict(status="fail", reason="cannot read index blobs: %s" % exc, violations=[])
    bad = []
    for p, rec in sorted(pre_dirty.items()):
        if p in exempt or p not in candidates:
            continue
        want, head_sha = rec.get("pre"), rec.get("head")
        now = index_shas.get(p, "<deleted>")
        if want and want != "<deleted>" and (now == want or (now != "<deleted>" and now != head_sha)):
            bad.append(dict(path=p, sha=now[:12], source="pre_dirty"))
        elif want == "<deleted>" and now == "<deleted>" and head_sha is not None:
            bad.append(dict(path=p, sha="<deleted>", source="pre_dirty"))
    for p, sha in sorted(pre_hashes.items()):
        if p in exempt or p in pre_dirty or p not in candidates:
            continue
        now = index_shas.get(p, "<deleted>")
        if sha and sha != "<deleted>" and now != "<deleted>":
            bad.append(dict(path=p, sha=now[:12], source="pre_hashes"))
    if bad:
        return dict(status="fail", violations=bad, exempt=sorted(exempt),
                    reason="late_snapshot: content of "
                           + ", ".join(b["path"] for b in bad)
                           + " includes edits recorded before the snapshot (PRE record) — either pre-existing user "
                             "WIP was picked up by `git add -A` / `git commit -a`, or the snapshot was taken after "
                             "editing. Remedies: run `snapshot` before editing (`snapshot --rebase-pre` is ONLY for "
                             "human edits made during a wait, never for agent edits).")
    return dict(status="pass", violations=[], exempt=sorted(exempt))


def verify_pre(root, state, cur_head=_UNSET):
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
    snap_head = state.get("head")
    actual_head = (gitio.head(root) if cur_head is _UNSET else cur_head) or UNBORN
    head_moved = bool(isinstance(snap_head, str) and snap_head.strip() and snap_head.strip() != actual_head)
    return dict(status="fail" if bad else "pass",
                checked=len(set(state.get("pre_hashes") or {}) | set(dirty)), violations=bad,
                base=state.get("base"), base_kind=state.get("base_kind"),
                snapshot_head=snap_head, current_head=actual_head, head_moved=head_moved,
                scratch_excluded=state.get("excluded"), pre_history=state.get("pre_history") or [])
