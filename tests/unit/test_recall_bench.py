import gzip
import json
import re
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from bench.recall import run  # noqa: E402
from compaction_repair.llm import LLM  # noqa: E402

SCENARIO = {
    "id": "toy", "title": "Toy",
    "halves": [
        [{"user": "look", "tools": [{"name": "Bash", "input": {"command": "ls"}, "output": "port 8443"}],
          "assistant": "The port is 8443."}],
        [{"user": "again", "tools": [], "assistant": "Done."}],
    ],
    "questions": [
        {"id": "q1", "kind": "detail", "prompt": "Which port?", "source_turns": [0],
         "checks": [{"id": "port", "what": "the port", "any": [r"\b8443\b"]}]},
        {"id": "q2", "kind": "stated", "prompt": "What was said?", "source_turns": [0],
         "checks": [{"id": "said", "what": "done", "any": ["done"]}]},
        {"id": "q3", "kind": "absent", "prompt": "Which password?", "source_turns": [], "checks": []},
    ],
}


def load(name):
    assert name == "toy"
    return SCENARIO


class FakeCLI:
    """Answers every message, and compacts on the second message of a half."""

    def __init__(self):
        self.calls, self.since, self.fail = [], {}, 0

    def __call__(self, command, prompt, env, cwd):
        self.calls.append((command, prompt, env, cwd))
        if self.fail:
            self.fail -= 1
            raise RuntimeError("boom")
        sid = command[command.index("--resume") + 1]
        folder = re.sub(r"[^A-Za-z0-9]", "-", str(cwd.resolve()))
        path = Path.home() / ".claude" / "projects" / folder / f"{sid}.jsonl"
        entries = []
        if "CLAUDE_CODE_AUTO_COMPACT_WINDOW" in env:
            self.since[sid] = self.since.get(sid, 0) + 1
            if self.since[sid] == 2:
                meta = {"trigger": "auto", "preTokens": 100, "postTokens": 10}
                summary = f"This session is being continued from a previous conversation. Read {path}"
                entries = [
                    {"type": "system", "subtype": "compact_boundary", "compactMetadata": meta},
                    {"type": "user", "isCompactSummary": True, "uuid": "u", "message": {"content": summary}},
                ]
        if "--plugin-dir" in command:
            entries.append({"type": "attachment", "attachment": {
                "type": "hook_additional_context", "content": ["remember 8443"]}})
        with path.open("a", encoding="utf-8") as handle:
            handle.writelines(json.dumps(e) + "\n" for e in entries)
        return [
            {"type": "assistant", "message": {"content": [
                {"type": "tool_use", "name": "Grep", "input": {"pattern": "port", "path": str(path)}}]}},
            {"type": "result", "result": "It is **8443**, done.", "num_turns": 2, "total_cost_usd": 0.01, "usage": {}},
        ]


@pytest.fixture
def tmp_path(tmp_path_factory):
    """A short one: transcript folders repeat the whole path, and Windows stops at 260 characters."""
    return tmp_path_factory.mktemp("r")


@pytest.fixture
def cli(monkeypatch, tmp_path):
    fake = FakeCLI()
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path / "home"))
    monkeypatch.setattr(run, "find_claude", lambda: "claude")
    monkeypatch.setattr(run, "launch", fake)
    return fake


class Judge(LLM):
    def complete(self, system, prompt, **kwargs):
        self.prompt = prompt
        ids = re.findall(r"^(r\d+): ", prompt, re.M)
        return json.dumps({"grades": [{"id": i, "verdict": True} for i in ids]})


def execute(tmp_path, *extra):
    out = tmp_path / "out"
    out.mkdir(exist_ok=True)
    args = run.parse(["--out", str(out), *extra])
    budget = run.Budget(out / "calls.txt", args.max_calls)
    return out, run.run(out, [SCENARIO], args, budget)


def test_normalising_and_grading():
    question = {"checks": [{"id": "n", "what": "", "any": [r"\b12000\b"]}, {"id": "c", "what": "", "any": [r"12,000"]},
                           {"id": "d", "what": "", "any": [r"eu-west-1"]}, {"id": "s", "what": "", "any": [r"max_retry_count"]},
                           {"id": "x", "what": "", "any": [r"nothing"]}]}
    answer = "**12\u00a0000**? no: _12,000_ rows in `EU\u2013west\u22121`, max_retry_count, *.py"
    assert run.grade(question, answer) == {"n": True, "c": True, "d": True, "s": True, "x": False}
    assert run.grade(question, "12000 rows")["c"]  # separators added as well as removed
    assert "max_retry_count, *.py" in run.normalise(answer)[0]
    assert run.normalise("*very* __bold__")[0] == "very bold"


