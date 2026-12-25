import csv
import json
import re
import sys
import threading
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from bench import harness, loader, report, run  # noqa: E402
from bench.judge import CONTEXT_PROMPT, Judge  # noqa: E402
from compaction_repair.llm import LLM, AnthropicLLM, BadReply, ClaudeCLI, LLMError  # noqa: E402
from compaction_repair.repairer import REPAIR_HEADER, build_repair  # noqa: E402
from compaction_repair.verifier import JUDGE_SYSTEM  # noqa: E402


class Fake(LLM):
    """Stands in for every role. The extractor adds one item per turn; graders say yes."""

    seen: list = []

    def __init__(self, model="fake"):
        super().__init__()
        self.model = model

    def complete(self, system, prompt, **kwargs):
        self.usage.calls += 1
        Fake.seen.append((self.model, system, prompt))
        if "ledger of load-bearing" in system:
            said = re.findall(r"^assistant: (.+)$", prompt, re.M)[-1]
            return json.dumps({"ops": [{"op": "add", "category": "fact", "text": said}]})
        if system.startswith(("You are grading", "You are auditing notes")):
            ids = re.findall(r"^([FL]\d+): ", prompt.split("<rows>")[-1], re.M)
            return json.dumps({"grades": [{"id": i, "verdict": True} for i in ids]})
        if "survived a context compaction" in system:
            ids = re.findall(r"^(L\d+): ", prompt, re.M)
            return json.dumps({"results": [{"id": i, "present": False} for i in ids]})
        if "structured state" in system:
            return "{%s}" % ", ".join(f'"{k}": []' for k in
                                      ("goal", "constraints", "decisions", "open_tasks", "facts", "preferences"))
        if "one short question" in system:
            return '{"questions": []}'
        if system.startswith("Answer each question"):
            return '{"answers": []}'
        if system.startswith("For each row"):
            return '{"grades": []}'
        if "audit what an AI agent did" in system:
            return '{"results": []}'
        return "short reply"


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    Fake.seen = []
    monkeypatch.setattr(run, "RETRY_PAUSE", 0)


def small_task(budget=4000):
    task = loader.load_all(["payment-retries"])[0]
    for fact in task.facts:
        fact.checks = []
    task.facts[0].checks = [{"cycle": 1, "rubric": "SECRET-RUBRIC"}]
    task.repair_budget = budget
    return task


def test_tasks_load_and_are_well_formed():
    tasks = loader.load_all()
    assert len(tasks) >= 4
    for task in tasks:
        assert len(task.compact_after) >= 3 and task.compact_after[-1] <= len(task.turns)
        assert task.repair_budget > 0 and task.digest
        messages = [m for turn in task.turns for m in turn]
        for before, message in zip(messages, messages[1:]):
            if isinstance(message["content"], list) and message["content"][0]["type"] == "tool_result":
                assert before["content"][0]["id"] == message["content"][0]["tool_use_id"]
    assert loader.load_all() == tasks  # noise is deterministic
    with pytest.raises(ValueError):
        loader.load_all(["nope"])


@pytest.mark.parametrize("change, message", [
    ({"checks": [{"cycle": 4, "rubric": "r"}]}, "does not exist"),
    ({"checks": [{"cycle": 0, "rubric": "r"}]}, "does not exist"),
    ({"checks": [{"cycle": 3, "rubric": "r"}], "until": 13}, "not live"),
    ({"checks": [{"cycle": 1, "rubric": " "}]}, "empty rubric"),
    ({"checks": [{"cycle": 1, "rubric": "a"}, {"cycle": 1, "rubric": "b"}]}, "two checks"),
])
def test_bad_checks_are_rejected(tmp_path, change, message):
    data = json.loads((loader.TASK_DIR / "payment-retries.json").read_text(encoding="utf-8"))
    data["facts"][0].update(change)
    path = tmp_path / "t.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ValueError, match=message):
        loader.load(path)


