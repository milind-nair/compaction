"""Show what the plugin is tracking and what the last compaction lost."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from ..ledger import read_json
from .state import Session, data_dir


def recall_lines(session: Session) -> list:
    settings = read_json(session.settings_path, {})

    def shown(name: str, default: bool) -> str:
        return "on" if settings.get(name, default) else "off"

    meta = read_json(session.dir / "recall.json", {})
    lines = [f"Recall: {shown('recall', True)}. Ledger (verify and repair): {shown('ledger', False)}."]
    if meta:
        lines.append(f"Archive: {meta['dir']} ({meta['outputs']} tool output(s))")
        lines.append(f"Excerpts injected {meta.get('injected', 0)} time(s).")
    else:
        lines.append("Nothing archived: no compaction seen.")
    return lines


def render(session: Session) -> str:
    items = session.ledger().active()
    state = session.state()
    lines = [f"Session {session.dir.name}"]
    lines += recall_lines(session)
    error = state.get("last_error")
    if error:
        lines.append(f"Not recording: {error['message']} (at {error['time']})")
    if state.get("unprocessed"):
        lines.append(f"{state['unprocessed']} turn(s) waiting to be recorded.")
    if state.get("skipped_chars"):
        lines.append(f"Skipped: {state['skipped_chars']} characters of this conversation were never recorded.")
    lines.append(f"Ledger: {len(items)} active item(s)")
    lines += [f"  {i.id} [{i.category}] {i.text}" for i in items]
    reports = session.reports()
    if not reports:
        lines.append("No compaction has been verified yet.")
    else:
        last = reports[-1]
        lines.append(
            f"Compactions verified: {len(reports)}. Last ({last['trigger']}, {last['verifier']} check): "
            f"{last['present']}/{last['checked']} items survived, {len(last['repaired'])} repaired."
        )
        if last.get("judge_error"):
            lines.append(f"The last check fell back to word matching: {last['judge_error']}")
        if last.get("behind"):
            later = last.get("caught_up")
            lines.append(
                "The ledger was behind at the last check"
                + ("; it has not caught up yet." if later is None else f"; {len(later)} item(s) recorded later.")
            )
        lines += [f"  missing {m['id']}: {m['text']}" for m in last["missing"]]
        if last.get("kept"):
            lines.append(f"{len(last['kept'])} of these were still in the messages kept after compaction.")
        if last["missing"]:
            lines.append(f"Repair delivered by: {last['delivered'] or 'not yet'}")
    usage = state.get("extraction")
    if usage:
        lines.append(
            f"Extraction so far: {usage['calls']} model call(s), "
            f"{usage['input_tokens']} input and {usage['output_tokens']} output tokens."
        )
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
    parser = argparse.ArgumentParser(prog="compaction-guard status")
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
        text = render(session) if session else f"Nothing tracked yet under {root}."
        shown = bool(session and session.state().get("last_error"))
    except (OSError, ValueError) as error:  # a locked or damaged file
        text, shown = f"Could not read the session's files: {error}", False
    # The session's own error is already shown; errors.log covers everything else.
    problem = "" if shown else last_error(root)
    sys.stdout.buffer.write((text + ("\n" + problem if problem else "") + "\n").encode("utf-8"))
