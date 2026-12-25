"""Hook handlers.

Claude Code runs them in this order around a compaction:
PreCompact, SessionStart(source=compact), PostCompact. The summary only exists
at PostCompact, which cannot add context, so the repair found there is delivered
by the next UserPromptSubmit or PostToolUse hook.
"""

from __future__ import annotations

import json
import os
import sys
import time
import traceback

from ..extractor import Extractor
from ..llm import INTERNAL_ENV, LLM, LLMError, default_llm
from ..repairer import build_repair, keep_instructions
from ..verifier import HybridVerifier, PresenceVerifier
from . import status as status_module
from .state import Session, log
from .transcript import chunks, read_new

CHUNK_CHARS = 24_000
MAX_BACKLOG_CHARS = 96_000  # four model calls; older text is skipped when joining a long session
MAX_FAILURES = 3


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


def make_llm(deadline: float) -> LLM:
    llm = default_llm(option("MODEL", "") or None)
    if hasattr(llm, "timeout"):
        llm.timeout = max(5.0, min(llm.timeout, deadline - time.monotonic()))
    return llm


def catch_up(session: Session, state: dict, transcript_path: str, deadline: float,
             last_message: str = "") -> None:
    """Feed unread transcript text to the extractor. Call with the session lock held.

    The cursor advances chunk by chunk, so a timeout or model error resumes
    where it left off next time.
    """
    if not transcript_path or not os.path.exists(transcript_path):
        return
    offset = state.get("offset", 0) if state.get("transcript") == transcript_path else 0
    rows = read_new(transcript_path, offset)
    total = sum(len(text) for text, _ in rows)
    skip = 0
    while total > MAX_BACKLOG_CHARS and skip < len(rows) - 1:
        total -= len(rows[skip][0])
        skip += 1
    if skip:
        log(f"skipped {skip} old transcript entries (backlog over {MAX_BACKLOG_CHARS} chars)")
        rows = rows[skip:]
    batches = chunks(rows, CHUNK_CHARS)
    # The transcript can lag behind the reply that just finished.
    last_message = (last_message or "").strip()
    if last_message and not any(last_message[:200] in text for text, _ in batches):
        extra = f"assistant: {last_message}"
        text, end = batches.pop() if batches else ("", offset)
        if text and len(text) + len(extra) > CHUNK_CHARS:  # one more model call only if it must
            batches.append((text, end))
            text = ""
        batches.append((f"{text}\n\n{extra}".strip(), end))

    # Saved together: a new path with the old file's offset would skip its start.
    state["transcript"], state["offset"] = transcript_path, offset
    for text, end in batches:
        if text.strip():
            if time.monotonic() >= deadline - 5:
                log("extraction stopped at the time limit; it resumes on the next hook")
                return
            llm = make_llm(deadline)
            ledger = session.ledger()
            try:
                Extractor(llm, max_chars=max(CHUNK_CHARS, len(text))).extract(
                    ledger, text, state.get("turns", 0)
                )
            except LLMError as error:
                state["failures"] = state.get("failures", 0) + 1
                log(f"extraction failed ({state['failures']}): {error}")
                if state["failures"] < MAX_FAILURES:
                    session.save_state(state)
                    return
                log("giving up on this part of the transcript")
            else:
                ledger.save(session.ledger_path)
            usage = state.setdefault("extraction", {"calls": 0, "input_tokens": 0, "output_tokens": 0})
            for key in usage:
                usage[key] += getattr(llm.usage, key)
        state["offset"], state["failures"] = end, 0
        session.save_state(state)


def on_stop(data: dict, deadline: float) -> None:
    session = Session(data.get("session_id", ""))
    with session.lock(wait=90) as held:
        if not held:
            return
        state = session.state()
        state["turns"] = state.get("turns", 0) + 1
        state["unprocessed"] = state.get("unprocessed", 0) + 1
        session.save_state(state)
        if state["unprocessed"] < number("EVERY_N", 1):
            return
        catch_up(session, state, data.get("transcript_path", ""), deadline,
                 data.get("last_assistant_message", ""))
        state["unprocessed"] = 0
        session.save_state(state)


def on_pre_compact(data: dict, deadline: float) -> str:
    session = Session(data.get("session_id", ""))
    with session.lock(wait=max(0.0, deadline - time.monotonic() - 20)) as held:
        if held:
            state = session.state()
            try:
                catch_up(session, state, data.get("transcript_path", ""), deadline)
                state["unprocessed"] = 0
                session.save_state(state)
            except Exception:  # still print instructions from what the ledger has
                log(traceback.format_exc())
    return keep_instructions(session.ledger().active())


def on_post_compact(data: dict, deadline: float) -> None:
    session = Session(data.get("session_id", ""))
    items = session.ledger().active()
    if not items:
        return
    summary = data.get("compact_summary") or ""
    if not summary:
        log("PostCompact gave no compact_summary; nothing verified")
        return
    llm = None
    verifier = PresenceVerifier()
    if option("VERIFIER", "judge").lower() != "presence":
        try:
            llm = make_llm(deadline)
            verifier = HybridVerifier(llm)
        except LLMError as error:
            log(f"judge unavailable, using presence check: {error}")
    results = verifier.check(items, summary)
    missing = [r.item for r in results if not r.present]
    repair = build_repair(missing, max_chars=min(number("MAX_REPAIR_CHARS", 4000), 9500))
    session.set_pending(repair.text)
    session.add_report(
        {
            "time": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "trigger": data.get("trigger"),
            "verifier": verifier.method,
            "checked": len(items),
            "present": len(items) - len(missing),
            "missing": [{"id": i.id, "category": i.category, "text": i.text} for i in missing],
            "repaired": [i.id for i in repair.included],
            "over_budget": [i.id for i in repair.dropped],
            "summary_chars": len(summary),
            "repair_chars": len(repair.text),
            "model_calls": llm.usage.calls if llm else 0,
            "input_tokens": llm.usage.input_tokens if llm else 0,
            "output_tokens": llm.usage.output_tokens if llm else 0,
            "delivered": None,
        }
    )


def deliver(data: dict, deadline: float) -> str:
    """Hand the pending repair to the model, once."""
    session = Session(data.get("session_id", ""))
    if not session.pending_path.exists():
        return ""
    text = session.take_pending()
    if not text:
        return ""
    event = data.get("hook_event_name")
    reports = session.reports()
    if reports:
        reports[-1]["delivered"] = event
        from ..ledger import write_json

        write_json(session.report_path, reports)
    return json.dumps({"hookSpecificOutput": {"hookEventName": event, "additionalContext": text}})


# event name -> (handler, seconds allowed; kept under the timeout in hooks.json)
HANDLERS = {
    "Stop": (on_stop, 100),
    "PreCompact": (on_pre_compact, 85),
    "PostCompact": (on_post_compact, 80),
    "UserPromptSubmit": (deliver, 8),
    "PostToolUse": (deliver, 8),
}


def handle(data: dict) -> str:
    """Run the handler for one hook input and return what to print."""
    # Hooks inside a subagent see its context, not the conversation being guarded.
    if data.get("agent_id"):
        return ""
    entry = HANDLERS.get(data.get("hook_event_name"))
    if not entry:
        return ""
    handler, seconds = entry
    return handler(data, time.monotonic() + seconds) or ""


def main(argv: list[str]) -> None:
    """Entry point for hooks/run.py. A failing hook must never disturb the session."""
    if argv and argv[0] == "status":
        status_module.main(argv[1:])
        return
    if os.environ.get(INTERNAL_ENV):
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