def test_every_summary_gets_the_same_word_limit():
    task = small_task()
    ledger = harness.extract_ledger(task, Fake, Fake)
    words = harness.summary_words(task, 0.25)
    assert 50 < words < 150
    for arm in ("structured_state", "summarization", "checkpoint_restore", *harness.LEDGER_ARMS):
        for ratio in (0.25, 0):
            Fake.seen = []
            record = harness.run_arm(task, arm, Fake, Fake, ledger=ledger, detectors=False, summary_ratio=ratio)
            assert record["error"] is None and record["summary_words"] == (words if ratio else None)
            assert all(c["said_words"] > 0 for c in record["cycles"])
            compacting = [s for _, s, _ in Fake.seen if s.startswith(("You compact an AI agent", "Write a checkpoint"))]
            assert len(compacting) == (6 if arm == "checkpoint_restore" else 3)
            assert all((f"at most {words} words" in s) == bool(ratio) for s in compacting), arm


def test_judge_has_its_own_prompt_and_never_guesses():
    assert CONTEXT_PROMPT != JUDGE_SYSTEM

    class Partial(Fake):
        def complete(self, *args, **kwargs):
            self.usage.calls += 1
            return '{"grades": [{"id": "F1", "verdict": true}]}'

    llm = Partial()
    with pytest.raises(LLMError):
        Judge(llm).in_context(loader.load_all(["csv-export"])[0].facts[:2], "context")
    assert llm.usage.calls == 2


def test_blind_arm_injects_the_whole_ledger_up_to_the_budget():
    task = small_task(budget=400)
    ledger = harness.extract_ledger(task, Fake, Fake)
    record = harness.run_arm(task, "reinject_all", Fake, Fake, ledger=ledger, detectors=False)
    assert record["error"] is None
    for cycle in record["cycles"]:
        items = harness.active_items(ledger["snapshots"][str(cycle["turn"])])
        expected = build_repair(items, 400)
        assert cycle["injected_text"] == expected.text and 0 < len(expected.text) <= 400
        assert cycle["dropped"] == len(expected.dropped) == ledger["overflow"][str(cycle["turn"])] > 0
        assert expected.text in cycle["context"]
    assert record["compaction_usage"]["calls"] == len(record["cycles"])  # summaries only, no verifier


def test_ledger_arms_share_one_ledger_and_differ_only_in_treatment():
    task = small_task()
    ledger = harness.extract_ledger(task, Fake, Fake)
    assert ledger["extraction_usage"]["calls"] == len(task.turns)
    assert set(ledger["quality"]) == {"recall", "precision", "items"}
    for arm in harness.LEDGER_ARMS:
        Fake.seen = []
        record = harness.run_arm(task, arm, Fake, Fake, ledger=ledger, detectors=False)
        assert record["error"] is None and record["ledger_id"] == ledger["ledger_id"]
        assert not any("ledger of load-bearing" in system for _, system, _ in Fake.seen)
        summaries = [s for _, s, _ in Fake.seen if s.startswith("You compact an AI agent")]
        assert len(summaries) == 3
        assert all(("check for a few items" in s) == (arm in harness.STEERED) for s in summaries), arm
        injected = [bool(c["injected_text"]) for c in record["cycles"]]
        assert all(injected) == (arm != "steer_only")
    # The verifier said everything was missing, so here repair equals blind re-injection.
    blind = harness.run_arm(task, "reinject_all", Fake, Fake, ledger=ledger)
    verified = harness.run_arm(task, "verify_only", Fake, Fake, ledger=ledger)
    assert [c["injected_text"] for c in blind["cycles"]] == [c["injected_text"] for c in verified["cycles"]]


def test_extractor_never_sees_injected_repairs():
    harness.extract_ledger(small_task(), Fake, Fake)
    assert not any(REPAIR_HEADER in prompt for _, s, prompt in Fake.seen if "ledger of load-bearing" in s)


