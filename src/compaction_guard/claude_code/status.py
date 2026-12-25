"""Show what the plugin is tracking and what the last compaction lost."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from .state import Session, data_dir


def render(session: Session) -> str:
    items = session.ledger().active()
    state = session.state()
    lines = [f"Session {session.dir.name}", f"Ledger: {len(items)} active item(s)"]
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
        lines += [f"  missing {m['id']}: {m['text']}" for m in last["missing"]]
        if last["missing"]:
            lines.append(f"Repair delivered by: {last['delivered'] or 'not yet'}")
    usage = state.get("extraction")
    if usage:
        lines.append(
            f"Extraction so far: {usage['calls']} model call(s), "
            f"{usage['input_tokens']} input and {usage['output_tokens']} output tokens."
        )
    return "\n".join(lines)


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
    text = render(session) if session else f"Nothing tracked yet under {root}."
    sys.stdout.buffer.write((text + "\n").encode("utf-8"))
