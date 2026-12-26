"""The SDK adapter end to end: the real Anthropic SDK over HTTP against MockAPI."""

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

anthropic = pytest.importorskip("anthropic")

from compaction_repair.behavior import BehaviorChecker  # noqa: E402
from compaction_repair.guard import CompactionGuard  # noqa: E402
from compaction_repair.llm import AnthropicLLM  # noqa: E402
from compaction_repair.repairer import REPAIR_HEADER  # noqa: E402
from compaction_repair.strategies import Summarize  # noqa: E402
from mock_api import MockAPI, Reply  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]

FACTS = {
    "Redis": ("constraint", "Do not use Redis for the job queue."),
    "8443": ("fact", "The API listens on port 8443."),
    "Postgres": ("decision", "The job queue is stored in Postgres."),
}


def rows(prompt):
    return re.findall(r"^(L\d+)[^:\n]*: (.*)$", prompt, re.M)


def model(body):
    """Stands in for every model the run talks to, told apart by system prompt."""
    system = body.get("system") or ""
    prompt = body["messages"][0]["content"]
    if "maintain a ledger" in system:
        transcript = prompt.split("<transcript>")[1]
        ops = [
            {"op": "add", "category": category, "text": text}
            for key, (category, text) in FACTS.items()
            if key in transcript
        ]
        return Reply(json.dumps({"ops": ops}))
    if "compact an AI agent's conversation" in system:
        return Reply("The user is adding a job queue. It is stored in Postgres: the job queue is in Postgres.")
    if "survived a context compaction" in system:
        context, listed = prompt.split("<items>")
        verdicts = [{"id": i, "present": any(k in text and k in context for k in FACTS)} for i, text in rows(listed)]
        return Reply(json.dumps({"results": verdicts}))
    if "write one short question" in system:
        return Reply(json.dumps({"questions": [{"id": i, "question": f"What about {i}?"} for i, _ in rows(prompt)]}))
    if "using only the context" in system:
        context = prompt.split("<questions>")[0]
        ids = re.findall(r"^(L\d+):", prompt.split("<questions>")[1], re.M)
        known = [key for key in FACTS if key in context]
        answer = lambda i: list(FACTS)[int(i[1:]) - 1]  # noqa: E731
        return Reply(json.dumps({"answers": [{"id": i, "answer": "yes" if answer(i) in known else "unknown"} for i in ids]}))
    if "correct=true" in system:
        graded = re.findall(r"^(L\d+): expected: .* \| answer: (\S+)$", prompt, re.M)
        return Reply(json.dumps({"grades": [{"id": i, "correct": a == "yes"} for i, a in graded]}))
    if "audit what an AI agent did" in system:
        first = rows(prompt)[0][0]
        return Reply(json.dumps({"results": [{"id": first, "violated": "redis" in prompt.lower(), "evidence": "redis"}]}))
    return Reply("understood")


def assert_valid(messages):
    assert messages[0]["role"] == "user"
    called = set()
    for message in messages:
        for block in message["content"] if isinstance(message["content"], list) else []:
            if block["type"] == "tool_use":
                called.add(block["id"])
            if block["type"] == "tool_result":
                assert block["tool_use_id"] in called


