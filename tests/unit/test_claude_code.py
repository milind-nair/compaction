import json
import os
import subprocess
import sys

import pytest

from compaction_repair.claude_code import hooks
from compaction_repair.claude_code.memory import loaded_memory
from compaction_repair.claude_code.state import Session, file_lock
from compaction_repair.claude_code.status import main as status_main, render
from compaction_repair.claude_code.transcript import chunks, read_new
from compaction_repair.llm import LLM, BadReply, LLMError


class FakeLLM(LLM):
    """Adds one fact per extraction call, or fails when told to."""

    def __init__(self):
        super().__init__()
        self.prompts = []
        self.fail = False
        self.error = LLMError

    def complete(self, system, prompt, *, schema=None, max_tokens=4000):
        if self.fail:
            raise self.error("boom")
        self.prompts.append(prompt)
        return json.dumps({"ops": [{"op": "add", "category": "fact", "text": f"Fact {len(self.prompts)}."}]})


@pytest.fixture
def llm(monkeypatch, tmp_path):
    for name in list(os.environ):
        if name.startswith(("COMPACTION_GUARD_", "CLAUDE_PLUGIN_")) or name == "CLAUDE_PROJECT_DIR":
            monkeypatch.delenv(name)
    monkeypatch.setenv("COMPACTION_GUARD_DATA", str(tmp_path / "data"))
    monkeypatch.setenv("COMPACTION_GUARD_LEDGER", "on")  # off unless asked for
    # Never read the real ~/.claude, or a CLAUDE.md above the working directory.
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(tmp_path / "project"))
    fake = FakeLLM()
    monkeypatch.setattr(hooks, "default_llm", lambda model=None: fake)
    return fake


def entry(role, content, **extra):
    return json.dumps({"type": role, "message": {"role": role, "content": content}, **extra}) + "\n"


def write(path, *lines):
    with open(path, "a", encoding="utf-8") as handle:
        handle.write("".join(lines))


def event(name, transcript="", **extra):
    return dict(hook_event_name=name, session_id="s1", transcript_path=str(transcript), **extra)


def test_transcript_keeps_a_message_queued_during_a_turn(tmp_path):
    """The shape Claude Code 2.1.358 writes; there is no "user" entry for it."""

    def queued(prompt, mode="prompt", **extra):
        attachment = {"type": "queued_command", "prompt": prompt, "commandMode": mode, **extra}
        return json.dumps({"type": "attachment", "isSidechain": False, "attachment": attachment}) + "\n"

    path = tmp_path / "t.jsonl"
    write(
        path,
        queued("Refunds above 75 USD need two approvals."),
        queued("a background task finished", mode="task-notification"),
        queued("a message from another agent", isMeta=True),
        json.dumps({"type": "attachment", "attachment": {"type": "file", "prompt": "not typed"}}) + "\n",
    )
    texts = [text for text, _ in read_new(str(path), 0) if text]
    assert texts == ["user: Refunds above 75 USD need two approvals."]


def test_transcript_skips_bookkeeping_and_partial_lines(tmp_path):
    path = tmp_path / "t.jsonl"
    write(
        path,
        entry("user", "Use port 8443. <system-reminder>noise</system-reminder>"),
        json.dumps({"type": "attachment"}) + "\n",
        entry("user", "old summary", isCompactSummary=True),
        entry("user", "<command-name>/compact</command-name>"),
        entry("assistant", [{"type": "thinking", "thinking": "hm"}, {"type": "text", "text": "Done."}]),
        '{"type": "user", "message": {"role": "us',
    )
    rows = read_new(str(path), 0)
    assert [text for text, _ in rows if text] == ["user: Use port 8443.", "assistant: Done."]
    assert read_new(str(path), rows[-1][1]) == []
    assert chunks(rows, 20) == [("user: Use port 8443.", rows[3][1]), ("assistant: Done.", rows[4][1])]


def test_stop_extracts_only_new_text_at_the_configured_cadence(llm, tmp_path, monkeypatch):
    monkeypatch.setenv("CLAUDE_PLUGIN_OPTION_EVERY_N", "2")
    monkeypatch.setenv("COMPACTION_GUARD_STEER", "on")
    path = tmp_path / "t.jsonl"
    write(path, entry("user", "first turn"))
    assert hooks.handle(event("Stop", path)) == ""
    assert llm.prompts == []
    write(path, entry("user", "second turn"))
    hooks.handle(event("Stop", path, last_assistant_message="not flushed yet"))
    assert len(llm.prompts) == 1
    assert all(t in llm.prompts[0] for t in ("first turn", "second turn", "assistant: not flushed yet"))
    write(path, entry("user", "third turn"))
    keep = hooks.handle(event("PreCompact", path))  # catches up despite the cadence
    assert "third turn" in llm.prompts[1] and "second turn" not in llm.prompts[1]
    assert "Fact 1." in keep and "Fact 2." in keep


