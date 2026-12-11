"""Build throwaway git repositories from the frozen corpus (shared by selftest.py and backtest.py)."""
import os
import shutil
import subprocess
import sys
import tempfile

GIT_ENV = {
    "GIT_AUTHOR_NAME": "harness", "GIT_AUTHOR_EMAIL": "harness@example.invalid",
    "GIT_COMMITTER_NAME": "harness", "GIT_COMMITTER_EMAIL": "harness@example.invalid",
    "GIT_CONFIG_NOSYSTEM": "1",
}


def git(repo, *args, check=True):
    env = dict(os.environ, **GIT_ENV)
    r = subprocess.run(["git", "-C", repo, *args], capture_output=True, env=env)
    if check and r.returncode != 0:
        raise RuntimeError("git %s failed: %s" % (" ".join(args), r.stderr.decode("utf-8", "replace")))
    return r


def encode(text, enc=None):
    if isinstance(text, bytes):  # raw bytes: a fixture that is not valid UTF-8 (cp950 sources, broken files)
        return text
    if enc == "utf-16":
        return b"\xff\xfe" + text.encode("utf-16-le")
    if enc:
        return text.encode(enc)
    return text.encode("utf-8")


def write(repo, rel, data):
    p = os.path.join(repo, *rel.split("/"))
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "wb") as f:
        f.write(data)


def init_repo(prefix="sv-", autocrlf="false"):
    repo = tempfile.mkdtemp(prefix=prefix)
    git(repo, "init", "-q")
    # Repo-local config written directly (one git process per repo instead of four): fixtures must not inherit
    # the host's core.autocrlf, signing or quotepath settings.
    with open(os.path.join(repo, ".git", "config"), "a", encoding="utf-8") as f:
        f.write("[core]\n\tautocrlf = %s\n\tquotepath = true\n[commit]\n\tgpgsign = false\n" % autocrlf)
    return repo


def build(cases, repo=None):
    """Materialise ``cases`` into one repo. Returns (repo, base_commit)."""
    repo = repo or init_repo()
    write(repo, "README.txt", b"fixture\n")
    for c in cases:
        if c["kind"] in ("added", "removed", "moved"):
            write(repo, c["path"], encode(c.get("old", ""), c.get("enc")))
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "base")
    base = git(repo, "rev-parse", "HEAD").stdout.decode().strip()
    for c in cases:
        if c["kind"] == "moved":
            os.remove(os.path.join(repo, *c["path"].split("/")))
            write(repo, c["new_path"], encode(c["new"], c.get("enc")))
        else:
            write(repo, c["path"], encode(c["new"], c.get("enc")))
    return repo, base


def remove(repo):
    def onerr(func, path, _exc):
        os.chmod(path, 0o700)
        func(path)
    if sys.version_info >= (3, 12):
        shutil.rmtree(repo, onexc=onerr)
    else:
        shutil.rmtree(repo, onerror=onerr)
