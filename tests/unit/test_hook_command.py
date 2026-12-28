"""The command lines in hooks/hooks.json, run in every shell Claude Code may use.

Claude Code puts the plugin directory into the command text and also exports
CLAUDE_PLUGIN_ROOT and CLAUDE_PLUGIN_DATA; these tests do the same.
"""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from compaction_repair.claude_code import hooks
from compaction_repair.claude_code.state import Session

ROOT = Path(__file__).resolve().parents[2]
CONFIG = json.loads((ROOT / "hooks" / "hooks.json").read_text(encoding="utf-8"))["hooks"]
TEXT = "What is the retry limit for caf\u00e9 \u00ac billing?"
ANSWER = "retry_limit: 7 caf\u00e9"


def find_shell(name):
    if os.name == "nt" and name in ("sh", "bash", "dash"):
        # Git's own shells. A bare "bash" on Windows may be the WSL launcher.
        git = shutil.which("git")
        for parent in Path(git).parents if git else []:
            candidate = parent / "usr" / "bin" / f"{name}.exe"
            if candidate.is_file():
                return str(candidate)
        return None
    return shutil.which(name)


def installed(names):
    return [
        pytest.param(name, marks=() if find_shell(name) else pytest.mark.skip(f"{name} is not installed"))
        for name in names
    ]


POSIX_SHELLS = installed(["sh", "bash", "dash"])
ALL_SHELLS = installed(["sh", "bash", "dash", "pwsh", "powershell"])


@pytest.fixture
def plugin(tmp_path):
    """A copy of the plugin, and a data directory, at awkward paths."""
    root = tmp_path / "it's a plugin"
    for part in ("hooks", "src"):
        shutil.copytree(ROOT / part, root / part, ignore=shutil.ignore_patterns("__pycache__"))
    return root, tmp_path / "it's plugin data"


def environment(root, data, **extra):
    env = {
        name: value
        for name, value in os.environ.items()
        if not name.upper().startswith(("COMPACTION_GUARD_", "CLAUDE_PLUGIN_", "CLAUDE_CODE_SESSION_ID"))
    }
    env["CLAUDE_PLUGIN_ROOT"] = str(root)
    if data is not None:
        env["CLAUDE_PLUGIN_DATA"] = str(data)
    env.update(extra)
    return env


@pytest.fixture
def transcript(tmp_path):
    """A compacted session whose answer to TEXT is only in a tool result."""
    call = {"type": "tool_use", "id": "c1", "name": "Bash", "input": {"command": "cat billing.yaml"}}
    result = {"type": "tool_result", "tool_use_id": "c1", "content": ANSWER}
    entries = [
        {"type": "user", "message": {"role": "user", "content": "Look at the config."}},
        {"type": "assistant", "message": {"role": "assistant", "content": [call]}},
        {"type": "user", "message": {"role": "user", "content": [result]}},
        {"type": "system", "subtype": "compact_boundary", "compactMetadata": {}},
    ]
    path = tmp_path / "it's a transcript.jsonl"
    path.write_text("".join(json.dumps(e) + "\n" for e in entries), encoding="utf-8")
    return path


def run_hook(shell, command_of, root, env, transcript=""):
    command = CONFIG[command_of][0]["hooks"][0]["command"]
    command = command.replace("${CLAUDE_PLUGIN_ROOT}", root.as_posix())
    flags = ["-NoProfile", "-Command"] if shell in ("pwsh", "powershell") else ["-c"]
    payload = {"hook_event_name": command_of, "session_id": "s1", "transcript_path": str(transcript),
               "source": "resume", "prompt": TEXT}
    done = subprocess.run(
        [find_shell(shell), *flags, command],
        input=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        capture_output=True, env=env, timeout=60,
    )
    assert done.returncode == 0, done.stderr
    return done.stdout.decode("utf-8")


def fake_pythons(tmp_path, **bodies):
    """A PATH holding only shell scripts named like interpreters, each leaving a mark."""
    directory = tmp_path / "fake bin"
    directory.mkdir()
    marker = tmp_path / "started.txt"
    for name in ("python3", "python", "py"):
        script = directory / name
        body = bodies.get(name, "exit 0")
        script.write_bytes(f'#!/bin/sh\necho {name} >> "$MARKER"\n{body}\n'.encode())
        script.chmod(0o755)
    return {"PATH": str(directory), "MARKER": marker.as_posix()}, marker


def started(marker):
    return marker.read_text().split() if marker.exists() else []


def test_events_match_the_handlers():
    assert set(CONFIG) == set(hooks.HANDLERS)


@pytest.mark.parametrize("command_of", ["UserPromptSubmit", "SessionStart"])
@pytest.mark.parametrize("shell", ALL_SHELLS)
def test_hook_command_runs_exactly_once(shell, command_of, plugin, transcript):
    """Every shell Claude Code may use must print one JSON object and exit 0."""
    root, data = plugin
    Session("s1", data).set_compacted(True)
    output = run_hook(shell, command_of, root, environment(root, data), transcript)
    context = json.loads(output)["hookSpecificOutput"]["additionalContext"]
    assert (ANSWER if command_of == "UserPromptSubmit" else "index.txt") in context
    assert not (data / "errors.log").exists()


