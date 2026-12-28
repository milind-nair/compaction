"""Hook handlers.

Recall (on by default) makes what a compaction dropped available again from the
transcript: SessionStart says where it is, UserPromptSubmit quotes the passages
that bear on the prompt. The ledger (off by default; it costs model calls) is
the verify-and-repair below.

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
import uuid

from ..extractor import CHUNK_CHARS, MAX_BAD_REPLIES, Extractor
from ..ledger import read_json, write_json, write_text
from ..llm import INTERNAL_ENV, LLM, BadReply, LLMError, Usage, default_llm
from ..repairer import build_repair, join_repair, keep_instructions, split_repair
from ..verifier import HybridVerifier, PresenceVerifier
from . import status as status_module
from .memory import loaded_memory
from .recall import Archive
from .state import Session, log
from .transcript import chunks, contains, long_path, preserved_text, read_new

MAX_BACKLOG_CHARS = 200_000  # oldest text is skipped when the plugin joins a long session
MAX_FAILURES = MAX_BAD_REPLIES  # also failed calls in a row before the user is told
STALE_PENDING = 7 * 86400  # seconds before another session's undelivered file is dropped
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


def enabled(name: str, default: bool) -> bool:
    value = option(name, "").strip().lower()
    if value in ("on", "true", "1", "yes"):
        return True
    if value in ("off", "false", "0", "no"):
        return False
    return default


def recall_on() -> bool:
    return enabled("RECALL", True)


def ledger_on() -> bool:
    return enabled("LEDGER", False)


def note_settings(session: Session) -> None:
    """For status, which does not get the plugin's options."""
    settings = {"recall": recall_on(), "ledger": ledger_on()}
    try:
        if read_json(session.settings_path, {}) != settings:
            write_json(session.settings_path, settings)
    except (OSError, ValueError):
        log(traceback.format_exc())


def make_llm(deadline: float) -> LLM:
    llm = default_llm(option("MODEL", "") or None)
    llm.deadline = deadline
    return llm


def repair_budget() -> int:
    return min(number("MAX_REPAIR_CHARS", 4000), 9500)


def project_dir(data: dict) -> str:
    return os.environ.get("CLAUDE_PROJECT_DIR") or data.get("cwd") or ""


def file_size(path: str) -> int | None:
    try:
        return os.path.getsize(long_path(path))
    except OSError:
        return None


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


def record_skip(session: Session, state: dict, chars: int, reason: str) -> None:
    """Text that will never be read: count it for good, and say so."""
    state["skipped_chars"] = state.get("skipped_chars", 0) + chars
    log(f"skipped {chars} characters of the conversation: {reason}")
    if not state.get("warned_skip"):  # once per outage
        state["warned_skip"] = (
            f"compaction-guard skipped {state['skipped_chars']} characters of this session's conversation "
            f"({reason.rstrip('.')}). What was said only there is not tracked. "
            "Run /compaction-guard:status for details."
        )
        session.set_notice(state["warned_skip"])


def note_error(state: dict, reason: str) -> None:
    state["last_error"] = {"time": timestamp(), "message": reason}


def recovered(session: Session, state: dict) -> None:
    state.pop("last_error", None)
    state.pop("transient", None)
    skip_notice = state.pop("warned_skip", "")
    if state.pop("warned", None):  # "not recording" is over; skipped text stays skipped
        session.set_notice(skip_notice)


