"""Read the new part of a Claude Code transcript (JSON lines) as plain text."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

from ..messages import content_text

_REMINDER = re.compile(r"<system-reminder>.*?</system-reminder>", re.S)
_COMMAND_MARKERS = ("<command-name>", "<local-command-stdout>", "<local-command-caveat>")


def long_path(path) -> str:
    """``path`` in a form Windows can open past its 260-character limit."""
    text = str(path)
    if os.name != "nt" or not text or text.startswith("\\\\?\\"):
        return text
    full = os.path.abspath(text)
    if len(full) < 240:  # a directory is limited to 248
        return text
    return "\\\\?\\" + ("UNC\\" + full[2:] if full.startswith("\\\\") else full)


def entry_text(entry: dict, max_tool_chars: int = 1500) -> str:
    """The conversation text of one transcript entry, or "" for bookkeeping entries.

    Compaction summaries are skipped: extracting from a lossy summary would
    rewrite ledger items with the very wording the ledger exists to check.
    """
    if entry.get("isMeta") or entry.get("isCompactSummary") or entry.get("isSidechain"):
        return ""
    if entry.get("type") == "attachment":
        message = _queued_prompt(entry.get("attachment") or {})
    elif entry.get("type") in ("user", "assistant"):
        message = entry.get("message") or {}
    else:
        return ""
    text = _REMINDER.sub("", content_text(message.get("content", ""), max_tool_chars)).strip()
    if not text or text.startswith(_COMMAND_MARKERS):
        return ""
    return f"{message.get('role', entry['type'])}: {text}"


def _queued_prompt(attachment: dict) -> dict:
    """A message the user typed while a turn was running, as a user message.

    Claude Code folds it into that turn and stores it only as this attachment.
    Task notifications and messages from other agents arrive the same way and
    are not the user's words.
    """
    if (
        attachment.get("type") != "queued_command"
        or attachment.get("commandMode") != "prompt"
        or attachment.get("isMeta")
    ):
        return {}
    return {"role": "user", "content": attachment.get("prompt") or ""}


def _lines(handle):
    """(start, end, entry) for each complete line; the entry is {} if it is not a JSON object."""
    end = handle.tell()
    for line in handle:
        if not line.endswith(b"\n"):  # still being written
            return
        start, end = end, end + len(line)
        try:
            entry = json.loads(line.decode("utf-8", "replace"))
        except ValueError:
            entry = None
        yield start, end, entry if isinstance(entry, dict) else {}


def read_new(path: str, offset: int) -> list[tuple[str, int]]:
    """Return (text, end_offset) for each complete line after ``offset``.

    The last offset always marks the end of what was read, even when trailing
    lines carry no text (those get an empty string).
    """
    file = Path(long_path(path))
    if offset > file.stat().st_size:  # the transcript was rewritten
        offset = 0
    with open(file, "rb") as handle:
        handle.seek(offset)
        return [(entry_text(entry), end) for _, end, entry in _lines(handle)]


def chunks(rows: list[tuple[str, int]], max_chars: int) -> list[tuple[str, int]]:
    """Group rows into chunks of at most ``max_chars`` (a longer single row stays whole)."""
    grouped: list[tuple[str, int]] = []
    parts: list[str] = []
    size, end = 0, 0
    for text, offset in rows:
        if text and parts and size + len(text) > max_chars:
            grouped.append(("\n\n".join(parts), end))
            parts, size = [], 0
        if text:
            parts.append(text)
            size += len(text) + 2
        end = offset
    if rows:
        grouped.append(("\n\n".join(parts), end))
    return grouped


def _entries(path: str, start: int):
    """(line start, entry) for each complete line that begins at or after ``start``."""
    with open(long_path(path), "rb") as handle:
        if start:
            handle.seek(start - 1)
            handle.readline()  # the rest of a line cut in two
        for offset, _, entry in _lines(handle):
            yield offset, entry


def contains(path: str, needle: str, tail: int = 256_000) -> bool:
    """Whether the last ``tail`` bytes of the transcript already say ``needle``."""
    start = max(0, os.stat(long_path(path)).st_size - tail)
    return any(needle in entry_text(entry) for _, entry in _entries(path, start))


def preserved_text(path: str, size: int, before: int = 2_000_000) -> str:
    """The messages kept word for word by the compaction that ran at ``size`` bytes.

    Claude Code writes the ``compact_boundary`` line naming them only after the
    PostCompact hooks, so it is the first boundary past that size.
    """
    earlier: dict = {}
    for offset, entry in _entries(path, max(0, size - before)):
        if offset >= size and entry.get("subtype") == "compact_boundary":
            kept = (entry.get("compactMetadata") or {}).get("preservedMessages") or {}
            return "\n\n".join(filter(None, (entry_text(earlier[u]) for u in kept.get("uuids") or [] if u in earlier)))
        if entry.get("uuid"):
            earlier[entry["uuid"]] = entry
    return ""
