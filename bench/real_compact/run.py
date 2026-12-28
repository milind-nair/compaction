#!/usr/bin/env python3
"""Compare Claude Code's real /compact with and without the plugin. See README.md.

    python bench/real_compact/run.py --out DIR [--repeats 3] [--max-calls 1500] [--sessions a]
    python bench/real_compact/run.py --report DIR

Uses the signed-in `claude`. Finished pieces in --out are kept, so running it again resumes.
"""

from __future__ import annotations

import argparse
import json
import os
import random
import re
import shutil
import subprocess
import sys
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
sys.path[:0] = [str(ROOT / "src"), str(ROOT)]

from bench.judge import Judge  # noqa: E402
from bench.loader import Fact  # noqa: E402
from bench.report import load_records, ratio  # noqa: E402
from compaction_repair.claude_code.state import Session as PluginData  # noqa: E402
from compaction_repair.llm import ClaudeCLI, find_claude  # noqa: E402

MODEL = "claude-haiku-5-5"
BLOCK = 5  # turns of one project before the session switches to the other
ARMS = ("full", "plain", "plugin")
CLEAN = {k: v for k, v in os.environ.items() if not k.startswith(("CLAUDE", "COMPACTION_"))}


class Budget:
    """Counts model calls: one per plugin hook that needs the model, judge call and agent step."""

    def __init__(self, path: Path, limit: int) -> None:
        self.path, self.limit, self.lock = path, limit, threading.Lock()
        self.used = int(path.read_text()) if path.exists() else 0

    def spend(self, calls: int = 1) -> None:
        with self.lock:
            self.used += calls
            self.path.write_text(str(self.used))
            if self.used > self.limit:
                raise SystemExit(f"stopped: more than {self.limit} model calls")