@pytest.mark.parametrize("shell", POSIX_SHELLS)
def test_a_session_that_was_not_compacted_starts_no_python(shell, plugin, tmp_path):
    root, data = plugin
    fakes, marker = fake_pythons(tmp_path)
    env = environment(root, data, **fakes)
    assert run_hook(shell, "UserPromptSubmit", root, env) == ""  # no data directory yet
    session = Session("s1", data)
    session.dir.mkdir(parents=True)
    for name in ("settings.json", "precompact", "compacted.tmp"):
        (session.dir / name).write_text("{}")
    assert run_hook(shell, "UserPromptSubmit", root, env) == ""
    assert started(marker) == []


@pytest.mark.parametrize("shell", POSIX_SHELLS)
def test_which_data_directory_the_shortcut_reads(shell, plugin, tmp_path):
    root, data = plugin
    fakes, marker = fake_pythons(tmp_path)
    # COMPACTION_GUARD_DATA wins over CLAUDE_PLUGIN_DATA, as in state.data_dir().
    Session("s1", data).set_compacted(True)
    empty = str(tmp_path / "empty")
    run_hook(shell, "UserPromptSubmit", root, environment(root, data, COMPACTION_GUARD_DATA=empty, **fakes))
    assert started(marker) == []
    run_hook(shell, "UserPromptSubmit", root, environment(root, empty, COMPACTION_GUARD_DATA=str(data), **fakes))
    assert started(marker) == ["python3"]
    # With neither set, Python decides.
    marker.unlink()
    run_hook(shell, "UserPromptSubmit", root, environment(root, None, **fakes))
    assert started(marker) == ["python3"]


@pytest.mark.parametrize("shell", POSIX_SHELLS)
def test_a_plain_session_id_narrows_the_shortcut_to_that_session(shell, plugin, tmp_path):
    root, data = plugin
    fakes, marker = fake_pythons(tmp_path)
    Session("other", data).set_compacted(True)

    def starts(session_id):
        marker.unlink(missing_ok=True)
        env = environment(root, data, CLAUDE_CODE_SESSION_ID=session_id, **fakes)
        run_hook(shell, "UserPromptSubmit", root, env)
        return bool(started(marker))

    assert not starts("s1")
    assert starts("other")
    # Anything but a plain id falls back to looking at every session.
    for odd in ("", "a b", "../x", "*"):
        assert starts(odd), odd


@pytest.mark.parametrize("shell", POSIX_SHELLS)
def test_interpreter_probes_print_nothing_to_stderr(shell, plugin, tmp_path):
    root, data = plugin
    stub = 'echo "Python was not found" >&2; exit 49'
    fakes, _ = fake_pythons(tmp_path, python3=stub, python=stub, py=stub)
    command = CONFIG["PreCompact"][0]["hooks"][0]["command"].replace("${CLAUDE_PLUGIN_ROOT}", root.as_posix())
    done = subprocess.run(
        [find_shell(shell), "-c", command], input=b"{}", capture_output=True,
        env=environment(root, data, **fakes), timeout=60,
    )
    assert done.returncode == 0 and done.stderr == b""


@pytest.mark.parametrize("command_of", ["PreCompact", "SessionStart"])
@pytest.mark.parametrize("shell", POSIX_SHELLS)
def test_other_events_always_start_python(shell, command_of, plugin, tmp_path):
    root, data = plugin
    fakes, marker = fake_pythons(tmp_path)
    run_hook(shell, command_of, root, environment(root, data, **fakes))
    assert started(marker) == ["python3"]


@pytest.mark.parametrize(
    "bodies, order",
    [
        ({"python3": "exit 49", "python": 'exec "$REAL" "$@"'}, ["python3", "python"]),
        ({"python3": "exit 49", "python": "exit 1", "py": 'shift; exec "$REAL" "$@"'}, ["python3", "python", "py"]),
    ],
)
@pytest.mark.parametrize("shell", POSIX_SHELLS)
def test_an_unusable_interpreter_is_passed_over_with_stdin_intact(shell, bodies, order, plugin, transcript, tmp_path):
    """49 is what the Microsoft Store stub for python3 exits with."""
    root, data = plugin
    fakes, marker = fake_pythons(tmp_path, **bodies)
    Session("s1", data).set_compacted(True)
    env = environment(root, data, REAL=Path(sys.executable).as_posix(), **fakes)
    output = run_hook(shell, "UserPromptSubmit", root, env, transcript)
    assert ANSWER in json.loads(output)["hookSpecificOutput"]["additionalContext"]
    assert started(marker) == order


def test_an_old_interpreter_exits_non_zero_without_reading():
    code = "import runpy, sys; sys.version_info = (3, 8); runpy.run_path(sys.argv[1])"
    done = subprocess.run(
        [sys.executable, "-c", code, str(ROOT / "hooks" / "run.py")],
        input=b"{}", capture_output=True, timeout=60,
    )
    assert done.returncode != 0 and done.stdout == b""
