"""Command line. The MCP library is loaded only when the server starts, so the hooks start quickly."""

import argparse
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any, TextIO

from sporfavn import __version__

if TYPE_CHECKING:
    from sporfavn.store import NoteSummary, Store

ENV_WORKSPACE = "SPORFAVN_WORKSPACE"


_UNITS = {"h": "hours", "d": "days", "w": "weeks"}


def parse_period(value: str) -> timedelta:
    """Turn "24h", "1d" or "2w" into a time period."""
    match = re.fullmatch(r"\s*(\d+)\s*([hdw])\s*", value.lower())
    if not match or int(match.group(1)) == 0:
        raise argparse.ArgumentTypeError(f"invalid period {value!r}, use e.g. 24h, 1d or 2w")
    return timedelta(**{_UNITS[match.group(2)]: int(match.group(1))})


def _where(note: "NoteSummary") -> str:
    if note.scope == "shared":
        return f"shared (from {note.origin or 'unknown repo'})"
    return note.repo or "unknown repo"


def review(store: "Store", period: timedelta, out: TextIO, now: datetime | None = None) -> int:
    """Print automatic memories from the period, most recently updated first. Returns the count."""
    notes = store.auto_since((now or datetime.now().astimezone()) - period)
    if not notes:
        print("No automatic memories in the period.", file=out)
        return 0
    print(f"{len(notes)} automatic memories, most recently updated first:\n", file=out)
    for note in notes:
        when = (note.updated or "")[:16].replace("T", " ")
        print(f"{when}  {note.id}  {_where(note)}", file=out)
        print(f"  {' '.join(note.title.split())}", file=out)
        print(f"  {store.path_for(note.id)}", file=out)
    print("\nEdit or delete the files directly; Sporfavn picks up the changes on the next call.", file=out)
    return len(notes)


def stale(store: "Store", period: timedelta, out: TextIO, now: datetime | None = None) -> int:
    """Print memories not updated, confirmed or read in the period, oldest first."""
    notes = store.stale((now or datetime.now().astimezone()) - period)
    if not notes:
        print("No stale memories in the period.", file=out)
        return 0
    print(f"{len(notes)} memories not updated, confirmed or read in the period, oldest first:\n", file=out)
    for note, last in notes:
        when = last.strftime("%Y-%m-%d") if last else "unknown"
        print(f"{when}  {note.id}  {_where(note)}", file=out)
        print(f"  {' '.join(note.title.split())}", file=out)
        print(f"  {store.path_for(note.id)}", file=out)
    print("\nConfirm the ones still correct with `sporfavn --confirm ID ...`; edit or delete the rest.", file=out)
    return len(notes)


def _hook_binaries(path: Path) -> list[str]:
    """The programs run by Sporfavn's hooks in a Copilot or Claude Code settings file."""
    commands: list[str] = []

    def collect(node: Any) -> None:
        if isinstance(node, list):
            for item in node:
                collect(item)
        elif isinstance(node, dict):
            for key, value in node.items():
                if key in ("command", "bash") and isinstance(value, str) and "sporfavn" in value:
                    commands.append(value)
                else:
                    collect(value)

    collect(json.loads(path.read_text(encoding="utf-8")))
    return sorted({shlex.split(command)[0] for command in commands})


def versions(store: "Store", note_id: str, out: TextIO) -> int:
    """Print earlier versions of a note, newest first. Returns the count."""
    from sporfavn.notes import parse

    paths = store.versions(note_id)
    if not paths:
        print(f"No earlier versions of {note_id}.", file=out)
        return 0
    print(f"{len(paths)} earlier versions of {note_id}, newest first:\n", file=out)
    for path in paths:
        try:
            note = parse(path.read_text(encoding="utf-8"), fallback_id=note_id)
            text = f"{note.updated[:16].replace('T', ' ')}  {' '.join(note.title.split())}"
        except (OSError, ValueError) as exc:
            text = f"cannot read: {exc}"
        print(f"{text}\n  {path}", file=out)
    print(f"\nTo go back, copy a version over {store.path_for(note_id)}.", file=out)
    return len(paths)


