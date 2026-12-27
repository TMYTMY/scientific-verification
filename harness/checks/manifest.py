"""Path-scoped tiering manifest: is `.agents/verification-templates/tier1-scope.md` approved, and which changed
files does it put in Tier 1?

The manifest counts only when git tracks it, it is identical to HEAD in both worktree and index, and its
``Approved-by`` is not TODO. HEAD, never BASE: a `git stash create` BASE would absorb a pre-existing uncommitted edit
and let a dirty worktree self-approve or narrow scope (v3.5.1). The dependency walk and doubt escalation are *not*
decided here; they stay a documented manual step.
"""
import os

from . import gitio

_UNSET = object()
MANIFEST = ".agents/verification-templates/tier1-scope.md"
TEMPLATES = ".agents/verification-templates"


def inspect(root, is_git=True, commit_set=None, cur_head=_UNSET):
    reasons, prefixes, approver = [], [], None
    data = gitio.read_bytes(root, MANIFEST)
    if data is None:
        return dict(state="absent", reasons=["missing"], prefixes=[], tracked_clean=False)
    clean = False
    actual_head = gitio.head(root) if (is_git and cur_head is _UNSET) else cur_head
    if not is_git:
        reasons.append("not a git repository")
    elif actual_head is None:
        reasons.append("HEAD is unborn")
    else:
        idx_env = gitio.index_env(root, commit_set)
        tracked = gitio.git(root, "ls-files", "--error-unmatch", "--", MANIFEST, ok=(0, 1), env=idx_env).returncode == 0
        dirty = gitio.git(root, "status", "--porcelain=v1", "-z", "--", MANIFEST, env=idx_env).stdout.strip(b"\0")
        if not tracked:
            reasons.append("untracked")
        if dirty:
            reasons.append("differs from HEAD (worktree or index)")
        clean = tracked and not dirty
    text = gitio.decode(data) or ""
    for line in gitio.lines_of(text):
        s = line.strip()
        if not s or s.startswith("#") or s.startswith("<!--"):
            continue
        if s.lower().startswith("approved-by:"):
            approver = s.split(":", 1)[1].strip()
            continue
        p = s.lstrip("-* ").strip("`").strip()
        while p.startswith("./"):
            p = p[2:]
        prefixes.append(p.lstrip("/"))
    if not approver or approver.upper().startswith("TODO") or approver.startswith("<"):
        reasons.append("Approved-by is TODO or empty")
    return dict(state="absent" if reasons else "approved", reasons=reasons, prefixes=prefixes,
                approved_by=approver, tracked_clean=clean)


def under(path, prefixes):
    for p in prefixes:
        if path == p.rstrip("/") or path.startswith(p.rstrip("/") + "/"):
            return p
    return None


def tier1_changed(changed, renamed, prefixes):
    """Changed files whose new or old path sits under a manifest prefix (direct Tier 1 only, no walk)."""
    out = []
    for p in changed:
        hit = under(p, prefixes) or under(renamed.get(p, p), prefixes)
        if hit:
            out.append(dict(path=p, prefix=hit, via="old path" if not under(p, prefixes) else "path"))
    return out


def template_shas(root, is_git=True, cur_head=_UNSET):
    """Every file under the templates directory with its worktree and HEAD blob sha (None when absent there)."""
    out = {}
    base = os.path.join(root, *TEMPLATES.split("/"))
    for dirpath, _, files in os.walk(base):
        for f in files:
            full = os.path.join(dirpath, f)
            rel = os.path.relpath(full, root).replace(os.sep, "/")
            out[rel] = dict(wt=gitio.file_sha(root, rel), head=None)
    actual_head = gitio.head(root) if (is_git and cur_head is _UNSET) else cur_head
    if is_git and actual_head:
        out_ls = gitio.git(root, "ls-tree", "-r", "-z", "--full-tree", "HEAD", "--", TEMPLATES).stdout
        for item in out_ls.split(b"\0"):
            if not item or b"\t" not in item:
                continue
            meta, path = item.split(b"\t", 1)
            parts = meta.split()
            rel = path.decode("utf-8", "surrogateescape")
            if len(parts) == 3 and parts[1] == b"blob":
                out.setdefault(rel, dict(wt=None, head=None))["head"] = parts[2].decode()
    return out


