import json
import re

import pytest

from compaction_guard.behavior import BehaviorChecker
from compaction_guard.guard import CompactionGuard
from compaction_guard.ledger import Ledger
from compaction_guard.llm import LLM, LLMError
from compaction_guard.repairer import REPAIR_HEADER
from compaction_guard.strategies import MaskObservations, StructuredState, Summarize, Truncate, normalize


class FakeLLM(LLM):
    """Answers by role: extraction, summary, state, judge."""

    def __init__(self):
        super().__init__()
        self.fail = False
        self.systems, self.prompts = [], []

    def complete(self, system, prompt, *, schema=None, max_tokens=4000):
        if self.fail:
            raise LLMError("down")
        self.systems.append(system)
        self.prompts.append(prompt)
        if "maintain a ledger" in system:
            transcript = prompt.split("<transcript>")[1]
            found = re.findall(r"RULE: ([^\n\"]+)", transcript)
            return json.dumps({"ops": [{"op": "add", "category": "constraint", "text": t} for t in found]})
        if "survived a context compaction" in system:
            return json.dumps({"results": []})
        if "structured state" in system:
            state = dict.fromkeys(("constraints", "decisions", "open_tasks", "facts", "preferences"), [])
            return json.dumps(dict(state, goal=["ship it"]))
        return "a vague summary"


def history():
    return [
        {"role": "user", "content": "RULE: Never deploy on Friday."},
        {
            "role": "assistant",
            "content": [
                {"type": "thinking", "thinking": "hm", "signature": "s"},
                {"type": "tool_use", "id": "t1", "name": "read", "input": {"path": "a"}},
            ],
        },
        {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t1", "content": "A" * 50}]},
        {"role": "assistant", "content": "done"},
        {"role": "user", "content": "next"},
        {"role": "assistant", "content": "ok"},
    ]


def assert_valid(messages):
    assert messages[0]["role"] == "user"
    called = set()
    for message in messages:
        if isinstance(message["content"], list):
            for block in message["content"]:
                assert block["type"] not in ("thinking", "redacted_thinking")
                if block["type"] == "tool_use":
                    called.add(block["id"])
                if block["type"] == "tool_result":
                    assert block["tool_use_id"] in called


@pytest.mark.parametrize("strategy", [Truncate, MaskObservations, Summarize, StructuredState])
@pytest.mark.parametrize("keep_last", range(0, 8))
def test_strategies_stay_valid_and_do_not_mutate(strategy, keep_last):
    original = history()
    out = strategy(keep_last=keep_last)(original, FakeLLM())
    assert_valid(out)
    assert original == history()


def test_cut_keeps_tool_pair_together():
    out = Truncate(keep_last=4)(history(), FakeLLM())
    assert [m["role"] for m in out] == ["user", "assistant", "user", "assistant", "user", "assistant"]


def test_masking_blanks_only_old_results():
    out = MaskObservations(keep_last=2)(history(), FakeLLM())
    assert out[2]["content"][0]["content"] == "[observation masked]"
    out = MaskObservations(keep_last=4)(history(), FakeLLM())
    assert out[2]["content"][0]["content"] == "A" * 50


def test_compact_repairs_missing_item_and_passes_instructions():
    llm = FakeLLM()
    guard = CompactionGuard(llm=llm, strategy=Summarize(keep_last=2))
    messages = history()
    guard.observe(messages)
    result = guard.compact(messages)
    assert [r.item.text for r in result.missing] == ["Never deploy on Friday."]
    assert result.repair.text.startswith(REPAIR_HEADER)
    assert any("Never deploy on Friday." in s for s in llm.systems if "compact an AI agent" in s)
    assert_valid(result.messages)
    # the list ends with an assistant turn, so the repair joins the opening message
    assert result.messages[0]["content"][-1]["text"] == result.repair.text
    # a second cycle finds it still there
    again = guard.compact(result.messages + [{"role": "user", "content": "more"}])
    assert_valid(again.messages)


def test_repair_joins_a_final_user_message_and_is_not_re_extracted():
    llm = FakeLLM()
    guard = CompactionGuard(llm=llm, strategy=Truncate(keep_last=1), verify="presence")
    messages = history() + [{"role": "user", "content": "carry on"}]
    guard.observe(messages[:2])
    result = guard.compact(messages)
    assert result.messages[-1]["content"][0]["text"] == "carry on"
    assert result.messages[-1]["content"][1]["text"] == result.repair.text
    guard.observe(result.messages)
    assert "compaction-guard" not in llm.prompts[-1].split("<transcript>")[1]


def test_failed_extraction_is_retried_not_lost(tmp_path):
    llm = FakeLLM()
    llm.fail = True
    path = tmp_path / "ledger.json"
    guard = CompactionGuard(llm=llm, ledger_path=path, every_n=2)
    guard.observe({"role": "user", "content": "RULE: Keep the port at 8443."})
    guard.observe({"role": "user", "content": "hello"})
    assert guard.ledger.active() == [] and guard.last_error
    llm.fail = False
    assert guard.flush()["added"] == 1
    assert guard.last_error is None
    assert [i.text for i in Ledger.load(path).active()] == ["Keep the port at 8443."]


def test_normalize_drops_thinking_only_messages():
    assert normalize([{"role": "assistant", "content": [{"type": "thinking", "thinking": "x"}]}]) == []


def test_behavior_check_reports_violations_only():
    ledger = Ledger()
    first = ledger.add("constraint", "Do not use Redis.")
    second = ledger.add("fact", "The port is 8443.")

    class Judge(LLM):
        def complete(self, system, prompt, *, schema=None, max_tokens=4000):
            return json.dumps({"results": [{"id": first.id, "violated": True, "evidence": "added redis"}]})

    results = BehaviorChecker(Judge()).check([first, second], "assistant: added redis")
    assert [(r.present, r.method) for r in results] == [(False, "behavior"), (True, "behavior")]
    assert results[0].detail == "added redis"
