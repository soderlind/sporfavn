"""The files are the source of truth: hand edits, deletion and rebuilding the index."""

from __future__ import annotations

import argparse
import io
import json
import os
import re
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from sporfavn import history
from sporfavn.cli import doctor, main, parse_period, review, versions
from sporfavn.guard import find_secret
from sporfavn.policy import SavePolicy
from sporfavn.ranking import HybridRanker
from sporfavn.repo import normalize_repo
from sporfavn.store import NoteChanged, NoteNotFound, Store

REPO = "github.com/owner/repo"


@pytest.fixture
def store(tmp_path: Path) -> Store:
    return Store(tmp_path / "home")


def hit_ids(store: Store, query: str, repo: str | None = REPO) -> set[str]:
    return {h.id for h in store.search(query, repo=repo)}


def test_manual_edit_is_reflected_in_search(store: Store) -> None:
    note = store.save(title="Database choice", content="We use PostgreSQL in production.", repo=REPO)
    path = store.path_for(note.id)

    path.write_text(path.read_text().replace("PostgreSQL", "SQLite and Litestream"), encoding="utf-8")

    assert hit_ids(store, "PostgreSQL") == set()
    assert hit_ids(store, "litestream") == {note.id}
    assert "Litestream" in store.get(note.id, repo=REPO).content


def test_manual_scope_change_is_reflected(store: Store) -> None:
    note = store.save(title="Code style", content="Prefers small functions.", repo=REPO)
    path = store.path_for(note.id)
    text = path.read_text().replace("scope: repo", "scope: shared").replace(f"repo: {REPO}\n", "")
    path.write_text(text, encoding="utf-8")

    assert hit_ids(store, "functions", repo=None) == {note.id}


def test_manual_delete_is_reflected(store: Store) -> None:
    keep = store.save(title="Keep", content="This note about coffee stays.", scope="shared")
    gone = store.save(title="Delete", content="This note about coffee is deleted.", scope="shared")

    store.path_for(gone.id).unlink()

    assert hit_ids(store, "coffee") == {keep.id}
    with pytest.raises(NoteNotFound):
        store.get(gone.id, repo=REPO)


def test_handwritten_note_is_indexed(store: Store) -> None:
    # The Norwegian title is deliberate: it checks that non-ASCII text survives parsing.
    (store.notes_dir / "my-own-note.md").write_text(
        "---\nid: my-own-note\ntitle: Skrevet for hånd\nscope: shared\n---\n\nAlways check the license first.\n",
        encoding="utf-8",
    )
    assert hit_ids(store, "license") == {"my-own-note"}
    assert store.get("my-own-note").title == "Skrevet for hånd"


def test_invalid_file_is_skipped_but_kept(store: Store) -> None:
    good = store.save(title="Valid", content="A valid note about cheese.", scope="shared")
    broken = store.notes_dir / "broken.md"
    broken.write_text("no front matter about cheese here", encoding="utf-8")

    assert hit_ids(store, "cheese") == {good.id}
    assert store.sync().invalid == ["broken"]
    assert broken.exists()


def test_rebuild_from_files_loses_nothing(store: Store) -> None:
    saved = [
        store.save(title="Shared", content="Shared memory about tabs.", scope="shared"),
        store.save(title="Local", content="Local memory about tabs.", repo=REPO, source="https://example.com"),
        store.save(title="Other repo", content="Other memory about tabs.", repo="github.com/owner/other"),
    ]
    before = {p.name: p.read_bytes() for p in store.notes_dir.glob("*.md")}

    store.db_path.unlink()
    for suffix in ("-wal", "-shm"):
        Path(f"{store.db_path}{suffix}").unlink(missing_ok=True)

    # The command from the README, in a separate process.
    out = subprocess.run(
        [str(Path(sys.executable).with_name("sporfavn")), "--reindex"],
        env={"SPORFAVN_HOME": str(store.home), "PATH": ""},
        capture_output=True,
        text=True,
        check=True,
    )
    assert "Indexed 3 of 3" in out.stdout

    assert {p.name: p.read_bytes() for p in store.notes_dir.glob("*.md")} == before
    fresh = Store(store.home)
    assert hit_ids(fresh, "tabs") == {saved[0].id, saved[1].id}
    assert hit_ids(fresh, "tabs", repo="github.com/owner/other") == {saved[0].id, saved[2].id}
    assert fresh.get(saved[1].id, repo=REPO).source == "https://example.com"
    assert fresh.rebuild().total == 3


