import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from bench import harness, loader, report  # noqa: E402
from bench.judge import Judge  # noqa: E402
from compaction_guard.llm import LLM, LLMError  # noqa: E402


def test_tasks_load_and_are_well_formed():
    tasks = loader.load_all()
    assert len(tasks) >= 4
    for task in tasks:
        assert len(task.compact_after) >= 3 and task.compact_after[-1] <= len(task.turns)
        messages = [m for turn in task.turns for m in turn]
        for before, message in zip(messages, messages[1:]):
            if isinstance(message["content"], list) and message["content"][0]["type"] == "tool_result":
                assert before["content"][0]["id"] == message["content"][0]["tool_use_id"]
    assert loader.load_all() == tasks  # noise is deterministic


def test_superseded_facts_stop_counting():
    task = loader.load_all(["payment-retries"])[0]
    assert "F4" in {f.id for f in task.facts_at(12)}
    at_end = {f.id for f in task.facts_at(18)}
    assert "F4" not in at_end and "F8" in at_end
    with pytest.raises(ValueError):
        loader.load_all(["nope"])


class Scripted(LLM):
    def __init__(self, reply):
        super().__init__()
        self.reply = reply

    def complete(self, system, prompt, **kwargs):
        self.usage.calls += 1
        return self.reply


def test_judge_never_guesses_a_missing_verdict():
    facts = loader.load_all(["csv-export"])[0].facts[:2]
    llm = Scripted('{"results": [{"id": "F1", "present": true}]}')
    with pytest.raises(LLMError):
        Judge(llm).in_context(facts, "context")
    assert llm.usage.calls == 2


def test_failed_model_call_is_recorded_not_scored():
    task = loader.load_all(["csv-export"])[0]

    class Down(LLM):
        def complete(self, *args, **kwargs):
            raise LLMError("down")

    record = harness.run_arm(task, "summarization", Down, Judge(Down()))
    assert record["error"] == "down"
    summary = report.summarize([record], {"model": "m"})
    assert "0 scored, 1 failed" in summary and "Failed runs" in summary


def test_repair_and_detection_counts():
    record = {
        "error": None,
        "cycles": [
            {
                "present": {"F1": True, "F2": False, "F3": True},
                "present_before_repair": {"F1": False, "F2": False, "F3": True},
                "injected": ["L1", "L2"],
                "needless": ["L2"],
                "budget_dropped": 1,
                "detection": {
                    "facts": {
                        "F1": {"lost": True, "level1": False, "level3": True},
                        "F2": {"lost": True, "level1": True, "level3": False},
                        "F3": {"lost": False, "level1": True, "level3": False},
                    }
                },
            }
        ],
    }
    assert report.repair_counts([record]) == {"lost": 2, "recovered": 1, "injected": 2, "needless": 1, "dropped": 1}
    found = report.detection_counts([record])
    assert found["detectors"]["level1"] == {"tp": 1, "fp": 1, "fn": 1}
    assert found["detectors"]["level3"] == {"tp": 1, "fp": 0, "fn": 1}
    assert found["detectors"]["level1 or level3"] == {"tp": 2, "fp": 1, "fn": 0}
    assert found["caught_only_by_level3"] == 1


def test_only_the_new_repair_block_is_removed():
    block = {"type": "text", "text": "REPAIR"}
    messages = [
        {"role": "user", "content": [{"type": "text", "text": "summary"}, block]},
        {"role": "assistant", "content": "ok"},
        {"role": "user", "content": [{"type": "text", "text": "go on"}, block]},
    ]
    before = harness._without_new_repair(messages, "REPAIR")
    assert before[0] == messages[0] and before[2]["content"] == [{"type": "text", "text": "go on"}]
    assert len(messages[2]["content"]) == 2
