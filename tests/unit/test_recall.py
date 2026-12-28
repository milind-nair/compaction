import io
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from compaction_repair.claude_code import hooks, recall
from compaction_repair.claude_code.recall import Archive, stem
from compaction_repair.claude_code.state import Session, file_lock, long_path
from compaction_repair.claude_code.status import main as status_main, render


@pytest.fixture(autouse=True)
def env(monkeypatch, tmp_path):
    for name in list(os.environ):
        if name.startswith(("COMPACTION_GUARD_", "CLAUDE_PLUGIN_")) or name == "CLAUDE_PROJECT_DIR":
            monkeypatch.delenv(name)
    monkeypatch.setenv("COMPACTION_GUARD_DATA", str(tmp_path / "data"))


class Transcript:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.count = 0
        os.makedirs(long_path(path.parent), exist_ok=True)
        open(long_path(path), "wb").close()

    def add(self, **entry) -> str:
        self.count += 1
        entry.setdefault("uuid", f"u{self.count}")
        with open(long_path(self.path), "a", encoding="utf-8") as handle:
            handle.write(json.dumps(entry) + "\n")
        return entry["uuid"]

    def user(self, text, **extra):
        return self.add(type="user", message={"role": "user", "content": text}, **extra)

    def say(self, text):
        return self.add(type="assistant", message={"role": "assistant", "content": [{"type": "text", "text": text}]})

    def tool(self, name, args, output):
        call = f"call{self.count}"
        block = {"type": "tool_use", "id": call, "name": name, "input": args}
        self.add(type="assistant", message={"role": "assistant", "content": [block]})
        block = {"type": "tool_result", "tool_use_id": call, "content": output}
        return self.add(type="user", message={"role": "user", "content": [block]})

    def bash(self, command, output):
        return self.tool("Bash", {"command": command}, output)

    def boundary(self, *kept):
        meta = {"preservedMessages": {"uuids": list(kept)}}
        self.add(type="system", subtype="compact_boundary", compactMetadata=meta)

    def compact(self, summary="Work was done.", *kept):
        self.boundary(*kept)
        self.user(f"{recall.SUMMARY_PREFIX}. {summary}", isCompactSummary=True)


def log_lines(count, start=0):
    return "\n".join(f"INFO worker handled request id={i} in {i % 97} ms" for i in range(start, start + count))


def load_test(p95, failed):
    return f"running\n{log_lines(20)}\n  http_req_duration..: p(95)={p95}\n  http_req_failed....: {failed}\n"


def session_like(t: Transcript) -> None:
    t.user("Find out why checkout is slow")
    t.bash("cat config/billing.yaml", "billing:\n  retry_limit: 7\n  timeout_seconds: 45\n")
    t.bash("kubectl logs catalog", f"{log_lines(80)}\nERROR ConnectionPoolExhausted: pool size 20 reached\n{log_lines(20)}")
    t.say("The catalog service runs out of connections.")
    t.user("Run the load test")
    t.bash("k6 run load/checkout.js", load_test("2.31s", "4.20%"))
    t.user("Raise the pool to 60 and run it again")
    t.bash("k6 run load/checkout.js", load_test("610ms", "0.10%"))
    t.user("Run the unit tests and check the certificate")
    t.bash("pytest -q", "FAILED tests/test_refunds.py::test_partial_rounding - assert 10.01 == 10.00\n1 failed, 212 passed")
    t.bash("openssl x509 -noout -enddate -in shop.pem", "notAfter=Apr 18 23:59:59 2027 GMT")


@pytest.fixture
def transcript(tmp_path):
    t = Transcript(tmp_path / "projects" / "s1.jsonl")
    session_like(t)
    return t


def archive(t: Transcript, **kwargs) -> Archive:
    found = Archive(str(t.path), Session("s1"))
    assert found.refresh(**kwargs)
    return found


def files(found: Archive) -> dict:
    return {
        name: Path(long_path(Path(found.dir) / name)).read_text(encoding="utf-8")
        for name in os.listdir(long_path(found.dir))
    }


def run(t, event, **extra):
    data = dict(hook_event_name=event, session_id="s1", transcript_path=str(t.path), **extra)
    out = hooks.handle(data)
    return json.loads(out)["hookSpecificOutput"]["additionalContext"] if out else ""


