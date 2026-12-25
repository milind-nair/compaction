import json
import re

import pytest

from compaction_repair.behavior import BehaviorChecker
from compaction_repair.guard import CompactionGuard
from compaction_repair.ledger import Ledger
from compaction_repair.llm import LLM, BadReply, LLMError
from compaction_repair.repairer import REPAIR_HEADER
from compaction_repair.strategies import MaskObservations, StructuredState, Summarize, Truncate, normalize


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


@pytest.mark.parametrize("steer", [False, True])
def test_compact_repairs_missing_item_and_steers_only_when_asked(steer):
    llm = FakeLLM()
    guard = CompactionGuard(llm=llm, strategy=Summarize(keep_last=2), steer=steer)
    messages = history()
    guard.observe(messages)
    result = guard.compact(messages)
    assert [r.item.text for r in result.missing] == ["Never deploy on Friday."]
    assert result.repair.text.startswith(REPAIR_HEADER)
    assert any("Never deploy on Friday." in s for s in llm.systems if "compact an AI agent" in s) == steer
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


class Picky(FakeLLM):
    """Gives a bad reply for text holding POISON, and no answer for text holding OUTAGE."""

    outage = True

    def complete(self, system, prompt, **kwargs):
        if "maintain a ledger" in system:
            transcript = prompt.split("<transcript>")[1]
            self.prompts.append(transcript)
            if "POISON" in transcript:
                raise BadReply("refusal")
            if "OUTAGE" in transcript and self.outage:
                raise LLMError("rate limit")
        return super().complete(system, prompt, **kwargs)


def say(text):
    return {"role": "user", "content": text}


def test_partial_progress_is_saved_and_not_sent_again(tmp_path):
    llm = Picky()
    path = tmp_path / "l.json"
    guard = CompactionGuard(llm=llm, ledger_path=path, every_n=3)
    guard.extractor.max_chars = 40
    for text in ("RULE: one." + " " * 24, "RULE: two." + " " * 24, "OUTAGE RULE: three."):
        guard.observe(say(text))
    assert sorted(i.text for i in Ledger.load(path).active()) == ["one.", "two."]
    sent = len(llm.prompts)
    llm.outage = False
    assert guard.flush()["added"] == 1 and guard.last_error is None
    assert not any("RULE: one" in p or "RULE: two" in p for p in llm.prompts[sent:])


def test_a_chunk_is_dropped_after_three_bad_replies(tmp_path):
    guard = CompactionGuard(llm=Picky(), ledger_path=tmp_path / "l.json")
    guard.observe(say("POISON RULE: lost."))
    guard.observe(say("RULE: kept."))
    assert guard.ledger.active() == [] and guard.skipped_chunks == 0
    guard.observe(say("RULE: also kept."))  # the third bad reply
    assert sorted(i.text for i in guard.ledger.active()) == ["also kept.", "kept."]
    assert guard.skipped_chunks == 1 and guard.skipped_chars > 0 and guard.last_error is None


def test_transient_errors_never_drop_text():
    llm = Picky()
    guard = CompactionGuard(llm=llm)
    guard.observe(say("OUTAGE RULE: patient."))
    for _ in range(10):
        assert guard.flush() is None
    assert guard.skipped_chunks == 0
    llm.outage = False
    assert guard.flush()["added"] == 1


def test_bad_replies_must_be_in_a_row():
    llm = FakeLLM()
    guard = CompactionGuard(llm=llm)
    errors = [BadReply("a"), BadReply("b"), LLMError("network"), BadReply("c"), BadReply("d")]

    def complete(*args, **kwargs):
        raise errors.pop(0)

    llm.complete = complete
    guard.observe(say("RULE: x."))
    for _ in range(4):
        guard.flush()
    assert not errors and guard.skipped_chunks == 0


def test_compact_reports_that_the_ledger_is_behind():
    llm = Picky()
    guard = CompactionGuard(llm=llm, strategy=Truncate(keep_last=1), verify="presence")
    result = guard.compact(history())
    assert result.error is None and result.ledger_behind is False
    guard.observe(say("OUTAGE RULE: unseen."))
    result = guard.compact(history())
    assert result.ledger_behind and "rate limit" in str(result.error)
    guard.observe(say("RULE: seen."))  # joins the waiting text
    llm.outage = False
    result = guard.compact(history())
    assert result.error is None and result.ledger_behind is False
    assert sorted(i.text for i in guard.ledger.active()) == ["seen.", "unseen."]