def test_messages_pair_tool_calls_with_results():
    turn = run.messages("toy", 0, SCENARIO["halves"][0])[0]
    assert [m["role"] for m in turn] == ["user", "assistant", "user", "assistant"]
    assert turn[1]["content"][0]["id"] == turn[2]["content"][0]["tool_use_id"]


def test_arms_commands_env_and_resume(cli, tmp_path, monkeypatch):
    monkeypatch.setattr(run, "CLEAN", {"PATH": "p", "DISABLE_AUTO_COMPACT": "1"})
    out, failed = execute(tmp_path, "--questions", "q1")
    assert not failed
    triggers = [c for c in cli.calls if c[1] == run.TRIGGER]
    assert len(triggers) == 8  # 2 repeats, 2 halves, 2 messages each
    for command, _, env, _ in triggers:
        assert env == {"PATH": "p", "CLAUDE_CODE_AUTO_COMPACT_WINDOW": "100000"}
        assert "--plugin-dir" not in command and "--append-system-prompt" not in command
    asks = [c for c in cli.calls if c[1] == "Which port?"]
    assert len(asks) == 6
    for command, _, env, _ in asks:
        assert env["DISABLE_AUTO_COMPACT"] == "1" and "CLAUDE_CODE_AUTO_COMPACT_WINDOW" not in env
        assert command[command.index("--tools") + 1] == command[command.index("--allowedTools") + 1] == "Read,Grep,Glob"
    plugin = [(c, e) for c, _, e, _ in asks if "--plugin-dir" in c]
    assert len({e["COMPACTION_GUARD_DATA"] for _, e in plugin}) == 2
    assert all(c[c.index("--plugin-dir") + 1] == str(run.ROOT) for c, _ in plugin)
    hint = [c for c, _, _, _ in asks if "--append-system-prompt" in c]
    assert len(hint) == 1 and hint[0][-1] == run.HINT
    assert len({str(cwd) for _, _, _, cwd in asks}) == 6  # every ask has its own project folder

    records = run.collect(out, load)
    by_arm = {r["arm"]: r for r in records if r["type"] == "ask"}
    assert by_arm["plugin"]["injected"] == ["remember 8443"] and by_arm["plain"]["injected"] == []
    assert not by_arm["plain"]["strayed"] and by_arm["plain"]["passed"] == {"port": True}
    compactions = [r for r in records if r["type"] == "compaction"]
    assert len(compactions) == 4 and compactions[0]["pre_tokens"] == 100
    # repeat 2's half 2 is a copy of its half 1, and the summary names its own transcript
    first, second = (r for r in compactions if r["repeat"] == 2)
    assert second["sid"] in second["summary"] and first["sid"] not in second["summary"]
    # 8 trigger messages and 6 asks of 2 turns, plus one call for each compaction
    assert int((out / "calls.txt").read_text()) == 8 * 2 + 6 * 2 + 4

    made = len(cli.calls)
    execute(tmp_path, "--questions", "q1")
    assert len(cli.calls) == made  # everything was kept


def test_retry_once_then_fail(cli, tmp_path):
    cli.fail = 1
    out, failed = execute(tmp_path, "--questions", "q1", "--arms", "full")
    assert not failed and len(cli.calls) == 2
    cli.fail = 2
    out, failed = execute(tmp_path, "--questions", "q2", "--arms", "full")
    assert failed == [("toy", "q2", "full", 1)]


def test_no_compaction_fails_loudly(cli, tmp_path, monkeypatch):
    monkeypatch.setattr(run, "TRIES", 1)
    _, failed = execute(tmp_path, "--questions", "q1", "--arms", "plain", "--repeats-main", "1")
    assert failed == [("toy", 1)]
    assert [c[1] for c in cli.calls] == [run.TRIGGER]


def test_judge_sees_no_arm_and_runs_once(cli, tmp_path, monkeypatch):
    llm = Judge()
    monkeypatch.setattr(run, "ClaudeCLI", lambda *a, **k: llm)
    out, _ = execute(tmp_path, "--questions", "q3")
    assert "Which password?" in llm.prompt and "plugin" not in llm.prompt and "plain" not in llm.prompt
    asks = [r for r in run.collect(out, load) if r["type"] == "ask"]
    assert all(r["passed"] == {"absent": True} for r in asks)
    llm.prompt = None
    execute(tmp_path, "--questions", "q3")
    assert llm.prompt is None