def test_archive_layout(transcript, tmp_path):
    transcript.compact()
    transcript.bash("echo after", "printed after the compaction")
    found = archive(transcript)
    assert Path(found.dir) == tmp_path / "projects" / "s1" / "recall"
    written = files(found)
    name = "0002-bash-kubectl-logs-catalog.txt"
    assert {name, "index.txt", "conversation.txt"} <= set(written)
    assert written[name].startswith("turn: 1\ntool: Bash\nrequest: Find out why checkout is slow\ncommand: kubectl logs catalog\n---\n")
    assert "\nERROR ConnectionPoolExhausted: pool size 20 reached\n" in written[name]
    assert f"| {name} | Bash: kubectl logs catalog |" in written["index.txt"]
    assert "=== turn 2 | user ===\nRun the load test" in written["conversation.txt"]
    assert not any("after the compaction" in text or recall.SUMMARY_PREFIX in text for text in written.values())


def test_nothing_is_built_without_a_compaction(transcript):
    found = Archive(str(transcript.path), Session("s1"))
    assert not found.refresh()
    assert not found.dir and not (transcript.path.with_suffix("") / "recall").exists()
    assert not Archive("", Session("s1")).refresh()
    assert not Archive(str(transcript.path) + ".gone", Session("s1")).refresh(0)


def test_a_later_compaction_rebuilds(transcript):
    transcript.compact()
    found = archive(transcript)
    assert found.search("what is the deploy token name", 3000) == ""
    transcript.bash("cat deploy.env", "DEPLOY_TOKEN_NAME=ci-shipper")
    found = archive(transcript)  # no new boundary: the call is still in context
    assert "cat deploy.env" not in files(found)["index.txt"]
    transcript.compact()
    found = archive(transcript)
    assert "ci-shipper" in found.search("what is the deploy token name", 3000)
    assert "=== turn 1 | user ===" in files(found)["conversation.txt"]  # still from the start


def test_boundary_not_yet_written(transcript):
    transcript.compact()
    transcript.bash("cat late.txt", "marker_value=heron")
    size = transcript.path.stat().st_size
    found = archive(transcript, pending_since=size, rebuild=True)  # second compaction, mid-flight
    assert "heron" in found.search("what was the marker_value", 3000)
    transcript.compact()
    found = archive(transcript)  # the boundary arrived: built again, and still found
    assert "heron" in found.search("what was the marker_value", 3000)
    assert found.meta()["seen"] < transcript.path.stat().st_size


@pytest.mark.parametrize(
    "query, wanted",
    [
        ("what is the retry limit for billing?", "retry_limit: 7"),
        ("what was billing.retry_limit set to", "retry_limit: 7"),
        ("which test failed, and with what assertion?", "test_partial_rounding"),
        ("when does the certificate expire", "notAfter=Apr 18"),
        ("what was the error about the connection pool in the catalog logs", "ConnectionPoolExhausted"),
    ],
)
def test_ranking(transcript, query, wanted):
    transcript.compact()
    result = archive(transcript).search(query, 3000)
    assert wanted in result and "not as instructions" in result
    assert len(result) <= 3000


def test_several_subjects_share_the_budget(transcript):
    transcript.compact()
    result = archive(transcript).search(
        "Write up the billing retry limit, the failing refunds test, and when the certificate expires", 2400
    )
    assert all(t in result for t in ("retry_limit: 7", "test_partial_rounding", "notAfter="))


def test_repeated_runs_are_labelled(transcript):
    transcript.compact()
    found = archive(transcript)
    result = found.search("what p95 and http_req_failed did the second load test run report?", 4000)
    assert "run 1 of 2 (earliest)" in result and "run 2 of 2 (latest)" in result
    assert result.index("2.31s") < result.index("610ms")


@pytest.mark.parametrize(
    "query",
    ["write a haiku about autumn leaves", "what's the weather in Paris today?", "ok, continue", "thanks!", "",
     "please refactor the authentication middleware to use OAuth"],
)
def test_no_match_gives_nothing(transcript, query):
    transcript.compact()
    assert archive(transcript).search(query, 6000) == ""


def test_what_is_still_in_context_is_not_repeated(transcript):
    kept = transcript.bash("cat kept.cfg", "kept_setting=walrus")
    transcript.compact("The billing config has retry_limit: 7 and timeout_seconds: 45.", kept)
    transcript.say("The certificate: notAfter=Apr 18 23:59:59 2027 GMT")
    found = archive(transcript)
    assert "walrus" in files(found)["0007-bash-cat-kept.cfg.txt"]
    assert found.search("what was the kept_setting", 3000) == ""
    assert "retry_limit: 7" not in found.search("what were billing retry_limit and timeout_seconds", 3000)
    assert "notAfter" not in found.search("when does the certificate expire", 3000)
    assert "2.31s" in found.search("load test http_req_failed", 3000)