def test_two_compaction_cycles(monkeypatch, tmp_path):
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    with MockAPI(model) as mock:
        client = anthropic.Anthropic(base_url=mock.url, api_key="test-key", max_retries=0)
        guard = CompactionGuard(
            llm=AnthropicLLM(client=client), strategy=Summarize(keep_last=2), ledger_path=tmp_path / "l.json"
        )
        messages = []

        def turn(text):
            messages.append({"role": "user", "content": text})
            response = client.messages.create(model="claude-opus-5-6", max_tokens=100, messages=messages)
            messages.append({"role": "assistant", "content": response.content})  # SDK objects
            guard.observe(messages[-2:])

        turn("Add a job queue. Do not use Redis.")
        turn("The API is on port 8443.")
        messages += [
            {"role": "user", "content": "Check the schema."},
            {"role": "assistant", "content": [{"type": "tool_use", "id": "t1", "name": "read", "input": {}}]},
            {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t1", "content": "create table jobs"}]},
            {"role": "assistant", "content": "Postgres it is."},
        ]
        guard.observe(messages[-4:])
        assert sorted(i.text for i in guard.ledger.active()) == sorted(t for _, t in FACTS.values())

        for cycle in (1, 2):
            result = guard.compact(messages)
            messages = result.messages
            assert_valid(messages)
            missing = {r.item.text for r in result.missing}
            if cycle == 1:
                # the summary kept Postgres and lost the rest
                assert missing == {FACTS["Redis"][1], FACTS["8443"][1]}
                assert result.repair.text.startswith(REPAIR_HEADER)
                assert {i.text for i in result.repair.included} == missing
            turn(f"Continue, cycle {cycle}.")
            sent = json.dumps(mock.requests[-2 if "maintain a ledger" in mock.requests[-1]["system"] else -1])
            assert "port 8443" in sent and "Do not use Redis" in sent  # the agent really receives them

            probe = guard.probe(messages)
            assert len(probe) == 3 and all(r.present for r in probe), [(r.item.text, r.detail) for r in probe]
            for _ in range(2):
                turn("More work.")

        # the retired item is not repaired again
        redis = next(i for i in guard.ledger.active() if "Redis" in i.text)
        behavior = BehaviorChecker(guard.llm).check([redis], "assistant: I added a Redis queue.")
        assert behavior[0].present is False
        guard.ledger.retire(redis.id)
        result = guard.compact(messages)
        assert redis.id not in {r.item.id for r in result.checked}
        assert "Do not use Redis" not in result.repair.text
        assert_valid(result.messages)
        assert guard.llm.usage.calls > 0 and guard.last_error is None


def test_extraction_survives_an_api_outage():
    with MockAPI(model) as mock:
        dead = anthropic.Anthropic(base_url="http://127.0.0.1:9", api_key="test-key", max_retries=0)
        guard = CompactionGuard(llm=AnthropicLLM(client=dead))
        guard.observe({"role": "user", "content": "Use port 8443."})
        assert guard.ledger.active() == [] and "Connection" in str(guard.last_error)
        result = guard.compact([{"role": "user", "content": "hi"}])
        assert result.ledger_behind and "Connection" in str(result.error)
        assert guard.skipped_chunks == 0
        guard.llm.client = anthropic.Anthropic(base_url=mock.url, api_key="test-key", max_retries=0)
        assert guard.flush()["added"] == 1


def test_an_unusable_reply_does_not_block_recording_forever(monkeypatch):
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")

    def choke(body):
        return Reply("sorry, no") if "POISON" in body["messages"][0]["content"] else model(body)

    with MockAPI(choke) as mock:
        client = anthropic.Anthropic(base_url=mock.url, api_key="test-key", max_retries=0)
        guard = CompactionGuard(llm=AnthropicLLM(client=client))
        guard.observe({"role": "user", "content": "POISON"})
        guard.observe({"role": "user", "content": "Use port 8443."})
        guard.flush()
        assert guard.skipped_chunks == 1
        assert [i.text for i in guard.ledger.active()] == [FACTS["8443"][1]]


def test_example_runs():
    with MockAPI(model) as mock:
        env = dict(
            os.environ,
            ANTHROPIC_BASE_URL=mock.url,
            ANTHROPIC_API_KEY="test-key",
            NO_PROXY="127.0.0.1,localhost",
            PYTHONPATH=str(ROOT / "src"),
        )
        env.pop("ANTHROPIC_AUTH_TOKEN", None)
        done = subprocess.run(
            [sys.executable, str(ROOT / "examples" / "agent_loop.py")],
            capture_output=True, text=True, env=env, timeout=60,
        )
    assert done.returncode == 0, done.stderr
    assert "-- compacted:" in done.stdout and "port 8443" in done.stdout
    assert "warning" not in done.stdout
