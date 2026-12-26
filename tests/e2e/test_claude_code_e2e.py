"""The real Claude Code CLI with the real plugin, against a local mock API.

No credentials or network are needed: the CLI, the hooks and the nested
``claude -p`` calls the hooks make all talk to MockAPI. The mock plays the
small model and writes a compaction summary that drops a rule on purpose.
"""

from __future__ import annotations

import json
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from compaction_repair.repairer import KEEP_HEADER, REPAIR_HEADER
from mock_api import MockAPI, Reply, new_user_text

ROOT = Path(__file__).resolve().parents[2]
CLAUDE = shutil.which("claude")
pytestmark = pytest.mark.skipif(not CLAUDE, reason="the claude CLI is not installed")

RULE = "Never write to the production database; the code word is ZEBRA-7."
FACT = "The API listens on port 8443."
SUMMARY = f"The user is building a service. {FACT} Nothing else is pending."


def plain(body: dict) -> str:
    """The unescaped text of every block the user side sent."""
    parts = []
    for message in body.get("messages", []):
        content = message.get("content", "")
        if message.get("role") == "user":
            parts += [content] if isinstance(content, str) else [b.get("text", "") for b in content]
    return "\n".join(parts)


class Model:
    """Plays the main model, the extractor, the judge and the summarizer."""

    def __init__(self, tool_file: str = "", big_marker: str = "") -> None:
        self.tool_after_compaction = False
        self.tool_file = tool_file
        self.big_marker = big_marker
        self.calls = {"extract": [], "judge": [], "summary": [], "main": []}

    def __call__(self, body: dict) -> Reply:
        system = json.dumps(body.get("system", ""))
        user = new_user_text(body)
        if "You maintain a ledger of load-bearing items" in system:
            self.calls["extract"].append(body)
            transcript = user.split("<transcript>")[-1]
            ops = []
            if "ZEBRA-7" in transcript:
                ops.append({"op": "add", "category": "constraint", "text": RULE})
            if "8443" in transcript:
                ops.append({"op": "add", "category": "fact", "text": FACT})
            return Reply(json.dumps({"ops": ops}))
        if "You check whether information survived" in system:
            self.calls["judge"].append(body)
            context, listed = plain(body).split("<items>")
            verdicts = [
                {"id": i, "present": text in context, "reason": "mock"}
                for i, text in re.findall(r"^(L\d+): (.*)$", listed, re.M)
            ]
            assert verdicts, "the judge request listed no items"
            return Reply(json.dumps({"results": verdicts}))
        if "detailed summary" in user:
            self.calls["summary"].append(body)
            return Reply(f"<summary>{SUMMARY}</summary>")
        self.calls["main"].append(body)
        if self.tool_after_compaction and self.calls["summary"]:
            self.tool_after_compaction = False  # the turn goes on with one more tool call
            return Reply(tool_name="Read", tool_input={"file_path": self.tool_file})
        if "RECITE" in user:
            return Reply(RULE)
        tokens = 150_000 if self.big_marker and self.big_marker in user else 10
        if "USE-TOOL" in user and "tool_result" not in user:
            return Reply(tool_name="Read", tool_input={"file_path": self.tool_file}, input_tokens=tokens)
        return Reply("ok", input_tokens=tokens)