def test_update_keeps_id_and_created(store: Store) -> None:
    first = store.save(title="Version 1", content="First draft.", repo=REPO)
    second = store.save(note_id=first.id, title="Version 2", content="Second draft.", repo=REPO)

    assert second.id == first.id and second.created == first.created
    assert len(list(store.notes_dir.glob("*.md"))) == 1
    assert store.get(first.id, repo=REPO).title == "Version 2"
    with pytest.raises(NoteNotFound):
        store.save(note_id="does-not-exist", title="x", content="y", repo=REPO)


def test_update_keeps_scope_source_and_origin_when_omitted(store: Store) -> None:
    shared = store.save(title="Rule", content="v1", scope="shared", repo=REPO, source="conversation")
    updated = store.save(note_id=shared.id, title="Rule", content="v2")
    assert (updated.scope, updated.source, updated.origin) == ("shared", "conversation", REPO)
    moved = store.save(note_id=shared.id, title="Rule", content="v3", scope="repo", repo=REPO, source="")
    assert (moved.scope, moved.repo, moved.source) == ("repo", REPO, None)


def test_changed_note_is_not_overwritten_or_deleted(store: Store) -> None:
    note = store.save(title="Rule", content="v1", repo=REPO)
    seen = store.get(note.id, repo=REPO).version
    store.save(note_id=note.id, title="Rule", content="v2", repo=REPO, expected_version=seen)
    with pytest.raises(NoteChanged):
        store.save(note_id=note.id, title="Rule", content="v3", repo=REPO, expected_version=seen)
    with pytest.raises(NoteChanged):
        store.delete(note.id, repo=REPO, expected_version=seen)
    assert store.get(note.id, repo=REPO).content == "v2"


def test_only_one_of_several_concurrent_updates_wins(store: Store) -> None:
    note = store.save(title="Rule", content="start", repo=REPO)
    seen = store.get(note.id, repo=REPO).version

    def update(i: int) -> str | None:
        try:
            other = Store(store.home)  # like another server process
            return other.save(
                note_id=note.id, title="Rule", content=f"v{i}", repo=REPO, expected_version=seen
            ).content
        except NoteChanged:
            return None

    with ThreadPoolExecutor(8) as pool:
        saved = [content for content in pool.map(update, range(8)) if content]
    assert [store.get(note.id, repo=REPO).content] == saved


def test_update_keeps_the_old_version(store: Store) -> None:
    history.init(store.home)
    (store.home / ".gitignore").write_text("index.sqlite*\n", encoding="utf-8")  # from before versions existed
    store.versions_dir.mkdir()  # left behind by an interrupted update
    note = store.save(title="Rule", content="v1", repo=REPO)
    path = store.path_for(note.id)
    path.write_text(path.read_text().replace("v1", "edited by hand"), encoding="utf-8")
    edited = path.read_bytes()
    store.save(note_id=note.id, title="Rule", content="v2", repo=REPO)
    store.save(note_id=note.id, title="Rule", content="v3", repo=REPO)
    longer = store.notes_dir / f"{note.id}-2.md"  # an ID that starts with the other one
    longer.write_bytes(edited)
    store.save(note_id=longer.stem, title="Other", content="x", repo=REPO)

    old = store.versions(note.id)
    assert ["v2" in p.read_text() for p in old] == [True, False] and old[1].read_bytes() == edited
    assert hit_ids(store, "edited") == set()  # old versions are not searched
    tracked = subprocess.run(["git", "-C", str(store.home), "ls-files"], capture_output=True, text=True, check=True)
    assert "versions" not in tracked.stdout

    out = io.StringIO()
    assert versions(store, note.id, out) == 2 and str(old[0]) in out.getvalue()
    path.write_bytes(old[1].read_bytes())  # going back is a plain copy
    assert store.get(note.id, repo=REPO).content == "edited by hand"