def test_failed_extraction_is_retried_then_skipped(llm, tmp_path):
    path = tmp_path / "t.jsonl"
    write(path, entry("user", "important"))
    llm.fail = True
    hooks.handle(event("Stop", path))
    assert Session("s1").state().get("offset", 0) == 0
    llm.fail = False
    hooks.handle(event("Stop", path))
    assert "important" in llm.prompts[0]
    llm.fail, llm.error = True, BadReply
    write(path, entry("user", "poison"))
    for _ in range(hooks.MAX_FAILURES):
        hooks.handle(event("Stop", path))
    assert Session("s1").state()["offset"] == path.stat().st_size


def test_verify_then_deliver_once(llm, monkeypatch):
    monkeypatch.setenv("COMPACTION_GUARD_VERIFIER", "presence")
    session = Session("s1")
    ledger = session.ledger()
    ledger.add("constraint", "Never delete the audit log.")
    ledger.add("fact", "The API port is 8443.")
    ledger.save(session.ledger_path)
    hooks.handle(event("PostCompact", trigger="manual", compact_summary="The API port is 8443."))
    out = json.loads(hooks.handle(event("PostToolBatch")))["hookSpecificOutput"]
    assert out["hookEventName"] == "PostToolBatch"
    assert "audit log" in out["additionalContext"] and "8443" not in out["additionalContext"]
    assert hooks.handle(event("UserPromptSubmit")) == ""
    assert session.reports()[-1]["delivered"] == "PostToolBatch"
    assert llm.prompts == []
    # A later compaction that keeps everything clears nothing to deliver.
    hooks.handle(event("PostCompact", compact_summary="Never delete the audit log. The API port is 8443."))
    assert hooks.handle(event("UserPromptSubmit")) == ""


def test_subagents_and_unknown_events_are_ignored(llm):
    Session("s1").set_pending("repair")
    assert hooks.handle(event("PostToolBatch", agent_id="sub-1")) == ""
    assert hooks.handle(event("SessionEnd")) == ""
    assert Session("s1").pending_path.exists()


def test_lock_excludes_and_recovers_from_a_stale_holder(llm, tmp_path):
    path = tmp_path / "x.lock"
    with file_lock(path, wait=0) as first:
        with file_lock(path, wait=0.2) as second:
            assert first and not second
    path.touch()
    os.utime(path, (1, 1))
    with file_lock(path, wait=0) as held:
        assert held


def test_new_transcript_starts_at_the_beginning_even_if_the_first_call_fails(llm, tmp_path):
    old, new = tmp_path / "old.jsonl", tmp_path / "new.jsonl"
    write(old, entry("user", "a long first conversation " * 20))
    hooks.handle(event("Stop", old))
    write(new, entry("user", "start of the second file"), entry("user", "more " * 200))
    llm.fail = True
    hooks.handle(event("Stop", new))
    llm.fail = False
    hooks.handle(event("Stop", new))
    assert "start of the second file" in llm.prompts[-1]


def no_backend(model=None):
    raise LLMError("the claude CLI was not found on PATH")


def test_unavailable_backend_keeps_the_text_and_warns_once(llm, tmp_path, monkeypatch, capsysbinary):
    monkeypatch.setenv("COMPACTION_GUARD_EVERY_N", "2")
    path = tmp_path / "t.jsonl"
    write(path, entry("user", "important"))
    monkeypatch.setattr(hooks, "default_llm", no_backend)
    session = Session("s1")
    for _ in range(2 + hooks.MAX_FAILURES):
        hooks.handle(event("Stop", path))
    state = session.state()
    assert state["offset"] == 0 and not state.get("failures")
    assert state["unprocessed"] == 2 + hooks.MAX_FAILURES
    assert "not found" in state["last_error"]["message"]
    errors = (tmp_path / "data" / "errors.log").read_text(encoding="utf-8")
    assert "Traceback" not in errors
    status_main([])
    shown = capsysbinary.readouterr().out.decode("utf-8")
    assert "Not recording: the claude CLI" in shown and "5 turn(s) waiting" in shown
    assert "Last logged problem" not in shown  # not the same failure twice

    out = json.loads(hooks.handle(event("PostToolBatch")))
    assert list(out) == ["systemMessage"] and "not found" in out["systemMessage"]
    hooks.handle(event("PreCompact", path))
    assert hooks.handle(event("UserPromptSubmit")) == ""  # once per outage
    assert session.state()["unprocessed"] == 5

    monkeypatch.setattr(hooks, "default_llm", lambda model=None: llm)
    hooks.handle(event("Stop", path))  # retried at once, not after another two turns
    assert "important" in llm.prompts[0]
    state = session.state()
    assert state["unprocessed"] == 0 and "last_error" not in state and "warned" not in state