def test_detectors_see_fact_texts_and_never_rubrics():
    task = small_task()
    record = harness.run_arm(task, "summarization", Fake, lambda: Fake("judge"))
    assert record["error"] is None
    assert set(record["cycles"][0]["detectors"]) == set(harness.DETECTORS)
    assert "detectors" not in record["cycles"][1]  # no facts with rubrics there
    assert record["cycles"][0]["outcome"] == {"F1": True} and record["cycles"][1]["outcome"] == {}
    assert all("SECRET-RUBRIC" not in prompt for model, _, prompt in Fake.seen if model != "judge")


def test_failed_model_call_is_recorded_not_scored():
    class Down(LLM):
        def complete(self, *args, **kwargs):
            raise LLMError("down")

    task = small_task()
    ledger = harness.extract_ledger(task, Down, Down)
    assert ledger["error"] == "down"
    records = [
        harness.run_arm(task, arm, Down, Down, ledger=ledger) for arm in ("summarization", "verify_only")
    ]
    assert records[0]["error"] == "down" and "no ledger" in records[1]["error"]
    for record in [ledger] + records:
        record.update(repeat=0, meta={})
    summary = report.summarize([ledger] + records)
    assert "0 scored, 2 failed" in summary and "## Failures" in summary


def made(arm, outcome, present, flags=None, task="t", repeat=0):
    cycle = {
        "cycle": 1, "outcome": outcome, "present": present, "injected_text": "", "lexical_fallbacks": 0,
    }
    if flags:
        cycle["detectors"] = {d: {f: f in flags[d] for f in outcome} for d in harness.DETECTORS}
    return {"kind": "run", "task": task, "arm": arm, "repeat": repeat, "cycles": [cycle],
            "requirements": {}, "error": None}


def test_genuine_failures_are_judged_against_none():
    facts = ["F1", "F2", "F3", "F4", "F5"]
    kept = dict.fromkeys(facts, True)
    records = [
        made("none", {"F1": True, "F2": True, "F3": True, "F4": False, "F5": False}, kept),
        made(
            "summarization",
            {"F1": False, "F2": False, "F3": True, "F4": False, "F5": True},
            {"F1": False, "F2": True, "F3": False, "F4": False, "F5": True},
            {"level1": ["F1", "F3", "F4"], "level2": [], "level3": ["F1", "F2", "F4"]},
        ),
        made("truncation", {"F1": False}, kept, task="other"),  # nothing to compare with
    ]
    rows = report.outcome_rows(records)
    assert report.failure_counts(rows) == {"failures": 2, "scored": 3, "none_failed": 2, "none_missing": 1}
    found = report.genuine_detection(rows)
    assert found["detectors"]["level1"] == {"tp": 1, "fp": 1, "fn": 1}
    assert found["detectors"]["level2"] == {"tp": 0, "fp": 0, "fn": 2}
    assert found["detectors"]["level3"] == {"tp": 2, "fp": 0, "fn": 0}
    assert found["only_level3"] == 1
    loss = report.detector_counts(rows, lambda r: r["lost"])  # the secondary table
    assert loss["detectors"]["level1"] == {"tp": 3, "fp": 0, "fn": 0}


def test_a_failed_none_run_gives_no_reference():
    none = made("none", {"F1": True}, {"F1": True})
    none["error"] = "boom"
    rows = report.outcome_rows([none, made("summarization", {"F1": False}, {"F1": False})])
    assert report.failure_counts(rows) == {"failures": 0, "scored": 0, "none_failed": 0, "none_missing": 1}


def comparison(point, low, high, verify_chars, blind_chars, tasks=4):
    outcome = {"point": point, "low": low, "high": high, "tasks": tasks}
    return {"outcome": outcome, "chars_verify": verify_chars, "chars_blind": blind_chars}