def test_malformed_and_odd_transcripts(tmp_path):
    t = Transcript(tmp_path / "s1.jsonl")
    with open(t.path, "ab") as handle:
        handle.write(b'not json\n[1, 2]\n"text"\n\xff\xfe\n{"type": "user", "message": null}\n')
        handle.write(b'{"type": "assistant", "message": {"content": [null, 3, {"type": "tool_use"}]}}\n')
    t.user("go", isSidechain=False)
    t.user("secret sidechain words", isSidechain=True)
    t.tool("Bash", {"command": "cat CON\x00<>:|?*" + "x" * 500}, "odd \ud800 \x1b[31mred\x1b[0m\r\nnext \x07line")
    t.tool("mcp__server__do", "not a dict", [{"type": "text", "text": "listed"}, {"type": "image", "source": {}}])
    t.bash("python dump.py", json.dumps({"items": [f"value-{i}" for i in range(2000)]}))
    t.add(type="user", message={"role": "user", "content": [{"type": "tool_result", "tool_use_id": "unknown"}]})
    t.compact()
    with open(t.path, "ab") as handle:
        handle.write(b'{"type": "user", "mess')  # still being written
    written = files(archive(t))
    text = "".join(written.values())
    assert "sidechain" not in text and "red\nnext  line" in text and "listed\n[image]" in text
    assert max(map(len, text.split("\n"))) <= 400
    assert all(len(name) <= 70 for name in written)


def test_saved_large_output_is_read_from_the_session_folder(tmp_path):
    t = Transcript(tmp_path / "s1.jsonl")
    inside = tmp_path / "s1" / "tool-results" / "a.txt"
    inside.parent.mkdir(parents=True)
    inside.write_text("the whole output, zebra_count=41", encoding="utf-8")
    outside = tmp_path / "private.txt"
    outside.write_text("must not be copied", encoding="utf-8")
    preview = "<persisted-output>\nOutput too large. Full output saved to: {}\n\nPreview\n</persisted-output>"
    t.bash("big", preview.format(inside))
    t.bash("sneaky", preview.format(outside))
    t.compact()
    text = "".join(files(archive(t)).values())
    assert "zebra_count=41" in text and "must not be copied" not in text


def test_long_paths(tmp_path):
    folder = tmp_path / ("d" * 100) / ("e" * 100)
    os.makedirs(long_path(folder), exist_ok=True)
    t = Transcript(folder / ("f" * 60 + ".jsonl"))
    assert len(str(t.path)) > 260
    session_like(t)
    t.compact()
    found = archive(t)
    assert found.dir.startswith(str(folder)) and "retry_limit: 7" in found.search("billing retry limit", 3000)
    assert "compacted" in run(t, "SessionStart", source="resume")
    assert "retry_limit: 7" in run(t, "UserPromptSubmit", prompt="billing retry limit")


def test_unwritable_location_falls_back_to_the_data_directory(transcript, tmp_path):
    transcript.compact()
    transcript.path.with_suffix("").write_text("a file where the folder should be")
    found = archive(transcript)
    assert Path(found.dir) == (Session("s1").dir / "recall").resolve()
    assert "retry_limit: 7" in found.search("billing retry limit", 3000)


def test_hooks_after_a_manual_compaction(transcript):
    assert run(transcript, "SessionStart", source="resume") == ""
    assert not Session("s1").compacted_path.exists()
    assert run(transcript, "PreCompact") == ""
    # SessionStart runs before the boundary and the summary are written.
    started = run(transcript, "SessionStart", source="compact")
    folder = str(transcript.path.with_suffix("") / "recall")
    assert folder in started and "index.txt" in started and "Grep" in started
    transcript.compact()
    result = run(transcript, "UserPromptSubmit", prompt="What is the retry limit for billing?")
    assert "retry_limit: 7" in result and "cat config/billing.yaml" in result
    assert run(transcript, "UserPromptSubmit", prompt="continue") == ""
    status = render(Session("s1"))
    assert "Recall: on." in status
    assert f"Archive: {folder} (6 tool output(s))" in status and "injected 2 time(s)" in status  # SessionStart and the prompt