def test_recovery_drops_an_undelivered_notice_and_allows_the_next(llm, tmp_path, monkeypatch):
    path = tmp_path / "t.jsonl"
    session = Session("s1")
    write(path, entry("user", "one"))
    monkeypatch.setattr(hooks, "default_llm", no_backend)
    hooks.handle(event("Stop", path))
    assert session.notice_path.exists()
    monkeypatch.setattr(hooks, "default_llm", lambda model=None: llm)
    hooks.handle(event("Stop", path))
    assert not session.notice_path.exists()
    llm.fail = True
    write(path, entry("user", "two"))
    for _ in range(hooks.MAX_FAILURES - 1):
        hooks.handle(event("Stop", path))
    assert not session.notice_path.exists()  # still being retried
    hooks.handle(event("Stop", path))
    assert "boom" in session.take_notice()
    assert session.state()["last_error"]["message"] == "boom"


def test_notice_and_repair_are_one_json_object(llm):
    session = Session("s1")
    session.add_report({"delivered": None})
    session.set_notice("notice")
    hooks.handle(event("PostToolBatch"))
    assert session.reports()[-1]["delivered"] is None
    session.set_notice("notice")
    session.set_pending("repair")
    out = json.loads(hooks.handle(event("UserPromptSubmit")))
    assert out["systemMessage"] == "notice"
    assert out["hookSpecificOutput"]["additionalContext"] == "repair"
    assert list(session.dir.glob("pending-*")) == []


def test_make_llm_hands_the_backend_the_deadline(llm):
    assert hooks.make_llm(123.0).deadline == 123.0


def test_judge_fallback_is_reported(llm, monkeypatch):
    session = Session("s1")
    ledger = session.ledger()
    ledger.add("fact", "The API port is 8443.")
    ledger.save(session.ledger_path)
    llm.fail = True
    hooks.handle(event("PostCompact", compact_summary="Nothing."))
    assert "1 of 1" in session.reports()[-1]["judge_error"]
    assert "fell back to word matching" in render(session)
    monkeypatch.setattr(hooks, "default_llm", no_backend)
    hooks.handle(event("PostCompact", compact_summary="Nothing."))
    assert "not found" in session.reports()[-1]["judge_error"]
    monkeypatch.setenv("COMPACTION_GUARD_VERIFIER", "presence")
    hooks.handle(event("PostCompact", compact_summary="Nothing."))
    assert session.reports()[-1]["judge_error"] is None


def test_items_in_claude_md_are_not_repaired(llm, tmp_path, monkeypatch):
    monkeypatch.setenv("COMPACTION_GUARD_VERIFIER", "presence")
    session = Session("s1")
    ledger = session.ledger()
    ledger.add("constraint", "Never delete the audit log.")
    ledger.add("fact", "The API port is 8443.")
    ledger.save(session.ledger_path)
    (tmp_path / "project").mkdir()
    (tmp_path / "project" / "CLAUDE.md").write_text("Never delete the audit log.", encoding="utf-8")
    hooks.handle(event("PostCompact", compact_summary="Other work."))
    report = session.reports()[-1]
    assert [m["text"] for m in report["missing"]] == ["The API port is 8443."]
    assert report["summary_chars"] == len("Other work.")
    hooks.handle(event("PostCompact", compact_summary=""))
    assert len(session.reports()) == 1


