#!/usr/bin/env python3
"""Run the benchmark. This calls real models and costs money or plan usage.

    python bench/run.py --backend api --dry-run
    python bench/run.py --backend cli --limit 1
    python bench/run.py --out bench/results/full --repeats 3 --workers 4 --resume
    python bench/run.py --report-only bench/results/full
    python bench/run.py --agreement bench/results/full/review.csv

Exit codes: 1 some step failed, 3 stopped at --max-calls, 4 stopped by a usage limit
or repeated call failures. After 3 or 4, --resume carries on.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import threading
import time
import traceback
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "src"), str(ROOT)]

import compaction_guard  # noqa: E402
from bench import harness, loader, report  # noqa: E402
from bench.judge import DEFAULT_JUDGE_MODEL  # noqa: E402
from compaction_guard.llm import DEFAULT_MODEL, LLM, AnthropicLLM, BadReply, ClaudeCLI, LLMError  # noqa: E402

BACKENDS = {"api": AnthropicLLM, "cli": ClaudeCLI}
# Settings that must match for records from two invocations to be comparable.
_FIXED = (
    "backend", "model", "judge_model", "base_url", "keep_last", "max_cycles", "detectors", "summary_ratio",
    "source_hash",
)


CALL_TIMEOUT = 300  # seconds; long contexts are slow through the CLI
RETRY_PAUSE = 5.0
MAX_FAILURES_IN_A_ROW = 4
_LIMIT = re.compile(
    r"(usage|rate|session|weekly|spend)[ _-]?limit|limit (reached|will reset)|hit your .{0,20}limit"
    r"|too many requests|\b429\b|quota|credit balance",
    re.I,
)


class Stop(BaseException):
    """Ends the run. Not an Exception, so no fallback or error record can swallow it."""


class Meter:
    """Counts model attempts across threads and decides when the whole run must stop."""

    def __init__(self, max_calls: int | None = None, used: int = 0) -> None:
        self.max_calls, self.attempts, self.failures = max_calls, used, 0
        self.code, self.reason = 0, ""
        self._lock = threading.Lock()

    def check(self) -> None:
        if self.code:
            raise Stop(self.reason)

    def abort(self, code: int, reason: str) -> None:
        """No further attempt may start. The first reason given stands."""
        if not self.code:
            self.code, self.reason = code, reason

    def _stop(self, code: int, reason: str) -> None:
        self.abort(code, reason)
        raise Stop(self.reason)

    def begin(self) -> None:
        with self._lock:
            self.check()
            if self.max_calls is not None and self.attempts >= self.max_calls:
                self._stop(3, f"--max-calls {self.max_calls} reached")
            self.attempts += 1

    def succeeded(self) -> None:
        with self._lock:
            self.failures = 0

    def failed(self, error: str) -> None:
        with self._lock:
            self.failures += 1
            if _LIMIT.search(error):
                self._stop(4, f"usage or rate limit: {error}")
            if self.failures >= MAX_FAILURES_IN_A_ROW:
                self._stop(4, f"{self.failures} model calls failed in a row, the last with: {error}")
            self.check()


class Metered(LLM):
    """A backend whose every attempt is counted, with one retry for an isolated failure."""

    def __init__(self, llm: LLM, meter: Meter) -> None:
        self.llm, self.meter, self.usage, self.attempts = llm, meter, llm.usage, 0

    def complete(self, system, prompt, **kwargs):
        for last in (False, True):
            self.meter.begin()
            self.attempts += 1
            try:
                reply = self.llm.complete(system, prompt, **kwargs)
            except LLMError as error:
                if isinstance(error, BadReply):  # the service answered: no sign of a limit or outage
                    self.meter.succeeded()
                else:
                    self.meter.failed(str(error))
                if last:
                    error.retried = True  # tells the judge not to ask again
                    raise
                time.sleep(RETRY_PAUSE)
            else:
                self.meter.succeeded()
                return reply


def backend_for(name: str, model: str) -> LLM:
    llm = BACKENDS[name](model)
    llm.timeout = CALL_TIMEOUT  # on the API this also turns off the SDK's own, uncounted retries
    return llm


def provenance(executable: str | None) -> dict:
    """What produced the numbers: the code, and for the cli backend the CLI."""

    def output(*command):
        try:
            done = subprocess.run(command, capture_output=True, cwd=ROOT, timeout=60)
        except (OSError, subprocess.TimeoutExpired):
            return None
        return done.stdout.decode("utf-8", "replace").strip() if done.returncode == 0 else None

    changes = output("git", "status", "--porcelain")
    found = {
        "git_commit": output("git", "rev-parse", "HEAD") or "unknown",
        "git_dirty": "unknown" if changes is None else bool(changes),
    }
    if executable:
        found["claude_version"] = output(executable, "--version") or "unknown"
    return found


def source_hash() -> str:
    """Of the code that affects results, so that --resume cannot mix two versions of it."""
    bench = Path(harness.__file__).parent
    paths = sorted(Path(compaction_guard.__file__).parent.glob("*.py"))  # not claude_code/
    paths += [bench / f"{name}.py" for name in ("harness", "judge", "loader")]
    digest = hashlib.sha1()
    for path in paths:
        digest.update(path.name.encode("utf-8") + b"\0" + path.read_bytes().replace(b"\r\n", b"\n") + b"\0")
    return digest.hexdigest()[:12]


def names(values) -> list:
    return [n for value in values or [] for n in value.split(",") if n]


def parser_for() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--backend", choices=sorted(BACKENDS), default="api")
    parser.add_argument("--model", default=DEFAULT_MODEL, help="model for agents, compaction and detectors")
    parser.add_argument("--judge-model", default=DEFAULT_JUDGE_MODEL, help="model that grades")
    parser.add_argument("--arms", nargs="+", help=f"any of: {', '.join(harness.ARMS)}")
    parser.add_argument("--tasks", nargs="+", help="task ids in bench/tasks")
    parser.add_argument("--limit", type=int, help="run only the first N tasks")
    parser.add_argument("--max-cycles", type=int, help="compaction cycles per task")
    parser.add_argument("--repeats", type=int, default=1)
    parser.add_argument("--keep-last", type=int, default=4)
    parser.add_argument(
        "--summary-ratio", type=float, default=0.25,
        help="word limit of every summary, as a share of the words the user and assistant say (0: no limit)",
    )
    parser.add_argument("--no-behavior", action="store_true", help="skip the level 1, 2 and 3 detectors")
    parser.add_argument("--max-calls", type=int, help="hard cap on model attempts, counting those in --out")
    parser.add_argument("--workers", type=int, default=1, help="(task, repeat) groups run at once")
    parser.add_argument("--out", type=Path, help="output directory (default bench/results/<time>)")
    parser.add_argument("--resume", action="store_true", help="skip records already complete in --out")
    parser.add_argument("--report-only", type=Path, metavar="DIR", help="rebuild summary.md from DIR/raw.jsonl")
    parser.add_argument("--agreement", type=Path, metavar="CSV", help="score a hand-checked review.csv")
    parser.add_argument("--dry-run", action="store_true", help="print the call estimate and stop")
    return parser


def print_estimate(tasks, arms, args) -> None:
    calls = harness.estimate_calls(tasks, arms, detectors=not args.no_behavior, max_cycles=args.max_cycles)
    by_model: dict = {}
    for row, roles in calls.items():
        model, judge = (roles[k] * args.repeats for k in ("model", "judge"))
        print(f"  {row}: up to {model} agent-model and {judge} judge-model calls")
        for name, count in ((args.model, model), (args.judge_model, judge)):
            by_model[name] = by_model.get(name, 0) + count
    for name, count in by_model.items():
        print(f"  {name}: up to {count} calls")
    print(f"estimated total: up to {sum(by_model.values())} model calls")
    print(
        f"(judge retries included, the one retry of a failed call not; assumes no ledger exceeds "
        f"{harness.ASSUMED_LEDGER_ITEMS} items)"
    )


def write_outputs(records: list, out: Path) -> None:
    (out / "summary.md").write_text(report.summarize(records), encoding="utf-8")
    if not report.write_review(records, out):
        print("review.csv has human verdicts in it; left as it is")


def run_group(task, repeat, arms, done: dict, meter: Meter, factories, save, options: dict) -> None:
    """One (task, repeat): the shared ledger first, then each arm that is not done."""
    made: list = []  # the backends of the record being worked on

    def metered(factory):
        def make():
            made.append(Metered(factory(), meter))
            return made[-1]

        return make

    def keep(record: dict) -> dict:
        record["attempts"] = sum(llm.attempts for llm in made)
        made.clear()
        return save(record, repeat)

    make_llm, make_judge = (metered(f) for f in factories)
    ledger = None
    if any(a in harness.LEDGER_ARMS for a in arms):
        ledger = done.get(("extraction", task.id, repeat, ""))
        if ledger is None or ledger["error"]:
            meter.check()
            print(f"[{repeat + 1}] {task.id} / extraction", flush=True)
            ledger = keep(harness.extract_ledger(task, make_llm, make_judge))
        elif "quality_error" in ledger:
            meter.check()
            ledger = keep(harness.score_ledger(task, dict(ledger), make_judge))
    for arm in arms:
        old = done.get(("run", task.id, repeat, arm))
        if old and not old["error"]:
            if arm not in harness.LEDGER_ARMS or old.get("ledger_id") == ledger["ledger_id"]:
                continue
        meter.check()
        print(f"[{repeat + 1}] {task.id} / {arm}", flush=True)
        keep(harness.run_arm(task, arm, make_llm, make_judge, ledger=ledger, **options))


def main(argv=None) -> int:
    parser = parser_for()
    args = parser.parse_args(argv)
    try:
        if args.agreement:
            print(report.agreement(args.agreement))
            return 0
        if args.report_only:
            records = report.load_records(args.report_only / "raw.jsonl")
            write_outputs(records, args.report_only)
            print(f"wrote {args.report_only / 'summary.md'}")
            return 0
        tasks = loader.load_all(names(args.tasks))[: args.limit]
    except (OSError, ValueError, KeyError) as error:
        parser.error(str(error))

    arms = names(args.arms) or list(harness.ARMS)
    unknown = [a for a in arms if a not in harness.ARMS]
    if unknown:
        parser.error(f"unknown arms: {', '.join(unknown)}")
    if "none" not in arms:
        print("warning: without the none arm no genuine failure can be scored", file=sys.stderr)
    if args.workers < 1:
        parser.error("--workers must be at least 1")
    if args.max_calls is not None and args.max_calls < 1:
        parser.error("--max-calls must be at least 1")
    print(f"tasks: {', '.join(t.id for t in tasks)}; repeats: {args.repeats}")
    print_estimate(tasks, arms, args)
    if args.dry_run:
        return 0
    if args.resume and not args.out:
        parser.error("--resume needs --out")

    out = args.out or ROOT / "bench" / "results" / time.strftime("%Y%m%d-%H%M%S")
    raw = out / "raw.jsonl"
    if raw.exists() and not args.resume:
        parser.error(f"{raw} already exists; use --resume or choose another --out")

    meta = {
        "date": time.strftime("%Y-%m-%d"),
        "backend": args.backend,
        "model": args.model,
        "judge_model": args.judge_model,
        "base_url": os.environ.get("ANTHROPIC_BASE_URL", ""),
        "keep_last": args.keep_last,
        "max_cycles": args.max_cycles,
        "detectors": not args.no_behavior,
        "summary_ratio": args.summary_ratio,
        "source_hash": source_hash(),
    }
    records = report.load_records(raw) if raw.exists() else []
    hashes = {t.id: t.digest for t in tasks}
    for record in records:
        changed = [k for k in _FIXED if record["meta"].get(k) != meta[k]]
        if changed:
            parser.error(f"cannot resume: {', '.join(changed)} differ from the records in {raw}")
        if record["kind"] != "stop" and hashes.get(record["task"], record["task_hash"]) != record["task_hash"]:
            parser.error(f"cannot resume: task {record['task']} has changed since {raw} was written")

    try:
        probe = backend_for(args.backend, args.judge_model)
    except LLMError as error:
        parser.error(str(error))
    meta.update(provenance(probe.executable if args.backend == "cli" else None))

    out.mkdir(parents=True, exist_ok=True)
    cut_short = raw.exists() and raw.stat().st_size and not raw.read_bytes().endswith(b"\n")
    lock = threading.Lock()
    done = report.latest(records)
    meter = Meter(args.max_calls, used=sum(r.get("attempts", 0) for r in records))
    recorded = meter.attempts
    with raw.open("a", encoding="utf-8") as handle:
        if cut_short:
            handle.write("\n")

        def save(record: dict, repeat: int) -> dict:
            nonlocal recorded
            record.update(repeat=repeat, meta=meta)
            line = json.dumps(record, ensure_ascii=False) + "\n"
            error = record["error"] or record.get("quality_error")
            with lock:
                records.append(record)
                recorded += record["attempts"]
                handle.write(line)
                handle.flush()
                if error:
                    print(f"  failed: {record['task']}: {error[:200]}", file=sys.stderr)
            return record

        options = {"keep_last": args.keep_last, "detectors": not args.no_behavior, "max_cycles": args.max_cycles,
                   "summary_ratio": args.summary_ratio}
        factories = (
            lambda: backend_for(args.backend, args.model),
            lambda: backend_for(args.backend, args.judge_model),
        )
        pool, pending = ThreadPoolExecutor(args.workers), set()
        try:
            for repeat in range(args.repeats):
                for task in tasks:
                    pending.add(pool.submit(run_group, task, repeat, arms, done, meter, factories, save, options))
            while pending:
                # The timeout keeps Ctrl+C responsive: Windows cannot interrupt an endless wait.
                finished, pending = wait(pending, timeout=0.2, return_when=FIRST_COMPLETED)
                for group in finished:
                    try:
                        group.result()
                    except Stop:
                        pass  # nothing is saved for the work it interrupted
        except KeyboardInterrupt:
            meter.abort(130, "interrupted")
        except BaseException as error:
            traceback.print_exc()
            meter.abort(1, f"{type(error).__name__}: {error}")
        finally:
            for group in pending:
                group.cancel()
            pool.shutdown(wait=True)  # calls already running finish; no new one can start
        if meter.code:  # keeps the attempts spent on discarded work, for --max-calls
            records.append({
                "kind": "stop", "reason": meter.reason, "attempts": meter.attempts - recorded, "meta": meta,
            })
            handle.write(json.dumps(records[-1], ensure_ascii=False) + "\n")

    write_outputs(records, out)
    if meter.code:
        again = [a for a in (sys.argv[1:] if argv is None else argv) if a != "--resume"]
        again += ([] if args.out else ["--out", str(out)]) + ["--resume"]
        print(f"stopped: {meter.reason}", file=sys.stderr)
        print(f"{meter.attempts} model attempts so far; outputs are in {out}")
        if meter.code == 3:
            print("raise --max-calls, which counts them, then resume:")
        else:
            print("when the cause is dealt with, resume:")
        print(f"  python bench/run.py {subprocess.list2cmdline(again)}")
        return meter.code
    print(f"wrote {raw}, {out / 'summary.md'} and {out / 'review.csv'}")
    return 1 if any(r["error"] or "quality_error" in r for r in report.latest(records).values()) else 0


if __name__ == "__main__":
    sys.exit(main())
