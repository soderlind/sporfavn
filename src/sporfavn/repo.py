"""Repo IDs: from a folder or a git remote to a stable, canonical repository name.

- `normalize_repo` makes IDs stable: `git@github.com:Owner/Repo.git` -> `github.com/owner/repo`.
- `detect_repo` asks git which repository a folder belongs to.
- `RepoIds` follows `<home>/aliases.json` to the canonical ID and decides which
  repositories a tool call is about when the workspace has several.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path

Repos = str | Sequence[str] | None
Git = Callable[..., "str | None"]

_SCP_LIKE = re.compile(r"^[\w.-]+@([\w.-]+):(.+)$")
# Repo IDs are written unquoted in the front matter, so a line break could inject fields such as `scope: shared`.
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f\u2028\u2029]")


def normalize_repo(repo: str | None) -> str | None:
    """Make repo IDs stable: `git@github.com:Owner/Repo.git` -> `github.com/owner/repo`."""
    if repo is None:
        return None
    value = repo.strip()
    if not value:
        return None
    m = _SCP_LIKE.match(value)
    if m:
        value = f"{m.group(1)}/{m.group(2)}"
    value = re.sub(r"^[a-z+]+://", "", value, flags=re.IGNORECASE)
    value = re.sub(r"^[^/@]+@", "", value)  # user@ in URL
    value = value.strip("/")
    if value.endswith(".git"):
        value = value[:-4]
    value = value.lower()
    if not value or _CONTROL.search(value) or any(part in ("", ".", "..") for part in value.split("/")):
        raise ValueError(f"Invalid repo ID: {repo!r}")
    return value


def owner_of(repo: str | None) -> str | None:
    """`github.com/owner/repo` -> `github.com/owner/*`. Local repositories have no owner."""
    repo = normalize_repo(repo)
    if not repo or repo.startswith("local/"):
        return None
    parts = repo.split("/")
    return "/".join(parts[:-1]) + "/*" if len(parts) >= 3 else None


def normalize_owner(value: str | None) -> str | None:
    if not value:
        return None
    value = value.strip()
    base = normalize_repo(value[:-2] if value.endswith("/*") else value)
    return f"{base}/*" if base and not base.startswith("local") and "/" in base else None


def _git(cwd: Path, *args: str) -> str | None:
    try:
        out = subprocess.run(
            ["git", "-C", str(cwd), *args],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    value = out.stdout.strip()
    return value if out.returncode == 0 and value else None


def detect_repo(workspace: Path | str, git: Git = _git, *, require_worktree: bool = False) -> str | None:
    """`origin` (or the first remote) gives e.g. `github.com/owner/repo`.

    Without a remote, `local/<folder name>` is used for the git root or the working folder.
    Returns None for missing folders and, with require_worktree, outside Git worktrees.
    Aliases are not applied; see `RepoIds.detect`.
    """
    path = Path(workspace).expanduser()
    if not path.is_dir():
        return None
    path = path.resolve()
    toplevel = git(path, "rev-parse", "--show-toplevel") if require_worktree else None
    if require_worktree and not toplevel:
        return None

    remotes = (git(path, "remote") or "").split()
    if remotes:
        remote = "origin" if "origin" in remotes else remotes[0]
        url = git(path, "remote", "get-url", remote)
        if url:
            try:
                return normalize_repo(url)
            except ValueError:
                pass

    toplevel = toplevel or git(path, "rev-parse", "--show-toplevel")
    root = Path(toplevel) if toplevel else path
    return normalize_repo(f"local/{root.name}")


@dataclass
class Aliases:
    """The contents of `aliases.json`: old repo ID -> new repo ID, plus the raw text to detect changes."""

    mapping: dict[str, str] = field(default_factory=dict)
    raw: str = ""

    def resolve(self, repo: str | None) -> str | None:
        """Follow aliases from an already normalized repo ID. Cycles stop where they loop."""
        seen: set[str] = set()
        while repo in self.mapping and repo not in seen:
            seen.add(repo)
            repo = self.mapping[repo]
        return repo


class RepoIds:
    def __init__(self, home: Path, git: Git = _git) -> None:
        self.aliases_path = home / "aliases.json"
        self._git = git

    def aliases(self) -> Aliases:
        """Read `aliases.json`. An invalid file counts as empty, with a warning."""
        try:
            raw = self.aliases_path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return Aliases()
        try:
            data = json.loads(raw)
            if not isinstance(data, dict):
                raise ValueError("must be a JSON object")
            mapping = {}
            for old, new in data.items():
                old_id, new_id = normalize_repo(str(old)), normalize_repo(str(new))
                if old_id and new_id and old_id != new_id:
                    mapping[old_id] = new_id
        except ValueError as exc:
            print(f"sporfavn: ignoring {self.aliases_path}: {exc}", file=sys.stderr)
            return Aliases(raw=raw)
        return Aliases(mapping, raw)

    def canonical(self, repo: str | None) -> str | None:
        """Normalize a repo ID and follow aliases to the canonical ID."""
        return self.aliases().resolve(normalize_repo(repo))

    def canonical_all(self, repos: Repos) -> list[str]:
        """Canonical IDs without duplicates, in the order given."""
        items = [repos] if repos is None or isinstance(repos, str) else list(repos)
        aliases = self.aliases()
        out: list[str] = []
        for item in items:
            repo = aliases.resolve(normalize_repo(item))
            if repo and repo not in out:
                out.append(repo)
        return out

    def detect(self, folder: Path | str) -> str | None:
        """The canonical repo ID of a folder."""
        return self.canonical(detect_repo(folder, self._git))

    def for_tool(self, explicit: str | None, workspace: Sequence[str]) -> list[str]:
        """The repositories a read should see: the explicit one, otherwise all in the workspace."""
        repo = self.canonical(explicit)
        return [repo] if repo else self.canonical_all(workspace)

    def for_save(self, explicit: str | None, workspace: Sequence[str], allow_none: bool = False) -> str | None:
        """The repository a save belongs to: the explicit one, otherwise the only one in the workspace.

        With several workspace repositories and no explicit one, the caller must choose,
        unless `allow_none` (e.g. for shared memories, which need no repository).
        """
        repo = self.canonical(explicit)
        if repo:
            return repo
        if len(workspace) == 1:
            return self.canonical(workspace[0])
        if len(workspace) > 1 and not allow_none:
            raise ValueError(
                "The workspace has multiple repos (" + ", ".join(workspace) + "). Pass the repo the memory applies to."
            )
        return None