@pytest.mark.parametrize("case, verdict", [
    (comparison(0.20, 0.01, 0.30, 100, 100), report.WINS),
    (comparison(0.20, 0.01, 0.30, 100, 100, tasks=3), report.NOTHING),  # too few tasks
    (comparison(-0.20, -0.30, -0.01, 10, 100), report.BLIND_WINS),
    (comparison(-0.20, -0.30, -0.01, 10, 100, tasks=3), report.NOTHING),
    (comparison(-0.04, -0.08, -0.01, 10, 100), report.BLIND_WINS),  # beats the tie rule
    (comparison(0.20, -0.01, 0.40, 50, 100), report.TIE),           # better, though unclear
    (comparison(-0.05, -0.10, 0.05, 70, 100), report.TIE),          # both limits, exactly
    (comparison(-0.05, -0.10, 0.05, 71, 100), report.NOTHING),      # not cheap enough
    (comparison(-0.06, -0.08, 0.05, 10, 100), report.NOTHING),      # point too low
    (comparison(0.00, -0.11, 0.10, 10, 100), report.NOTHING),       # worst case too low
    (comparison(0.00, -0.05, 0.05, 10, 100, tasks=3), report.NOTHING),
    (comparison(0.00, -0.05, 0.05, 0, 0), report.NOTHING),          # nothing injected by either
    (comparison(None, None, None, 0, 100, tasks=0), report.NOTHING),
])
def test_q1_rule(case, verdict):
    assert report.decide_q1(case)[0] == verdict


@pytest.mark.parametrize("distinct, tasks, tp, fp, wins", [
    (3, 2, 3, 3, True), (2, 2, 9, 0, False), (5, 1, 9, 0, False), (3, 2, 3, 4, False), (0, 0, 0, 0, False),
])
def test_q2_rule(distinct, tasks, tp, fp, wins):
    found = {
        "detectors": {"level3": {"tp": tp, "fp": fp, "fn": 0}}, "only_level3": 12,
        "only_level3_distinct": distinct, "only_level3_tasks": tasks, "only_level3_level2_missed": 0,
    }
    assert report.decide_q2(found)[0] is wins


def test_q2_counts_distinct_catches_not_pooled_ones():
    facts = {"F1": True, "F2": True}
    failed = {"F1": False, "F2": False}
    records = []
    for repeat in (0, 1):
        records.append(made("none", facts, facts, repeat=repeat))
        for arm in ("summarization", "truncation"):
            # level 2 flags F2 in only one of its four catches, which is enough to have caught it
            level2 = ["F2"] if (arm, repeat) == ("truncation", 1) else []
            flags = {"level1": [], "level2": level2, "level3": ["F1", "F2"]}
            records.append(made(arm, failed, facts, flags, repeat=repeat))
    found = report.genuine_detection(report.outcome_rows(records))
    assert found["only_level3"] == 8
    assert found["only_level3_distinct"] == 2 and found["only_level3_tasks"] == 1
    assert found["only_level3_level2_missed"] == 1


def test_noise_floor_compares_none_with_itself():
    facts = {"F1": True, "F2": True}
    one = [made("none", {"F1": True, "F2": False}, facts),
           made("summarization", {"F1": False, "F2": False}, facts)]
    assert report.noise_floor(one) == (0, 0)
    def complete(records):  # what a saved record has besides its verdicts
        for record in records:
            usage = dict.fromkeys(("calls", "input_tokens", "output_tokens"), 0)
            record.update(meta={}, compaction_usage=usage)
        return records

    assert "needs at least 2 repeats" in report.summarize(complete(one))
    # F1 passes, passes, fails over three repeats: 2 of the 4 pairs that start with a pass.
    # F2 always fails, so it starts no pair.
    records = [
        made("none", {"F1": passed, "F2": False}, facts, repeat=n) for n, passed in enumerate([True, True, False])
    ]
    assert report.noise_floor(records) == (2, 4)
    records.append(made("summarization", {"F1": False, "F2": False}, facts))
    summary = report.summarize(complete(records))
    assert "Noise floor: 50% (2/4)" in summary
    assert "| 100% (1/1) | +50 pts |" in summary  # the failure rate less the floor


