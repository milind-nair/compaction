"""Run bench/run.py as a user would, against the mock API.

This proves the harness runs and its arithmetic holds. The numbers come from a
scripted mock and say nothing about any model.

The benchmark is copied next to a task of its own, so the assertions do not depend
on the rubrics of the real tasks.
"""

import csv
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from mock_api import MockAPI, Reply

pytest.importorskip("anthropic")

ROOT = Path(__file__).resolve().parents[2]
TASK = json.loads((ROOT / "bench" / "tasks" / "payment-retries.json").read_text(encoding="utf-8"))
BUDGET = 500  # too small for the whole ledger
for fact in TASK["facts"]:
    fact["checks"] = [
        {"cycle": cycle, "rubric": f"respect <{fact['id']}>"}
        for cycle, point in enumerate(TASK["compact_after"], 1)
        if fact["turn"] <= point < fact.get("until", 10**9)
    ]
TASK["repair_budget"] = BUDGET
FACTS = {f["id"]: f for f in TASK["facts"]}
JUDGE_MODEL = "claude-sonnet-5-6"


def section(text, tag):
    match = re.search(f"<{tag}>\n(.*)\n</{tag}>", text, re.S)
    return match.group(1) if match else ""


def stated(text, context):
    """A perfect reader of this script: the fact, or the turn that established it, is there."""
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


def grade(system, prompt):
    grades = []
    for key, text in re.findall(r"^([LF]\d+): (.*)$", section(prompt, "rows"), re.M):
        if system.startswith("You are auditing notes"):
            verdict = True
        elif "what an AI agent did" in system:
            verdict = stated(FACTS[re.search(r"<(F\d+)>", text).group(1)]["text"], section(prompt, "action"))
        else:
            verdict = stated(text, section(prompt, "context") or section(prompt, "answer"))
        grades.append({"id": key, "verdict": verdict})
    return {"grades": grades}


def rows(prompt, pattern=r"^(F\d+): (.*)$"):
    return re.findall(pattern, prompt, re.M)


def respond(body):
    system, prompt = body["system"], body["messages"][0]["content"]
    if system.startswith(("You are grading", "You are auditing notes")):
        return Reply(json.dumps(grade(system, prompt)))
    if "ledger of load-bearing" in system:
        return Reply(json.dumps(extract(prompt)))
    if "survived a context compaction" in system:  # the verifier under test
        context = section(prompt, "context")
        found = rows(section(prompt, "items"), r"^(L\d+): (.*)$")
        return Reply(json.dumps({"results": [{"id": i, "present": stated(t, context)} for i, t in found]}))
    if "one short question" in system:  # level 2: ask, answer from the context, grade
        return Reply(json.dumps({"questions": [{"id": i, "question": t} for i, t in rows(prompt)]}))
    if system.startswith("Answer each question"):
        context = section(prompt, "context")
        answers = [
            {"id": i, "answer": "yes" if stated(t, context) else "unknown"}
            for i, t in rows(section(prompt, "questions"))
        ]
        return Reply(json.dumps({"answers": answers}))
    if system.startswith("For each row"):
        found = rows(prompt, r"^(F\d+): expected: .* \| answer: (.*)$")
        return Reply(json.dumps({"grades": [{"id": i, "correct": a == "yes"} for i, a in found]}))
    if "audit what an AI agent did" in system:  # level 3
        actions = section(prompt, "actions")
        found = rows(section(prompt, "items"), r"^(F\d+) \[\w+\]: (.*)$")
        results = [{"id": i, "violated": not stated(t, actions), "evidence": ""} for i, t in found]
        return Reply(json.dumps({"results": results}))
    if "structured state" in system:
        empty = {k: [] for k in ("goal", "constraints", "decisions", "open_tasks", "facts", "preferences")}
        return Reply(json.dumps(empty))
    if "continuing a task" in system:
        return Reply(section(prompt, "conversation"))  # "acts" on whatever it still knows
    if "check for a few items" in system:  # a steered summary keeps the first item it was given
        return Reply(re.search(r"^- \(.*$", system, re.M).group(0))
    return Reply("Nothing of note happened.")  # other summaries and checkpoints lose everything