def catch_up(session: Session, state: dict, transcript_path: str, deadline: float,
             last_message: str = "") -> bool:
    """Feed unread transcript text to the extractor. Call with the session lock held.

    The cursor advances chunk by chunk, so a timeout or model error resumes
    where it left off next time. Returns False when text is left to be retried.
    Only a BadReply can make us give up on text: other errors may pass.
    """
    last_message = (last_message or "").strip()
    missing = not transcript_path or not os.path.exists(long_path(transcript_path))
    skipped, why_skipped = 0, ""
    if missing:  # no cursor to move; the reply Claude Code handed us is all there is
        batches = [(f"assistant: {last_message}", None)] if last_message else []
    else:
        offset = state.get("offset", 0) if state.get("transcript") == transcript_path else 0
        rows = read_new(transcript_path, offset)
        total = sum(len(text) for text, _ in rows)
        skip = 0
        while total > MAX_BACKLOG_CHARS and skip < len(rows) - 1:
            total -= len(rows[skip][0])
            skip += 1
        if skip:
            skipped = sum(len(text) for text, _ in rows[:skip])
            why_skipped = f"the unread backlog was over {MAX_BACKLOG_CHARS} characters"
            rows = rows[skip:]
        batches = chunks(rows, CHUNK_CHARS)
        # The transcript can lag behind the reply that just finished. A hook that
        # runs late must not feed an old reply back in as if it were new.
        needle = last_message[:200]
        if last_message and not any(needle in text for text, _ in batches) \
                and not contains(transcript_path, needle):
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
                note_error(state, reason)
                warn(session, state, reason)
                session.save_state(state)
                return False
            ledger = session.ledger()
            try:
                Extractor(llm, max_chars=max(CHUNK_CHARS, len(text))).extract(
                    ledger, text, state.get("turns", 0)
                )
            except BadReply as error:
                state.pop("transient", None)
                state["failures"] = state.get("failures", 0) + 1
                reason = one_line(error)
                log(f"unusable reply ({state['failures']}): {reason}")
                note_error(state, reason)
                if end is None or state["failures"] < MAX_FAILURES:
                    session.save_state(state)
                    return False
                skipped += len(text)
                why_skipped = f"the model gave no usable answer {MAX_FAILURES} times: {reason}"
            except LLMError as error:
                state["transient"] = state.get("transient", 0) + 1
                reason = one_line(error)
                log(f"extraction failed ({state['transient']}): {reason}")
                note_error(state, reason)
                if state["transient"] >= MAX_FAILURES:
                    warn(session, state, reason)
                session.save_state(state)
                return False
            else:
                ledger.save(session.ledger_path)
                recovered(session, state)
            usage = state.setdefault("extraction", {"calls": 0, "input_tokens": 0, "output_tokens": 0})
            for key in usage:
                usage[key] += getattr(llm.usage, key)
        if end is not None:
            state["offset"], state["failures"] = end, 0
            if skipped:  # only now is the cursor past it
                record_skip(session, state, skipped, why_skipped)
                skipped = 0
        session.save_state(state)
    if missing:
        reason = f"the transcript file is missing: {transcript_path or '(none given)'}"
        log(reason)
        note_error(state, reason)
        session.save_state(state)
        return False
    return True


def caught_up(session: Session, state: dict, data: dict) -> None:
    """After a full catch-up: queue what a check made while behind could not see."""
    offset = state.get("offset", 0)
    size = session.behind_size()
    if size is not None and offset >= size:
        session.behind_path.unlink()
    reports = session.reports()
    report = reports[-1] if reports else {}
    if not report.get("behind") or "caught_up" in report or offset < report.get("behind_size", 0):
        return
    active = session.ledger().active()
    late = [i for i in active if report.get("known", {}).get(i.id) != i.text]
    memory = loaded_memory(project_dir(data))
    late = [r.item for r in PresenceVerifier().check(late, memory) if not r.present]
    report["caught_up"] = [i.id for i in late]
    repair = None
    if late:
        _, pending = session.take_pending()
        wanted = {i.id for i in late} | set(report["repaired"] if pending else [])
        repair = build_repair([i for i in active if i.id in wanted], max_chars=repair_budget())
        report.update(repaired=[i.id for i in repair.included], over_budget=[i.id for i in repair.dropped],
                      repair_chars=len(repair.text), delivered=None)
    try:
        session.save_reports(reports)
    except OSError:
        log(traceback.format_exc())
    if repair:
        session.set_pending(repair.text, report.get("id", ""))


def on_stop(data: dict, deadline: float) -> None:
    session = Session(data.get("session_id", ""))
    note_settings(session)
    if not ledger_on():
        return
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
            caught_up(session, state, data)