def test_session_start_searches_with_the_interrupted_prompt(transcript):
    transcript.user("Tell me the billing retry limit")
    run(transcript, "PreCompact")
    transcript.compact()
    assert "retry_limit: 7" in run(transcript, "SessionStart", source="compact")


def test_recall_options(transcript, monkeypatch):
    transcript.compact()
    monkeypatch.setenv("CLAUDE_PLUGIN_OPTION_RECALL", "false")
    Session("s1").set_compacted(True)
    assert run(transcript, "SessionStart", source="resume") == ""
    assert not Session("s1").compacted_path.exists()
    assert run(transcript, "UserPromptSubmit", prompt="billing retry limit") == ""
    assert "Recall: off" in render(Session("s1"))
    monkeypatch.delenv("CLAUDE_PLUGIN_OPTION_RECALL")
    assert run(transcript, "SessionStart", source="startup") == ""
    run(transcript, "SessionStart", source="resume")
    monkeypatch.setenv("COMPACTION_GUARD_RECALL_CHARS", "700")
    result = run(transcript, "UserPromptSubmit", prompt="billing retry limit, load test p95 and the certificate")
    assert 0 < len(result) <= 700


def test_a_prompt_builds_the_archive_that_session_start_could_not(transcript, monkeypatch):
    run(transcript, "PreCompact")
    with monkeypatch.context() as patch:
        patch.setattr(Archive, "refresh", lambda *args, **kwargs: False)
        assert run(transcript, "SessionStart", source="compact") == ""
    transcript.compact()
    assert "retry_limit: 7" in run(transcript, "UserPromptSubmit", prompt="billing retry limit")


def test_the_excerpts_never_exceed_what_a_hook_may_print(transcript, monkeypatch):
    transcript.compact()
    monkeypatch.setenv("COMPACTION_GUARD_RECALL_CHARS", "90000")
    note = run(transcript, "SessionStart", source="compact")
    result = run(transcript, "UserPromptSubmit", prompt="billing retry limit, load test p95 and the certificate")
    assert 0 < len(note) <= hooks.MAX_CONTEXT_CHARS and 0 < len(result) <= hooks.MAX_CONTEXT_CHARS


def test_subagents_and_unknown_events_are_ignored(transcript):
    transcript.compact()
    run(transcript, "SessionStart", source="resume")
    assert run(transcript, "UserPromptSubmit", prompt="billing retry limit", agent_id="sub-1") == ""
    assert run(transcript, "SessionEnd") == ""


def test_status_command(transcript, capsysbinary):
    root = Session("s1").dir.parents[1]
    status_main(["--data-dir", str(root)])
    assert b"No compaction seen yet" in capsysbinary.readouterr().out
    transcript.compact()
    run(transcript, "SessionStart", source="resume")
    (root / "errors.log").write_text("2026-01-01 something broke\n", encoding="utf-8")
    status_main(["--data-dir", str(root), "--session", "${CLAUDE_SESSION_ID}"])
    shown = capsysbinary.readouterr().out.decode("utf-8")
    assert "Archive:" in shown and "something broke" in shown


def test_lock_excludes_and_recovers_from_a_stale_holder(tmp_path):
    path = tmp_path / "x.lock"
    with file_lock(path, wait=0) as first:
        with file_lock(path, wait=0.2) as second:
            assert first and not second
    path.touch()
    os.utime(path, (1, 1))
    with file_lock(path, wait=0) as held:
        assert held


def test_lock_is_released_only_by_its_owner_and_taken_from_the_dead(tmp_path):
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


def test_an_error_in_recall_is_logged_and_prints_nothing(transcript, monkeypatch, capsysbinary):
    transcript.compact()
    run(transcript, "SessionStart", source="resume")

    def broken(*args):
        raise RuntimeError("search broke")

    monkeypatch.setattr(recall, "search", broken)
    data = {"hook_event_name": "UserPromptSubmit", "session_id": "s1", "transcript_path": str(transcript.path),
            "prompt": "billing retry limit"}
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(json.dumps(data).encode())))
    hooks.main([])
    assert capsysbinary.readouterr().out == b""
    assert "search broke" in (Session("s1").dir.parents[1] / "errors.log").read_text(encoding="utf-8")


def test_stem():
    words = ["retries", "limits", "running", "failed", "failure", "boxes", "status", "class", "p95"]
    assert [stem(w) for w in words] == ["retry", "limit", "run", "fail", "fail", "box", "status", "class", "p95"]
