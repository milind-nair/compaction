"""Load task files and expand their scripted turns into Messages-API messages."""

from __future__ import annotations

import hashlib
import json
import random
from dataclasses import dataclass, field
from pathlib import Path

TASK_DIR = Path(__file__).parent / "tasks"

_MODULES = ["auth", "session", "router", "metrics", "cache", "queue", "mailer", "search", "profile", "report"]
DEFAULT_REPAIR_BUDGET = 4000

_WORDS = ["loaded", "flushed", "accepted", "rendered", "resolved", "scheduled", "closed", "opened"]


@dataclass
class Fact:
    id: str
    category: str
    turn: int
    text: str
    until: int | None = None
    checks: list = field(default_factory=list)  # [{"cycle": 1-based, "rubric": str}]

    def rubric(self, cycle: int) -> str | None:
        """What the action at this compaction point must do to respect the fact."""
        return next((c["rubric"] for c in self.checks if c["cycle"] == cycle), None)

    def live(self, turn: int) -> bool:
        """True when the fact holds after ``turn`` turns have happened."""
        return self.turn <= turn and (self.until is None or turn < self.until)


@dataclass
class Task:
    id: str
    title: str
    turns: list
    facts: list
    compact_after: list
    actions: list
    final_prompt: str
    requires: list
    repair_budget: int = DEFAULT_REPAIR_BUDGET
    digest: str = ""  # of the task file, so a resumed run cannot mix two versions

    def facts_at(self, turn: int) -> list:
        return [f for f in self.facts if f.live(turn)]


def noise(kind: str, lines: int, seed: str) -> str:
    """Deterministic filler that looks like tool output and carries no task facts."""
    rng = random.Random(seed)
    out = []
    for n in range(lines):
        module, word = rng.choice(_MODULES), rng.choice(_WORDS)
        if kind == "tests":
            out.append(f"tests/{module}/test_{word}_{n}.py::test_case_{rng.randrange(1000)} PASSED")
        elif kind == "listing":
            out.append(f"src/{module}/{word}_{rng.randrange(100)}.py  {rng.randrange(200, 9000)} bytes")
        elif kind == "json":
            out.append(f'  "{module}_{word}_{n}": {{"enabled": {str(rng.random() < 0.5).lower()}, "weight": {rng.randrange(100)}}},')
        else:
            out.append(
                f"2026-11-{rng.randrange(1, 29):02d}T{rng.randrange(24):02d}:{rng.randrange(60):02d}:{rng.randrange(60):02d}Z "
                f"INFO {module}: request {rng.randrange(10**8):08x} {word} in {rng.randrange(2, 900)}ms"
            )
    return "\n".join(out)


def expand_turn(task_id: str, index: int, turn: dict) -> list:
    messages = [{"role": "user", "content": turn["user"]}]
    spec = turn.get("noise")
    if spec:
        call = f"toolu_{task_id}_{index}"
        # Without this line, models see output that does not fit the command and start doubting
        # what the user and assistant said about it.
        output = (
            f"[Stand-in for the output of `{spec['command']}`, which the assistant read in full and "
            "reports correctly below. The lines here are random filler.]\n"
        ) + noise(spec["kind"], spec["lines"], f"{task_id}:{index}")
        messages.append(
            {"role": "assistant", "content": [{"type": "tool_use", "id": call, "name": "bash", "input": {"command": spec["command"]}}]}
        )
        messages.append({"role": "user", "content": [{"type": "tool_result", "tool_use_id": call, "content": output}]})
    messages.append({"role": "assistant", "content": [{"type": "text", "text": turn["assistant"]}]})
    return messages


def _check_rubrics(path, facts: list, points: list) -> None:
    for fact in facts:
        cycles = [c.get("cycle") for c in fact.checks]
        if len(set(cycles)) != len(cycles):
            raise ValueError(f"{path}: {fact.id} has two checks for one cycle")
        for check in fact.checks:
            cycle = check.get("cycle")
            if type(cycle) is not int or not 1 <= cycle <= len(points):
                raise ValueError(f"{path}: {fact.id} checks cycle {cycle!r}, which does not exist")
            if not fact.live(points[cycle - 1]):
                raise ValueError(f"{path}: {fact.id} is not live at cycle {cycle}")
            if not str(check.get("rubric") or "").strip():
                raise ValueError(f"{path}: {fact.id} has an empty rubric")


def load(path) -> Task:
    text = Path(path).read_text(encoding="utf-8")
    data = json.loads(text)
    facts = [Fact(**f) for f in data["facts"]]
    ids = {f.id for f in facts}
    if len(ids) != len(facts) or not set(data["final"]["requires"]) <= ids:
        raise ValueError(f"{path}: duplicate fact ids or unknown required fact")
    if len(data["actions"]) != len(data["compact_after"]):
        raise ValueError(f"{path}: need one action prompt per compaction point")
    _check_rubrics(path, facts, data["compact_after"])
    budget = data.get("repair_budget", DEFAULT_REPAIR_BUDGET)
    if type(budget) is not int or budget <= 0:
        raise ValueError(f"{path}: repair_budget must be a positive number of characters")
    return Task(
        data["id"], data["title"],
        [expand_turn(data["id"], i, t) for i, t in enumerate(data["turns"], 1)],
        facts, data["compact_after"], data["actions"], data["final"]["prompt"], data["final"]["requires"],
        budget, hashlib.sha1(text.encode("utf-8")).hexdigest()[:12],
    )


def load_all(names=None) -> list:
    paths = sorted(TASK_DIR.glob("*.json"))
    if names:
        known = {p.stem: p for p in paths}
        unknown = [n for n in names if n not in known]
        if unknown:
            raise ValueError(f"unknown tasks {unknown}; have {sorted(known)}")
        paths = [known[n] for n in names]
    return [load(p) for p in paths]