def on_pre_compact(data: dict, deadline: float) -> str:
    session = Session(data.get("session_id", ""))
    # Marked first, so a hook that is killed or locked out still leaves the mark.
    size = file_size(data.get("transcript_path") or "") or 0
    session.dir.mkdir(parents=True, exist_ok=True)
    note_settings(session)
    write_text(session.precompact_path, str(size))
    if not ledger_on():
        return ""
    session.behind_path.write_text(str(size), encoding="utf-8")
    with session.lock(wait=max(0.0, deadline - time.monotonic() - 20)) as held:
        if held:
            try:  # on any failure, still print instructions from what the ledger has
                state = session.state()
                if catch_up(session, state, data.get("transcript_path", ""), deadline):
                    state["unprocessed"] = 0
                    session.save_state(state)
                    if session.behind_path.exists():  # everything there was has been read
                        session.behind_path.unlink()
                    caught_up(session, state, data)
            except Exception:
                log(traceback.format_exc())
    if option("STEER", "off").strip().lower() != "on":
        return ""
    return keep_instructions(session.ledger().active())


def on_post_compact(data: dict, deadline: float) -> None:
    session = Session(data.get("session_id", ""))
    note_settings(session)
    session.set_compacted(recall_on())
    if not ledger_on():
        return
    behind = session.behind_size()  # read before the ledger, which may be catching up
    items = session.ledger().active()
    summary = data.get("compact_summary") or ""
    if behind is None:
        if not items:
            session.set_pending("")  # every item was retired, so an older repair is stale
            return
        if not summary:
            # Nothing was checked, so an older undelivered repair still stands.
            log("PostCompact gave no compact_summary; nothing verified")
            return
    checked = items if summary else []
    llm = None
    judge_error = None
    verifier = PresenceVerifier()
    if checked and option("VERIFIER", "judge").lower() != "presence":
        try:
            llm = make_llm(deadline)
            verifier = HybridVerifier(llm)
        except LLMError as error:
            judge_error = one_line(error)
            log(f"judge unavailable, using presence check: {judge_error}")
    results = []
    if checked:
        # CLAUDE.md is loaded again after compaction, so what it says is not lost.
        results = verifier.check(checked, f"{summary}\n\n{loaded_memory(project_dir(data))}")
    # HybridVerifier keeps the lexical verdict when the judge gives none.
    unjudged = sum(r.method == "presence" for r in results)
    if llm and unjudged:
        judge_error = f"no verdict from the model for {unjudged} of {len(checked)} item(s)"
        log(f"judge failed, using presence check: {judge_error}")
    missing = [r.item for r in results if not r.present]
    repair = build_repair(missing, max_chars=repair_budget())
    transcript = data.get("transcript_path") or ""
    usage = llm.usage if llm else Usage()
    report = {
        "id": uuid.uuid4().hex[:12],
        "time": timestamp(),
        "trigger": data.get("trigger"),
        "verifier": verifier.method,
        "judge_error": judge_error,
        "checked": len(checked),
        "present": len(checked) - len(missing),
        "missing": [{"id": i.id, "category": i.category, "text": i.text} for i in missing],
        "repaired": [i.id for i in repair.included],
        "over_budget": [i.id for i in repair.dropped],
        "summary_chars": len(summary),
        "repair_chars": len(repair.text),
        "model_calls": usage.calls,
        "input_tokens": usage.input_tokens,
        "output_tokens": usage.output_tokens,
        "delivered": None,
        "transcript": transcript,
        "transcript_size": file_size(transcript),
    }
    if behind is not None:
        report.update(behind=True, behind_size=behind, known={i.id: i.text for i in items})
    with session.lock(wait=10):  # against a catch-up queueing late items; write even without it
        if not summary and session.pending_path.exists():  # the older repair still stands
            older = session.reports()
            report["repaired"] = older[-1].get("repaired", []) if older else []
        try:
            session.add_report(report)  # first, so that whoever delivers finds it
        except OSError:
            log(traceback.format_exc())
        if summary or not items:
            session.set_pending(repair.text, report["id"])


