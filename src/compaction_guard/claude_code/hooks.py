"""Hook handlers.

Claude Code runs them in this order around a compaction:
PreCompact, SessionStart(source=compact), PostCompact. The summary only exists
at PostCompact, which cannot add context, so the repair found there is delivered
by the next UserPromptSubmit or PostToolBatch hook, which also shows the user
any notice that the session is not being recorded.
"""

from __future__ import annotations

import json
import os
import sys
import time
import traceback

from ..extractor import Extractor
from ..ledger import write_json
from ..llm import INTERNAL_ENV, LLM, LLMError, default_llm
from ..repairer import build_repair, keep_instructions
from ..verifier import HybridVerifier, PresenceVerifier
from . import status as status_module
from .memory import loaded_memory
from .state import Session, log
from .transcript import chunks, read_new

CHUNK_CHARS = 24_000
MAX_BACKLOG_CHARS = 200_000  # oldest text is skipped when the plugin joins a long session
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
        left = deadline - time.monotonic()
        llm.timeout = max(5.0, left if llm.timeout is None else min(llm.timeout, left))
    return llm


def timestamp() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def one_line(error: Exception) -> str:
    return " ".join(str(error).split())[:300]


def warn(session: Session, state: dict, reason: str) -> None:
    """Tell the user once per outage; a successful extraction ends the outage."""
    if not state.get("warned"):
        session.set_notice(
            f"compaction-guard is not recording this session: {reason.rstrip('.')}. "
            "Run /compaction-guard:status for details."
        )
        state["warned"] = True


def catch_up(session: Session, state: dict, transcript_path: str, deadline: float,
             last_message: str = "") -> bool:
    """Feed unread transcript text to the extractor. Call with the session lock held.

    The cursor advances chunk by chunk, so a timeout or model error resumes
    where it left off next time. Returns False when text is left to be retried.
    """
    if not transcript_path or not os.path.exists(transcript_path):
        return True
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
                return False
            try:
                llm = make_llm(deadline)
            except LLMError as error:  # nothing was tried: keep the text, count no failure
                reason = one_line(error)
                log(f"no model backend: {reason}")
                state["last_error"] = {"time": timestamp(), "message": reason}
                warn(session, state, reason)
                session.save_state(state)
                return False
            ledger = session.ledger()
            try:
                Extractor(llm, max_chars=max(CHUNK_CHARS, len(text))).extract(
                    ledger, text, state.get("turns", 0)
                )
            except LLMError as error:
                state["failures"] = state.get("failures", 0) + 1
                reason = one_line(error)
                log(f"extraction failed ({state['failures']}): {reason}")
                state["last_error"] = {"time": timestamp(), "message": reason}
                if state["failures"] < MAX_FAILURES:
                    session.save_state(state)
                    return False
                log("giving up on this part of the transcript")
                warn(session, state, reason)
            else:
                ledger.save(session.ledger_path)
                state.pop("last_error", None)
                state.pop("warned", None)
                session.set_notice("")
            usage = state.setdefault("extraction", {"calls": 0, "input_tokens": 0, "output_tokens": 0})
            for key in usage:
                usage[key] += getattr(llm.usage, key)
        state["offset"], state["failures"] = end, 0
        session.save_state(state)
    return True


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
        if catch_up(session, state, data.get("transcript_path", ""), deadline,
                    data.get("last_assistant_message", "")):
            state["unprocessed"] = 0  # otherwise the next Stop retries
            session.save_state(state)


def on_pre_compact(data: dict, deadline: float) -> str:
    session = Session(data.get("session_id", ""))
    with session.lock(wait=max(0.0, deadline - time.monotonic() - 20)) as held:
        if held:
            state = session.state()
            try:
                if catch_up(session, state, data.get("transcript_path", ""), deadline):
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
    judge_error = None
    verifier = PresenceVerifier()
    if option("VERIFIER", "judge").lower() != "presence":
        try:
            llm = make_llm(deadline)
            verifier = HybridVerifier(llm)
        except LLMError as error:
            judge_error = one_line(error)
            log(f"judge unavailable, using presence check: {judge_error}")
    # CLAUDE.md is loaded again after compaction, so what it says is not lost.
    memory = loaded_memory(os.environ.get("CLAUDE_PROJECT_DIR") or data.get("cwd") or "")
    results = verifier.check(items, f"{summary}\n\n{memory}")
    # HybridVerifier keeps the lexical verdict when the judge gives none.
    unjudged = sum(r.method == "presence" for r in results)
    if llm and unjudged:
        judge_error = f"no verdict from the model for {unjudged} of {len(items)} item(s)"
        log(f"judge failed, using presence check: {judge_error}")
    missing = [r.item for r in results if not r.present]
    repair = build_repair(missing, max_chars=min(number("MAX_REPAIR_CHARS", 4000), 9500))
    session.set_pending(repair.text)
    session.add_report(
        {
            "time": timestamp(),
            "trigger": data.get("trigger"),
            "verifier": verifier.method,
            "judge_error": judge_error,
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
    """Hand the pending repair to the model and any notice to the user, once."""
    session = Session(data.get("session_id", ""))
    text, notice = session.take_pending(), session.take_notice()
    event = data.get("hook_event_name")
    output: dict = {}
    if notice:
        output["systemMessage"] = notice
    if text:
        reports = session.reports()
        if reports:
            reports[-1]["delivered"] = event
            write_json(session.report_path, reports)
        output["hookSpecificOutput"] = {"hookEventName": event, "additionalContext": text}
    return json.dumps(output) if output else ""


# event name -> (handler, seconds allowed; kept under the timeout in hooks.json)
HANDLERS = {
    "Stop": (on_stop, 100),
    "PreCompact": (on_pre_compact, 85),
    "PostCompact": (on_post_compact, 80),
    "UserPromptSubmit": (deliver, 8),
    "PostToolBatch": (deliver, 8),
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