def doctor(store: "Store", workspace: str | None, out: TextIO) -> int:
    """Check the setup. Returns the number of problems."""
    from sporfavn import history
    from sporfavn.policy import SavePolicy

    problems = 0

    def line(ok: bool | None, text: str) -> None:
        nonlocal problems
        mark = "ok  " if ok else ("-   " if ok is None else "FAIL")
        problems += ok is False
        print(f"[{mark}] {text}", file=out)

    print(f"sporfavn {__version__}", file=out)
    mode = store.home.stat().st_mode & 0o777
    line(mode & 0o077 == 0, f"data folder {store.home} (permissions {mode:o})")
    if not os.access(store.notes_dir, os.R_OK | os.X_OK):
        line(False, f"cannot read {store.notes_dir}")
    report = store.sync()
    unusable = [store.path_for(note_id) for note_id in report.invalid]
    unusable += [store.notes_dir / name for name in report.skipped]
    line(not unusable, f"{report.total + len(report.skipped)} notes, {len(unusable)} invalid")
    for path in unusable:
        print(f"       invalid: {path}", file=out)
    auto = len(store.auto_since(datetime(1970, 1, 1).astimezone()))
    line(None, f"{auto} saved automatically, {len(list(store.trash_dir.glob('*.md')))} in the trash, "
         f"{len(list(store.versions_dir.glob('*.md')))} old versions")
    if store.repos.aliases_path.exists():
        try:
            json.loads(store.repos.aliases_path.read_text(encoding="utf-8"))
            line(True, f"aliases: {store.repos.aliases_path}")
        except ValueError as exc:
            line(False, f"aliases: {store.repos.aliases_path} is invalid JSON ({exc})")
    policy = SavePolicy(store)
    line(None, f"ignore: {len(policy.ignore_patterns())} patterns in {policy.ignore_path}")
    folder = workspace if workspace and "${" not in workspace else os.getcwd()
    repo = store.repos.detect(folder)
    ignored = " (automatic saving turned off)" if policy.ignored(repo) else ""
    line(repo is not None, f"repo ID for {folder}: {repo or '-'}{ignored}")
    if history.enabled(store.home):
        remote = subprocess.run(
            ["git", "-C", str(store.home), "remote", "get-url", "origin"], capture_output=True, text=True, check=False
        ).stdout.strip()
        line(True, f"history: on, remote {remote or '-'}")
    else:
        line(None, "history: off (turn on with --git-init)")
    if store.ranker is None:
        line(None, "semantic search: off (SPORFAVN_EMBEDDINGS=ollama)")
    else:
        embedder = store.ranker.embedder
        works = embedder.embed(["test"]) is not None
        line(works, f"semantic search: {embedder.model} via {embedder.url}")
    for hooks in (Path.home() / ".copilot" / "hooks" / "sporfavn.json", Path.home() / ".claude" / "settings.json"):
        try:
            binaries = _hook_binaries(hooks)
        except FileNotFoundError:
            binaries = []
        except (OSError, ValueError) as exc:
            line(False, f"hooks: cannot read {hooks} ({exc})")
            continue
        if binaries:
            line(all(shutil.which(b) for b in binaries), f"hooks: {hooks} -> {', '.join(binaries)}")
        else:
            line(None, f"hooks: none in {hooks}")
    summary = f"{problems} problem{'s' if problems != 1 else ''}." if problems else "All good."
    print(f"\n{summary}", file=out)
    return problems


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="sporfavn", description="Local memory for Copilot (MCP over stdio).")
    parser.add_argument("--version", action="version", version=f"sporfavn {__version__}")
    parser.add_argument("--where", action="store_true", help="Show the data folder and the workspace repo ID, and exit.")
    parser.add_argument("--reindex", action="store_true", help="Rebuild the search index from the files, and exit.")
    parser.add_argument(
        "--review",
        nargs="?",
        const="1d",
        type=parse_period,
        metavar="PERIOD",
        help="Show automatically saved memories from the period (e.g. 24h, 7d, 2w; default 1d), and exit.",
    )
    parser.add_argument(
        "--stale",
        nargs="?",
        const="90d",
        type=parse_period,
        metavar="PERIOD",
        help="Show memories not updated, confirmed or read in the period (default 90d), and exit.",
    )
    parser.add_argument(
        "--confirm", nargs="+", metavar="ID", help="Mark memories as confirmed (still correct), and exit."
    )
    parser.add_argument("--versions", metavar="ID", help="Show earlier versions of a memory, and exit.")
    parser.add_argument("--doctor", action="store_true", help="Check the setup, and exit.")
    parser.add_argument(
        "--git-init", action="store_true", help="Make the data folder a git repository with automatic commits, and exit."
    )
    parser.add_argument("--sync", action="store_true", help="Sync the data folder with the git remote origin, and exit.")
    parser.add_argument(
        "--hook",
        choices=("session-start", "prompt", "stop"),
        help="Run a Copilot or Claude Code hook (stop is Copilot only). Read JSON from stdin and write JSON to stdout.",
    )
    parser.add_argument(
        "--serve",
        action="store_true",
        help="Start the MCP server over stdio. This is the default when stdin is not a terminal (e.g. VS Code).",
    )
    args = parser.parse_args(argv)

    # Without arguments in an interactive terminal, show help instead of waiting silently for MCP input.
    if not args.serve and not any(v not in (None, False) for v in vars(args).values()) and sys.stdin.isatty():
        parser.print_help()
        return

    if args.hook:
        from sporfavn.hooks import run

        sys.exit(run(args.hook, sys.stdin, sys.stdout))

    from sporfavn.store import Store

    store = Store()
    if args.review is not None:
        review(store, args.review, sys.stdout)
        return
    if args.stale is not None:
        stale(store, args.stale, sys.stdout)
        return
    if args.confirm:
        from sporfavn.store import NoteNotFound

        failed = False
        for note_id in args.confirm:
            try:
                note = store.confirm(note_id)
                print(f"Confirmed {note.id}: {note.title}")
            except (NoteNotFound, ValueError) as exc:
                print(f"sporfavn: {exc}", file=sys.stderr)
                failed = True
        sys.exit(1 if failed else 0)
    if args.versions is not None:
        try:
            versions(store, args.versions.strip().lower(), sys.stdout)
        except ValueError as exc:
            sys.exit(f"sporfavn: {exc}")
        return
    if args.doctor:
        sys.exit(1 if doctor(store, os.environ.get(ENV_WORKSPACE), sys.stdout) else 0)
    if args.git_init or args.sync:
        from sporfavn import history

        try:
            print(history.init(store.home) if args.git_init else history.sync(store.home))
        except RuntimeError as exc:
            sys.exit(f"sporfavn: {exc}")
        return

    from sporfavn.server import WorkspaceRepo, build_server

    workspace_repo = WorkspaceRepo(os.environ.get(ENV_WORKSPACE))
    if args.where:
        print(f"data folder: {store.home}")
        print(f"workspace: {workspace_repo.workspace or '-'}")
        print(f"repo ID: {store.repos.canonical(workspace_repo.get()) or '-'}")
        return
    if args.reindex:
        report = store.rebuild()
        print(f"Indexed {report.total - len(report.invalid)} of {report.total} notes in {store.notes_dir}")
        for note_id in report.invalid:
            print(f"  invalid: {note_id}.md", file=sys.stderr)
        return

    from sporfavn.policy import SavePolicy

    store.sync()
    build_server(store, workspace_repo, SavePolicy.for_store(store)).run("stdio")


if __name__ == "__main__":
    main()
