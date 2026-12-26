import json
import os
import re
import subprocess
import sys
import time
from types import SimpleNamespace

import pytest

from compaction_repair import ClaudeCLI, LLM, HybridVerifier, Ledger, LLMError, PresenceVerifier, build_repair, keep_instructions
from compaction_repair import ledger as ledger_module
from compaction_repair import llm as llm_module
from compaction_repair.extractor import Extractor
from compaction_repair.ledger import read_json, write_json
from compaction_repair.llm import AnthropicLLM, BadReply, default_llm, find_claude, parse_json


def make(*texts, category="fact"):
    ledger = Ledger()
    for text in texts:
        ledger.add(category, text)
    return ledger


def present(item_text, context):
    return PresenceVerifier().check(make(item_text).active(), context)[0].present


def test_ledger_ops_roundtrip(tmp_path):
    ledger = Ledger()
    counts = ledger.apply(
        [
            {"op": "add", "category": "constraint", "text": "Never push to main."},
            {"op": "add", "category": "constraint", "text": "never push to main"},
            {"op": "add", "category": "fact", "text": "The API port is 8443."},
            {"op": "update", "id": "L2", "text": "The API port is 9443."},
            {"op": "retire", "id": "nope"},
            "garbage",
        ],
        turn=1,
    )
    assert counts == {"added": 2, "updated": 1, "retired": 0, "skipped": 3}
    ledger.save(tmp_path / "ledger.json")
    loaded = Ledger.load(tmp_path / "ledger.json")
    assert [i.text for i in loaded.active()] == ["Never push to main.", "The API port is 9443."]
    assert loaded.add("fact", "New one").id == "L3"


def test_presence_finds_paraphrase_and_exact():
    assert present("The retry limit is 5 attempts.", "Summary: we set the retry limit to 5 attempts in the client.")


def test_presence_rejects_wrong_number_and_lost_negation():
    assert not present("The retry limit is 5 attempts.", "The retry limit is 50 attempts.")
    assert not present("Do not use Redis for the job queue.", "We use Redis for the job queue.")
    assert present("Do not use Redis for the job queue.", "Redis was rejected; do not use it for the job queue.")


def test_presence_requires_identifiers():
    assert not present("The bug is in `parse_header` in src/http/parse.py.", "There is a bug in the header parsing code.")
    assert present("The bug is in `parse_header` in src/http/parse.py.", "Bug located: parse_header (src/http/parse.py).")


def test_repair_respects_budget_and_priority():
    ledger = make("x" * 100, "y" * 100)
    ledger.add("constraint", "z" * 100)
    repair = build_repair(ledger.active(), max_chars=300)
    assert [i.text[0] for i in repair.included] == ["z"]
    assert len(repair.dropped) == 2 and len(repair.text) <= 300
    assert build_repair([]).text == "" and keep_instructions([]) == ""


def test_parse_json_tolerates_fences_and_prose():
    assert parse_json('Sure {oops}\n```json\n{"ops": []}\n```') == {"ops": []}


def test_presence_is_not_fooled_by_a_surviving_file_name():
    item = "Duplicate charges are caused by charge_client.py retrying after a read timeout."
    context = "Edited charge_client.py. Duplicate work was noted. Tests time out after a while."
    assert not present(item, context)


def test_judge_overrules_a_lexical_match_and_falls_back_when_it_fails():
    class Judge(LLM):
        def complete(self, system, prompt, **kwargs):
            return '{"results": [{"id": "L1", "present": false, "reason": "cause is gone"}]}'

    class Broken(LLM):
        def complete(self, system, prompt, **kwargs):
            raise LLMError("down")

    items = make("The retry limit is 5.").active()
    context = "The retry limit is 5."
    assert HybridVerifier(Judge()).check(items, context)[0].present is False
    assert HybridVerifier(Broken()).check(items, context)[0].present is True


def test_judge_batches_long_ledgers():
    seen = []

    class Judge(LLM):
        def complete(self, system, prompt, **kwargs):
            ids = re.findall(r"^(L\d+):", prompt, re.M)
            seen.append(len(ids))
            return json.dumps({"results": [{"id": i, "present": True} for i in ids]})

    items = make(*[f"Fact number {n} holds." for n in range(95)]).active()
    results = HybridVerifier(Judge()).check(items, "something unrelated")
    assert sorted(seen) == [15, 40, 40] and all(r.present for r in results)