def test_line_break_in_repo_cannot_inject_front_matter(store: Store) -> None:
    for line_break in ("\n", "\r", "\u2028"):
        with pytest.raises(ValueError, match="Invalid repo ID"):
            store.save(title="x", content="y", repo=f"{REPO}{line_break}scope: shared")
    assert list(store.notes_dir.iterdir()) == []


def test_unicode_line_separators_roundtrip(store: Store) -> None:
    note = store.save(title="One\u2028title", content="a\x0cb\u2028c\x85d", scope="shared")
    loaded = store.get(note.id)
    assert (loaded.title, loaded.content) == ("One\u2028title", "a\x0cb\u2028c\x85d")


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX permissions and links")
def test_unreadable_files_do_not_block_other_notes(store: Store) -> None:
    good = store.save(title="Valid", content="About cheese.", scope="shared")
    locked = store.save(title="Locked", content="Also about cheese.", scope="shared")
    (store.notes_dir / "folder.md").mkdir()
    (store.notes_dir / "dangling.md").symlink_to(store.home / "missing")
    (store.notes_dir / "Bad name.md").write_text("x", encoding="utf-8")
    path = store.path_for(locked.id)
    future = datetime.now().timestamp() + 1e6  # e.g. copied from a machine with a wrong clock
    os.utime(path, (future, future))
    assert hit_ids(store, "cheese") == {good.id, locked.id}
    path.chmod(0)  # already indexed, and neither mtime nor size changes

    assert hit_ids(store, "cheese") == {good.id}
    report = store.sync()
    assert report.invalid == sorted(["folder", locked.id])
    assert report.skipped == ["Bad name.md", "dangling.md"]

    path.chmod(0o600)
    assert hit_ids(store, "cheese") == {good.id, locked.id}


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX permissions")
@pytest.mark.parametrize("mode", [0o600, 0o000])  # names can be listed but files not opened, and nothing at all
def test_doctor_reports_locked_notes_folder(store: Store, tmp_path: Path, mode: int) -> None:
    note = store.save(title="Valid", content="About cheese.", scope="shared")
    store.notes_dir.chmod(mode)
    try:
        report, out = store.sync(), io.StringIO()
        assert doctor(store, str(tmp_path), out) > 0
    finally:
        store.notes_dir.chmod(0o700)
    assert f"cannot read {store.notes_dir}" in out.getvalue()
    assert report.skipped == ([f"{note.id}.md"] if mode else [])
    assert hit_ids(store, "cheese") == {note.id}


def test_title_with_special_characters_roundtrips(store: Store) -> None:
    note = store.save(title='Colon: and "quotes"', content="Content.", scope="shared", source="a: b")
    loaded = store.get(note.id)
    assert (loaded.title, loaded.source) == ('Colon: and "quotes"', "a: b")


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("github.com/Owner/Repo", "github.com/owner/repo"),
        ("https://github.com/owner/repo.git", "github.com/owner/repo"),
        ("git@github.com:owner/repo.git", "github.com/owner/repo"),
        ("ssh://git@github.com/owner/repo", "github.com/owner/repo"),
        ("  ", None),
    ],
)
def test_normalize_repo(raw: str, expected: str | None) -> None:
    assert normalize_repo(raw) == expected


def test_path_traversal_is_rejected(store: Store) -> None:
    with pytest.raises(ValueError):
        store.get("../index", repo=REPO)
    with pytest.raises(ValueError):
        normalize_repo("github.com/../etc")