class Session:
    """One Claude Code transcript that we write to, and the plugin data that belongs to it."""

    def __init__(self, base: Path, budget: Budget, name: str, sid: str | None = None) -> None:
        self.base, self.budget, self.name = base, budget, name
        self.sid = sid or str(uuid.uuid4())
        self.cwd = base / "work"
        self.cwd.mkdir(parents=True, exist_ok=True)
        folder = re.sub(r"[^A-Za-z0-9]", "-", str(self.cwd.resolve()))
        self.transcript = Path.home() / ".claude" / "projects" / folder / f"{self.sid}.jsonl"
        self.transcript.parent.mkdir(parents=True, exist_ok=True)
        self.data = base / "data" / self.sid

    def copy(self, name: str, plugin: bool) -> "Session":
        twin = Session(self.base, self.budget, name)
        text = self.transcript.read_text(encoding="utf-8")
        twin.transcript.write_bytes(text.replace(self.sid, twin.sid).encode("utf-8"))
        if plugin:  # ids have one length, so the plugin's offsets into the transcript still hold
            shutil.copytree(self.data, twin.data)
            for path in sorted(twin.data.rglob("*"), reverse=True):
                if path.is_file() and path.suffix in (".json", ".txt", ""):
                    body = path.read_text(encoding="utf-8")
                    path.write_bytes(body.replace(self.sid, twin.sid).encode("utf-8"))
                if self.sid in path.name:
                    path.rename(path.with_name(path.name.replace(self.sid, twin.sid)))
        return twin

    def entries(self) -> list:
        if not self.transcript.exists():
            return []
        return [json.loads(line) for line in self.transcript.read_text(encoding="utf-8").splitlines() if line.strip()]

    def append(self, messages: list) -> None:
        parent = next((e["uuid"] for e in reversed(self.entries()) if e.get("uuid") and not e.get("isSidechain")), None)
        with self.transcript.open("a", encoding="utf-8", newline="\n") as handle:
            for message in messages:
                entry = {
                    "parentUuid": parent, "isSidechain": False, "type": message["role"], "uuid": str(uuid.uuid4()),
                    "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime()), "userType": "external",
                    "entrypoint": "sdk-cli", "cwd": str(self.cwd.resolve()), "sessionId": self.sid,
                    "version": "2.1.358", "gitBranch": "HEAD", "message": message,
                }
                if message["role"] == "assistant":
                    calls = any(b["type"] == "tool_use" for b in message["content"])
                    entry["message"] = {
                        "model": MODEL, "id": f"msg_{uuid.uuid4().hex[:24]}", "type": "message", **message,
                        "stop_reason": "tool_use" if calls else "end_turn", "stop_sequence": None,
                        "usage": {"input_tokens": 1, "output_tokens": 1},
                    }
                handle.write(json.dumps(entry) + "\n")
                parent = entry["uuid"]

    def stop_hook(self) -> None:
        """What Claude Code does after a turn when the plugin is installed."""
        event = {
            "hook_event_name": "Stop", "session_id": self.sid, "cwd": str(self.cwd.resolve()),
            "transcript_path": str(self.transcript),
        }
        self.budget.spend()
        subprocess.run(
            [sys.executable, str(ROOT / "hooks" / "run.py")], input=json.dumps(event).encode(), timeout=200,
            env={**CLEAN, "COMPACTION_GUARD_DATA": str(self.data)}, cwd=self.cwd, capture_output=True,
        )

    def say(self, prompt: str, plugin: bool) -> dict:
        command = [
            find_claude(), "-p", "--resume", self.sid, "--model", MODEL, "--output-format", "stream-json",
            "--verbose", "--strict-mcp-config", "--tools", "Read,Grep", "--allowedTools", "Read,Grep",
        ]
        env = dict(CLEAN)
        if plugin:
            command += ["--plugin-dir", str(ROOT)]
            env["COMPACTION_GUARD_DATA"] = str(self.data)
        done = subprocess.run(command, input=prompt.encode(), capture_output=True, env=env, cwd=self.cwd, timeout=400)
        events = [json.loads(line) for line in done.stdout.decode("utf-8", "replace").splitlines() if line.startswith("{")]
        result = next((e for e in reversed(events) if e.get("type") == "result"), None)
        if not result or result.get("is_error"):
            raise RuntimeError(f"{self.name}: {result or done.stderr[:300]}")
        lookups = [
            {"tool": b["name"], "input": b["input"]}
            for e in events if e.get("type") == "assistant"
            for b in e["message"]["content"] if b.get("type") == "tool_use"
        ]
        self.budget.spend(max(1, result.get("num_turns") or 1))
        return {"text": result.get("result") or "", "lookups": lookups, "cost_usd": result.get("total_cost_usd")}

    def compact(self, plugin: bool) -> dict:
        before = len(self.reports())
        self.say("/compact", plugin)
        summary = next((
            e["message"]["content"] for e in reversed(self.entries())
            if e.get("type") == "user" and "being continued from a previous conversation" in str(e["message"]["content"])[:200]
        ), None)
        if not isinstance(summary, str):
            raise RuntimeError(f"{self.name}: no summary found after /compact")
        info = {"summary": summary}
        if plugin:
            reports = self.reports()
            if len(reports) != before + 1:
                raise RuntimeError(f"{self.name}: the plugin wrote no report for this compaction")
            self.budget.spend(reports[-1].get("model_calls") or 0)
            pending = PluginData(self.sid, self.data).pending_path
            info.update(report=reports[-1], repair=pending.read_text(encoding="utf-8") if pending.exists() else "")
        return info

    def reports(self) -> list:
        return PluginData(self.sid, self.data).reports()


def projects(letter: str) -> list:
    return [json.loads((HERE / "projects" / f"{letter}{n}.json").read_text(encoding="utf-8")) for n in (1, 2)]


def turns(pair: list, half: int) -> list:
    """The messages of 40 turns: the projects take it in turns, BLOCK turns at a time."""
    outputs = json.loads((HERE / "projects" / "outputs.json").read_text(encoding="utf-8"))
    out = []
    for start in range(half * 20, half * 20 + 20, BLOCK):
        for project in pair:
            for index in range(start, start + BLOCK):
                turn = project["turns"][index]
                messages = [{"role": "user", "content": turn["user"]}]
                if turn["tool"]:
                    tool, call = turn["tool"], f"toolu_{project['id']}_{index}"
                    messages.append({"role": "assistant", "content": [
                        {"type": "tool_use", "id": call, "name": "Bash", "input": {"command": tool["command"]}}]})
                    text = outputs[project["id"]][str(index)]  # see outputs.py
                    messages.append({"role": "user", "content": [
                        {"type": "tool_result", "tool_use_id": call, "content": text}]})
                messages.append({"role": "assistant", "content": [{"type": "text", "text": turn["assistant"]}]})
                out.append(messages)
    return out