def template_drift(root, is_git, before, cur_head=_UNSET):
    """Paths under the templates directory added, removed or changed since the snapshot (any commit state)."""
    old = (before or {}).get("templates") or {}
    now = template_shas(root, is_git, cur_head=cur_head)
    bad = []
    for p in sorted(set(old) | set(now)):
        was = (old.get(p) or {}).get("wt")
        cur = (now.get(p) or {}).get("wt")
        if was != cur:
            bad.append((p, "added" if p not in old else "removed" if p not in now else "changed"))
    return bad


def _template_index_drift(root, is_git, before, commit_set=None):
    """Detect template edits staged in the index while the worktree still matches the snapshot."""
    if not is_git:
        return []
    old = (before or {}).get("templates") or {}
    idx_env = gitio.index_env(root, commit_set)
    idx = {}
    out_ls = gitio.git(root, "ls-files", "-s", "-z", "--", TEMPLATES, env=idx_env).stdout
    for item in gitio.split_z(out_ls):
        if "\t" not in item:
            continue
        meta, rel = item.split("\t", 1)
        parts = meta.split()
        if len(parts) >= 2:
            idx[rel] = parts[1]
    bad = []
    for p in sorted(set(old) | set(idx)):
        rec = old.get(p) or {}
        wt_now = gitio.file_sha(root, p)
        was_wt = rec.get("wt")
        if wt_now != was_wt:
            continue  # already handled by worktree template_drift
        if p in idx:
            if p not in old:
                bad.append((p, "added (index)"))
            elif idx[p] != was_wt:
                filtered = gitio.git(root, "hash-object", "--", p).stdout.decode().strip() if wt_now is not None else None
                if idx[p] == filtered:
                    continue
                bad.append((p, "changed (index)"))
        elif rec.get("head") is not None and was_wt is not None:
            bad.append((p, "removed (index)"))
    return bad


def snapshot_view(root, is_git, cur_head=_UNSET):
    d = inspect(root, is_git, cur_head=cur_head)
    d["present"] = os.path.exists(os.path.join(root, *MANIFEST.split("/")))
    d["templates"] = template_shas(root, is_git, cur_head=cur_head)
    return d


def check(root, is_git, state, changed, renamed, commit_set=None, cur_head=_UNSET):
    now = inspect(root, is_git, commit_set=commit_set, cur_head=cur_head)
    before = (state or {}).get("manifest")
    res = dict(now)
    res["status"] = "pass"
    if before and before.get("tracked_clean") and not now.get("tracked_clean") and before.get("present", True):
        res["status"] = "fail"
        res["reasons"] = now["reasons"] + ["manifest was clean at snapshot and changed during the task: "
                                           "the manifest belongs to the human; propose the change instead"]
    for p, kind in template_drift(root, is_git, before, cur_head=cur_head):
        res["status"] = "fail"
        res["reasons"] = list(res["reasons"]) + ["verification template %s during the task: %s (the directory "
                                                 "belongs to the human; propose the change instead)" % (kind, p)]
    for p, kind in _template_index_drift(root, is_git, before, commit_set=commit_set):
        res["status"] = "fail"
        res["reasons"] = list(res["reasons"]) + ["verification template %s during the task: %s (the directory "
                                                 "belongs to the human; propose the change instead)" % (kind, p)]
    approved_before = before is None or (before.get("state") == "approved" and before.get("tracked_clean"))
    if now["state"] == "approved" and approved_before:
        res["tier1_changed"] = tier1_changed(changed, renamed, now["prefixes"])
    else:
        res["tier1_changed"] = []
        res["note"] = ("no approved manifest at snapshot: the whole task takes the highest tier any part of it "
                       "reaches" if before is None else
                       "manifest was not tracked, clean and approved at snapshot: it does not narrow scope")
    res["not_covered"] = "dependency walk and doubt escalation (references/scoped-tiering.md) remain manual"
    return res

