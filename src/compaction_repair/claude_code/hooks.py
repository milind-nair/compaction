"""Hook handlers: make what a compaction dropped available again, with no model calls.

Claude Code runs PreCompact and then SessionStart(source=compact) around a
compaction. SessionStart writes the archive and says where it is, and
UserPromptSubmit quotes the passages that bear on the prompt.
"""

from __future__ import annotations

import json
import os
import sys
import traceback

from ..ledger import read_json, write_json, write_text
from ..llm import INTERNAL_ENV
from . import status as status_module
from .recall import Archive
from .state import Session, log, long_path

MAX_CONTEXT_CHARS = 9800  # Claude Code sets a longer hook output aside in a file


def option(name: str, default: str) -> str:
    """A plugin option (/plugin configure) or a COMPACTION_GUARD_* variable."""
    return (
        os.environ.get(f"COMPACTION_GUARD_{name}")
        or os.environ.get(f"CLAUDE_PLUGIN_OPTION_{name}")
        or default
    )


def number(name: str, default: int) -> int:
    try:
        return max(1, int(float(option(name, str(default)))))
    except ValueError:
        return default


def recall_on() -> bool:
    return option("RECALL", "").strip().lower() not in ("off", "false", "0", "no")


def note_settings(session: Session) -> None:
    """For status, which does not get the plugin's options."""
    settings = {"recall": recall_on()}
    try:
        if read_json(session.settings_path, {}) != settings:
            write_json(session.settings_path, settings)
    except (OSError, ValueError):
        log(traceback.format_exc())


def excerpts(archive: Archive, query: str, used: int = 0, recent: bool = False) -> str:
    budget = min(number("RECALL_CHARS", 6000), MAX_CONTEXT_CHARS - used)
    found = archive.search(query, budget, recent)
    if found:
        archive.count_injection()
    return found


def recall_note(folder: str) -> str:
    return (
        f"This session was compacted. The full text of everything before the compaction is in {folder}: "
        "index.txt lists one file per tool result, conversation.txt holds what was said, and Grep over that "
        "folder finds exact strings. Details such as exact values, errors and test results are not all in the "
        "summary: look them up there rather than guessing or saying they are unavailable, and say so if the "
        "archive does not have them. It records the past, so re-check current state when that matters."
    )


def on_pre_compact(data: dict) -> str:
    """Note how long the transcript is: all of that is from before the compaction."""
    session = Session(data.get("session_id", ""))
    note_settings(session)
    try:
        size = os.path.getsize(long_path(data.get("transcript_path") or ""))
    except OSError:
        size = 0
    write_text(session.precompact_path, str(size))
    return ""


def on_session_start(data: dict) -> str:
    source = data.get("source")
    if source not in ("compact", "resume"):
        return ""
    session = Session(data.get("session_id", ""))
    note_settings(session)
    if not recall_on():
        session.set_compacted(False)
        return ""
    if source == "compact":  # marked first, so that a prompt can still build an archive that fails here
        session.set_compacted(True)
    archive = Archive(data.get("transcript_path") or "", session)
    # During a compaction the new boundary may not be in the file yet.
    pending = (session.precompact_size() or 0) if source == "compact" else None
    if not archive.refresh(pending, rebuild=True):
        return ""
    session.set_compacted(True)
    text = recall_note(archive.dir)
    if source == "compact":  # an automatic compaction comes after the prompt it interrupts
        try:
            found = excerpts(archive, archive.recent_activity(), len(text) + 2, recent=True)
            text = f"{text}\n\n{found}" if found else text
        except Exception:
            log(traceback.format_exc())
    return added_context("SessionStart", text)


def on_prompt(data: dict) -> str:
    session = Session(data.get("session_id", ""))
    if not session.compacted_path.exists() or not recall_on():
        return ""
    archive = Archive(data.get("transcript_path") or "", session)
    if not archive.refresh():
        return ""
    return added_context("UserPromptSubmit", excerpts(archive, data.get("prompt") or ""))


def added_context(event: str, text: str) -> str:
    if not text:
        return ""
    return json.dumps({"hookSpecificOutput": {"hookEventName": event, "additionalContext": text}})


HANDLERS = {
    "PreCompact": on_pre_compact,
    "SessionStart": on_session_start,
    "UserPromptSubmit": on_prompt,
}


def handle(data: dict) -> str:
    """Run the handler for one hook input and return what to print."""
    # Hooks inside a subagent see its context, not the conversation that was compacted.
    if data.get("agent_id"):
        return ""
    handler = HANDLERS.get(data.get("hook_event_name"))
    return handler(data) if handler else ""


def main(argv: list[str]) -> None:
    """Entry point for hooks/run.py. A failing hook must never disturb the session."""
    if argv and argv[0] == "status":
        status_module.main(argv[1:])
        return
    if os.environ.get(INTERNAL_ENV):  # a model call made by the Python library
        return
    try:
        raw = sys.stdin.buffer.read().decode("utf-8", "replace")
        if not raw.strip():  # a second interpreter in the hook command found nothing to do
            return
        output = handle(json.loads(raw))
        if output:
            sys.stdout.buffer.write(output.encode("utf-8"))
            sys.stdout.flush()
    except Exception:
        log(traceback.format_exc())