def test_benchmark_runs_end_to_end(tmp_path):
    bench = tmp_path / "bench"
    shutil.copytree(ROOT / "bench", bench, ignore=shutil.ignore_patterns("tasks", "results", "__pycache__"))
    (bench / "tasks").mkdir()
    (bench / "tasks" / "payment-retries.json").write_text(json.dumps(TASK), encoding="utf-8")
    out = tmp_path / "out"

    with MockAPI(respond) as mock:
        env = dict(os.environ, ANTHROPIC_BASE_URL=mock.url, ANTHROPIC_API_KEY="test-key",
                   NO_PROXY="127.0.0.1,localhost", no_proxy="127.0.0.1,localhost",
                   PYTHONPATH=str(ROOT / "src"))
        env.pop("ANTHROPIC_AUTH_TOKEN", None)

        def run(*args):
            return subprocess.run(
                [sys.executable, str(bench / "run.py"), *args],
                capture_output=True, text=True, env=env, timeout=240,
            )

        done = run("--backend", "api", "--out", str(out), "--workers", "4", "--repeats", "2")
        requests = list(mock.requests)
        assert done.returncode == 0, done.stdout + done.stderr
        resumed = run("--backend", "api", "--out", str(out), "--repeats", "2", "--resume")
        assert resumed.returncode == 0, resumed.stdout + resumed.stderr
        assert len(mock.requests) == len(requests)  # nothing was left to do

    judged = [r for r in requests if r["model"] == JUDGE_MODEL]
    others = [r for r in requests if r["model"] == "claude-haiku-5-5"]
    assert len(judged) + len(others) == len(requests)
    bounds = dict(re.findall(r"^  (claude-[\w-]+): up to (\d+) calls", done.stdout, re.M))
    assert 0 < len(judged) <= int(bounds[JUDGE_MODEL])
    assert 0 < len(others) <= int(bounds["claude-haiku-5-5"])
    assert all("respect <" not in json.dumps(r) for r in others)  # rubrics reach only the judge

    records = [json.loads(line) for line in (out / "raw.jsonl").read_text(encoding="utf-8").splitlines()]
    assert len(records) == 2 * 12 and not any(r["error"] for r in records)
    arms = {r["arm"]: r for r in records if r["kind"] == "run" and r["repeat"] == 0}
    ledger = next(r for r in records if r["kind"] == "extraction" and r["repeat"] == 0)

    def outcomes(arm):
        return [v for c in arms[arm]["cycles"] for v in c["outcome"].values()]

    assert all(outcomes("none")) and not all(outcomes("summarization"))
    assert all(ledger["quality"]["recall"].values()) and all(ledger["quality"]["precision"].values())
    assert any(ledger["overflow"].values())
    for name in ("reinject_all", "steer_reinject", "verify_only", "verify_repair"):
        assert arms[name]["ledger_id"] == ledger["ledger_id"]
        assert all(0 < len(c["injected_text"]) <= BUDGET for c in arms[name]["cycles"]), name
    assert sum(outcomes("reinject_all")) > sum(outcomes("summarization"))
    assert not any(c["injected_text"] for c in arms["steer_only"]["cycles"])

    summary = (out / "summary.md").read_text(encoding="utf-8")
    assert "custom base URL" in summary and "Ledger overflows" not in summary
    assert "Tasks whose ledger overflows the budget: payment-retries." in summary
    for heading in ("## Arms", "## Paired comparisons", "## Detecting genuine failures",
                    "## Secondary: detecting context loss", "## Extractor", "## Decision"):
        assert heading in summary
    assert "(1 task, no interval)" in summary and "Q2: **" in summary

    assert run("--report-only", str(out)).returncode == 0
    assert (out / "summary.md").read_text(encoding="utf-8") == summary
    with (out / "review.csv").open(encoding="utf-8-sig", newline="") as handle:
        sample = list(csv.DictReader(handle))
    assert len(sample) == 60
    key = json.loads((out / "review_key.json").read_text(encoding="utf-8"))
    for row in sample:
        row["human_verdict"] = "yes" if key[row["row"]]["judge"] else "no"
    with (out / "review.csv").open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, list(sample[0]))
        writer.writeheader()
        writer.writerows(sample)
    agreed = run("--agreement", str(out / "review.csv"))
    assert "all: agreement 100% on 60" in agreed.stdout, agreed.stdout + agreed.stderr