def current(project: dict, turn: int) -> list:
    facts = [Fact(**{k: v for k, v in f.items() if k in ("id", "turn", "until", "category", "text")}) for f in project["facts"]]
    return [f for f in facts if f.live(turn)]


class CountedJudge(Judge):
    def __init__(self, budget: Budget) -> None:
        super().__init__(ClaudeCLI(MODEL, timeout=300))
        self.budget = budget

    def _grade(self, system, material, rows):
        out, keys = {}, list(rows)
        for start in range(0, len(keys), 25):
            self.budget.spend()
            out.update(super()._grade(system, material, {k: rows[k] for k in keys[start:start + 25]}))
        return out


def measure(session: Session, arm: str, pair: list, half: int, context: str | None) -> list:
    """Ask for each project's piece of work, on a fresh copy each time, and grade it."""
    rows, judge = [], CountedJudge(session.budget)
    turn = 20 * (half + 1)
    for project in pair:
        question = project["questions"][("half", "end")[half]]
        facts = current(project, turn)
        answer = session.copy(f"{session.name}/q", arm == "plugin").say(
            f"{question['prompt']}\n\nReply with the text itself. Do not create or change any files.", arm == "plugin")
        rows.append({
            "project": project["id"], "half": half, "arm": arm, "prompt": question["prompt"], "answer": answer,
            "required": judge.in_answer([f for f in facts if f.id in question["requires"]], answer["text"]),
            "in_context": judge.in_context(facts, context) if context is not None else None,
        })
    return rows


def once(path: Path, make):
    """The stored result of a finished piece, or a new one."""
    if not path.exists():
        value = make()
        path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
    return json.loads(path.read_text(encoding="utf-8"))


def first_half(letter: str, out: Path, budget: Budget) -> Session:
    def build():
        session = Session(out, budget, letter)
        for messages in turns(projects(letter), 0):
            session.append(messages)
            session.stop_hook()
        return {"sid": session.sid}

    return Session(out, budget, letter, once(out / f"{letter}-start.json", build)["sid"])


def trajectory(letter: str, repeat: int, start: Session, out: Path, budget: Budget) -> list:
    pair, name = projects(letter), f"{letter}{repeat}"

    def run():
        records, extra = [], {}
        base = start.copy(name, True)
        first = base.compact(True)
        extra["first"] = first
        plugin, plain = base.copy(f"{name}/plugin", True), base.copy(f"{name}/plain", False)
        shared = first["summary"]
        records += measure(plain, "plain", pair, 0, shared)
        records += measure(plugin, "plugin", pair, 0, f"{shared}\n\n{first['repair']}")
        for session, arm in ((plain, "plain"), (plugin, "plugin")):
            # A live turn, so that a pending repair is delivered the way it always is.
            session.say("Thanks. Let's carry on from here, I'll send the next question in a moment. Just say ok.", arm == "plugin")
            for messages in turns(pair, 1):
                session.append(messages)
                if arm == "plugin":
                    session.stop_hook()
            second = session.compact(arm == "plugin")
            extra[arm] = second
            records += measure(session, arm, pair, 1, "\n\n".join(filter(None, (second["summary"], second.get("repair")))))
        return {"session": letter, "repeat": repeat, "compactions": extra, "records": records}

    return once(out / f"{name}.json", run)


def reference(letter: str, repeat: int, start: Session, out: Path, budget: Budget) -> dict:
    def run():
        pair, records = projects(letter), []
        session = start.copy(f"{letter}{repeat}/full", False)
        records += measure(session, "full", pair, 0, None)
        for messages in turns(pair, 1):
            session.append(messages)
        records += measure(session, "full", pair, 1, None)
        return {"session": letter, "repeat": repeat, "records": records}

    return once(out / f"{letter}{repeat}-full.json", run)


def share(verdicts: list) -> str:
    return ratio(sum(verdicts), len(verdicts))