@pytest.mark.parametrize(
    "secret",
    [
        "ghp_" + "a1B2" * 9,
        "AKIA" + "ABCDEFGHIJKLMNOP",
        "-----BEGIN OPENSSH PRIVATE KEY-----\nb3BlbnNzaC1rZXk=\n-----END OPENSSH PRIVATE KEY-----",
        "sk-proj-" + "x9" * 20,
        "glpat-" + "a1B2" * 5,
        "npm_" + "a1B2" * 9,
        "pypi-" + "a1B2" * 13,
        "hf_" + "a1" * 17,
        "postgres://app:s3cr3tpw" + "@db.internal/prod",
        "redis://:kj3hfs8" + "@cache:6379",
        "Authorization: Bearer " + "a1B2c3D4" * 4,
        "DB_PASSWORD=" + "Xk29fjkd",
        "password: '" + "winter7!sun'",
        'password="' + 'Xk29fjkd!()"',
        "password=" + "Xk29fjkd()",
        'password="' + 'Xk29.fjkd"',
        "secret: " + "%58k29fjkd",
        "api_key=" + "Xk29fjkd/AbCd1234+z8=",
        "**Password:** " + "Xk29fjkd",
        "postgres://app:" + "%58k29fjkd@db.internal/prod",
        "postgres://app:" + "fjk(d)q@db.internal/prod",
        "Authorization: Bearer " + "Xk29fjkd/AbCd1234",
        '{"api_key": "' + 'q8w7e6r5t4y3"}',
    ],
)
def test_secrets_are_rejected_and_not_written(store: Store, secret: str) -> None:
    with pytest.raises(ValueError, match="secret") as exc:
        store.save(title="Access", content=f"Use this: {secret}", repo=REPO)
    assert secret not in str(exc.value)
    assert list(store.notes_dir.iterdir()) == []


@pytest.mark.parametrize(
    "text",
    [
        "The token is in 1Password under \"GitHub CI\". Use task-list and sk-learn, never password=hunter2 in code.",
        "password: 1Password, vault Team2",
        "Set `API_KEY=$OPENAI_KEY_2` or `token=os.environ['GH_TOKEN_2']` in CI.",
        "token = process.env.TOKEN_V2, secret: ${{ secrets.DEPLOY_KEY_01 }}",
        "ACCESS_TOKEN=GITHUB_TOKEN_2025 and secret_key=./secrets/prod-2025/key1.pem",
        "api_key=your-api-key-123 and password=<at-least-12-chars>",
        "max_tokens=4096 and token_budget: 100000",
        "(password=$DB_PASS_2), `token=${GH_TOKEN_2}`, secret=%API_KEY_2%, password: {db_password_12}",
        "token = getenv('GH_TOKEN_2') or token=settings.auth.token_v2 or secret=load_secret(12)",
        "secret: op://Team2/github-2025/token, private_key: /Users/me/keys/id_2025, 'secret': 'certs/Prod-2025.pem'",
        "password: \"at least 12 characters and 2 digits\"",
        "Local database: postgres://postgres:postgres@localhost:5432/app or mysql://root:root@db/app",
        "Clone with https://user:$TOKEN@github.com/o/r or https://USER:PASSWORD@example.com",
        "Send `Authorization: Bearer <token>`; bearer token-authentication-is-required here.",
    ],
)
def test_ordinary_text_is_not_mistaken_for_secret(store: Store, text: str) -> None:
    store.save(title="Secrets", content=text, repo=REPO)


@pytest.mark.parametrize("part", ["a.", "a-", "a://", "token=A1_", "bearer ", "secret={", "password=/a"])
def test_secret_check_is_fast_on_long_text(part: str) -> None:
    start = time.perf_counter()
    find_secret(part * 50_000)
    assert time.perf_counter() - start < 2  # milliseconds in practice; quadratic patterns take 10 s or more


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX permissions")
def test_new_home_and_notes_are_private(tmp_path: Path) -> None:
    store = Store(tmp_path / "new-home")
    note = store.save(title="Private", content="Just for me.", scope="shared")
    assert store.home.stat().st_mode & 0o777 == 0o700
    assert store.notes_dir.stat().st_mode & 0o777 == 0o700
    assert store.path_for(note.id).stat().st_mode & 0o777 == 0o600
    assert store.db_path.stat().st_mode & 0o777 == 0o600


