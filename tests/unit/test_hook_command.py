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
IDLE_EVENTS = ["UserPromptSubmit", "PostToolBatch"]  # start no Python with nothing pending
TEXT = "repair \u00ac\u00e9 text"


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


def run_hook(shell, command_of, root, env, event=None):
    command = CONFIG[command_of][0]["hooks"][0]["command"]
    command = command.replace("${CLAUDE_PLUGIN_ROOT}", root.as_posix())
    flags = ["-NoProfile", "-Command"] if shell in ("pwsh", "powershell") else ["-c"]
    payload = {"hook_event_name": event or command_of, "session_id": "s1", "transcript_path": "", "prompt": TEXT}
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


@pytest.mark.parametrize("command_of", [*IDLE_EVENTS, "Stop"])
@pytest.mark.parametrize("shell", ALL_SHELLS)
def test_hook_command_runs_exactly_once(shell, command_of, plugin):
    """Every shell Claude Code may use must deliver one repair and exit 0."""
    root, data = plugin
    Session("s1", data).set_pending(TEXT)
    # The Stop command has no shortcut; give it an event that prints something.
    event = "UserPromptSubmit" if command_of == "Stop" else command_of
    output = run_hook(shell, command_of, root, environment(root, data), event)
    assert json.loads(output)["hookSpecificOutput"]["additionalContext"] == TEXT
    assert not (data / "errors.log").exists()


@pytest.mark.parametrize("command_of", IDLE_EVENTS)
@pytest.mark.parametrize("shell", POSIX_SHELLS)
def test_nothing_pending_starts_no_python(shell, command_of, plugin, tmp_path):
    root, data = plugin
    fakes, marker = fake_pythons(tmp_path)
    env = environment(root, data, **fakes)
    assert run_hook(shell, command_of, root, env) == ""  # no data directory yet
    session = Session("s1", data)
    session.dir.mkdir(parents=True)
    for name in ("ledger.json", "pending-repair.tmp", "pending-repair.1.claimed"):
        (session.dir / name).write_text("{}")
    assert run_hook(shell, command_of, root, env) == ""
    assert started(marker) == []


@pytest.mark.parametrize(
    "pending, command_of",
    [(name, event) for name in ("pending-repair.txt", "pending-notice.txt") for event in IDLE_EVENTS]
    + [("compacted.txt", "UserPromptSubmit")],
)
@pytest.mark.parametrize("shell", POSIX_SHELLS)
def test_something_pending_starts_python(shell, command_of, pending, plugin, tmp_path):
    root, data = plugin
    fakes, marker = fake_pythons(tmp_path)
    session = Session("another session", data)
    session.dir.mkdir(parents=True)
    (session.dir / pending).write_text("x")
    run_hook(shell, command_of, root, environment(root, data, **fakes))
    assert started(marker) == ["python3"]


@pytest.mark.parametrize("shell", POSIX_SHELLS)
def test_a_compacted_session_starts_python_on_prompts_only(shell, plugin, tmp_path):
    root, data = plugin
    fakes, marker = fake_pythons(tmp_path)
    Session("s1", data).set_compacted(True)
    env = environment(root, data, CLAUDE_CODE_SESSION_ID="s1", **fakes)
    run_hook(shell, "PostToolBatch", root, env)
    assert started(marker) == []
    run_hook(shell, "UserPromptSubmit", root, env)
    assert started(marker) == ["python3"]


@pytest.mark.parametrize("shell", POSIX_SHELLS)
def test_which_data_directory_the_shortcut_reads(shell, plugin, tmp_path):
    root, data = plugin
    fakes, marker = fake_pythons(tmp_path)
    # COMPACTION_GUARD_DATA wins over CLAUDE_PLUGIN_DATA, as in state.data_dir().
    Session("s1", data).set_pending("x")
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
    Session("other", data).set_pending("x")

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
    command = CONFIG["Stop"][0]["hooks"][0]["command"].replace("${CLAUDE_PLUGIN_ROOT}", root.as_posix())
    done = subprocess.run(
        [find_shell(shell), "-c", command], input=b"{}", capture_output=True,
        env=environment(root, data, **fakes), timeout=60,
    )
    assert done.returncode == 0 and done.stderr == b""


@pytest.mark.parametrize("command_of", ["Stop", "PreCompact", "PostCompact", "SessionStart"])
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
def test_an_unusable_interpreter_is_passed_over_with_stdin_intact(shell, bodies, order, plugin, tmp_path):
    """49 is what the Microsoft Store stub for python3 exits with."""
    root, data = plugin
    fakes, marker = fake_pythons(tmp_path, **bodies)
    Session("s1", data).set_pending(TEXT)
    env = environment(root, data, REAL=Path(sys.executable).as_posix(), **fakes)
    output = run_hook(shell, "PostToolBatch", root, env)
    assert json.loads(output)["hookSpecificOutput"]["additionalContext"] == TEXT
    assert started(marker) == order


def test_an_old_interpreter_exits_non_zero_without_reading():
    code = "import runpy, sys; sys.version_info = (3, 8); runpy.run_path(sys.argv[1])"
    done = subprocess.run(
        [sys.executable, "-c", code, str(ROOT / "hooks" / "run.py")],
        input=b"{}", capture_output=True, timeout=60,
    )
    assert done.returncode != 0 and done.stdout == b""
