#!/usr/bin/env python3
"""Run the benchmark. This calls a real model and costs money or plan usage.

    python bench/run.py --backend api --dry-run
    python bench/run.py --backend cli --limit 1
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "src"), str(ROOT)]

from bench import harness, loader, report  # noqa: E402
from bench.judge import Judge  # noqa: E402
from compaction_guard.llm import DEFAULT_MODEL, AnthropicLLM, ClaudeCLI, LLMError  # noqa: E402

BACKENDS = {"api": AnthropicLLM, "cli": ClaudeCLI}


def names(values) -> list:
    return [n for value in values or [] for n in value.split(",") if n]


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--backend", choices=sorted(BACKENDS), default="api")
    parser.add_argument("--model", default=DEFAULT_MODEL, help="model used by every arm")
    parser.add_argument("--judge-model", help="defaults to --model")
    parser.add_argument("--arms", nargs="+", help=f"any of: {', '.join(harness.ARMS)}")
    parser.add_argument("--tasks", nargs="+", help="task ids in bench/tasks")
    parser.add_argument("--limit", type=int, help="run only the first N tasks")
    parser.add_argument("--max-cycles", type=int, help="compaction cycles per task")
    parser.add_argument("--repeats", type=int, default=1)
    parser.add_argument("--keep-last", type=int, default=4)
    parser.add_argument("--max-repair-chars", type=int, default=4000)
    parser.add_argument("--no-behavior", action="store_true", help="skip the level 1 against level 3 comparison")
    parser.add_argument("--out", type=Path, help="output directory (default bench/results/<time>)")
    parser.add_argument("--dry-run", action="store_true", help="print the call estimate and stop")
    args = parser.parse_args(argv)

    arms = names(args.arms) or list(harness.ARMS)
    unknown = [a for a in arms if a not in harness.ARMS]
    if unknown:
        parser.error(f"unknown arms: {', '.join(unknown)}")
    try:
        tasks = loader.load_all(names(args.tasks))[: args.limit]
    except ValueError as error:
        parser.error(str(error))

    behavior = not args.no_behavior
    calls = harness.estimate_calls(tasks, arms, behavior=behavior, max_cycles=args.max_cycles)
    total = sum(calls.values()) * args.repeats
    print(f"tasks: {', '.join(t.id for t in tasks)}; repeats: {args.repeats}")
    for arm, count in calls.items():
        print(f"  {arm}: up to {count * args.repeats} model calls")
    print(f"estimated total: up to {total} model calls (retries not counted)")
    if args.dry_run:
        return 0

    out = args.out or ROOT / "bench" / "results" / time.strftime("%Y%m%d-%H%M%S")
    raw = out / "raw.jsonl"
    if raw.exists():
        parser.error(f"{raw} already exists; choose another --out")
    out.mkdir(parents=True, exist_ok=True)

    judge_model = args.judge_model or args.model
    backend = BACKENDS[args.backend]
    try:
        judge = Judge(backend(judge_model))
    except LLMError as error:
        parser.error(str(error))
    meta = {
        "date": time.strftime("%Y-%m-%d"),
        "backend": args.backend,
        "model": args.model,
        "judge_model": judge_model,
        "base_url": os.environ.get("ANTHROPIC_BASE_URL", ""),
        "tasks": ", ".join(t.id for t in tasks),
        "repeats": args.repeats,
        "keep_last": args.keep_last,
        "max_repair_chars": args.max_repair_chars,
    }

    records = []
    with raw.open("w", encoding="utf-8") as handle:
        for repeat in range(args.repeats):
            for task in tasks:
                for arm in arms:
                    print(f"[{repeat + 1}/{args.repeats}] {task.id} / {arm}", flush=True)
                    record = harness.run_arm(
                        task, arm, lambda: backend(args.model), judge,
                        keep_last=args.keep_last, max_repair_chars=args.max_repair_chars,
                        behavior=behavior, max_cycles=args.max_cycles,
                    )
                    record.update(repeat=repeat, meta=meta)
                    if record["error"]:
                        print(f"  failed: {record['error'][:200]}", file=sys.stderr)
                    records.append(record)
                    handle.write(json.dumps(record, ensure_ascii=False) + "\n")
                    handle.flush()

    summary = out / "summary.md"
    summary.write_text(report.summarize(records, meta), encoding="utf-8")
    print(f"wrote {raw} and {summary}")
    return 1 if any(r["error"] for r in records) else 0


if __name__ == "__main__":
    sys.exit(main())
