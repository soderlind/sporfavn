"""Optional history: the data folder as a git repository, with a commit for every change.

Turned on with `sporfavn --git-init`. After that, the store commits automatically when
`<home>/.git` exists. `sync` pulls and pushes changes through the user's own remote.
Errors here never stop a save; they are only written to stderr.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

GITIGNORE = "# Derived and local; rebuilt from notes/.\nindex.sqlite*\n*.tmp\ntrash/\n"
TIMEOUT = 30


def enabled(home: Path) -> bool:
    return (home / ".git").exists()


def _git(home: Path, *args: str, timeout: int = TIMEOUT) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(home), *args], capture_output=True, text=True, timeout=timeout, check=False
    )


def init(home: Path) -> str:
    if enabled(home):
        return f"{home} is already a git repository."
    result = _git(home, "init", "-q")
    if result.returncode != 0:
        raise RuntimeError(result.stderr.strip() or "git init failed")
    (home / ".gitignore").write_text(GITIGNORE, encoding="utf-8")
    commit(home, "Sporfavn: start history")
    return f"Started history in {home}. Every change is now committed automatically."


def commit(home: Path, message: str) -> None:
    if not enabled(home):
        return
    try:
        _git(home, "add", "-A")
        result = _git(
            home,
            "-c", "user.name=Sporfavn",
            "-c", "user.email=sporfavn@localhost",
            "commit", "-q", "--no-verify", "-m", message,
        )
        # "nothing to commit" is not an error.
        if result.returncode not in (0, 1):
            print(f"sporfavn: git commit failed: {result.stderr.strip()}", file=sys.stderr)
    except (OSError, subprocess.SubprocessError) as exc:
        print(f"sporfavn: git commit failed: {exc}", file=sys.stderr)


def sync(home: Path) -> str:
    """Pull and push changes through the `origin` remote. Notes have random IDs, so conflicts are rare."""
    if not enabled(home):
        raise RuntimeError("History is not turned on. Run `sporfavn --git-init` first.")
    if not _git(home, "remote", "get-url", "origin").stdout.strip():
        raise RuntimeError(f"No remote. Add a private remote: git -C {home} remote add origin <url>")
    commit(home, "Sporfavn: local changes")
    branch = _git(home, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip() or "main"
    remote_has_branch = _git(home, "ls-remote", "--exit-code", "--heads", "origin", branch).returncode == 0
    if remote_has_branch:
        pull = _git(home, "pull", "-q", "--rebase", "origin", branch)
        if pull.returncode != 0:
            _git(home, "rebase", "--abort")
            raise RuntimeError(f"Could not pull changes: {pull.stderr.strip()}. Resolve the conflict in {home} manually.")
    push = _git(home, "push", "-q", "-u", "origin", branch)
    if push.returncode != 0:
        raise RuntimeError(f"Could not push changes: {push.stderr.strip()}")
    return f"Synced {home} with origin/{branch}."