def drop_kept(session: Session, report_id: str, text: str, data: dict) -> tuple[str, list]:
    """Take out of a repair what the messages kept by the compaction still say.

    This waits until delivery: at PostCompact the transcript does not yet name them.
    """
    report = next((r for r in reversed(session.reports()) if r.get("id") == report_id), None)
    path = data.get("transcript_path") or ""
    if not report or report.get("transcript_size") is None or report.get("transcript") != path:
        return text, []
    kept_messages = preserved_text(path, report["transcript_size"])
    if not kept_messages:
        return text, []
    header, items = split_repair(text)
    results = PresenceVerifier().check(items, kept_messages)
    left = [r.item for r in results if not r.present]
    return join_repair(header, left), [r.item.text for r in results if r.present]


def mark_delivered(session: Session, report_id: str, how: str, kept: list) -> None:
    reports = session.reports()
    for report in reversed(reports):
        if not report_id or report.get("id") == report_id:
            report["delivered"] = how
            if kept:
                report["kept"] = kept
            session.save_reports(reports)
            return


def drop_stale_pending(session: Session) -> None:
    """Files left by finished sessions would keep the shell shortcut in hooks.json off."""
    for path in session.dir.parent.glob("*/pending-*.txt"):
        try:
            if path.parent != session.dir and time.time() - path.stat().st_mtime > STALE_PENDING:
                path.unlink()
        except OSError:
            pass


def recall_budget(used: int) -> int:
    return min(number("RECALL_CHARS", 6000), MAX_CONTEXT_CHARS - used)


def excerpts(archive: Archive, query: str, used: int, recent: bool = False) -> str:
    found = archive.search(query, recall_budget(used), recent)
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


def on_session_start(data: dict, deadline: float) -> str:
    source = data.get("source")
    if source not in ("compact", "resume"):
        return ""
    session = Session(data.get("session_id", ""))
    note_settings(session)
    if not recall_on():
        session.set_compacted(False)
        return ""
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
    return json.dumps({"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": text}})


def prompt_excerpts(session: Session, data: dict) -> str:
    if data.get("hook_event_name") != "UserPromptSubmit" or not session.compacted_path.exists():
        return ""
    if not recall_on():
        return ""
    archive = Archive(data.get("transcript_path") or "", session)
    if not archive.refresh():
        return ""
    try:  # leave room for a repair going out with it
        used = session.pending_path.stat().st_size + 2
    except OSError:
        used = 0
    return excerpts(archive, data.get("prompt") or "", used)


def deliver(data: dict, deadline: float) -> str:
    """Add excerpts for the prompt; hand over any pending repair and notice, once.

    Once claimed, nothing here may fail to print them.
    """
    session = Session(data.get("session_id", ""))
    drop_stale_pending(session)
    try:  # before anything is claimed: this can take a while
        found = prompt_excerpts(session, data)
    except Exception:
        log(traceback.format_exc())
        found = ""
    report_id, text = session.take_pending()
    notice = session.take_notice()
    event = data.get("hook_event_name")
    claimed, kept = bool(text), []
    if claimed:
        try:
            text, kept = drop_kept(session, report_id, text, data)
        except Exception:
            log(traceback.format_exc())
    output: dict = {}
    if notice:
        output["systemMessage"] = notice
    context = "\n\n".join(filter(None, (text, found)))
    if context:
        output["hookSpecificOutput"] = {"hookEventName": event, "additionalContext": context}
    if claimed:
        try:
            mark_delivered(session, report_id, event if text else "kept messages", kept)
        except Exception:
            log(traceback.format_exc())
    return json.dumps(output) if output else ""


# event name -> (handler, seconds allowed; kept under the timeout in hooks.json)
HANDLERS = {
    "Stop": (on_stop, 100),
    "PreCompact": (on_pre_compact, 85),
    "PostCompact": (on_post_compact, 80),
    "SessionStart": (on_session_start, 45),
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