def test_loaded_memory(llm, tmp_path, monkeypatch):
    project = tmp_path / "parent" / "project"
    files = {
        tmp_path / "config" / "CLAUDE.md": "user",
        tmp_path / "parent" / "CLAUDE.md": "parent <!-- commented out -->",
        project / "CLAUDE.md": "root @imported.md",
        project / ".claude" / "CLAUDE.md": "dot",
        project / "CLAUDE.local.md": "local",
        project / "imported.md": "IMPORTED",
        project / ".claude" / "rules" / "r.md": "RULE",
        project / "nested" / "CLAUDE.md": "NESTED",
    }
    for path, text in files.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    text = loaded_memory(str(project))
    for wanted in ("user", "parent", "root", "dot", "local"):
        assert text.count(wanted) == 1
    assert not any(t in text for t in ("IMPORTED", "RULE", "NESTED", "commented out"))
    # The config dir inside the tree is read once; unreadable files are skipped.
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(project / ".claude"))
    (project / "CLAUDE.local.md").write_bytes(b"\xff\xfe bad")
    assert loaded_memory(str(project)).count("dot") == 1
    (project / "CLAUDE.md").write_text("x" * 70_000, encoding="utf-8")
    assert len(loaded_memory(str(project))) == 60_000


def notices(session):
    return session.notice_path.read_text(encoding="utf-8") if session.notice_path.exists() else ""


def seed(*texts):
    session = Session("s1")
    ledger = session.ledger()
    for text in texts:
        ledger.add("decision", text)
    ledger.save(session.ledger_path)
    return session


def test_transient_failures_never_give_up_on_text(llm, tmp_path):
    path = tmp_path / "t.jsonl"
    write(path, entry("user", "important"))
    session = Session("s1")
    llm.fail = True
    for attempt in range(1, 8):
        hooks.handle(event("Stop", path))
        assert session.notice_path.exists() == (attempt == hooks.MAX_FAILURES)
        session.take_notice()
    state = session.state()
    assert state["offset"] == 0 and not state.get("skipped_chars")
    llm.fail = False
    hooks.handle(event("Stop", path))
    assert "important" in llm.prompts[0]


def test_skipped_text_is_counted_for_good(llm, tmp_path, monkeypatch):
    path = tmp_path / "t.jsonl"
    session = Session("s1")
    write(path, entry("user", "poison"))
    llm.fail, llm.error = True, BadReply
    for _ in range(hooks.MAX_FAILURES):
        hooks.handle(event("Stop", path))
    skipped = session.state()["skipped_chars"]
    assert skipped == len("user: poison") and f"skipped {skipped} characters" in notices(session)
    llm.fail = False
    write(path, entry("user", "fine"))
    hooks.handle(event("Stop", path))
    assert session.state()["skipped_chars"] == skipped and "skipped" in notices(session)
    assert f"Skipped: {skipped} characters" in render(session)

    # The backlog limit counts too, once, and only when the cursor has moved past it.
    monkeypatch.setattr(hooks, "MAX_BACKLOG_CHARS", 100)
    write(path, entry("user", "a" * 80), entry("user", "b" * 80))
    llm.fail, llm.error = True, LLMError
    hooks.handle(event("Stop", path))
    assert session.state()["skipped_chars"] == skipped
    llm.fail = False
    hooks.handle(event("Stop", path))
    assert session.state()["skipped_chars"] == skipped + len("user: ") + 80


def test_a_late_stop_does_not_feed_an_old_reply_back(llm, tmp_path):
    path = tmp_path / "t.jsonl"
    write(path, entry("assistant", "Use Postgres."), entry("assistant", "Use MySQL."))
    hooks.handle(event("Stop", path, last_assistant_message="Use MySQL."))
    hooks.handle(event("Stop", path, last_assistant_message="Use Postgres."))
    assert len(llm.prompts) == 1


def test_a_missing_transcript_is_not_processed(llm, tmp_path):
    session = Session("s1")
    hooks.handle(event("Stop", tmp_path / "gone.jsonl", last_assistant_message="Use MySQL."))
    state = session.state()
    assert "Use MySQL." in llm.prompts[0]
    assert state["unprocessed"] == 1 and "missing" in state["last_error"]["message"]


def test_items_recorded_after_a_check_made_while_behind_are_repaired(llm, tmp_path, monkeypatch):
    monkeypatch.setenv("COMPACTION_GUARD_VERIFIER", "presence")
    path = tmp_path / "t.jsonl"
    write(path, entry("user", "important"))
    session = seed("Old rule stays.")
    llm.fail = True
    hooks.handle(event("PreCompact", path))
    hooks.handle(event("PostCompact", path, compact_summary="Nothing."))
    report = session.reports()[-1]
    assert report["behind"] and "has not caught up" in render(session)
    llm.fail = False
    hooks.handle(event("Stop", path))
    assert session.behind_size() is None
    out = json.loads(hooks.handle(event("UserPromptSubmit", path)))
    text = out["hookSpecificOutput"]["additionalContext"]
    assert "Old rule stays." in text and "Fact 1." in text  # still pending, plus the late one
    assert session.reports()[-1]["delivered"] == "UserPromptSubmit"