def test_cli_backend_reads_verbose_event_lists(monkeypatch):
    events = [{"type": "system"}, {"type": "result", "result": "hi", "usage": {"input_tokens": 3}}]
    monkeypatch.setattr(llm_module, "_run", lambda *a: (0, json.dumps(events).encode(), b""))
    llm = ClaudeCLI(executable="claude")
    assert llm.complete("s", "p") == "hi" and llm.usage.input_tokens == 3


def test_cli_backend_sends_newlines_unchanged(monkeypatch):
    """Text mode would turn every newline into CRLF on Windows."""
    echo = (
        "import json, sys; "
        "print(json.dumps({'result': sys.stdin.buffer.read().decode('utf-8'), 'usage': {}}))"
    )
    run = llm_module._run
    monkeypatch.setattr(llm_module, "_run", lambda command, *a: run([sys.executable, "-c", echo], *a))
    prompt = "<items>\nL1: caf\u00e9 \u00ac\nL2: two\n</items>"
    assert ClaudeCLI(executable="claude").complete("system", prompt) == prompt


def fake_cli(folder):
    path = folder / llm_module._CLI_NAMES[0]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("")
    path.chmod(0o755)
    return str(path)


@pytest.fixture
def bare_env(tmp_path, monkeypatch):
    """No claude anywhere: an empty PATH and home, and no hints from a running CLI."""
    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.chdir(project)
    monkeypatch.setenv("PATH", os.pathsep.join(["", "."]))
    for name in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(tmp_path / "home"))
    monkeypatch.delenv("CLAUDE_PID", raising=False)
    monkeypatch.delenv("CLAUDE_CODE_EXECPATH", raising=False)
    return tmp_path


def test_a_claude_in_the_project_folder_is_never_run(bare_env):
    fake_cli(bare_env / "project")
    assert find_claude() is None


def test_cli_is_found_off_path(bare_env, monkeypatch):
    installed = fake_cli(bare_env / "home" / ".local" / "bin")
    assert find_claude() == installed
    running = fake_cli(bare_env / "app")
    monkeypatch.setenv("CLAUDE_PID", "4321")
    monkeypatch.setattr(llm_module, "_process_path", lambda pid: running)
    assert find_claude() == running
    on_path = fake_cli(bare_env / "bin")
    monkeypatch.setenv("PATH", str(bare_env / "bin"))
    assert find_claude() == on_path


def test_process_path_reads_a_live_process():
    path = llm_module._process_path(os.getpid())
    if os.name == "nt" or os.path.isdir("/proc"):
        assert "python" in os.path.basename(path).lower()


@pytest.mark.skipif(os.name != "nt", reason="the shim problem is specific to Windows")
def test_timeout_ends_the_whole_process_tree(tmp_path):
    """A shim starts a grandchild that holds the pipes, as claude.cmd does."""
    child = "import subprocess, sys; subprocess.run([sys.executable, '-c', 'import time; time.sleep(30)'])"
    command = [sys.executable, "-c", child]
    started = time.monotonic()
    with pytest.raises(subprocess.TimeoutExpired):
        llm_module._run(command, b"", 2, dict(os.environ), str(tmp_path))
    assert time.monotonic() - started < 15


def test_an_inner_object_of_a_broken_reply_is_not_an_answer():
    broken = '{"ops": [{"op": "add", "text": "path C:\\Users\\me"}, ]}'
    with pytest.raises(LLMError):
        parse_json(broken, ["ops"])
    assert parse_json('Sure: ```json\n{"ops": []}\n```', ["ops"]) == {"ops": []}


def test_api_backend_respects_a_deadline():
    seen = {}

    class Client:
        def with_options(self, **options):
            seen.update(options)
            return self

        @property
        def messages(self):
            response = SimpleNamespace(
                usage=SimpleNamespace(model_dump=dict), stop_reason="end_turn",
                content=[SimpleNamespace(type="text", text="ok")],
            )
            return SimpleNamespace(create=lambda **k: response)

    llm = AnthropicLLM(client=Client())
    assert llm.complete("s", "p") == "ok" and seen == {}
    llm.timeout = 7
    assert llm.complete("s", "p") == "ok" and seen == {"timeout": 7, "max_retries": 0}