def report(out: Path) -> str:
    if (out / "raw.jsonl.gz").exists():  # the published form: one finished piece per line
        done = load_records(out / "raw.jsonl")
    else:
        done = [json.loads(p.read_text(encoding="utf-8")) for p in sorted(out.glob("*.json")) if "-start" not in p.name]
    rows = [dict(r, repeat=d["repeat"]) for d in done for r in d["records"]]

    def pick(field, arm, half=None):
        return [v for r in rows if r["arm"] == arm and half in (None, r["half"]) and r[field] for v in r[field].values()]

    lines = ["# Real /compact, with and without the plugin", "",
             f"{len({(d['session'], d['repeat']) for d in done})} sessions, {len(rows)} graded answers.", "",
             "| Arm | Required facts right, both | after 1st compaction | after 2nd | Current facts in context, 1st | 2nd | Answers with a lookup |",
             "| --- | --- | --- | --- | --- | --- | --- |"]
    for arm in ARMS:
        mine = [r for r in rows if r["arm"] == arm]
        looked = sum(bool(r["answer"]["lookups"]) for r in mine)
        lines.append("| " + " | ".join([arm, share(pick("required", arm)), share(pick("required", arm, 0)), share(pick("required", arm, 1)),
                                        share(pick("in_context", arm, 0)), share(pick("in_context", arm, 1)), f"{looked}/{len(mine)}"]) + " |")
    names = sorted({r["project"] for r in rows})
    rng = random.Random(0)
    tally = {}  # (project, arm, half) -> (facts right, facts asked)
    for name in names:
        for arm in ARMS:
            for half in (None, 0, 1):
                v = [x for r in rows if r["project"] == name and r["arm"] == arm and half in (None, r["half"]) for x in r["required"].values()]
                tally[name, arm, half] = sum(v), len(v)

    def difference(sample, half):
        def rate(arm):
            right, total = (sum(column) for column in zip(*(tally[n, arm, half] for n in sample)))
            return right / total
        return 100 * (rate("plugin") - rate("plain"))

    lines += ["", "## Plugin minus plain, required facts right (95% interval over projects)", ""]
    for label, half in (("both compactions (the preregistered measure)", None), ("after the 1st", 0), ("after the 2nd", 1)):
        draws = sorted(difference(rng.choices(names, k=len(names)), half) for _ in range(2000))
        low, high = draws[50], draws[1949]
        lines.append(f"- {label}: {difference(names, half):+.1f} points [{low:+.1f}, {high:+.1f}]")
        if half is None:
            verdict = "the plugin helps" if low > 0 else "the plugin hurts" if high < 0 else "no difference shown"
    lines += ["", f"**By the rule in README.md: {verdict}.**", "", "| Project | " + " | ".join(ARMS) + " |", "| --- | --- | --- | --- |"]
    for name in names:
        lines.append(f"| {name} | " + " | ".join(ratio(*tally[name, arm, None]) for arm in ARMS) + " |")
    checks = [c["report"] for d in done for c in d.get("compactions", {}).values() if "report" in c]
    if checks:
        lines += ["", f"The plugin checked {sum(c['checked'] for c in checks)} ledger items over {len(checks)} compactions and found "
                  f"{sum(c['checked'] - c['present'] for c in checks)} missing. Mean repair {sum(c['repair_chars'] for c in checks) // len(checks)} characters, "
                  f"mean summary {sum(c['summary_chars'] for c in checks) // len(checks)}."]
    return "\n".join(lines) + "\n"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--report", type=Path, metavar="DIR")
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--sessions", nargs="+", default=["a", "b", "c"])
    parser.add_argument("--max-calls", type=int, default=1500)
    args = parser.parse_args()
    if args.report:
        print(report(args.report))
        return
    if not hasattr(PluginData, "reports"):
        sys.exit("This tested the plugin's ledger, which was removed after 0.2.0. To run it, check out 675ab55.")
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=True)
    budget = Budget(out / "calls.txt", args.max_calls)
    failed = []
    with ThreadPoolExecutor(5) as pool:
        starts = dict(zip(args.sessions, pool.map(lambda s: first_half(s, out, budget), args.sessions)))
        jobs = {(kind.__name__, s, n): pool.submit(kind, s, n, starts[s], out, budget)
                for n in range(1, args.repeats + 1) for s in args.sessions for kind in (trajectory, reference)}
        for key, job in jobs.items():
            try:
                job.result()
                print("done", *key, "calls", budget.used, flush=True)
            except (Exception, SystemExit) as error:
                failed.append(key)
                print("FAILED", *key, repr(error)[:400], flush=True)
    if failed:
        sys.exit("not finished: run the same command again to resume")
    text = report(out)
    (out / "summary.md").write_text(text, encoding="utf-8")
    print(text)


if __name__ == "__main__":
    main()
