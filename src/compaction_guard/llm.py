"""Model backends for extraction, judging and summarizing.

Two backends share one method, ``complete``:

* ``AnthropicLLM`` uses the Anthropic SDK (needs ``pip install anthropic``).
* ``ClaudeCLI`` shells out to ``claude -p``, so the Claude Code plugin works with
  the sign-in the user already has and needs no Python packages.
"""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass

DEFAULT_MODEL = "claude-haiku-5-5"

# Set on nested CLI calls so this project's own hooks do nothing inside them.
INTERNAL_ENV = "COMPACTION_GUARD_INTERNAL"


class LLMError(RuntimeError):
    pass


class BadReply(LLMError):
    """The model answered, but the answer is unusable, so asking again may not help.

    Any other ``LLMError`` (sign-in, rate limit, network, timeout, a crashed CLI)
    means no answer was had, and a later retry can succeed.
    """


_RECORDING = threading.Lock()  # the verifier makes several calls at once


@dataclass
class Usage:
    calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0

    def record(self, usage: dict) -> None:
        with _RECORDING:
            self.calls += 1
            self.input_tokens += sum(
                usage.get(key) or 0
                for key in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")
            )
            self.output_tokens += usage.get("output_tokens") or 0


class LLM:
    """Base class. Subclasses implement ``complete``."""

    deadline: float | None = None  # time.monotonic() value that no call may run past

    def __init__(self) -> None:
        self.usage = Usage()

    def _time_limit(self, timeout: float | None) -> float | None:
        """Seconds the next call may take. Raises LLMError when it is too late to start one."""
        if self.deadline is None:
            return timeout
        left = self.deadline - time.monotonic()
        if left < 1:
            raise LLMError("no time left before the deadline")
        return left if timeout is None else min(timeout, left)

    def complete(self, system: str, prompt: str, *, schema: dict | None = None, max_tokens: int = 16000) -> str:
        raise NotImplementedError

    def complete_json(self, system: str, prompt: str, schema: dict, *, max_tokens: int = 16000) -> dict:
        reply = self.complete(system, prompt, schema=schema, max_tokens=max_tokens)
        return parse_json(reply, schema.get("required", ()))


def parse_json(text: str, required=()) -> dict:
    """Parse the first JSON object holding the ``required`` keys, tolerating fences and prose.

    Without that check, a malformed reply would yield one of its inner objects,
    which reads as an answer with nothing in it.
    """
    decoder = json.JSONDecoder()
    start = text.find("{")
    while start != -1:
        try:
            value, _ = decoder.raw_decode(text, start)
            if isinstance(value, dict) and all(key in value for key in required):
                return value
        except ValueError:
            pass
        start = text.find("{", start + 1)
    raise BadReply(f"model reply contained no usable JSON object: {text[:200]!r}")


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
        self.timeout: float | None = None  # seconds for one call; None keeps the SDK defaults

    def _request(self, system: str, prompt: str, schema: dict | None, max_tokens: int) -> dict:
        output_config: dict = {}
        if self.effort:
            output_config["effort"] = self.effort
        if schema:
            output_config["format"] = {"type": "json_schema", "schema": schema}
        request: dict = {
            "model": self.model,
            "max_tokens": max_tokens,
            "system": system,
            "messages": [{"role": "user", "content": prompt}],
        }
        if output_config:
            request["output_config"] = output_config
        return request

    def complete(self, system, prompt, *, schema=None, max_tokens=16000):
        request = self._request(system, prompt, schema, max_tokens)
        limit = self._time_limit(self.timeout)
        ends = None if limit is None else time.monotonic() + limit
        try:
            try:
                response = self._create(request, limit)
            except Exception as error:
                # Older models (Haiku 4.5 among them) answer effort with a 400.
                rejected = getattr(error, "status_code", None) == 400 and "effort" in str(error).lower()
                if not (rejected and "effort" in request.get("output_config", {})):
                    raise
                self.effort = None
                left = None if ends is None else ends - time.monotonic()
                too_late = self.deadline is not None and self.deadline - time.monotonic() < 1
                if too_late or left is not None and left <= 0:
                    raise
                response = self._create(self._request(system, prompt, schema, max_tokens), left)
        except Exception as error:  # the SDK's typed errors all mean "no answer" here
            raise LLMError(f"{type(error).__name__}: {error}") from error
        self.usage.record(response.usage.model_dump())
        if response.stop_reason not in ("end_turn", "stop_sequence"):
            raise BadReply(f"model stopped with {response.stop_reason}")
        return "".join(block.text for block in response.content if block.type == "text")

    def _create(self, request: dict, timeout: float | None):
        client = self.client
        if timeout is not None:  # a hook deadline: no retries past it
            client = client.with_options(timeout=timeout, max_retries=0)
        return client.messages.create(**request)