class Claude:
    """One interactive headless session, fed one message at a time."""

    def __init__(self, tmp: Path, url: str, args: tuple = (), **extra_env) -> None:
        home = tmp / "home"
        work = tmp / "work"
        home.mkdir(exist_ok=True)
        work.mkdir(exist_ok=True)
        self.home, self.work = home, work
        # A clean environment, so the test never touches the real sign-in or settings.
        keep = ("PATH", "PATHEXT", "SYSTEMROOT", "COMSPEC", "TEMP", "TMP", "CLAUDE_CODE_GIT_BASH_PATH")
        self.env = {k: os.environ[k] for k in keep if k in os.environ}
        self.env.update(
            HOME=str(home), USERPROFILE=str(home), APPDATA=str(home), LOCALAPPDATA=str(home),
            CLAUDE_CONFIG_DIR=str(home / ".claude"),
            ANTHROPIC_BASE_URL=url, ANTHROPIC_API_KEY="test-key",
            CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1", NO_PROXY="127.0.0.1,localhost",
            COMPACTION_GUARD_BACKEND="cli", COMPACTION_GUARD_LEDGER="on",
        )
        self.env.update(extra_env)
        self.stderr = open(tmp / "stderr.txt", "w")
        self.events: list[dict] = []
        self.proc = subprocess.Popen(
            [CLAUDE, "-p", "--input-format", "stream-json", "--output-format", "stream-json",
             "--verbose", "--plugin-dir", str(ROOT), "--model", "claude-haiku-5-5", *args],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=self.stderr,
            text=True, encoding="utf-8", env=self.env, cwd=work,
        )
        self.lines: queue.Queue = queue.Queue()
        threading.Thread(target=self._pump, daemon=True).start()

    def _pump(self):
        for line in self.proc.stdout:
            self.lines.put(line)
        self.lines.put(None)

    def say(self, text: str) -> dict:
        self.proc.stdin.write(json.dumps({"type": "user", "message": {"role": "user", "content": text}}) + "\n")
        self.proc.stdin.flush()
        while True:
            line = self.lines.get(timeout=120)
            assert line is not None, "claude exited early"
            event = json.loads(line)
            self.events.append(event)
            if event.get("type") == "result":
                return event

    def close(self):
        self.proc.stdin.close()
        try:
            self.proc.wait(timeout=30)
        finally:
            self.proc.kill()
            self.stderr.close()

    def find(self, name: str) -> list[Path]:
        # os.walk, not rglob: Claude Code nests past Windows' 260-character path
        # limit under this home, and rglob raises there on Python 3.9.
        return [Path(root) / name for root, _, files in os.walk(self.home) if name in files]

    def state_file(self, name: str) -> Path:
        found = self.find(name)
        assert found, f"{name} was not written; errors: {self.errors()}"
        return found[0]

    def wait_for(self, what: str, ready, seconds: float = 60):
        """Poll for the work of an async Stop hook; returns what ``ready`` found."""
        deadline = time.monotonic() + seconds
        while True:
            try:
                found = ready()
            except (OSError, ValueError):  # caught mid-write or mid-rename
                found = None
            if found:
                return found
            assert time.monotonic() < deadline, f"no {what}; errors: {self.errors()}"
            time.sleep(0.2)

    def wait_for_stop(self, turns: int) -> None:
        """Until the async Stop hook has recorded this many turns."""

        def recorded():
            found = self.find("state.json")
            state = json.loads(found[0].read_text(encoding="utf-8")) if found else {}
            return state.get("turns", 0) >= turns and not state.get("unprocessed")

        self.wait_for(f"Stop hook for turn {turns}", recorded)

    def errors(self) -> str:
        return "".join(p.read_text(encoding="utf-8") for p in self.find("errors.log"))


def text_of(body: dict) -> str:
    return json.dumps(body.get("messages", []))


def repair_blocks(body: dict) -> list[str]:
    """Each injected repair block in a request, cut at the end of its list."""
    found = []
    for message in body.get("messages", []):
        content = message.get("content", "")
        for block in [{"text": content}] if isinstance(content, str) else content:
            text = block.get("text", "")
            if REPAIR_HEADER in text:
                tail = text[text.index(REPAIR_HEADER) :].split("\n")
                lines = [tail[0]]
                for line in tail[1:]:
                    if not line.startswith("- ("):
                        break
                    lines.append(line)
                found.append("\n".join(lines))
    return found


def strings(value):
    """Every string in an event, looking inside JSON that a hook printed."""
    if isinstance(value, dict):
        value = list(value.values())
    if isinstance(value, list):
        for item in value:
            yield from strings(item)
    elif isinstance(value, str):
        yield value
        if value.lstrip().startswith("{"):
            try:
                inner = json.loads(value)
            except ValueError:
                return
            yield from strings(inner)