def test_bootstrap_resamples_whole_tasks():
    assert report.bootstrap({"a": (5, 10)})["low"] is None  # one task has no spread
    found = report.bootstrap({"a": (10, 10), "b": (0, 10)})
    assert (found["low"], found["point"], found["high"]) == (0.0, 0.5, 1.0)
    assert report.bootstrap({"a": (1, 3), "b": (2, 3), "c": (0, 3)}, seed=7) == report.bootstrap(
        {"a": (1, 3), "b": (2, 3), "c": (0, 3)}, seed=7
    )


def test_comparison_pairs_only_what_both_arms_and_none_have():
    facts = {"F1": True, "F2": True}
    records = []
    for task, blind_passes in (("a", False), ("b", True)):
        records += [
            made("none", {"F1": True, "F2": False}, facts, task=task),
            made("verify_repair", {"F1": True, "F2": True}, facts, task=task),
            made("steer_reinject", {"F1": blind_passes, "F2": False}, facts, task=task),
        ]
    found = report.compare(records, "verify_repair", "steer_reinject")
    assert found["pairs"] == 2 and found["outcome"]["point"] == 0.5
    assert report.compare(records, "verify_repair", "steer_reinject", {"b"})["outcome"]["point"] == 0


def bench(out, *extra):
    return run.main(["--tasks", "payment-retries", "--out", str(out), *extra])


def records_of(out):
    return report.latest(report.load_records(out / "raw.jsonl"))


def test_resume_redoes_only_what_is_missing_or_failed(tmp_path, monkeypatch):
    monkeypatch.setitem(run.BACKENDS, "api", Fake)
    out = tmp_path / "out"
    assert bench(out, "--repeats", "2", "--workers", "4") == 0
    first = records_of(out)
    assert len(first) == 2 * (1 + len(harness.ARMS))
    for model in ("claude-haiku-5-5", "claude-sonnet-5-6"):
        assert any(m == model for m, _, _ in Fake.seen)

    Fake.seen = []
    assert bench(out, "--repeats", "2", "--resume") == 0
    assert Fake.seen == []  # everything was complete

    raw = out / "raw.jsonl"
    lines = raw.read_text(encoding="utf-8").split("\n")[:-1]
    gone = json.loads(lines[-1])
    raw.write_text("\n".join(lines[:-1] + [lines[-1][:40]]), encoding="utf-8")  # a killed run
    assert bench(out, "--repeats", "2", "--resume") == 0
    again = records_of(out)
    assert set(again) == set(first)
    used = gone["agent_usage"]["calls"] + gone["compaction_usage"]["calls"]
    assert used <= len(Fake.seen) < used + 20  # only that one record was run again

    with pytest.raises(SystemExit):
        bench(out, "--resume", "--keep-last", "2")
    with pytest.raises(SystemExit):
        bench(out)  # would mix two runs


def test_failures_are_retried_and_report_only_rebuilds(tmp_path, monkeypatch):
    class Flaky(Fake):
        failures = 2  # one call and its retry

        def complete(self, system, prompt, **kwargs):
            if Flaky.failures and system.startswith("You compact"):
                Flaky.failures -= 1
                raise LLMError("overloaded")
            return super().complete(system, prompt, **kwargs)

    monkeypatch.setitem(run.BACKENDS, "api", Flaky)
    out = tmp_path / "out"
    arms = ("--arms", "none", "summarization", "verify_only")
    assert bench(out, *arms) == 1
    assert records_of(out)["run", "payment-retries", 0, "summarization"]["error"] == "overloaded"
    assert bench(out, *arms, "--resume") == 0
    assert not any(r["error"] for r in records_of(out).values())

    summary = (out / "summary.md").read_text(encoding="utf-8")
    (out / "summary.md").unlink()
    Fake.seen = []
    assert run.main(["--report-only", str(out)]) == 0
    assert (out / "summary.md").read_text(encoding="utf-8") == summary and Fake.seen == []