def test_a_locked_out_pre_compact_is_behind_even_with_an_empty_ledger(llm, tmp_path, monkeypatch):
    path = tmp_path / "t.jsonl"
    write(path, entry("user", "important"))
    session = Session("s1")
    with session.lock(wait=0):
        monkeypatch.setitem(hooks.HANDLERS, "PreCompact", (hooks.on_pre_compact, 20))
        hooks.handle(event("PreCompact", path))
    hooks.handle(event("PostCompact", path, compact_summary="Nothing."))
    assert session.reports()[-1]["behind"]
    assert "could not get the lock" in (tmp_path / "data" / "errors.log").read_text(encoding="utf-8")
    hooks.handle(event("Stop", path))
    assert "Fact 1." in session.take_pending()[1]


def test_steering_is_off_unless_asked_for(llm, monkeypatch):
    seed("Keep me.")
    assert hooks.handle(event("PreCompact")) == ""
    monkeypatch.setenv("COMPACTION_GUARD_STEER", "on")
    assert "Keep me." in hooks.handle(event("PreCompact"))


def test_a_claimed_repair_is_delivered_even_if_the_report_cannot_be_written(llm, monkeypatch):
    session = Session("s1")
    session.add_report({"id": "new", "delivered": None})
    session.set_pending("repair", "old")
    hooks.handle(event("UserPromptSubmit"))
    assert session.reports()[-1]["delivered"] is None  # not this report's repair
    session.set_pending("repair", "new")

    def locked(*args):
        raise PermissionError("locked")

    monkeypatch.setattr(Session, "save_reports", locked)
    out = json.loads(hooks.handle(event("UserPromptSubmit")))
    assert out["hookSpecificOutput"]["additionalContext"] == "repair"


def test_old_files_of_other_sessions_are_dropped(llm):
    old, recent = Session("old"), Session("recent")
    for session in (old, recent):
        session.set_pending("x")
    os.utime(old.pending_path, (1, 1))
    Session("s1").set_notice("n")
    hooks.handle(event("UserPromptSubmit"))
    assert not old.pending_path.exists() and recent.pending_path.exists()


def test_lock_is_released_only_by_its_owner_and_taken_from_the_dead(llm, tmp_path):
    path = tmp_path / "x.lock"
    with file_lock(path, wait=0):
        path.write_text(f"{os.getpid()} someone-else")
    assert path.exists()
    with file_lock(path, wait=0) as held:
        assert not held  # its process is alive
    done = subprocess.Popen([sys.executable, "-c", "pass"])
    done.wait()
    path.write_text(f"{done.pid} dead")
    with file_lock(path, wait=0) as held:
        assert held


def test_an_empty_ledger_clears_an_older_repair_but_an_empty_summary_does_not(llm):
    session = Session("s1")
    session.set_pending("repair")
    hooks.handle(event("PostCompact", compact_summary="x"))
    assert not session.pending_path.exists()
    seed("A rule.")
    session.set_pending("repair")
    hooks.handle(event("PostCompact", compact_summary=""))
    assert session.pending_path.exists()


def test_items_still_in_the_kept_messages_are_not_repaired(llm, tmp_path, monkeypatch):
    monkeypatch.setenv("COMPACTION_GUARD_VERIFIER", "presence")
    path = tmp_path / "t.jsonl"

    def boundary(*uuids):
        meta = {"preservedMessages": {"uuids": list(uuids)}}
        return json.dumps({"type": "system", "subtype": "compact_boundary", "compactMetadata": meta}) + "\n"

    write(path, entry("user", "Never delete the audit log.", uuid="a"), boundary())  # an earlier one
    session = seed("Never delete the audit log.", "The API port is 8443.")
    hooks.handle(event("PostCompact", path, compact_summary="Other."))
    write(path, boundary("a"))  # written after the hook, as Claude Code does
    out = json.loads(hooks.handle(event("UserPromptSubmit", path)))["hookSpecificOutput"]
    assert "8443" in out["additionalContext"] and "audit" not in out["additionalContext"]
    assert session.reports()[-1]["kept"] == ["Never delete the audit log."]
    assert "1 of these were still in the messages kept" in render(session)