_CLI_NAMES = ("claude.exe", "claude.cmd", "claude.bat") if os.name == "nt" else ("claude",)


def _process_path(pid: int) -> str:
    """The program a process is running, or "" when that cannot be told."""
    if os.name != "nt":
        try:
            return os.readlink(f"/proc/{pid}/exe")
        except OSError:
            return _ps_path(pid)  # macOS has no /proc
    try:
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32")
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.QueryFullProcessImageNameW.argtypes = [
            wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD),
        ]
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return ""
        try:
            buffer = ctypes.create_unicode_buffer(32768)
            size = wintypes.DWORD(len(buffer))
            found = kernel32.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size))
            return buffer.value if found else ""
        finally:
            kernel32.CloseHandle(handle)
    except OSError:
        return ""


def _ps_path(pid: int) -> str:
    """What ``ps`` calls the program, which may be a bare name, or ""."""
    try:
        # By full path: a PATH lookup could run a "ps" from the project folder.
        done = subprocess.run(["/bin/ps", "-o", "comm=", "-p", str(pid)], capture_output=True, timeout=5)
        return os.fsdecode(done.stdout).strip() if done.returncode == 0 else ""
    except (OSError, ValueError, subprocess.SubprocessError):
        return ""


def find_claude() -> str | None:
    """Locate the claude CLI: PATH first, then the CLI that is running us.

    Claude Code's installer does not put itself on PATH everywhere (seen on
    Windows), and hooks inherit that PATH. Only absolute locations count:
    ``shutil.which`` on Windows searches the current directory first, and hooks
    run in the project folder, which may hold anybody's ``claude.exe``.
    """
    def usable(path: str) -> bool:
        return os.path.isabs(path) and os.path.isfile(path) and os.access(path, os.X_OK)

    for directory in os.environ.get("PATH", "").split(os.pathsep):
        for name in _CLI_NAMES:
            path = os.path.join(directory.strip('"'), name)
            if usable(path):
                return path
    pid = os.environ.get("CLAUDE_PID", "")
    running = _process_path(int(pid)) if pid.isdigit() else ""
    if os.path.basename(running).lower() not in _CLI_NAMES:  # e.g. node, for an npm install
        running = ""
    local = [os.path.join(os.path.expanduser("~"), ".local", "bin", name) for name in _CLI_NAMES]
    for path in [os.environ.get("CLAUDE_CODE_EXECPATH", ""), running, *local]:
        if os.path.basename(path).lower() in _CLI_NAMES and usable(path):
            return path
    return None


def _run(command: list, data: bytes, timeout: float, env: dict, cwd: str):
    """Run a command; a timeout ends it, on Windows with its whole process tree.

    Killing only the direct child is not enough on Windows: behind the
    ``claude.cmd`` shim the real process keeps the pipes open and we would wait.
    """
    # No "with" block: leaving it would wait on pipes that something else may hold.
    process = subprocess.Popen(
        command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env, cwd=cwd
    )
    try:
        stdout, stderr = process.communicate(data, timeout=timeout)
    except subprocess.TimeoutExpired:
        if os.name == "nt":
            taskkill = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "taskkill.exe")
            subprocess.run([taskkill, "/T", "/F", "/PID", str(process.pid)], capture_output=True)
        process.kill()
        try:
            process.communicate(timeout=1)
        except subprocess.TimeoutExpired:
            pass  # an orphaned descendant holds the pipes; do not wait for it
        raise
    except BaseException:
        process.kill()
        raise
    return process.returncode, stdout, stderr


