"""Path-scoped tiering manifest: is `.agents/verification-templates/tier1-scope.md` approved, and which changed
files does it put in Tier 1?

The manifest counts only when git tracks it, it is identical to HEAD in both worktree and index, and its
``Approved-by`` is not TODO. HEAD, never BASE: a `git stash create` BASE would absorb a pre-existing uncommitted edit
and let a dirty worktree self-approve or narrow scope (v3.5.1). The dependency walk and doubt escalation are *not*
decided here; they stay a documented manual step.
"""
import os

from . import gitio

MANIFEST = ".agents/verification-templates/tier1-scope.md"


def inspect(root, is_git=True):
    reasons, prefixes, approver = [], [], None
    data = gitio.read_bytes(root, MANIFEST)
    if data is None:
        return dict(state="absent", reasons=["missing"], prefixes=[], tracked_clean=False)
    clean = False
    if not is_git:
        reasons.append("not a git repository")
    elif gitio.head(root) is None:
        reasons.append("HEAD is unborn")
    else:
        tracked = gitio.git(root, "ls-files", "--error-unmatch", "--", MANIFEST, ok=(0, 1)).returncode == 0
        dirty = gitio.git(root, "status", "--porcelain=v1", "-z", "--", MANIFEST).stdout.strip(b"\0")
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


def check(root, is_git, state, changed, renamed):
    now = inspect(root, is_git)
    before = (state or {}).get("manifest")
    res = dict(now)
    res["status"] = "pass"
    if before and before.get("tracked_clean") and not now.get("tracked_clean") and before.get("present", True):
        res["status"] = "fail"
        res["reasons"] = now["reasons"] + ["manifest was clean at snapshot and changed during the task: "
                                           "the manifest belongs to the human; propose the change instead"]
    if now["state"] == "approved":
        res["tier1_changed"] = tier1_changed(changed, renamed, now["prefixes"])
    else:
        res["tier1_changed"] = []
        res["note"] = "no approved manifest: the whole task takes the highest tier any part of it reaches"
    res["not_covered"] = "dependency walk and doubt escalation (references/scoped-tiering.md) remain manual"
    return res


def snapshot_view(root, is_git):
    d = inspect(root, is_git)
    d["present"] = os.path.exists(os.path.join(root, *MANIFEST.split("/")))
    return d