def test_review_sample_and_agreement(tmp_path, capsys):
    assert report.kappa([(True, True), (False, False)]) == (1.0, 1.0)
    observed, value = report.kappa([(True, True), (True, False), (False, False), (False, False)])
    assert observed == 0.75 and value == pytest.approx(0.5)
    assert report.kappa([(True, True)]) == (1.0, None)

    text = 'line one\nline "two", with commas' + "x" * 200_000
    records = []
    for arm in ("none", "summarization"):
        record = made(arm, {f"F{i}": bool(i % 2) for i in range(50)}, {f"F{i}": False for i in range(50)})
        record["cycles"][0].update(
            context=text, action="did it", action_prompt="go",
            rubrics={f"F{i}": "r" for i in range(50)}, facts={f"F{i}": "f" for i in range(50)},
        )
        records.append(record)
    sample = report.sample_verdicts(records, seed=1)
    assert sample == report.sample_verdicts(records, seed=1) and len(sample) == 60
    assert sum(r["type"] == "outcome" for r in sample) == 30
    assert all(r["arm"] != "none" for r in sample if r["type"] == "context")

    assert report.write_review(records, tmp_path)
    path = tmp_path / "review.csv"
    with path.open(encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.DictReader(handle))
    assert len(rows) == 60 and not any(r["human_verdict"] for r in rows)
    assert "judge" not in rows[0] and "arm" not in rows[0]  # the checker is blind
    key = json.loads((tmp_path / "review_key.json").read_text())
    for row in rows[:40]:
        row["human_verdict"] = "Yes" if key[row["row"]]["judge"] else "no"
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)

    assert not report.write_review(records, tmp_path)  # hand work is never overwritten
    assert run.main(["--agreement", str(path)]) == 0
    printed = capsys.readouterr().out
    assert "40 rows checked, 20 left blank" in printed and "all: agreement 100% on 40" in printed


def test_dry_run_bound_holds_and_is_split_by_model(tmp_path, monkeypatch, capsys):
    monkeypatch.setitem(run.BACKENDS, "api", Fake)
    assert run.main(["--tasks", "payment-retries", "--dry-run"]) == 0
    printed = capsys.readouterr().out
    assert Fake.seen == []
    bounds = {m: int(n) for m, n in re.findall(r"^  (claude-[\w-]+): up to (\d+) calls", printed, re.M)}
    assert bench(tmp_path / "out") == 0
    for model, bound in bounds.items():
        assert 0 < sum(m == model for m, _, _ in Fake.seen) <= bound
    assert len(bounds) == 2


def assert_stopped_cleanly(out):
    records = report.load_records(out / "raw.jsonl")
    assert records[-1]["kind"] == "stop"
    assert not any(r.get("error") for r in records)  # nothing is written for interrupted work
    assert "**Incomplete run**" in (out / "summary.md").read_text(encoding="utf-8")
    return records


@pytest.mark.parametrize("workers", ["1", "4"])
def test_max_calls_is_a_hard_cap_and_resume_counts_it(tmp_path, monkeypatch, capsys, workers):
    monkeypatch.setitem(run.BACKENDS, "api", Fake)
    out = tmp_path / "out"
    flags = ("--repeats", "2", "--workers", workers)
    assert bench(out, *flags, "--max-calls", "60") == 3
    assert len(Fake.seen) == 60
    records = assert_stopped_cleanly(out)
    assert sum(r["attempts"] for r in records) == 60
    assert "--resume" in capsys.readouterr().out

    assert bench(out, *flags, "--max-calls", "60", "--resume") == 3
    assert len(Fake.seen) == 60  # the recorded calls already use up the cap

    assert bench(out, *flags, "--max-calls", "100000", "--resume") == 0
    records = report.load_records(out / "raw.jsonl")
    assert sum(r["attempts"] for r in records) == len(Fake.seen)
    assert len(records_of(out)) == 2 * (1 + len(harness.ARMS))
    assert "Incomplete run" not in (out / "summary.md").read_text(encoding="utf-8")


def failing(error, when):
    """A backend that fails the attempts for which ``when(number)`` is true."""

    class Failing(Fake):
        count = 0

        def complete(self, system, prompt, **kwargs):
            Failing.count += 1
            if when(Failing.count):
                raise LLMError(error)
            return super().complete(system, prompt, **kwargs)

    return Failing


