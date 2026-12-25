import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from compaction_guard.claude_code import hooks
from compaction_guard.claude_code.state import Session, file_lock
from compaction_guard.claude_code.transcript import chunks, read_new
from compaction_guard.llm import LLM, LLMError

ROOT = Path(__file__).resolve().parents[2]


class FakeLLM(LLM):
    """Adds one fact per extraction call, or fails when told to."""

    def __init__(self):
        super().__init__()
        self.prompts = []
        self.fail = False

    def complete(self, system, prompt, *, schema=None, max_tokens=4000):
        if self.fail:
            raise LLMError("boom")
        self.prompts.append(prompt)
        return json.dumps({"ops": [{"op": "add", "category": "fact", "text": f"Fact {len(self.prompts)}."}]})


@pytest.fixture
def llm(monkeypatch, tmp_path):
    for name in list(os.environ):
        if name.startswith(("COMPACTION_GUARD_", "CLAUDE_PLUGIN_")):
            monkeypatch.delenv(name)
    monkeypatch.setenv("COMPACTION_GUARD_DATA", str(tmp_path / "data"))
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
    llm.fail = True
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
    out = json.loads(hooks.handle(event("PostToolUse")))["hookSpecificOutput"]
    assert out["hookEventName"] == "PostToolUse"
    assert "audit log" in out["additionalContext"] and "8443" not in out["additionalContext"]
    assert hooks.handle(event("UserPromptSubmit")) == ""
    assert session.reports()[-1]["delivered"] == "PostToolUse"
    assert llm.prompts == []
    # A later compaction that keeps everything clears nothing to deliver.
    hooks.handle(event("PostCompact", compact_summary="Never delete the audit log. The API port is 8443."))
    assert hooks.handle(event("UserPromptSubmit")) == ""


def test_subagents_and_unknown_events_are_ignored(llm):
    Session("s1").set_pending("repair")
    assert hooks.handle(event("PostToolUse", agent_id="sub-1")) == ""
    assert hooks.handle(event("SessionEnd")) == ""
    assert Session("s1").pending_path.exists()


def test_lock_excludes_and_recovers_from_a_stale_holder(tmp_path):
    path = tmp_path / "x.lock"
    with file_lock(path, wait=0) as first:
        with file_lock(path, wait=0.2) as second:
            assert first and not second
    path.touch()
    os.utime(path, (1, 1))
    with file_lock(path, wait=0) as held:
        assert held


def hook_commands():
    config = json.loads((ROOT / "hooks" / "hooks.json").read_text(encoding="utf-8"))
    return {group["hooks"][0]["command"] for groups in config["hooks"].values() for group in groups}


@pytest.mark.parametrize("shell", [["sh", "-c"], ["pwsh", "-NoProfile", "-Command"], ["powershell", "-NoProfile", "-Command"]])
def test_hook_command_runs_exactly_once(shell, tmp_path):
    """Every shell Claude Code may use must deliver one repair and exit 0."""
    if not shutil.which(shell[0]):
        pytest.skip(f"{shell[0]} is not installed")
    command = hook_commands().pop().replace("${CLAUDE_PLUGIN_ROOT}", ROOT.as_posix())
    env = dict(os.environ, COMPACTION_GUARD_DATA=str(tmp_path))
    env.pop("COMPACTION_GUARD_INTERNAL", None)
    Session("s1", tmp_path).set_pending("repair ¬é text")
    done = subprocess.run(
        shell + [command], input=json.dumps(event("UserPromptSubmit")).encode(),
        capture_output=True, env=env, timeout=60,
    )
    assert done.returncode == 0, done.stderr
    assert json.loads(done.stdout.decode("utf-8"))["hookSpecificOutput"]["additionalContext"] == "repair ¬é text"
    assert not (tmp_path / "errors.log").exists()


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
