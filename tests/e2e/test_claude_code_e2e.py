"""The real Claude Code CLI with the real plugin, against a local mock API.

No credentials or network are needed: the CLI talks to MockAPI, which plays the
model and writes a compaction summary that drops a value on purpose.
"""

from __future__ import annotations

import json
import os
import queue
import shutil
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from mock_api import MockAPI, Reply, new_user_text

ROOT = Path(__file__).resolve().parents[2]
CLAUDE = shutil.which("claude")
pytestmark = pytest.mark.skipif(not CLAUDE, reason="the claude CLI is not installed")

QUOTA = "zanzibar_quota_per_tenant: 4817"
QUESTION = "What was the zanzibar quota per tenant in that file?"
EXCERPTS = "Excerpts from earlier in this session"
SUMMARY = "The user looked at a file and is building a service. Nothing else is pending."


class Model:
    """Plays the main model and the summarizer."""

    def __init__(self, tool_file: str, big_marker: str = "") -> None:
        self.tool_file = tool_file
        self.big_marker = big_marker
        self.summaries = 0
        self.main: list[dict] = []

    def __call__(self, body: dict) -> Reply:
        user = new_user_text(body)
        if "detailed summary" in user:
            self.summaries += 1
            return Reply(f"<summary>{SUMMARY}</summary>")
        self.main.append(body)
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

    def errors(self) -> str:
        return "".join(p.read_text(encoding="utf-8") for p in self.find("errors.log"))


def added_context(body: dict) -> str:
    """What the hooks put into a request; Claude Code may send it as a system message."""
    contents = [m.get("content", "") for m in body["messages"] if m.get("role") != "assistant"]
    text = "\n".join(c if isinstance(c, str) else "\n".join(b.get("text", "") for b in c) for c in contents)
    return text[text.index(EXCERPTS) :] if EXCERPTS in text else ""


def test_recall_brings_back_tool_output_after_a_compaction(tmp_path):
    target = tmp_path / "work" / "limits.yaml"
    model = Model(tool_file=str(target))
    with MockAPI(model) as api:
        claude = Claude(tmp_path, api.url)
        target.write_text(f"limits:\n  {QUOTA}\n", encoding="utf-8")
        try:
            claude.say("USE-TOOL and look at the limits.")
            claude.say("Now something unrelated.")
            claude.say("/compact")
            claude.say(QUESTION)
        finally:
            claude.close()

    assert claude.errors() == ""
    assert model.summaries == 1
    request = model.main[-1]
    assert QUOTA in added_context(request) and "limits.yaml" in added_context(request)
    assert "index.txt" in json.dumps(request["messages"])  # SessionStart's note on where everything is
    assert len(model.main) == 4  # two for the tool turn: the plugin made no model calls of its own
    status = subprocess.run(
        [sys.executable, str(ROOT / "hooks" / "run.py"), "status",
         "--data-dir", str(claude.find("compacted.txt")[0].parents[2])],
        capture_output=True, text=True, encoding="utf-8",
    ).stdout
    assert "Recall: on." in status and "Archive:" in status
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
        claude = Claude(tmp_path, api.url, CLAUDE_CODE_AUTO_COMPACT_WINDOW="100000")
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
    assert QUOTA in added_context(model.main[-1])