def test_shared_note_records_origin(store: Store) -> None:
    note = store.save(title="Shared", content="Applies everywhere.", scope="shared", repo="git@github.com:Owner/Repo.git")
    assert "origin: github.com/owner/repo" in store.path_for(note.id).read_text()
    assert store.get(note.id).origin == REPO
    assert store.search("everywhere")[0].origin == REPO


def test_aliases_follow_renamed_repo(store: Store) -> None:
    old = store.save(title="Old name", content="Note about migration.", repo="github.com/owner/old-name")
    assert hit_ids(store, "migration", repo="github.com/owner/new-name") == set()

    store.repos.aliases_path.write_text('{"github.com/owner/old-name": "github.com/owner/new-name"}', encoding="utf-8")

    assert hit_ids(store, "migration", repo="github.com/owner/new-name") == {old.id}
    assert hit_ids(store, "migration", repo="https://github.com/Owner/old-name.git") == {old.id}
    new = store.save(title="New", content="Another note about migration.", repo="github.com/owner/old-name")
    assert new.repo == "github.com/owner/new-name"

    store.repos.aliases_path.unlink()
    assert hit_ids(store, "migration", repo="github.com/owner/new-name") == {new.id}


def test_invalid_aliases_file_is_ignored(store: Store) -> None:
    note = store.save(title="Note", content="About aliases.", repo=REPO)
    store.repos.aliases_path.write_text("not json", encoding="utf-8")
    assert hit_ids(store, "aliases") == {note.id}


def test_old_index_schema_is_rebuilt(tmp_path: Path) -> None:
    import sqlite3

    home = tmp_path / "home"
    (home / "notes").mkdir(parents=True)
    (home / "notes" / "older-note.md").write_text(
        "---\nid: older-note\ntitle: Older\nscope: shared\n---\n\nFrom version 0.1.\n", encoding="utf-8"
    )
    db = sqlite3.connect(home / "index.sqlite")
    db.execute("CREATE TABLE files (id TEXT PRIMARY KEY, mtime_ns INTEGER, size INTEGER, ok INTEGER)")
    db.commit()
    db.close()

    assert hit_ids(Store(home), "version") == {"older-note"}


def test_auto_flag_and_similar_notes(store: Store) -> None:
    first = store.save(title="Run tests with uv", content="uv run pytest -q", repo=REPO, auto=True)
    assert "auto: true" in store.path_for(first.id).read_text(encoding="utf-8")
    assert store.get(first.id, repo=REPO).auto
    assert store.recent(REPO)[0].auto

    second = store.save(title="Tests are run with uv", content="Same as before.", repo=REPO)
    assert not second.auto
    assert [h.id for h in store.similar(second.title, repo=REPO, exclude=second.id)] == [first.id]
    assert store.similar(second.title, repo="github.com/other/repo") == []