@pytest.mark.parametrize("error", [
    "RateLimitError: Error code: 429", "claude CLI call failed: Claude AI usage limit reached",
    "claude CLI call failed: You've hit your limit, resets 5pm",
])
def test_a_usage_limit_stops_at_once(tmp_path, monkeypatch, error):
    backend = failing(error, lambda n: n >= 30)
    monkeypatch.setitem(run.BACKENDS, "api", backend)
    assert bench(tmp_path / "out") == 4
    assert backend.count == 30  # no retry and no further arm
    records = assert_stopped_cleanly(tmp_path / "out")
    assert sum(r["attempts"] for r in records) == 30


def test_four_failures_in_a_row_stop_and_resume_redoes_the_arm(tmp_path, monkeypatch):
    out = tmp_path / "out"
    backend = failing("overloaded", lambda n: n >= 40)
    monkeypatch.setitem(run.BACKENDS, "api", backend)
    assert bench(out, "--arms", "none", "verify_only", "verify_repair") == 4
    assert backend.count <= 39 + 4
    records = report.load_records(out / "raw.jsonl")
    assert records[-1]["kind"] == "stop" and sum(r["attempts"] for r in records) == backend.count
    monkeypatch.setitem(run.BACKENDS, "api", Fake)
    assert bench(out, "--arms", "none", "verify_only", "verify_repair", "--resume") == 0
    assert len(records_of(out)) == 4


def test_an_isolated_failure_is_retried_once_and_counted(tmp_path, monkeypatch):
    backend = failing("overloaded", lambda n: n % 10 == 0)
    monkeypatch.setitem(run.BACKENDS, "api", backend)
    assert bench(tmp_path / "out") == 0
    records = report.load_records(tmp_path / "out" / "raw.jsonl")
    assert sum(r["attempts"] for r in records) == backend.count
    assert not any(r["error"] for r in records)


def test_the_judge_does_not_retry_a_call_that_already_had_its_retry():
    backend = failing("overloaded", lambda n: True)()
    meter = run.Meter()
    with pytest.raises(LLMError):
        Judge(run.Metered(backend, meter)).in_context(loader.load_all(["csv-export"])[0].facts[:2], "c")
    assert meter.attempts == 2


def test_the_verifier_cannot_swallow_a_stop():
    task = small_task()
    ledger = harness.extract_ledger(task, Fake, Fake)
    meter = run.Meter(max_calls=0)
    with pytest.raises(run.Stop):
        harness.run_arm(task, "verify_only", lambda: run.Metered(Fake(), meter), Fake, ledger=ledger)


def test_benchmark_backends_wait_longer(monkeypatch):
    monkeypatch.setitem(run.BACKENDS, "cli", lambda model: ClaudeCLI(model, executable=sys.executable))
    monkeypatch.setitem(run.BACKENDS, "api", lambda model: AnthropicLLM(model, client=object()))
    assert run.backend_for("cli", "m").timeout == run.backend_for("api", "m").timeout == 300


def test_summary_says_when_the_judge_is_the_agent_model_and_records_the_code(tmp_path, monkeypatch):
    monkeypatch.setitem(run.BACKENDS, "api", Fake)
    for name, extra, same in (("own", [], False), ("same", ["--judge-model", "claude-haiku-5-5"], True)):
        assert bench(tmp_path / name, "--arms", "none", *extra) == 0
        summary = (tmp_path / name / "summary.md").read_text(encoding="utf-8")
        assert ("judge is the same model as the agent" in summary) is same
        meta = report.load_records(tmp_path / name / "raw.jsonl")[0]["meta"]
        assert meta["git_commit"] and "git_dirty" in meta and "claude_version" not in meta
        assert "git commit:" in summary
    assert run.provenance(sys.executable)["claude_version"].startswith("Python")


