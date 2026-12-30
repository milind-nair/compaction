"""Show where the archive is and how often excerpts were added."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from ..ledger import read_json
from .state import Session, data_dir


def render(session: Session) -> str:
    on = read_json(session.settings_path, {}).get("recall", True)
    lines = [f"Session {session.dir.name}", f"Recall: {'on' if on else 'off'}."]
    meta = read_json(session.dir / "recall.json", {})
    if meta:
        lines.append(f"Archive: {meta['dir']} ({meta['outputs']} tool output(s))")
        lines.append(f"Excerpts injected {meta.get('injected', 0)} time(s).")
    else:
        lines.append("Nothing archived: no compaction seen.")
    return "\n".join(lines)


def last_error(root: Path) -> str:
    """The last line of errors.log, so a plugin that cannot work does not look idle."""
    try:
        lines = (root / "errors.log").read_text(encoding="utf-8", errors="replace").split("\n")
    except OSError:
        return ""
    found = [line.strip() for line in lines if line.strip()]
    return f"Last logged problem (see {root / 'errors.log'}): {found[-1][:300]}" if found else ""


def main(argv: list[str]) -> None:
    parser = argparse.ArgumentParser(prog="compaction-repair status")
    parser.add_argument("--data-dir", help="state directory (default: the plugin's)")
    parser.add_argument("--session", help="session id (default: most recently active)")
    args = parser.parse_args(argv)
    # An unsubstituted ${...} placeholder means the value is unknown here.
    root = Path(args.data_dir) if args.data_dir and "${" not in args.data_dir else data_dir()
    sessions = root / "sessions"
    session = None
    if args.session and "${" not in args.session and (sessions / args.session).is_dir():
        session = Session(args.session, root)
    elif sessions.is_dir():
        found = sorted(sessions.iterdir(), key=lambda p: p.stat().st_mtime, reverse=True)
        if found:
            session = Session(found[0].name, root)
    try:
        text = render(session) if session else f"No compaction seen yet under {root}."
    except (OSError, ValueError) as error:  # a locked or damaged file
        text = f"Could not read the session's files: {error}"
    problem = last_error(root)
    sys.stdout.buffer.write((text + ("\n" + problem if problem else "") + "\n").encode("utf-8"))