def answer(scenario, arm, passed, kind="detail", repeat=1, question="q"):
    return {"type": "ask", "scenario": scenario, "question": question, "kind": kind, "arm": arm, "repeat": repeat,
            "passed": {str(i): v for i, v in enumerate(passed)}, "lookups": [], "num_turns": 1, "seconds": 2,
            "cost_usd": 0.5, "strayed": False, "injected": ["abcd"] if arm == "plugin" else []}


def records():
    rows = []
    for name in ("a", "b"):
        for kind in ("detail", "stated", "absent"):
            good = kind != "detail"
            rows += [answer(name, "plain", [good, True], kind, question=kind),
                     answer(name, "plugin", [True, True], kind, question=kind)]
    return rows


def test_report_arithmetic_and_rule():
    found = run.difference(records(), "plugin", "plain", run.PRIMARY)
    assert (found["point"], found["low"], found["high"], found["tasks"]) == (0.5, 0.5, 0.5, 2)
    assert found["counts"] == ("100% (4/4)", "50% (2/4)")
    text = run.report(records())
    assert "+50.0 points [+50.0, +50.0]" in text and "**Result: the plugin is considerably better.**" in text
    assert run.RULE in text
    assert "| plugin | 100% (4/4) | 100% (4/4) | - | 100% (4/4) | 100% (4/4) | 100% (6/6) |" in text


def test_scenarios_weigh_equally_and_repeats_are_averaged():
    rows = [answer("a", "plain", [False]), answer("a", "plugin", [True]), answer("a", "plugin", [False], repeat=2)]
    rows += [answer("b", "plain", [False], question=q) for q in "xyz"]
    rows += [answer("b", "plugin", [False], question=q) for q in "xyz"]
    found = run.difference(rows, "plugin", "plain", run.PRIMARY)
    assert found["point"] == 0.25
    assert found == run.difference(rows, "plugin", "plain", run.PRIMARY)  # seeded
    assert found["low"] == 0 and found["high"] == 0.5


def test_rule_edges():
    ok = {"point": 0.2, "low": 0.06}
    same = {"point": -0.05}
    assert run.decide(ok, same, same).endswith("is considerably better")
    assert "NOT" in run.decide({"point": 0.2, "low": 0.05}, same, same)
    assert "NOT" in run.decide({"point": 0.14, "low": 0.1}, same, same)
    assert "NOT" in run.decide(ok, {"point": -0.06}, same)
    assert run.decide(ok, {"point": None}, same).startswith("not decided")


def test_publish_scrubs(cli, tmp_path, monkeypatch):
    monkeypatch.setattr(run, "ClaudeCLI", lambda *a, **k: Judge())
    out, _ = execute(tmp_path)
    path = out / "ask-toy-q1-plain-1.json"
    record = json.loads(path.read_text(encoding="utf-8"))
    home = str(Path.home())
    record["answer"] = (f"{home}\\x {home.replace(chr(92), '/')}/y someone@example.co.uk zebedee "
                        "12345678-1234-1234-1234-123456789abc\n@pytest.fixture")
    path.write_text(json.dumps(record), encoding="utf-8")
    run.publish(out, tmp_path / "public", load, names=["Zebedee"])
    raw = gzip.decompress((tmp_path / "public" / "raw.jsonl.gz").read_bytes()).decode("utf-8")
    for secret in ("zebedee", "example.co.uk", "123456789abc", tmp_path.parent.name, '"sid"'):
        assert secret not in raw.lower()
    assert "<email> <user> <session-id>\\n@pytest.fixture" in raw
    # the published folder gives the same report without the scenarios
    summary = (tmp_path / "public" / "summary.md").read_text(encoding="utf-8")
    assert run.report(run.collect(tmp_path / "public", None)) == summary


def test_publish_aborts_on_leftovers(cli, tmp_path, monkeypatch):
    out, _ = execute(tmp_path, "--questions", "q1", "--arms", "full")
    monkeypatch.setattr(run, "scrub", lambda value, patterns: value)
    with pytest.raises(SystemExit, match="not published"):
        run.publish(out, tmp_path / "public", load, names=[])
    assert not (tmp_path / "public").exists()