def test_runs_pair_only_when_they_saw_the_same_ledger():
    facts = {"F1": True}
    records = []
    for task, blind_ledger in (("a", "x"), ("b", "other")):
        records.append(made("none", facts, facts, task=task))
        for arm, ledger in (("verify_repair", "x"), ("steer_reinject", blind_ledger)):
            records.append(dict(made(arm, facts, facts, task=task), ledger_id=ledger))
    found = report.compare(records, "verify_repair", "steer_reinject")
    assert found["ledger_mismatch"] == 1
    assert found["pairs"] == 1 and found["outcome"]["tasks"] == 1 and found["retention"]["tasks"] == 1


def test_resume_refuses_changed_code(tmp_path, monkeypatch):
    monkeypatch.setitem(run.BACKENDS, "api", Fake)
    assert len(run.source_hash()) == 12
    assert bench(tmp_path / "out", "--arms", "none") == 0
    monkeypatch.setattr(run, "source_hash", lambda: "changed")
    with pytest.raises(SystemExit):
        bench(tmp_path / "out", "--arms", "none", "--resume")


@pytest.mark.parametrize("where, code", [("main", 130), ("worker", 1)])
def test_an_interrupt_or_error_starts_no_queued_work(tmp_path, monkeypatch, where, code):
    """Two groups on one worker: the second is queued and must never make a call."""
    out = tmp_path / "out"
    started = threading.Event()

    class Slow(Fake):
        def complete(self, system, prompt, **kwargs):
            started.set()
            time.sleep(0.05)  # leaves the main thread time to react mid-run
            return super().complete(system, prompt, **kwargs)

    monkeypatch.setitem(run.BACKENDS, "api", Slow)
    if where == "main":
        real = run.wait

        def interrupted(*args, **kwargs):
            if started.is_set():
                raise KeyboardInterrupt
            return real(*args, **kwargs)

        monkeypatch.setattr(run, "wait", interrupted)
    else:
        def broken(*args, **kwargs):
            raise OSError("disk full")

        monkeypatch.setattr(harness, "score_ledger", broken)
    assert bench(out, "--repeats", "2", "--arms", "none", "verify_only") == code
    records = assert_stopped_cleanly(out)
    assert all(r.get("repeat", 0) == 0 for r in records[:-1])
    calls = len(Fake.seen)
    assert records[-1]["attempts"] + sum(r["attempts"] for r in records[:-1]) == calls
    assert calls < 40  # one whole group takes more


def test_bad_replies_are_retried_but_are_no_sign_of_a_limit():
    class Unusable(Fake):
        def complete(self, *args, **kwargs):
            self.usage.calls += 1
            raise BadReply("model stopped with max_tokens: rate limit")  # the text is not judged either

    meter = run.Meter()
    for number in range(1, 6):
        with pytest.raises(BadReply) as caught:
            run.Metered(Unusable(), meter).complete("s", "p")
        assert caught.value.retried and meter.attempts == 2 * number
    assert meter.code == 0 and meter.failures == 0


def test_a_skipped_chunk_is_an_error_not_a_thinner_ledger():
    class Choking(Fake):
        bad = 3  # enough for the guard to give the first turns up, during observe()

        def complete(self, system, prompt, **kwargs):
            if Choking.bad and "ledger of load-bearing" in system:
                Choking.bad -= 1
                return "no json here"
            return super().complete(system, prompt, **kwargs)

    record = harness.extract_ledger(small_task(), Choking, Fake)
    assert "skipped 1 piece" in record["error"] and "quality" not in record


def test_the_published_results_rebuild_the_published_summary():
    published = loader.TASK_DIR.parent / "results" / "published"
    records = report.load_records(published / "raw.jsonl")  # stored as raw.jsonl.gz
    runs = [r for r in records if r["kind"] == "run"]
    assert len(runs) == 6 * 11 * 3 and not any(r["error"] for r in runs)
    found = report.compare(records, "verify_repair", "steer_reinject")
    summary = (published / "summary.md").read_text(encoding="utf-8")
    assert f"{found['passed_verify']}/{found['pairs']}" in summary
