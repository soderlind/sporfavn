"""Repo ID from git in a working folder."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from sporfavn.repo import RepoIds, detect_repo


def git(*args: str) -> None:
    subprocess.run(["git", *args], check=True, capture_output=True)


@pytest.mark.parametrize(
    "url",
    ["git@github.com:Owner/Repo.git", "https://github.com/owner/repo", "ssh://git@github.com/owner/repo.git"],
)
def test_origin_remote(tmp_path: Path, url: str) -> None:
    git("init", "-q", str(tmp_path))
    git("-C", str(tmp_path), "remote", "add", "origin", url)
    assert detect_repo(tmp_path) == "github.com/owner/repo"


def test_first_remote_when_no_origin(tmp_path: Path) -> None:
    git("init", "-q", str(tmp_path))
    git("-C", str(tmp_path), "remote", "add", "upstream", "https://gitlab.com/group/project.git")
    assert detect_repo(tmp_path) == "gitlab.com/group/project"


def test_subfolder_of_repo_without_remote(tmp_path: Path) -> None:
    root = tmp_path / "My-Repo"
    sub = root / "src" / "package"
    sub.mkdir(parents=True)
    git("init", "-q", str(root))
    assert detect_repo(sub) == "local/my-repo"


def test_plain_folder_and_missing_folder(tmp_path: Path) -> None:
    folder = tmp_path / "Notes"
    folder.mkdir()
    assert detect_repo(folder) == "local/notes"
    assert detect_repo(tmp_path / "missing") is None


def test_detect_follows_aliases_with_fake_git(tmp_path: Path) -> None:
    def fake_git(cwd: Path, *args: str) -> str | None:
        return {("remote",): "origin", ("remote", "get-url", "origin"): "git@github.com:Owner/Old.git"}.get(args)

    repos = RepoIds(tmp_path, git=fake_git)
    assert repos.detect(tmp_path) == "github.com/owner/old"
    repos.aliases_path.write_text('{"github.com/owner/old": "github.com/owner/new"}', encoding="utf-8")
    assert repos.detect(tmp_path) == "github.com/owner/new"


def test_save_needs_explicit_repo_when_workspace_is_ambiguous(tmp_path: Path) -> None:
    repos = RepoIds(tmp_path)
    assert repos.for_save(None, ["github.com/a/x"]) == "github.com/a/x"
    assert repos.for_save("github.com/a/y", ["github.com/a/x", "github.com/a/z"]) == "github.com/a/y"
    assert repos.for_save(None, ["github.com/a/x", "github.com/a/z"], allow_none=True) is None
    with pytest.raises(ValueError, match="multiple repos"):
        repos.for_save(None, ["github.com/a/x", "github.com/a/z"])
