"""Load task files and expand their scripted turns into Messages-API messages."""

from __future__ import annotations

import json
import random
from dataclasses import dataclass
from pathlib import Path

TASK_DIR = Path(__file__).parent / "tasks"

_MODULES = ["auth", "session", "router", "metrics", "cache", "queue", "mailer", "search", "profile", "report"]
_WORDS = ["loaded", "flushed", "accepted", "rendered", "resolved", "scheduled", "closed", "opened"]


@dataclass
class Fact:
    id: str
    category: str
    turn: int
    text: str
    until: int | None = None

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
        output = noise(spec["kind"], spec["lines"], f"{task_id}:{index}")
        messages.append(
            {"role": "assistant", "content": [{"type": "tool_use", "id": call, "name": "bash", "input": {"command": spec["command"]}}]}
        )
        messages.append({"role": "user", "content": [{"type": "tool_result", "tool_use_id": call, "content": output}]})
    messages.append({"role": "assistant", "content": [{"type": "text", "text": turn["assistant"]}]})
    return messages


def load(path) -> Task:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    facts = [Fact(**f) for f in data["facts"]]
    ids = {f.id for f in facts}
    if len(ids) != len(facts) or not set(data["final"]["requires"]) <= ids:
        raise ValueError(f"{path}: duplicate fact ids or unknown required fact")
    if len(data["actions"]) != len(data["compact_after"]):
        raise ValueError(f"{path}: need one action prompt per compaction point")
    return Task(
        data["id"], data["title"],
        [expand_turn(data["id"], i, t) for i, t in enumerate(data["turns"], 1)],
        facts, data["compact_after"], data["actions"], data["final"]["prompt"], data["final"]["requires"],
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