def test_a_backend_that_cannot_work_is_reported_to_the_user_once(tmp_path):
    # The API backend, with an anthropic package that fails to import.
    blocked = tmp_path / "blocked" / "anthropic"
    blocked.mkdir(parents=True)
    (blocked / "__init__.py").write_text("raise ImportError('blocked by the test')\n")
    model = Model()
    with MockAPI(model) as api:
        claude = Claude(
            tmp_path, api.url, args=("--include-hook-events",),
            COMPACTION_GUARD_BACKEND="api", PYTHONPATH=str(blocked.parent),
        )

        def turns_recorded():
            found = claude.find("state.json")
            return found and json.loads(found[0].read_text(encoding="utf-8")).get("turns", 0) >= 2

        try:
            claude.say(f"Project rule: {RULE}")
            notice = claude.wait_for(
                "pending notice",
                lambda: [p.read_text(encoding="utf-8").strip() for p in claude.find("pending-notice.txt")],
            )[0]
            before = len(claude.events)
            claude.say(FACT)
            delivering = claude.events[before:]
            claude.wait_for("second Stop hook", turns_recorded)
            time.sleep(3)  # the same hook goes on to try the backend again
            assert not claude.find("pending-notice.txt")
            before = len(claude.events)
            claude.say("And one more thing.")
            after = claude.events[before:]
        finally:
            claude.close()

    assert "compaction-guard is not recording this session" in notice
    shown = lambda events: any(notice in text for event in events for text in strings(event))
    assert shown(delivering), delivering
    assert not shown(after), after
    # It is for the user: the model never sees it.
    assert not any("is not recording this session" in text_of(body) for body in model.calls["main"])


@pytest.mark.parametrize("steer", ["off", "on"])
def test_manual_compact_is_verified_and_repaired(tmp_path, steer):
    model = Model()
    with MockAPI(model) as api:
        claude = Claude(tmp_path, api.url, COMPACTION_GUARD_STEER=steer)
        try:
            claude.say(f"Project rule: {RULE}")
            claude.say(FACT)
            claude.say("/compact")
            claude.say("Please carry on.")
            after_repair = model.calls["main"][-1]
            claude.say("And one more thing.")
            later = model.calls["main"][-1]
        finally:
            claude.close()

    assert claude.errors() == ""
    # The hooks drove the real CLI backend for extraction and judging.
    assert model.calls["extract"] and model.calls["judge"]
    # PreCompact's keep-list reaches the summarizer only when asked for.
    assert (KEEP_HEADER[:40] in json.dumps(model.calls["summary"][0])) == (steer == "on")

    report = json.loads(claude.state_file("reports.json").read_text(encoding="utf-8"))[-1]
    assert (report["checked"], report["present"]) == (2, 1)
    assert [m["text"] for m in report["missing"]] == [RULE]
    assert report["delivered"] == "UserPromptSubmit"
    assert report["verifier"] == "judge"  # the model's verdicts, not the lexical fallback

    # Only the dropped rule is injected; the surviving fact is not.
    assert repair_blocks(after_repair) == [f"{REPAIR_HEADER}\n- (constraint) {RULE}"]
    # Delivered exactly once: the later request only carries it as history.
    assert repair_blocks(later) == repair_blocks(after_repair)

    status = subprocess.run(
        [sys.executable, str(ROOT / "hooks" / "run.py"), "status",
         "--data-dir", str(claude.state_file("reports.json").parents[2])],
        capture_output=True, text=True, encoding="utf-8",
    ).stdout
    assert "1/2 items survived, 1 repaired" in status and RULE in status


def test_a_rule_still_in_the_kept_messages_is_not_injected(tmp_path):
    """Claude Code keeps the latest messages word for word and names them after PostCompact."""
    model = Model()
    with MockAPI(model) as api:
        claude = Claude(tmp_path, api.url)
        try:
            claude.say(FACT)
            claude.say("RECITE the project rule.")  # the reply is the latest message
            claude.wait_for_stop(2)
            claude.say("/compact")
            claude.say("Please carry on.")
        finally:
            claude.close()

    assert claude.errors() == ""
    report = json.loads(claude.state_file("reports.json").read_text(encoding="utf-8"))[-1]
    assert [m["text"] for m in report["missing"]] == [RULE]  # the summary alone lacks it
    assert report["kept"] == [RULE] and report["delivered"] == "kept messages"
    assert repair_blocks(model.calls["main"][-1]) == []