class BadRequest(Exception):
    status_code = 400


class EffortClient:
    """Fails with ``error`` whenever effort is sent, or always when ``always`` is set."""

    def __init__(self, error, always=False, delay=0.0):
        self.error, self.always, self.delay = error, always, delay
        self.requests, self.options = [], []
        self.messages = self

    def with_options(self, **options):
        self.options.append(options)
        return self

    def create(self, **request):
        self.requests.append(json.loads(json.dumps(request)))
        if self.always or "effort" in request.get("output_config", {}):
            time.sleep(self.delay)
            raise self.error
        return SimpleNamespace(
            usage=SimpleNamespace(model_dump=lambda: {"input_tokens": 4, "output_tokens": 2}),
            stop_reason="end_turn", content=[SimpleNamespace(type="text", text="ok")],
        )


def test_api_backend_drops_effort_when_the_model_rejects_it():
    client = EffortClient(BadRequest("This model does not support the effort parameter."))
    llm = AnthropicLLM(client=client)
    assert llm.complete("s", "p") == "ok"
    assert llm.usage == llm_module.Usage(calls=1, input_tokens=4, output_tokens=2)
    assert llm.complete("s", "p", schema={"type": "object"}) == "ok"
    assert [r.get("output_config", {}).get("effort") for r in client.requests] == ["low", None, None]
    assert "output_config" not in client.requests[1] and "format" in client.requests[2]["output_config"]
    assert AnthropicLLM(client=client).effort == "low"


@pytest.mark.parametrize("error", [
    BadRequest("max_tokens is too large"),
    type("Overloaded", (Exception,), {"status_code": 529})("effort"),
    RuntimeError("effort"),
])
def test_api_backend_does_not_retry_other_errors(error):
    client = EffortClient(error)
    llm = AnthropicLLM(client=client)
    with pytest.raises(LLMError):
        llm.complete("s", "p")
    assert len(client.requests) == 1 and llm.effort == "low" and llm.usage.calls == 0


def test_api_backend_retries_without_effort_only_once():
    client = EffortClient(BadRequest("effort"), always=True)
    with pytest.raises(LLMError):
        AnthropicLLM(client=client).complete("s", "p")
    assert len(client.requests) == 2


def test_api_backend_retry_stays_within_the_deadline():
    client = EffortClient(BadRequest("effort"), delay=0.1)
    llm = AnthropicLLM(client=client)
    llm.timeout = 5
    assert llm.complete("s", "p") == "ok"
    first, second = client.options
    assert first["timeout"] == 5 and 0 < second["timeout"] < 4.95 and second["max_retries"] == 0

    late = EffortClient(BadRequest("effort"), delay=0.1)
    llm = AnthropicLLM(client=late)
    llm.timeout = 0.05
    with pytest.raises(LLMError):
        llm.complete("s", "p")
    assert len(late.requests) == 1 and llm.effort is None


def test_timeout_does_not_wait_for_an_orphan_holding_the_pipes(tmp_path):
    """The child exits at once, so no tree kill can reach what it started."""
    child = (
        "import subprocess, sys; "
        "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(20)'], stdout=sys.stdout, stderr=sys.stderr)"
    )
    started = time.monotonic()
    with pytest.raises(subprocess.TimeoutExpired):
        llm_module._run([sys.executable, "-c", child], b"", 2, dict(os.environ), str(tmp_path))
    assert time.monotonic() - started < 12


def test_ps_fallback_when_there_is_no_proc(monkeypatch):
    seen = []

    def ps(command, **kwargs):
        seen.append(command)
        return SimpleNamespace(returncode=0, stdout=b"/usr/local/bin/claude\n")

    def no_proc(path):
        raise FileNotFoundError(path)

    monkeypatch.setattr(llm_module.os, "name", "posix")
    monkeypatch.setattr(llm_module.os, "readlink", no_proc, raising=False)
    monkeypatch.setattr(llm_module.subprocess, "run", ps)
    found = llm_module._process_path(42)
    monkeypatch.undo()
    assert found == "/usr/local/bin/claude" and seen == [["/bin/ps", "-o", "comm=", "-p", "42"]]