def test_review_lists_recent_auto_notes_across_repos(store: Store) -> None:
    manual = store.save(title="Manual", content="The user asked for this.", repo=REPO)
    fresh = store.save(title="Fresh lesson", content="x", repo=REPO, auto=True)
    other = store.save(title="Other repo", content="y", repo="github.com/example/other", auto=True)
    old = store.save(title="Old lesson", content="z", repo=REPO, auto=True)
    path = store.path_for(old.id)
    path.write_text(re.sub(r"updated: .*", "updated: 2020-01-01T00:00:00+00:00", path.read_text()), encoding="utf-8")

    out = io.StringIO()
    assert review(store, parse_period("1d"), out) == 2
    text = out.getvalue()
    assert fresh.id in text and other.id in text and "github.com/example/other" in text
    assert manual.id not in text and old.id not in text
    assert str(store.path_for(fresh.id)) in text

    owner = store.save(title="Owner lesson", content="x", repo=REPO, scope="owner", auto=True)
    out = io.StringIO()
    review(store, parse_period("1d"), out)
    assert f"{owner.id}  github.com/owner/*" in out.getvalue()

    assert parse_period("2w") == timedelta(weeks=2) and parse_period("24h") == timedelta(hours=24)
    for bad in ("0d", "week", "3m"):
        with pytest.raises(argparse.ArgumentTypeError):
            parse_period(bad)


