"""End to end through MCP: in-process for speed, plus one stdio smoke test of the real binary."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from mcp import Client, StdioServerParameters, types
from mcp.server.mcpserver import MCPServer

from sporfavn.policy import RESOLVE_SIMILAR, SILENT_SAVES, SavePolicy
from sporfavn.server import WorkspaceRepo, build_server
from sporfavn.store import Store

REPO_A = "github.com/example/repo-a"
REPO_B = "github.com/example/repo-b"
SPORFAVN = str(Path(sys.executable).with_name("sporfavn"))


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


def serve(home: Path, workspace: str | Path | None = None, confirm_shared: bool = True) -> MCPServer:
    """A fresh server, built like `sporfavn --serve` does; each call is a new session."""
    store = Store(home)
    return build_server(
        store, WorkspaceRepo(str(workspace) if workspace else None), SavePolicy(store, confirm_shared=confirm_shared)
    )


def answering(confirm: bool, prompts: list[str] | None = None) -> Any:
    """Elicitation callback that answers the way the user would in VS Code."""

    async def callback(context: Any, params: types.ElicitRequestParams) -> types.ElicitResult:
        if prompts is not None:
            prompts.append(params.message)
        return types.ElicitResult(action="accept", content={"confirm": confirm})

    return callback


async def call(client: Client, tool: str, **args: Any) -> dict[str, Any]:
    result = await client.call_tool(tool, args)
    assert not result.is_error, result.content
    assert result.structured_content is not None
    return result.structured_content


async def call_error(client: Client, tool: str, **args: Any) -> str:
    result = await client.call_tool(tool, args)
    assert result.is_error
    return " ".join(getattr(c, "text", "") for c in result.content)


def ids(search_result: dict[str, Any]) -> set[str]:
    return {hit["id"] for hit in search_result["results"]}


@pytest.mark.anyio
async def test_shared_and_local_notes_across_repos(tmp_path: Path) -> None:
    home = tmp_path / "sporfavn-home"

    # Session 1: from repo A, save one shared and one project-local note.
    prompts: list[str] = []
    async with Client(serve(home), elicitation_callback=answering(True, prompts)) as client:
        tools = {t.name for t in (await client.list_tools()).tools}
        assert {"save_note", "search_notes", "get_note"} <= tools

        shared = await call(
            client,
            "save_note",
            title="Commit messages in Norwegian",
            content="The user wants commit messages in Norwegian Bokmål, in the imperative.",
            scope="shared",
            repo=REPO_A,
            source="conversation",
        )
        local = await call(
            client,
            "save_note",
            title="Test command in repo A",
            content="Run the tests in repo A with `make test-integration`.",
            repo=REPO_A,
            source="Makefile",
        )
        assert shared["scope"] == "shared" and shared["repo"] is None and shared["origin"] == REPO_A
        assert len(prompts) == 1 and "Commit messages in Norwegian" in prompts[0] and REPO_A in prompts[0]
        assert local["scope"] == "repo" and local["repo"] == REPO_A

        found = await call(client, "search_notes", query="commit tests", repo=REPO_A)
        assert ids(found) == {shared["id"], local["id"]}

        err = await call_error(client, "save_note", title="x", content="y", scope="repo")
        assert "repo ID" in err

    assert (home / "notes" / f"{shared['id']}.md").is_file()

    # Session 2: a new server, as if started from repo B.
    async with Client(serve(home)) as client:
        found = await call(client, "search_notes", query="commit", repo=REPO_B)
        assert ids(found) == {shared["id"]}
        hit = found["results"][0]
        assert hit["scope"] == "shared" and hit["source"] == "conversation" and hit["origin"] == REPO_A
        assert "«commit»" in hit["snippet"].lower()

        note = await call(client, "get_note", id=shared["id"], repo=REPO_B)
        assert note["content"] == "The user wants commit messages in Norwegian Bokmål, in the imperative."

        assert ids(await call(client, "search_notes", query="tests make", repo=REPO_B)) == set()
        assert "not found" in await call_error(client, "get_note", id=local["id"], repo=REPO_B)

        # Without a repo ID: only shared memories.
        assert ids(await call(client, "search_notes", query="commit tests")) == {shared["id"]}
        assert "not found" in await call_error(client, "get_note", id=local["id"])

    # Session 3: the repo ID decides the scope, not where the server runs.
    async with Client(serve(home)) as client:
        assert ids(await call(client, "search_notes", query="tests", repo=REPO_A)) == {local["id"]}
        note = await call(client, "get_note", id=local["id"], repo="git@github.com:Example/repo-a.git")
        assert note["source"] == "Makefile"

        updated = await call(
            client,
            "save_note",
            id=local["id"],
            title="Test command in repo A",
            content="Run the tests in repo A with `uv run pytest`.",
            repo=REPO_A,
        )
        assert updated == {**updated, "id": local["id"], "status": "updated"}
        note = await call(client, "get_note", id=local["id"], repo=REPO_A)
        assert "uv run pytest" in note["content"]

        # Another repo cannot overwrite repo A's note.
        await call_error(client, "save_note", id=local["id"], title="hijack", content="x", repo=REPO_B)


@pytest.mark.anyio
@pytest.mark.parametrize("mode", ["auto", "legacy"])
async def test_shared_save_requires_confirmation(tmp_path: Path, mode: str) -> None:
    home = tmp_path / "home"
    notes = home / "notes"
    args = dict(title="Shared rule", content="Always tabs.", scope="shared", repo=REPO_A)

    async with Client(serve(home), mode=mode, elicitation_callback=answering(False)) as client:
        assert "did not confirm" in await call_error(client, "save_note", **args)
    assert not notes.exists() or list(notes.glob("*.md")) == []

    # Without confirmation support, shared saves are rejected, but repo saves work.
    async with Client(serve(home), mode=mode) as client:
        assert "SPORFAVN_CONFIRM_SHARED" in await call_error(client, "save_note", **args)
        await call(client, "save_note", title="Local rule", content="Always tabs here.", repo=REPO_A)
    assert len(list(notes.glob("*.md"))) == 1

    prompts: list[str] = []
    async with Client(serve(home), mode=mode, elicitation_callback=answering(True, prompts)) as client:
        saved = await call(client, "save_note", **args)
        assert saved["scope"] == "shared" and len(prompts) == 1

        # Validation errors come before the question, so the user is not asked in vain.
        bad = {**args, "content": "Token: ghp_" + "a1B2" * 9}
        assert "secret" in await call_error(client, "save_note", **bad)
        assert len(prompts) == 1

        # Updating without a scope keeps the note shared, so it needs confirmation too.
        update = dict(id=saved["id"], title="Shared rule", content="x" * 600, repo=REPO_B)
        assert (await call(client, "save_note", **update))["scope"] == "shared"
        assert len(prompts) == 2 and prompts[1].startswith("Update") and "100 more characters" in prompts[1]

    # The client cannot confirm: the shared note is left alone instead of being moved to repo B.
    async with Client(serve(home), mode=mode) as client:
        assert "Leave it unchanged" in await call_error(client, "save_note", **update)
        assert (await call(client, "get_note", id=saved["id"]))["scope"] == "shared"

    async with Client(serve(home, confirm_shared=False), mode=mode) as client:
        await call(client, "save_note", **args)
    assert len(list(notes.glob("*.md"))) == 3


@pytest.mark.anyio
async def test_tool_annotations(tmp_path: Path) -> None:
    async with Client(serve(tmp_path / "home")) as client:
        listed = {t.name: t for t in (await client.list_tools()).tools}
    tools = {name: t.annotations for name, t in listed.items()}
    assert all("confirmation" not in t.input_schema["properties"] for t in listed.values())
    assert all("roots" not in t.input_schema["properties"] for t in listed.values())
    assert tools["search_notes"].read_only_hint is True
    assert tools["get_note"].read_only_hint is True
    assert tools["save_note"].read_only_hint is False


@pytest.mark.anyio
async def test_workspace_repo_is_default(tmp_path: Path) -> None:
    home = tmp_path / "home"
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    subprocess.run(["git", "init", "-q", str(workspace)], check=True)
    subprocess.run(
        ["git", "-C", str(workspace), "remote", "add", "origin", "git@github.com:Example/repo-a.git"], check=True
    )

    # cwd is another folder; SPORFAVN_WORKSPACE (${workspaceFolder} in VS Code) is what counts.
    async with Client(serve(home, workspace)) as client:
        saved = await call(client, "save_note", title="Build step", content="Build with `just build`.")
        assert saved["repo"] == REPO_A and saved["auto"] is False and saved["similar"] == []

        # Automatic saves are marked, and similar notes are shown to avoid duplicates.
        dup = await call(client, "save_note", title="Build step for release", content="Same.", auto=True)
        assert dup["auto"] is True and [n["id"] for n in dup["similar"]] == [saved["id"]]
        assert dup["similar"][0]["auto"] is False and "just" in dup["similar"][0]["snippet"]
        assert dup["resolve_similar"] == RESOLVE_SIMILAR and "resolve_similar" not in saved
        again = await call(client, "save_note", id=dup["id"], title="Build step for release", content="Same.", auto=True)
        assert again["similar"] and "resolve_similar" not in again

        # Changing shared notes needs the user, so nothing is suggested when only those are similar.
        Store(home).save(title="Deploy checklist", content="Shared.", scope="shared", repo=REPO_B)
        related = await call(client, "save_note", title="Deploy checklist here", content="Local.", auto=True)
        assert [n["scope"] for n in related["similar"]] == ["shared"] and "resolve_similar" not in related
        assert (await call(client, "get_note", id=dup["id"]))["auto"] is True
        assert (await call(client, "save_note", id=dup["id"], title="Release", content="Removed."))["status"] == "updated"

        found = await call(client, "search_notes", query="build step")
        assert found["repo"] == REPO_A and ids(found) == {saved["id"]}
        assert (await call(client, "get_note", id=saved["id"]))["repo"] == REPO_A

        # An explicit repo wins over the workspace.
        assert ids(await call(client, "search_notes", query="build step", repo=REPO_B)) == set()

    # An unresolved variable (no folder open in VS Code) means only shared memories.
    async with Client(serve(home, "${workspaceFolder}")) as client:
        found = await call(client, "search_notes", query="build")
        assert found["repo"] is None and ids(found) == set()


def roots_of(*paths: Path) -> Any:
    async def callback(context: Any) -> types.ListRootsResult:
        return types.ListRootsResult(roots=[types.Root(uri=p.as_uri()) for p in paths])

    return callback


@pytest.mark.anyio
@pytest.mark.parametrize("mode", ["auto", "legacy"])
async def test_workspace_repo_from_client_roots(tmp_path: Path, mode: str) -> None:
    home = tmp_path / "home"
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    subprocess.run(["git", "init", "-q", str(workspace)], check=True)
    subprocess.run(
        ["git", "-C", str(workspace), "remote", "add", "origin", "https://github.com/example/repo-a.git"], check=True
    )
    other = tmp_path / "other"
    other.mkdir()
    subprocess.run(["git", "init", "-q", str(other)], check=True)
    subprocess.run(["git", "-C", str(other), "remote", "add", "origin", "https://github.com/example/repo-b.git"], check=True)

    # VS Code does not resolve ${workspaceFolder} in the user's mcp.json; roots provide the folder.
    async with Client(
        serve(home, "${workspaceFolder}"), mode=mode, list_roots_callback=roots_of(workspace)
    ) as client:
        saved = await call(client, "save_note", title="Test command", content="Run `uv run pytest`.")
        assert saved["repo"] == REPO_A
        assert (await call(client, "search_notes", query="test command"))["repo"] == REPO_A

    # Several root folders with different repos: search covers all, saving requires a repo.
    async with Client(
        serve(home, "${workspaceFolder}"),
        mode=mode,
        list_roots_callback=roots_of(workspace, other),
        elicitation_callback=answering(True),
    ) as client:
        found = await call(client, "search_notes", query="test command")
        assert found["repo"] is None and found["repos"] == [REPO_A, REPO_B] and ids(found) == {saved["id"]}
        assert "multiple repos" in await call_error(client, "save_note", title="Where?", content="Unclear repo.")
        other_note = await call(client, "save_note", title="Lint", content="Run ruff.", repo=REPO_B)
        listed = await call(client, "list_notes")
        assert {n["id"] for n in listed["notes"]} == {saved["id"], other_note["id"]}

        # Updates need no repo, since the note knows where it belongs. Moving a note still does.
        for scope, repo in (("repo", REPO_B), ("owner", "github.com/example/*"), ("shared", None)):
            note = Store(home).save(title="Rule", content="v1", scope=scope, repo=REPO_B)
            updated = await call(client, "save_note", id=note.id, title="Rule", content="v2")
            assert (updated["scope"], updated["repo"], updated["origin"]) == (scope, repo, note.origin)
        (home / "notes" / "by-hand.md").write_text(
            "---\ntitle: By hand\nscope: owner\nrepo: github.com/example/*\n---\n\nNo origin.\n", encoding="utf-8"
        )
        updated = await call(client, "save_note", id="by-hand", title="By hand", content="v2")
        assert (updated["repo"], updated["origin"]) == ("github.com/example/*", REPO_A)
        error = await call_error(client, "save_note", id=note.id, title="Rule", content="v3", scope="repo")
        assert "multiple repos" in error


@pytest.mark.anyio
async def test_list_delete_tags_owner_and_prompts(tmp_path: Path) -> None:
    home = tmp_path / "home"
    prompts: list[str] = []
    async with Client(serve(home), elicitation_callback=answering(True, prompts)) as client:
        names = {t.name for t in (await client.list_tools()).tools}
        assert {"list_notes", "delete_note"} <= names
        listed_prompts = {p.name for p in (await client.list_prompts()).prompts}
        assert listed_prompts == {"remember", "what-do-you-know-about-this-repo", "summarize-and-remember"}
        remember = await client.get_prompt("remember", {"what": "Use pnpm"})
        assert "Use pnpm" in remember.messages[0].content.text
        assert SILENT_SAVES in remember.messages[0].content.text
        summary = await client.get_prompt("summarize-and-remember")
        text = summary.messages[0].content.text
        assert "this conversation" in text and "auto=true" in text
        assert SILENT_SAVES in text and "without a reply" in text

        tagged = await call(client, "save_note", title="CI", content="GitHub Actions.", repo=REPO_A, tags=["CI"])
        assert tagged["tags"] == ["ci"]
        owner = await call(client, "save_note", title="License", content="MIT everywhere.", repo=REPO_A, scope="owner")
        assert owner["repo"] == "github.com/example/*" and len(prompts) == 1 and "all repos under" in prompts[0]

        # The owner memory is visible in the sibling repo; the repo memory is not.
        assert ids(await call(client, "search_notes", query="MIT", repo=REPO_B)) == {owner["id"]}
        listed = await call(client, "list_notes", repo=REPO_A, tag="ci")
        assert [n["id"] for n in listed["notes"]] == [tagged["id"]]

        assert (await call(client, "delete_note", id=tagged["id"], repo=REPO_A))["status"] == "deleted"
        assert "not found" in await call_error(client, "get_note", id=tagged["id"], repo=REPO_A)


@pytest.mark.anyio
@pytest.mark.parametrize("scope", ["shared", "owner"])
async def test_removing_a_cross_repo_note_requires_confirmation(tmp_path: Path, scope: str) -> None:
    home = tmp_path / "home"
    note = Store(home).save(title="Rule", content="Always tabs.", scope=scope, repo=REPO_A)
    local = Store(home).save(title="Local", content="Only here.", repo=REPO_B)
    delete = dict(id=note.id, repo=REPO_B)
    # Limiting it to one repo takes it away from the others, so it must not be a way around the question.
    limit = dict(id=note.id, title="Rule", content="Always tabs.", scope="repo", repo=REPO_B)

    prompts: list[str] = []
    async with Client(serve(home), elicitation_callback=answering(False, prompts)) as client:
        assert "not deleted" in await call_error(client, "delete_note", **delete)
        assert "did not confirm" in await call_error(client, "save_note", **limit)
        assert len(prompts) == 2 and "Always tabs." in prompts[0] and "Until now it applied to all" in prompts[1]

    async with Client(serve(home)) as client:
        assert "Leave it unchanged" in await call_error(client, "delete_note", **delete)
        assert "Leave it unchanged" in await call_error(client, "save_note", **limit)
        assert (await call(client, "get_note", **delete))["scope"] == scope
        # Repo notes are still deleted without a question.
        assert (await call(client, "delete_note", id=local.id, repo=REPO_B))["status"] == "deleted"

    async with Client(serve(home), elicitation_callback=answering(True)) as client:
        assert (await call(client, "delete_note", **delete))["status"] == "deleted"


@pytest.mark.anyio
@pytest.mark.parametrize("mode", ["auto", "legacy"])
@pytest.mark.parametrize("tool", ["delete_note", "save_note"])
async def test_answer_does_not_apply_to_a_note_changed_while_asking(tmp_path: Path, mode: str, tool: str) -> None:
    home = tmp_path / "home"
    store = Store(home)
    # The change comes after the preview ends, so the visible text of the question stays the same.
    note = store.save(title="Rule", content="x" * 600 + "old", scope="shared", repo=REPO_A)
    asked: list[str] = []

    async def callback(context: Any, params: types.ElicitRequestParams) -> types.ElicitResult:
        asked.append(params.message)
        if len(asked) == 1:
            store.save(note_id=note.id, title="Rule", content="x" * 600 + "new", scope="shared", repo=REPO_A)
        return types.ElicitResult(action="accept", content={"confirm": len(asked) == 1})

    args = {} if tool == "delete_note" else dict(title="Rule", content="mine")
    async with Client(serve(home), mode=mode, elicitation_callback=callback) as client:
        error = await call_error(client, tool, id=note.id, repo=REPO_A, **args)
    # The newer protocol asks again; the older one cannot, so the change is refused.
    assert ("did not confirm" in error and len(asked) == 2) or ("was changed" in error and len(asked) == 1)
    assert store.get(note.id, repo=REPO_A).content.endswith("new")


@pytest.mark.anyio
@pytest.mark.parametrize("tool", ["delete_note", "save_note"])
async def test_note_shared_after_the_check_still_needs_confirmation(tmp_path: Path, tool: str) -> None:
    class RacingStore(Store):
        """Another session makes the note shared after the check, right before the write."""

        def share(self) -> None:
            Store(self.home).save(note_id=note.id, title="Rule", content="Shared now.", scope="shared", repo=REPO_A)

        def save(self, **kwargs: Any) -> Any:
            if not kwargs.get("dry_run"):
                self.share()
            return super().save(**kwargs)

        def delete(self, *args: Any, **kwargs: Any) -> Any:
            self.share()
            return super().delete(*args, **kwargs)

    note = Store(tmp_path).save(title="Rule", content="Local.", repo=REPO_A)
    store = RacingStore(tmp_path)
    args = {} if tool == "delete_note" else dict(title="Rule", content="mine")
    async with Client(build_server(store)) as client:
        assert "was changed" in await call_error(client, tool, id=note.id, repo=REPO_A, **args)
    assert store.get(note.id).content == "Shared now."


@pytest.mark.anyio
async def test_ignored_repo_skips_auto_saves(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    (home / "ignore").write_text("github.com/example/repo-a\n", encoding="utf-8")
    async with Client(serve(home)) as client:
        skipped = await call(client, "save_note", title="Auto", content="x", repo=REPO_A, auto=True)
        assert skipped["status"] == "ignored"
        manual = await call(client, "save_note", title="Manual", content="The user asked for it.", repo=REPO_A)
        assert manual["status"] == "created"
    assert len(list((home / "notes").glob("*.md"))) == 1


@pytest.mark.anyio
async def test_stdio_smoke(tmp_path: Path) -> None:
    """The installed binary serves over stdio and reads its settings from the environment."""
    home = tmp_path / "home"
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    subprocess.run(["git", "init", "-q", str(workspace)], check=True)
    subprocess.run(["git", "-C", str(workspace), "remote", "add", "origin", f"https://{REPO_A}.git"], check=True)
    env = {"SPORFAVN_HOME": str(home), "SPORFAVN_WORKSPACE": str(workspace), "SPORFAVN_CONFIRM_SHARED": "off"}
    params = StdioServerParameters(command=SPORFAVN, env={**os.environ, **env}, cwd=tmp_path)
    async with Client(params) as client:
        local = await call(client, "save_note", title="Build", content="Build with `just build`.")
        shared = await call(client, "save_note", title="Tabs", content="Always tabs.", scope="shared")
        assert local["repo"] == REPO_A and shared["scope"] == "shared"
        assert ids(await call(client, "search_notes", query="build tabs")) == {local["id"], shared["id"]}
    assert len(list((home / "notes").glob("*.md"))) == 2