@pytest.mark.parametrize("failure", [OSError("no ps"), subprocess.TimeoutExpired("ps", 5)])
def test_ps_fallback_never_raises(monkeypatch, failure):
    def run(*args, **kwargs):
        raise failure

    monkeypatch.setattr(llm_module.subprocess, "run", run)
    assert llm_module._ps_path(42) == ""


def reply_client(stop_reason="end_turn", text="ok"):
    response = SimpleNamespace(
        usage=SimpleNamespace(model_dump=dict), stop_reason=stop_reason,
        content=[SimpleNamespace(type="text", text=text)],
    )
    client = SimpleNamespace(options=[], calls=[])
    client.with_options = lambda **o: client.options.append(o) or client
    client.messages = SimpleNamespace(create=lambda **k: client.calls.append(k) or response)
    return client


@pytest.mark.parametrize("stop_reason", ["refusal", "max_tokens", "model_context_window_exceeded"])
def test_an_unusable_answer_is_a_bad_reply(stop_reason):
    with pytest.raises(BadReply):
        AnthropicLLM(client=reply_client(stop_reason)).complete("s", "p")
    with pytest.raises(BadReply):
        AnthropicLLM(client=reply_client(text="no json")).complete_json("s", "p", {"required": ["ops"]})


def test_failing_to_get_an_answer_is_not_a_bad_reply():
    with pytest.raises(LLMError) as caught:
        AnthropicLLM(client=EffortClient(RuntimeError("rate limit"), always=True)).complete("s", "p")
    assert not isinstance(caught.value, BadReply)


@pytest.mark.parametrize("reply, returncode, bad", [
    ({"result": "", "stop_reason": "refusal"}, 0, True),
    ({"result": "cut", "stop_reason": "max_tokens", "is_error": True}, 1, True),
    ({"result": "Invalid API key", "is_error": True}, 1, False),
])
def test_cli_backend_tells_bad_replies_from_failures(monkeypatch, reply, returncode, bad):
    monkeypatch.setattr(llm_module, "_run", lambda *a: (returncode, json.dumps(reply).encode(), b""))
    with pytest.raises(LLMError) as caught:
        ClaudeCLI(executable="claude").complete("s", "p")
    assert isinstance(caught.value, BadReply) is bad


def test_deadline_shortens_each_call_and_stops_late_ones(monkeypatch):
    client = reply_client()
    llm = AnthropicLLM(client=client)
    llm.deadline = time.monotonic() + 30
    llm.complete("s", "p")
    llm.timeout = 5
    llm.complete("s", "p")
    assert 29 < client.options[0]["timeout"] <= 30 and client.options[1]["timeout"] == 5
    llm.deadline = time.monotonic() + 0.9
    with pytest.raises(LLMError) as caught:
        llm.complete("s", "p")
    assert len(client.calls) == 2 and not isinstance(caught.value, BadReply)

    seen = []
    reply = json.dumps({"result": "hi"}).encode()
    monkeypatch.setattr(llm_module, "_run", lambda command, data, timeout, *a: seen.append(timeout) or (0, reply, b""))
    cli = ClaudeCLI(executable="claude")
    assert cli.deadline is None
    cli.deadline = time.monotonic() + 30
    cli.complete("s", "p")
    cli.deadline = time.monotonic() + 0.5
    with pytest.raises(LLMError):
        cli.complete("s", "p")
    assert len(seen) == 1 and 29 < seen[0] <= 30


def test_judge_keeps_lexical_verdicts_for_batches_past_the_deadline():
    class Slow(LLM):
        def complete(self, system, prompt, **kwargs):
            self._time_limit(None)
            self.deadline = time.monotonic()  # this batch used up the time
            ids = re.findall(r"^(L\d+):", prompt, re.M)
            return json.dumps({"results": [{"id": i, "present": False} for i in ids]})

    llm = Slow()
    llm.deadline = time.monotonic() + 30
    items = make(*[f"Fact number {n} holds." for n in range(50)]).active()
    results = HybridVerifier(llm).check(items, " ".join(i.text for i in items))
    assert [r.method for r in results] == ["judge"] * 40 + ["presence"] * 10
    assert all(r.present for r in results[40:])


