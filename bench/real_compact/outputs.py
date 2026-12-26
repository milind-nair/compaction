#!/usr/bin/env python3
"""Write projects/outputs.json: a believable tool output for every scripted command.

Random filler made the model doubt the whole session, in every arm. The writer sees the scripted
turns only, not the list of facts that is graded, the questions or the plugin.
"""

from __future__ import annotations

import json
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent.parent / "src"))

from compaction_repair.llm import ClaudeCLI  # noqa: E402

SYSTEM = """You write the terminal output of shell commands for a scripted coding session. For each \
numbered command, write the raw output that it would print, 15 to 50 lines, so that what the \
assistant says right after it is plainly supported by that output. Match the command: file contents \
for cat, matching lines for grep, a runner's log for tests, a diff for git diff. Keep names, values \
and paths consistent with the session. Do not write explanations, and do not add decisions, rules or \
problems that the session does not mention."""

SCHEMA = {
    "type": "object",
    "properties": {"outputs": {"type": "array", "items": {
        "type": "object",
        "properties": {"turn": {"type": "integer"}, "output": {"type": "string"}},
        "required": ["turn", "output"], "additionalProperties": False,
    }}},
    "required": ["outputs"], "additionalProperties": False,
}


def write(job: tuple) -> tuple:
    project, wanted = job
    session = "\n\n".join(
        f"[{i}] user: {t['user']}\n" + (f"[{i}] command: {t['tool']['command']}\n" if t["tool"] else "") + f"[{i}] assistant: {t['assistant']}"
        for i, t in enumerate(project["turns"]))
    prompt = f"<session>\n{session}\n</session>\n\nWrite the outputs of the commands numbered {', '.join(map(str, wanted))}."
    rows = ClaudeCLI(timeout=400).complete_json(SYSTEM, prompt, SCHEMA)["outputs"]
    return project["id"], {str(r["turn"]): r["output"] for r in rows if r["turn"] in wanted and r["output"].strip()}


def main() -> None:
    path = HERE / "projects" / "outputs.json"
    done = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    jobs = []
    for file in sorted((HERE / "projects").glob("[a-z][0-9].json")):
        project = json.loads(file.read_text(encoding="utf-8"))
        left = [i for i, t in enumerate(project["turns"]) if t["tool"] and str(i) not in done.get(project["id"], {})]
        jobs += [(project, left[n:n + 10]) for n in range(0, len(left), 10)]
    print(len(jobs), "model calls")
    with ThreadPoolExecutor(6) as pool:
        for name, outputs in pool.map(write, jobs):
            done.setdefault(name, {}).update(outputs)
    done = {name: dict(sorted(rows.items(), key=lambda r: int(r[0]))) for name, rows in sorted(done.items())}
    path.write_text(json.dumps(done, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    print({name: len(rows) for name, rows in done.items()})


if __name__ == "__main__":
    main()
