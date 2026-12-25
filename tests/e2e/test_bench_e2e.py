"""Run bench/run.py as a user would, against the mock API.

This proves the harness runs and its arithmetic holds. The numbers come from a
scripted mock and say nothing about any model.
"""

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from mock_api import MockAPI, Reply

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from bench import report  # noqa: E402

pytest.importorskip("anthropic")

ROOT = Path(__file__).resolve().parents[2]
TASK = json.loads((ROOT / "bench" / "tasks" / "payment-retries.json").read_text())


def section(text, tag):
    match = re.search(f"<{tag}>\n(.*)\n</{tag}>", text, re.S)
    return match.group(1) if match else ""


def rows(prompt):
    return re.findall(r"^([LF]\d+): (.*)$", section(prompt, "items"), re.M)


def stated(text, context):
    """A perfect judge for this script: the fact, or the turn that established it, is there."""
    turns = [TASK["turns"][f["turn"] - 1] for f in TASK["facts"] if f["text"] == text]
    return text in context or any(t["assistant"] in context for t in turns)


def extract(prompt):
    """An ideal extractor: records each hand fact on the turn that introduces it."""
    transcript, ledger = section(prompt, "transcript"), section(prompt, "ledger")
    ops = []
    for number, turn in enumerate(TASK["turns"], 1):
        if f"assistant: {turn['assistant']}" not in transcript:
            continue
        for fact in TASK["facts"]:
            if fact["turn"] == number:
                ops.append({"op": "add", "category": fact["category"], "text": fact["text"]})
            if fact.get("until") == number:
                old = re.search(rf"^(L\d+) \[\w+\] {re.escape(fact['text'])}$", ledger, re.M)
                ops.append({"op": "retire", "id": old.group(1)})
    return {"ops": ops}


def respond(body):
    system, prompt = body["system"], body["messages"][0]["content"]
    if "ledger of load-bearing" in system:
        return Reply(json.dumps(extract(prompt)))
    if "survived a context compaction" in system or "grade an agent's answer" in system:
        text = section(prompt, "context") or section(prompt, "answer")
        return Reply(json.dumps({"results": [{"id": i, "present": stated(t, text)} for i, t in rows(prompt)]}))
    if "audit what an AI agent did" in system:
        ids = re.findall(r"^(F\d+) \[", section(prompt, "items"), re.M)
        return Reply(json.dumps({"results": [{"id": i, "violated": i == "F1", "evidence": ""} for i in ids]}))
    if "structured state" in system:
        empty = {k: [] for k in ("goal", "constraints", "decisions", "open_tasks", "facts", "preferences")}
        return Reply(json.dumps(empty))
    if "continuing a task" in system:
        return Reply(section(prompt, "conversation"))  # "answers" with whatever it still knows
    return Reply("Nothing of note happened.")  # summaries and checkpoints lose everything


def test_benchmark_runs_end_to_end(tmp_path):
    out = tmp_path / "out"
    with MockAPI(respond) as mock:
        env = dict(os.environ, ANTHROPIC_BASE_URL=mock.url, ANTHROPIC_API_KEY="test-key",
                   NO_PROXY="127.0.0.1,localhost", no_proxy="127.0.0.1,localhost")
        env.pop("ANTHROPIC_AUTH_TOKEN", None)
        done = subprocess.run(
            [sys.executable, str(ROOT / "bench" / "run.py"), "--backend", "api",
             "--tasks", "payment-retries", "--out", str(out)],
            capture_output=True, text=True, env=env, timeout=120,
        )
        calls = len(mock.requests)
    assert done.returncode == 0, done.stdout + done.stderr

    records = {r["arm"]: r for r in map(json.loads, (out / "raw.jsonl").read_text().splitlines())}
    assert len(records) == 7 and not any(r["error"] for r in records.values())
    estimate = int(re.search(r"estimated total: up to (\d+)", done.stdout).group(1))
    assert 0 < calls <= estimate

    assert all(all(c["present"].values()) for c in records["none"]["cycles"])
    assert records["none"]["success"] and not records["truncation"]["success"]

    repaired = records["verify_repair"]
    assert len(repaired["cycles"]) == 3 and repaired["success"]
    for cycle, baseline in zip(repaired["cycles"], records["summarization"]["cycles"]):
        assert not all(cycle["present_before_repair"].values())  # facts had really been lost
        assert sum(cycle["present"].values()) > sum(baseline["present"].values())
    # Not 100%: the lexical check can accept a near match that this strict mock judge rejects.
    counts = report.repair_counts([repaired])
    assert counts["recovered"] >= 0.9 * counts["lost"] > 0
    assert all(repaired["extractor_recall"].values())
    assert repaired["compaction_usage"]["calls"] > records["summarization"]["compaction_usage"]["calls"]

    summary = (out / "summary.md").read_text()
    assert "custom base URL" in summary
    assert re.search(r"recovery rate[^|]*\| \d+%", summary)
    assert re.search(r"false repair rate[^|]*\| 0%", summary)
    assert "Detecting lost facts" in summary