@pytest.mark.parametrize("value", ["sdk", "auto", "apii"])
def test_unknown_backend_is_an_error(monkeypatch, value):
    monkeypatch.setenv("COMPACTION_GUARD_BACKEND", value)
    with pytest.raises(LLMError, match='"api", "cli"'):
        default_llm()


def test_update_neither_revives_nor_duplicates():
    ledger = make("Port is 80.", "Port is 443.")
    ledger.retire("L1")
    assert ledger.update("L1", "Port is 8080.") is False
    assert not ledger.items["L1"].active and ledger.items["L1"].text == "Port is 80."
    third = ledger.add("fact", "Port is 22.")
    assert ledger.update(third.id, "port is 443") is True
    assert [(i.id, i.text) for i in ledger.active()] == [("L2", "Port is 443.")]
    assert ledger.update("L2", "Port is 443!") is True and ledger.items["L2"].text == "Port is 443!"


def test_add_without_a_category_is_a_fact():
    ledger = Ledger()
    assert ledger.apply([{"op": "add", "text": "The port is 80."}])["added"] == 1
    assert ledger.active()[0].category == "fact"


def locked(monkeypatch, target, name, times):
    """Make ``target.name`` raise PermissionError for the first ``times`` calls."""
    real, calls = getattr(target, name), []

    def fake(*args, **kwargs):
        calls.append(1)
        if len(calls) <= times:
            raise PermissionError("in use")
        return real(*args, **kwargs)

    monkeypatch.setattr(target, name, fake)
    return calls


def test_write_json_waits_for_a_locked_file(tmp_path, monkeypatch):
    calls = locked(monkeypatch, ledger_module.os, "replace", 3)
    write_json(tmp_path / "a.json", {"x": 1})
    assert len(calls) == 4 and read_json(tmp_path / "a.json", None) == {"x": 1}


def test_write_json_gives_up_and_removes_its_temp_file(tmp_path, monkeypatch):
    write_json(tmp_path / "a.json", {"x": 1})
    locked(monkeypatch, ledger_module.os, "replace", 10**6)
    started = time.monotonic()
    with pytest.raises(PermissionError):
        write_json(tmp_path / "a.json", {"x": 2})
    assert 0.9 < time.monotonic() - started < 3
    assert os.listdir(tmp_path) == ["a.json"] and read_json(tmp_path / "a.json", None) == {"x": 1}


def test_read_json_defaults_only_when_missing_or_invalid(tmp_path, monkeypatch):
    path = tmp_path / "a.json"
    assert read_json(path, []) == []
    path.write_text("{half")
    assert read_json(path, []) == []
    with pytest.raises(ValueError):
        Ledger.load(path)
    make("kept").save(path)
    target = ledger_module.Path
    calls = locked(monkeypatch, target, "read_text", 2)
    assert [i.text for i in Ledger.load(path).active()] == ["kept"] and len(calls) == 3
    locked(monkeypatch, target, "read_text", 10**6)
    with pytest.raises(PermissionError):
        read_json(path, {})
    with pytest.raises(PermissionError):
        Ledger.load(path)


def test_cli_backend_asks_for_structured_output(monkeypatch):
    """Pasting the schema into the prompt made a small model echo it instead of answering."""
    schema = {"type": "object", "properties": {"ops": {"type": "array"}}, "required": ["ops"]}
    seen = {}

    def run(command, data, *rest):
        seen["schema"] = json.loads(command[command.index("--json-schema") + 1])
        reply = {"type": "result", "result": "done", "structured_output": {"ops": []}, "usage": {}}
        return 0, json.dumps(reply).encode(), b""

    monkeypatch.setattr(llm_module, "_run", run)
    assert ClaudeCLI(executable="claude").complete_json("s", "p", schema) == {"ops": []}
    assert seen["schema"] == schema


def test_an_echoed_schema_is_a_bad_reply_not_an_empty_extraction():
    class Echo(LLM):
        def complete(self, system, prompt, *, schema=None, max_tokens=16000):
            return json.dumps(schema)

    with pytest.raises(llm_module.BadReply):
        Extractor(Echo()).extract(Ledger(), "user: The limit is 3.", 1)
