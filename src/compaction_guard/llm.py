"""Model backends for extraction, judging and summarizing.

Two backends share one method, ``complete``:

* ``AnthropicLLM`` uses the Anthropic SDK (needs ``pip install anthropic``).
* ``ClaudeCLI`` shells out to ``claude -p``, so the Claude Code plugin works with
  the sign-in the user already has and needs no Python packages.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
from dataclasses import dataclass

DEFAULT_MODEL = "claude-haiku-5-5"

# Set on nested CLI calls so this project's own hooks do nothing inside them.
INTERNAL_ENV = "COMPACTION_GUARD_INTERNAL"


class LLMError(RuntimeError):
    pass


@dataclass
class Usage:
    calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0

    def record(self, usage: dict) -> None:
        self.calls += 1
        self.input_tokens += sum(
            usage.get(key) or 0
            for key in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")
        )
        self.output_tokens += usage.get("output_tokens") or 0


class LLM:
    """Base class. Subclasses implement ``complete``."""

    def __init__(self) -> None:
        self.usage = Usage()

    def complete(self, system: str, prompt: str, *, schema: dict | None = None, max_tokens: int = 16000) -> str:
        raise NotImplementedError

    def complete_json(self, system: str, prompt: str, schema: dict, *, max_tokens: int = 16000) -> dict:
        return parse_json(self.complete(system, prompt, schema=schema, max_tokens=max_tokens))


def parse_json(text: str) -> dict:
    """Parse the first JSON object in a reply, tolerating code fences and prose."""
    decoder = json.JSONDecoder()
    start = text.find("{")
    while start != -1:
        try:
            value, _ = decoder.raw_decode(text, start)
            if isinstance(value, dict):
                return value
        except ValueError:
            pass
        start = text.find("{", start + 1)
    raise LLMError(f"model reply contained no JSON object: {text[:200]!r}")


class AnthropicLLM(LLM):
    def __init__(self, model: str = DEFAULT_MODEL, client=None, effort: str | None = "low") -> None:
        super().__init__()
        if client is None:
            try:
                import anthropic
            except ImportError as error:
                raise LLMError("the Anthropic SDK is not installed: pip install anthropic") from error
            client = anthropic.Anthropic()
        self.client = client
        self.model = model
        self.effort = effort

    def complete(self, system, prompt, *, schema=None, max_tokens=16000):
        output_config: dict = {}
        if self.effort:
            output_config["effort"] = self.effort
        if schema:
            output_config["format"] = {"type": "json_schema", "schema": schema}
        kwargs: dict = {"output_config": output_config} if output_config else {}
        try:
            response = self.client.messages.create(
                model=self.model,
                max_tokens=max_tokens,
                system=system,
                messages=[{"role": "user", "content": prompt}],
                **kwargs,
            )
        except Exception as error:  # the SDK's typed errors all mean "no answer" here
            raise LLMError(f"{type(error).__name__}: {error}") from error
        self.usage.record(response.usage.model_dump())
        if response.stop_reason not in ("end_turn", "stop_sequence"):
            raise LLMError(f"model stopped with {response.stop_reason}")
        return "".join(block.text for block in response.content if block.type == "text")


class ClaudeCLI(LLM):
    def __init__(self, model: str = DEFAULT_MODEL, executable: str | None = None, timeout: float = 90) -> None:
        super().__init__()
        self.executable = executable or shutil.which("claude")
        if not self.executable:
            raise LLMError("the claude CLI was not found on PATH")
        self.model = model
        self.timeout = timeout

    def complete(self, system, prompt, *, schema=None, max_tokens=16000):
        if schema:
            system += "\n\nReply with one JSON object matching this schema and nothing else:\n" + json.dumps(schema)
        env = dict(os.environ, **{INTERNAL_ENV: "1"})
        try:
            with tempfile.TemporaryDirectory() as cwd:
                # The system prompt goes through a file: a multi-line argument does
                # not survive the claude.cmd shim that npm installs on Windows.
                prompt_file = os.path.join(cwd, "system-prompt.txt")
                with open(prompt_file, "w", encoding="utf-8", newline="\n") as handle:
                    handle.write(system)
                command = [
                    self.executable, "-p",
                    "--model", self.model,
                    "--tools", "",
                    "--safe-mode",
                    "--no-session-persistence",
                    "--output-format", "json",
                    "--system-prompt-file", prompt_file,
                ]
                # Bytes, not text mode: text mode would turn every newline into
                # CRLF on Windows, so the model would not see the prompt as written.
                done = subprocess.run(
                    command, input=prompt.encode("utf-8"), capture_output=True,
                    timeout=self.timeout, env=env, cwd=cwd,
                )
            stdout = done.stdout.decode("utf-8", "replace")
            stderr = done.stderr.decode("utf-8", "replace")
            reply = json.loads(stdout)
            if isinstance(reply, list):  # the "verbose" setting prints every event
                reply = next((e for e in reversed(reply) if e.get("type") == "result"), {})
            if not isinstance(reply, dict) or "result" not in reply and not reply.get("is_error"):
                raise ValueError(f"no result in the reply: {stdout[:200]!r} {stderr[:200]}")
        except (OSError, subprocess.TimeoutExpired, ValueError) as error:
            raise LLMError(f"claude CLI call failed: {error}") from error
        if done.returncode != 0 or reply.get("is_error"):
            raise LLMError(f"claude CLI call failed: {reply.get('result') or stderr[:300]}")
        self.usage.record(reply.get("usage") or {})
        return reply.get("result") or ""


def default_llm(model: str | None = None) -> LLM:
    """Pick a backend: COMPACTION_GUARD_BACKEND=api|cli, else the API when a key and SDK exist."""
    model = model or os.environ.get("COMPACTION_GUARD_MODEL") or DEFAULT_MODEL
    backend = os.environ.get("COMPACTION_GUARD_BACKEND", "").lower()
    if backend == "api":
        return AnthropicLLM(model)
    if backend != "cli" and os.environ.get("ANTHROPIC_API_KEY"):
        try:
            return AnthropicLLM(model)
        except LLMError:
            pass
    return ClaudeCLI(model)