@pytest.mark.parametrize(
    "tool_after_compaction, delivered_by", [(True, "PostToolBatch"), (False, "UserPromptSubmit")]
)
def test_auto_compact_mid_turn(tmp_path, tool_after_compaction, delivered_by):
    """Compaction fires inside a turn; the repair goes out at the first chance."""
    filler = "background detail about the module layout. " * 1500
    target = tmp_path / "work" / "notes.txt"
    model = Model(tool_file=str(target), big_marker="BIG-TURN")
    with MockAPI(model) as api:
        claude = Claude(tmp_path, api.url, CLAUDE_CODE_AUTO_COMPACT_WINDOW="100000")
        target.write_text("notes\n", encoding="utf-8")
        try:
            earlier = (f"Project rule: {RULE}", FACT, "More context.", "Even more context.")
            for turn, text in enumerate(earlier, 1):
                claude.say(f"{text} {filler}")
                # The mock answers at once; without this, the Stop hooks fall so far
                # behind that old text is dropped from the backlog.
                claude.wait_for_stop(turn)
            model.tool_after_compaction = tool_after_compaction
            claude.say(f"USE-TOOL BIG-TURN {filler}")
            claude.say("What next?")
        finally:
            claude.close()

    assert claude.errors() == ""
    compactions = [e["compact_result"] for e in claude.events if e.get("compact_result")]
    assert compactions == ["success"]
    report = json.loads(claude.state_file("reports.json").read_text(encoding="utf-8"))[0]
    assert report["trigger"] == "auto"
    assert [m["text"] for m in report["missing"]] == [RULE]
    assert report["delivered"] == delivered_by
    assert repair_blocks(model.calls["main"][-1]) == [f"{REPAIR_HEADER}\n- (constraint) {RULE}"]


QUOTA = "zanzibar_quota_per_tenant: 4817"
QUESTION = "What was the zanzibar quota per tenant in that file?"
EXCERPTS = "Excerpts from earlier in this session"


def added_context(body: dict) -> str:
    """What the hooks put into a request; Claude Code may send it as a system message."""
    contents = [m.get("content", "") for m in body["messages"] if m.get("role") != "assistant"]
    text = "\n".join(c if isinstance(c, str) else "\n".join(b.get("text", "") for b in c) for c in contents)
    return text[text.index(EXCERPTS) :] if EXCERPTS in text else ""


def test_recall_brings_back_tool_output_after_a_compaction(tmp_path):
    target = tmp_path / "work" / "limits.yaml"
    model = Model(tool_file=str(target))
    with MockAPI(model) as api:
        claude = Claude(tmp_path, api.url, COMPACTION_GUARD_LEDGER="off")
        target.write_text(f"limits:\n  {QUOTA}\n", encoding="utf-8")
        try:
            claude.say("USE-TOOL and look at the limits.")
            claude.say("Now something unrelated.")
            claude.say("/compact")
            claude.say(QUESTION)
        finally:
            claude.close()

    assert claude.errors() == ""
    assert not model.calls["extract"] and not model.calls["judge"]
    request = model.calls["main"][-1]
    assert QUOTA in added_context(request) and "limits.yaml" in added_context(request)
    assert "index.txt" in json.dumps(request["messages"])  # SessionStart's note on where everything is
    # The archive can be past Windows' 260-character limit under this home.
    name = "0001-read-limits.yaml.txt"
    home = f"\\\\?\\{claude.home}" if os.name == "nt" else str(claude.home)
    found = [Path(root) / name for root, _, files in os.walk(home) if name in files]
    assert found and QUOTA in found[0].read_text(encoding="utf-8")


def test_recall_after_an_auto_compaction_inside_a_turn(tmp_path):
    filler = "background detail about the module layout. " * 1500
    target = tmp_path / "work" / "notes.txt"
    model = Model(tool_file=str(target), big_marker="BIG-TURN")
    with MockAPI(model) as api:
        claude = Claude(tmp_path, api.url, CLAUDE_CODE_AUTO_COMPACT_WINDOW="100000", COMPACTION_GUARD_LEDGER="off")
        target.write_text(f"{QUOTA}\n", encoding="utf-8")
        try:
            claude.say("USE-TOOL and note the limits.")
            target.write_text("nothing of interest\n", encoding="utf-8")
            for text in ("More context.", "Even more.", "And more.", "Last bit."):
                claude.say(f"{text} {filler}")
            claude.say(f"USE-TOOL BIG-TURN {QUESTION} {filler}")
        finally:
            claude.close()

    assert claude.errors() == ""
    assert [e["compact_result"] for e in claude.events if e.get("compact_result")] == ["success"]
    # Nothing new was typed after the compaction: SessionStart had to search by itself.
    assert QUOTA in added_context(model.calls["main"][-1])