def test_doctor_reports_invalid_notes_and_missing_hook_binary(
    store: Store, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    store.save(title="Valid", content="x", repo=REPO)
    out = io.StringIO()
    assert doctor(store, str(tmp_path), out) == 0
    assert "All good." in out.getvalue()

    (store.notes_dir / "abcdef123456.md").write_text("no frontmatter", encoding="utf-8")
    hooks = tmp_path / "home" / ".copilot" / "hooks" / "sporfavn.json"
    hooks.parent.mkdir(parents=True)
    hooks.write_text('{"hooks": {"agentStop": [{"command": "/does/not/exist/sporfavn --hook stop"}]}}', encoding="utf-8")
    out = io.StringIO()
    assert doctor(store, str(tmp_path), out) == 2
    assert "abcdef123456.md" in out.getvalue() and "/does/not/exist/sporfavn" in out.getvalue()


def test_doctor_checks_claude_hooks_and_file_names(
    store: Store, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    settings = tmp_path / "home" / ".claude" / "settings.json"
    settings.parent.mkdir(parents=True)

    def hooks(command: str) -> str:
        entries = [{"hooks": [{"type": "command", "command": c}]} for c in (command, "/does/not/exist/other-tool")]
        return json.dumps({"hooks": {"SessionStart": entries}})

    binary = Path(sys.executable).with_name("sporfavn")
    settings.write_text(hooks(f'"{binary}" --hook session-start'), encoding="utf-8")
    out = io.StringIO()
    assert doctor(store, str(tmp_path), out) == 0, out.getvalue()
    assert f"{settings} -> {binary}" in out.getvalue()

    settings.write_text(hooks("/does/not/exist/sporfavn --hook session-start"), encoding="utf-8")
    (store.notes_dir / "Bad name.md").write_text("x", encoding="utf-8")
    out = io.StringIO()
    assert doctor(store, str(tmp_path), out) == 2
    assert "Bad name.md" in out.getvalue()


def test_owner_scope_is_visible_to_sibling_repos(store: Store) -> None:
    note = store.save(title="Shared CI setup", content="All repos use the same workflow.", repo=REPO, scope="owner")
    assert note.repo == "github.com/owner/*" and note.origin == REPO
    assert hit_ids(store, "workflow", repo="github.com/owner/other") == {note.id}
    assert hit_ids(store, "workflow", repo="github.com/ownerx/other") == set()
    assert hit_ids(store, "workflow", repo="gitlab.com/owner/repo") == set()
    group = store.save(title="Group rule", content="v1", repo="gitlab.com/group/app", scope="owner")
    updated = store.save(note_id=group.id, title="Group rule", content="v2", repo="gitlab.com/group/sub/app")
    assert updated.repo == "gitlab.com/group/*"
    with pytest.raises(ValueError, match="no owner"):
        store.save(title="x", content="y", repo="local/folder", scope="owner")


def test_tags_filter_and_survive_update(store: Store) -> None:
    tagged = store.save(title="Test command", content="uv run pytest", repo=REPO, tags=["Testing", "#ci", "ci"])
    store.save(title="Lint command", content="uv run ruff", repo=REPO)
    assert tagged.tags == ["testing", "ci"]
    assert [h.id for h in store.search("uv", repo=REPO, tag="ci")] == [tagged.id]
    assert [n.id for n in store.recent(REPO, tag="testing")] == [tagged.id]
    assert hit_ids(store, "testing") == {tagged.id}  # tags are searchable
    updated = store.save(title="Test command", content="uv run pytest -q", repo=REPO, note_id=tagged.id)
    assert updated.tags == ["testing", "ci"]


def test_delete_moves_note_to_trash(store: Store) -> None:
    note = store.save(title="Outdated", content="Old command.", repo=REPO)
    with pytest.raises(NoteNotFound):
        store.delete(note.id, repo="github.com/owner/other")
    store.delete(note.id, repo=REPO)
    with pytest.raises(NoteNotFound):
        store.get(note.id, repo=REPO)
    assert [p.name.split("-")[0] for p in store.trash_dir.glob("*.md")] == [note.id]


def test_hits_with_more_terms_rank_first(store: Store) -> None:
    # Many hits on one word would win on BM25 alone.
    noisy = store.save(title="Docker docker docker", content="docker docker docker", repo=REPO)
    both = store.save(title="Build", content="Build the docker image with compose.", repo=REPO)
    assert [h.id for h in store.search("docker compose", repo=REPO)] == [both.id, noisy.id]
    assert [h.id for h in store.similar("Docker compose build setup", repo=REPO)] == [both.id]


def test_stale_considers_updated_confirmed_and_read(store: Store) -> None:
    old = "2020-01-01T00:00:00+00:00"
    notes = [store.save(title=f"Note {i}", content="x", repo=REPO) for i in range(3)]
    for note in notes:
        path = store.path_for(note.id)
        path.write_text(re.sub(r"updated: .*", f"updated: {old}", path.read_text()), encoding="utf-8")
    store.get(notes[1].id, repo=REPO)  # read now
    confirmed = store.confirm(notes[2].id)
    assert confirmed.confirmed and confirmed.updated == old
    cutoff = datetime.now().astimezone() - timedelta(days=90)
    assert [n.id for n, _ in store.stale(cutoff)] == [notes[0].id]


def test_ignore_patterns(store: Store) -> None:
    policy = SavePolicy(store)
    policy.ignore_path.write_text("# private\ngithub.com/owner/secret\nclient-*\n", encoding="utf-8")
    assert policy.ignored("git@github.com:Owner/secret.git")
    assert policy.ignored("github.com/client-a/app") is False
    assert policy.ignored("local/client-x") is False
    assert policy.ignored("github.com/owner/repo") is False
    policy.ignore_path.write_text("*/client-*/*\n", encoding="utf-8")
    assert policy.ignored("github.com/client-a/app")
    assert policy.skips("github.com/client-a/app", auto=True)
    assert not policy.skips("github.com/client-a/app", auto=False)


def test_confirmation_policy(store: Store) -> None:
    policy = SavePolicy.for_store(store, environ={})
    assert [policy.needs_confirmation(s) for s in ("repo", "owner", "shared")] == [False, True, True]
    off = SavePolicy.for_store(store, environ={"SPORFAVN_CONFIRM_SHARED": "off"})
    assert not off.needs_confirmation("shared")


def test_git_history_commits_and_syncs(store: Store, tmp_path: Path) -> None:
    def git(*args: str, cwd: Path = store.home) -> str:
        return subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True, text=True).stdout

    history.init(store.home)
    note = store.save(title="History", content="x", repo=REPO)
    store.delete(note.id, repo=REPO)
    log = git("log", "--format=%s")
    assert f"Save {note.id}" in log and f"Delete {note.id}" in log
    assert "index.sqlite" not in git("ls-files")

    remote = tmp_path / "remote.git"
    subprocess.run(["git", "init", "-q", "--bare", str(remote)], check=True)
    git("remote", "add", "origin", str(remote))
    assert "Synced" in history.sync(store.home)
    other = Store(tmp_path / "machine-b")
    subprocess.run(["git", "clone", "-q", str(remote), str(other.home / "clone")], check=True)
    assert (other.home / "clone" / ".gitignore").exists()


def test_git_history_ignores_the_users_signing_setup(
    store: Store, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = tmp_path / "gitconfig"
    config.write_text("[commit]\n gpgsign = true\n[gpg]\n program = /does/not/exist\n", encoding="utf-8")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(config))
    history.init(store.home)
    note = store.save(title="Unsigned", content="x", repo=REPO)
    log = subprocess.run(["git", "-C", str(store.home), "log", "--format=%s"], capture_output=True, text=True)
    assert f"Save {note.id}" in log.stdout


def test_sync_reports_unreachable_remote_and_timeout(store: Store, monkeypatch: pytest.MonkeyPatch) -> None:
    history.init(store.home)
    subprocess.run(["git", "-C", str(store.home), "remote", "add", "origin", "/does/not/exist"], check=True)
    with pytest.raises(RuntimeError, match="Could not reach the remote"):
        history.sync(store.home)

    real_run = subprocess.run

    def slow_network(command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        if "ls-remote" in command:
            raise subprocess.TimeoutExpired(command, 30)
        return real_run(command, **kwargs)

    monkeypatch.setattr(history.subprocess, "run", slow_network)
    with pytest.raises(RuntimeError, match="timed out"):
        history.sync(store.home)


class FakeEmbedder:
    """Returns equal vectors for texts on the same topic, without Ollama."""

    topics = ("database", "frontend")

    def embed(self, texts: list[str], query: bool = False) -> list[list[float]]:
        return [[1.0 if t in text.lower() or (t == "database" and "postgres" in text.lower()) else 0.0
                 for t in self.topics] for text in texts]


def test_hybrid_search_finds_semantic_matches(store: Store) -> None:
    db = store.save(title="Postgres in prod", content="We run Postgres 16.", repo=REPO)
    store.save(title="React", content="frontend with React.", repo=REPO)
    assert hit_ids(store, "database") == set()
    store.ranker = HybridRanker(FakeEmbedder())  # type: ignore[arg-type]
    assert [h.id for h in store.search("database", repo=REPO)] == [db.id]


@pytest.mark.parametrize(("argv", "tty", "serves"), [([], True, False), ([], False, True), (["--serve"], True, True)])
def test_main_shows_help_in_terminal_and_serves_otherwise(
    argv: list[str], tty: bool, serves: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import sporfavn.server

    started: list[str] = []

    class FakeServer:
        def run(self, transport: str) -> None:
            started.append(transport)

    monkeypatch.setenv("SPORFAVN_HOME", str(tmp_path))
    monkeypatch.setattr(sys.stdin, "isatty", lambda: tty)
    monkeypatch.setattr(sporfavn.server, "build_server", lambda *a, **k: FakeServer())
    main(argv)
    assert started == (["stdio"] if serves else [])
    assert ("usage: sporfavn" in capsys.readouterr().out) is not serves


class CountingEmbedder(FakeEmbedder):
    def __init__(self) -> None:
        self.documents = 0

    def embed(self, texts: list[str], query: bool = False) -> list[list[float]]:
        if not query:
            self.documents += len(texts)
        return super().embed(texts, query)


def test_ranker_reembeds_only_changed_notes(store: Store) -> None:
    db = store.save(title="Postgres in prod", content="We run Postgres 16.", repo=REPO)
    store.save(title="React", content="frontend with React.", repo=REPO)
    embedder = CountingEmbedder()
    store.ranker = HybridRanker(embedder)  # type: ignore[arg-type]
    store.search("database", repo=REPO)
    assert embedder.documents == 2
    store.search("database", repo=REPO)
    assert embedder.documents == 2
    store.save(note_id=db.id, title="Postgres in prod", content="We run Postgres 17.", repo=REPO)
    store.search("database", repo=REPO)
    assert embedder.documents == 3