# The CLI adds its own notes to every request, and without this small models record them as if
# they were part of the session being summarized.
_CLI_NOTE = (
    "\n\nYou may also see notes about an environment: a working directory, an operating system, a "
    "shell, a date, an account. They describe the helper process that runs you, not the material "
    "you were given. Never use, record or mention them."
)


class ClaudeCLI(LLM):
    def __init__(self, model: str = DEFAULT_MODEL, executable: str | None = None, timeout: float = 90) -> None:
        super().__init__()
        self.executable = executable or find_claude()
        if not self.executable:
            raise LLMError("the claude CLI was not found on PATH or in its usual install folder")
        self.model = model
        self.timeout = timeout

    def complete(self, system, prompt, *, schema=None, max_tokens=16000):
        env = dict(os.environ, **{INTERNAL_ENV: "1"})
        limit = self._time_limit(self.timeout)
        try:
            with tempfile.TemporaryDirectory() as cwd:
                # The system prompt goes through a file: a multi-line argument does
                # not survive the claude.cmd shim that npm installs on Windows.
                prompt_file = os.path.join(cwd, "system-prompt.txt")
                with open(prompt_file, "w", encoding="utf-8", newline="\n") as handle:
                    handle.write(system + _CLI_NOTE)
                command = [
                    self.executable, "-p",
                    "--model", self.model,
                    "--tools", "",
                    "--safe-mode",
                    "--no-session-persistence",
                    "--output-format", "json",
                    "--system-prompt-file", prompt_file,
                ]
                if schema:  # not pasted into the prompt: small models sometimes echo it back
                    command += ["--json-schema", json.dumps(schema)]
                # Bytes, not text mode: text mode would turn every newline into
                # CRLF on Windows, so the model would not see the prompt as written.
                returncode, stdout, stderr = _run(command, prompt.encode("utf-8"), limit, env, cwd)
            stdout = stdout.decode("utf-8", "replace")
            stderr = stderr.decode("utf-8", "replace")
            reply = json.loads(stdout)
            if isinstance(reply, list):  # the "verbose" setting prints every event
                reply = next((e for e in reversed(reply) if e.get("type") == "result"), {})
            if not isinstance(reply, dict) or "result" not in reply and not reply.get("is_error"):
                raise ValueError(f"no result in the reply: {stdout[:200]!r} {stderr[:200]}")
        except (OSError, subprocess.TimeoutExpired, ValueError) as error:
            raise LLMError(f"claude CLI call failed: {error}") from error
        unusable = reply.get("stop_reason") in ("refusal", "max_tokens")
        if returncode != 0 or reply.get("is_error"):
            kind = BadReply if unusable else LLMError
            raise kind(f"claude CLI call failed: {reply.get('result') or stderr[:300]}")
        self.usage.record(reply.get("usage") or {})
        if unusable:
            raise BadReply(f"model stopped with {reply['stop_reason']}")
        if schema and isinstance(reply.get("structured_output"), dict):
            return json.dumps(reply["structured_output"])
        return reply.get("result") or ""


def default_llm(model: str | None = None) -> LLM:
    """Pick a backend: COMPACTION_GUARD_BACKEND=api|cli, else the API when a key and SDK exist."""
    model = model or os.environ.get("COMPACTION_GUARD_MODEL") or DEFAULT_MODEL
    backend = os.environ.get("COMPACTION_GUARD_BACKEND", "").strip().lower()
    if backend not in ("", "api", "cli"):
        raise LLMError(f'unknown COMPACTION_GUARD_BACKEND {backend!r}: use "api", "cli" or leave it unset')
    if backend == "api":
        return AnthropicLLM(model)
    if backend != "cli" and os.environ.get("ANTHROPIC_API_KEY"):
        try:
            return AnthropicLLM(model)
        except LLMError:
            pass
    return ClaudeCLI(model)
