"""Turn raw records into the markdown summary, the review sample and the agreement score.

Everything here is computed from the records alone, so a published raw.jsonl is enough
to recompute every number.
"""

from __future__ import annotations

import csv
import gzip
import json
import random
from pathlib import Path

from .harness import ARMS, DETECTION_ARMS, DETECTORS, LEDGER_ARMS

# Preregistered in README.md. Change them there first, and never after seeing results.
MIN_TASKS = 4  # tasks a comparison needs before it can say anything for either side
NEAR_POINTS = 0.05  # a tie: verification is no worse than this...
WORST_CASE = 0.10  # ...nor, at the low end of the interval, than this
FEWER_CHARS = 0.30  # ...and injects at least this much less
MIN_ONLY_LEVEL3 = 3  # distinct (task, cycle, fact)
MIN_ONLY_LEVEL3_TASKS = 2
MIN_PRECISION = 0.5
WINS = "verification wins"
BLIND_WINS = "blind re-injection wins"
TIE = "verification matches blind re-injection with less injected text"
NOTHING = "no advantage shown"
BOOTSTRAP = 10000
PRIMARY = ("verify_repair", "steer_reinject")
COMPARISONS = (PRIMARY, ("verify_only", "reinject_all"))
REVIEW_SIZE = 60
_CSV_FIELDS = ["row", "type", "question", "criterion", "text", "human_verdict"]


def key_of(record: dict) -> tuple:
    return (record["kind"], record["task"], record["repeat"], record.get("arm", ""))


def latest(records: list) -> dict:
    """The last record written for each (kind, task, repeat, arm) wins."""
    return {key_of(r): r for r in records if r["kind"] in ("run", "extraction")}


def load_records(path) -> list:
    """Read raw.jsonl, or else raw.jsonl.gz, skipping a line cut short by a killed run."""
    path, records = Path(path), []
    packed = path.with_name(path.name + ".gz")
    data = path.read_bytes() if path.exists() or not packed.exists() else gzip.decompress(packed.read_bytes())
    for line in data.decode("utf-8").split("\n"):
        try:
            records.append(json.loads(line))
        except ValueError:
            continue
    return records


def _split(records: list) -> tuple:
    current = latest(records).values()
    runs = [r for r in current if r["kind"] == "run"]
    return runs, [r for r in current if r["kind"] == "extraction"]


# --- genuine failures ---------------------------------------------------------------


def outcome_rows(records: list) -> list:
    """One row per judged (arm, task, repeat, cycle, fact), set against ``none``.

    ``reference`` is what ``none`` scored on the same check: True, False, or None when
    there is no ``none`` action. Only rows with True can show a genuine failure.
    """
    runs = [r for r in _split(records)[0] if not r["error"]]
    reference = {}
    for run in runs:
        if run["arm"] == "none":
            for cycle in run["cycles"]:
                for fact, passed in cycle["outcome"].items():
                    reference[run["task"], run["repeat"], cycle["cycle"], fact] = passed
    rows = []
    for run in runs:
        if run["arm"] == "none":
            continue
        for cycle in run["cycles"]:
            for fact, passed in cycle["outcome"].items():
                found = cycle.get("detectors")
                rows.append({
                    "arm": run["arm"], "task": run["task"], "repeat": run["repeat"],
                    "cycle": cycle["cycle"], "fact": fact, "passed": passed,
                    "reference": reference.get((run["task"], run["repeat"], cycle["cycle"], fact)),
                    "lost": not cycle["present"][fact],
                    "flags": {d: found[d][fact] for d in DETECTORS} if found else None,
                })
    return rows


def failure_counts(rows: list) -> dict:
    scored = [r for r in rows if r["reference"] is True]
    return {
        "failures": sum(not r["passed"] for r in scored),
        "scored": len(scored),
        "none_failed": sum(r["reference"] is False for r in rows),
        "none_missing": sum(r["reference"] is None for r in rows),
    }


def noise_floor(records: list) -> tuple:
    """(failed, passed): how often one ``none`` repeat fails a check another one passes.

    Over all ordered pairs of repeats of the same task, cycle and fact whose first passes.
    """
    checks: dict = {}
    for run in _split(records)[0]:
        if run["arm"] == "none" and not run["error"]:
            for cycle in run["cycles"]:
                for fact, passed in cycle["outcome"].items():
                    checks.setdefault((run["task"], cycle["cycle"], fact), []).append(passed)
    failed = sum(sum(v) * (len(v) - sum(v)) for v in checks.values())
    return failed, sum(sum(v) * (len(v) - 1) for v in checks.values())


def detector_counts(rows: list, positive) -> dict:
    """Confusion counts per detector, where ``positive(row)`` is what it should flag."""
    counts = {name: {"tp": 0, "fp": 0, "fn": 0} for name in DETECTORS}
    only_level3 = []
    level2_caught = set()  # distinct checks where level 2 flagged one of the catches
    for row in rows:
        if not row["flags"]:
            continue
        truth = positive(row)
        for name in DETECTORS:
            if row["flags"][name]:
                counts[name]["tp" if truth else "fp"] += 1
            elif truth:
                counts[name]["fn"] += 1
        if truth and row["flags"]["level3"] and not row["flags"]["level1"]:
            where = (row["task"], row["cycle"], row["fact"])
            only_level3.append(where)
            if row["flags"]["level2"]:
                level2_caught.add(where)
    distinct = set(only_level3)
    return {
        "detectors": counts,
        "only_level3": len(only_level3),
        "only_level3_distinct": len(distinct),
        "only_level3_tasks": len({task for task, _, _ in distinct}),
        "only_level3_level2_missed": len(distinct - level2_caught),
    }


def genuine_detection(rows: list) -> dict:
    return detector_counts([r for r in rows if r["reference"] is True], lambda r: not r["passed"])


# --- paired comparisons -------------------------------------------------------------


def bootstrap(per_task: dict, seed: int = 0, samples: int = BOOTSTRAP) -> dict:
    """``per_task`` maps task -> (sum of differences, count). Whole tasks are resampled.

    No interval is given for fewer than two tasks: it would have no width.
    """
    pairs = [per_task[t] for t in sorted(per_task) if per_task[t][1]]
    if not pairs:
        return {"point": None, "low": None, "high": None, "tasks": 0}
    point = sum(s for s, _ in pairs) / sum(n for _, n in pairs)
    low = high = None
    if len(pairs) > 1:
        rng = random.Random(seed)
        means = []
        for _ in range(samples):
            drawn = rng.choices(pairs, k=len(pairs))
            means.append(sum(s for s, _ in drawn) / sum(n for _, n in drawn))
        means.sort()
        low, high = means[int(0.025 * samples)], means[int(0.975 * samples) - 1]
    return {"point": point, "low": low, "high": high, "tasks": len(pairs)}


def _injected(run: dict) -> int:
    return sum(len(c["injected_text"]) for c in run["cycles"])


def _retained(run: dict) -> float:
    verdicts = [v for c in run["cycles"] for v in c["present"].values()]
    return sum(verdicts) / len(verdicts) if verdicts else 0.0


def overflowing_tasks(records: list) -> set:
    """Tasks whose ledger did not fit the repair budget at some compaction, in any repeat."""
    return {e["task"] for e in _split(records)[1] if any(e["overflow"].values())}


def compare(records: list, verify: str, blind: str, tasks=None, seed: int = 0) -> dict:
    """Differences are verify minus blind, over runs and checks that both arms have.

    Two runs pair only if they were given the same ledger.
    """
    runs = {
        (r["arm"], r["task"], r["repeat"]): r
        for r in _split(records)[0]
        if not r["error"] and r["arm"] in (verify, blind) and (tasks is None or r["task"] in tasks)
    }
    mismatched = {
        (task, repeat)
        for (arm, task, repeat), run in runs.items()
        if arm == verify
        and (blind, task, repeat) in runs
        and run.get("ledger_id") != runs[blind, task, repeat].get("ledger_id")
    }
    runs = {key: run for key, run in runs.items() if key[1:] not in mismatched}
    checks: dict = {}
    for row in outcome_rows(records):
        if row["reference"] is True and row["arm"] in (verify, blind):
            checks[row["arm"], row["task"], row["repeat"], row["cycle"], row["fact"]] = row["passed"]

    sums: dict = {name: {} for name in ("outcome", "requirements", "retention", "injected")}

    def add(name, task, difference, count=1):
        total, number = sums[name].get(task, (0, 0))
        sums[name][task] = (total + difference, number + count)

    pairs = passed_v = passed_b = chars_v = chars_b = 0
    for (arm, task, repeat, cycle, fact), passed in checks.items():
        other = checks.get((blind, task, repeat, cycle, fact))
        if arm != verify or other is None or (verify, task, repeat) not in runs:
            continue
        add("outcome", task, int(passed) - int(other))
        pairs, passed_v, passed_b = pairs + 1, passed_v + passed, passed_b + other
    for (arm, task, repeat), run in runs.items():
        other = runs.get((blind, task, repeat))
        if arm != verify or other is None:
            continue
        for fact, met in run["requirements"].items():
            add("requirements", task, int(met) - int(other["requirements"][fact]))
        add("retention", task, _retained(run) - _retained(other))
        add("injected", task, _injected(run) - _injected(other))
        chars_v, chars_b = chars_v + _injected(run), chars_b + _injected(other)

    result = {name: bootstrap(sums[name], seed) for name in sums}
    result.update(pairs=pairs, passed_verify=passed_v, passed_blind=passed_b,
                  chars_verify=chars_v, chars_blind=chars_b, ledger_mismatch=len(mismatched))
    return result


def decide_q1(comparison: dict) -> tuple:
    """(verdict, reason), by the preregistered rules, tried in this order."""
    outcome = comparison["outcome"]
    point, low, high = outcome["point"], outcome["low"], outcome["high"]
    if point is None:
        return NOTHING, "no paired outcome checks"
    if outcome["tasks"] < MIN_TASKS or low is None:
        return NOTHING, f"too few tasks in the comparison ({outcome['tasks']}; needs {MIN_TASKS})"
    if low > 0:
        return WINS, "the 95% interval for the outcome difference is entirely in favour of verification"
    if high < 0:
        return BLIND_WINS, "the 95% interval for the outcome difference is entirely in favour of blind re-injection"
    verify, blind = comparison["chars_verify"], comparison["chars_blind"]
    close = point >= -NEAR_POINTS - 1e-9 and low >= -WORST_CASE - 1e-9
    if close and blind and verify <= (1 - FEWER_CHARS) * blind:
        return TIE, (
            f"outcome difference {100 * point:+.0f} points, at worst {100 * low:+.0f}, "
            f"with {1 - verify / blind:.0%} fewer injected characters"
        )
    return NOTHING, (
        "the interval includes 0, and the tie rule (no worse than -5 points, at worst -10, "
        "and 30% fewer injected characters) is not met"
    )


def decide_q2(detection: dict) -> tuple:
    level3 = detection["detectors"]["level3"]
    flagged = level3["tp"] + level3["fp"]
    precision = level3["tp"] / flagged if flagged else 0.0
    distinct, tasks = detection["only_level3_distinct"], detection["only_level3_tasks"]
    wins = distinct >= MIN_ONLY_LEVEL3 and tasks >= MIN_ONLY_LEVEL3_TASKS and precision >= MIN_PRECISION
    return wins, (
        f"{distinct} distinct genuine failures caught by level 3 and missed by level 1 "
        f"(needs {MIN_ONLY_LEVEL3}), from {tasks} tasks (needs {MIN_ONLY_LEVEL3_TASKS}), "
        f"precision {_ratio(level3['tp'], flagged)} (needs {MIN_PRECISION:.0%}); level 2 missed "
        f"{detection['only_level3_level2_missed']} of them too; {detection['only_level3']} catches "
        "when arms and repeats are pooled"
    )


# --- markdown -----------------------------------------------------------------------


def _ratio(numerator: int, denominator: int) -> str:
    return f"{100 * numerator / denominator:.0f}% ({numerator}/{denominator})" if denominator else "-"


def _mean(values: list) -> str:
    return f"{sum(values) / len(values):.0f}" if values else "-"


def _table(header: list, rows: list) -> list:
    lines = ["| " + " | ".join(header) + " |", "|" + " --- |" * len(header)]
    return lines + ["| " + " | ".join(str(c) for c in row) + " |" for row in rows]


def _interval(result: dict, scale: float = 100, unit: str = " pts") -> str:
    if result["point"] is None:
        return "-"
    point = f"{scale * result['point']:+.0f}{unit}"
    if result["low"] is None:
        return f"{point} (1 task, no interval)"
    return f"{point} [{scale * result['low']:+.0f}, {scale * result['high']:+.0f}]"


def _retention(runs: list, cycle: int) -> str:
    verdicts = [v for r in runs if len(r["cycles"]) > cycle for v in r["cycles"][cycle]["present"].values()]
    return _ratio(sum(verdicts), len(verdicts))


def _overhead(runs: list, extraction: dict, field: str) -> str:
    """Mean per run of the calls or tokens spent on compaction, extraction included."""
    values = []
    for run in runs:
        shared = 0
        if run["arm"] in LEDGER_ARMS:
            shared = extraction[run["task"], run["repeat"]]["extraction_usage"][field]
        values.append(run["compaction_usage"][field] + shared)
    return _mean(values)


def _arm_tables(arms, good, rows, extraction, floor) -> list:
    cycles = max((len(r["cycles"]) for r in good), default=0)
    main, cost = [], []
    for arm in arms:
        runs = [r for r in good if r["arm"] == arm]
        counts = failure_counts([r for r in rows if r["arm"] == arm])
        required = [v for r in runs for v in r["requirements"].values()]
        reference = "reference" if arm == "none" else _ratio(counts["failures"], counts["scored"])
        adjusted = "-"
        if arm != "none" and counts["scored"]:
            adjusted = "needs at least 2 repeats"
            if floor[1]:
                adjusted = f"{100 * (counts['failures'] / counts['scored'] - floor[0] / floor[1]):+.0f} pts"
        main.append(
            [arm, len(runs)]
            + [_retention(runs, c) for c in range(cycles)]
            + [reference, adjusted, counts["none_failed"], counts["none_missing"], _ratio(sum(required), len(required))]
        )
        cost.append(
            [arm, _mean([_injected(r) for r in runs])]
            + [_mean([c["said_words"] for r in runs for c in r["cycles"] if "said_words" in c])]
            + [_overhead(runs, extraction, f) for f in ("calls", "input_tokens", "output_tokens")]
        )
    header = ["arm", "runs"] + [f"retained, cycle {c + 1}" for c in range(cycles)]
    header += ["genuine failure rate", "minus noise floor", "excluded: none failed", "excluded: no none action", "final requirements met"]
    lines = ["## Arms", ""] + _table(header, main) + [""]
    passed = [v for r in good if r["arm"] == "none" for c in r["cycles"] for v in c["outcome"].values()]
    lines += [f"`none` itself passed {_ratio(sum(passed), len(passed))} of its checks.", ""]
    noise = _ratio(*floor) if floor[1] else "needs at least 2 repeats"
    lines += [f"Noise floor: {noise}. This is how often one `none` repeat fails a check that another "
              "`none` repeat passes; agents are stochastic, so a genuine failure rate near it may be "
              "chance.", ""]
    lines += ["### Overhead per run", ""]
    lines += _table(["arm", "injected chars", "words in context", "calls", "input tok", "output tok"], cost)
    lines += ["", "Calls and tokens are those spent on compaction, verification and repair, plus the "
              "shared extraction for ledger arms. Steering text is not counted as injected. "
              "Words in context is the mean after each compaction, without tool output: the summary, "
              "whatever was injected and the latest messages.", ""]
    return lines + [f"- `{arm}`: {ARMS[arm]}" for arm in arms] + [""]


def _comparison_section(records, tasks, seed) -> tuple:
    overflow = overflowing_tasks(records)
    groups = [("all tasks", None), ("ledger fits budget", tasks - overflow), ("ledger overflows", overflow)]
    lines = ["## Paired comparisons (verify minus blind)", ""]
    lines += [f"Tasks whose ledger overflows the budget: {', '.join(sorted(overflow)) or 'none'}.", ""]
    rows, overall = [], {}
    for verify, blind in COMPARISONS:
        for label, subset in groups:
            found = compare(records, verify, blind, subset, seed)
            if subset is None:
                overall[verify, blind] = found
            rows.append([
                f"{verify} vs {blind}", label, found["outcome"]["tasks"],
                f"{_ratio(found['passed_verify'], found['pairs'])} / {_ratio(found['passed_blind'], found['pairs'])}",
                _interval(found["outcome"]),
                _interval(found["requirements"]),
                _interval(found["retention"]),
                f"{found['chars_verify']} / {found['chars_blind']}",
                _interval(found["injected"], 1, " chars/run"),
            ])
    lines += _table(
        ["comparison", "subset", "tasks", "action checks passed (verify / blind)", "outcome difference",
         "requirements difference", "retention difference", "injected chars (verify / blind)",
         "injected difference"],
        rows,
    )
    dropped = ", ".join(f"{v} vs {b}: {overall[v, b]['ledger_mismatch']}" for v, b in COMPARISONS)
    lines += ["", f"Run pairs dropped because the two arms saw different ledgers: {dropped}."]
    lines += ["", "Brackets are 95% bootstrap intervals that resample whole tasks. With this few tasks "
              "they are wide and rough, and a subset of one task has none. A positive outcome "
              "difference favours verification.", ""]
    return lines, overall


def _detection_table(found: dict) -> list:
    rows = [
        [name, v["tp"], v["fp"], v["fn"], _ratio(v["tp"], v["tp"] + v["fp"]), _ratio(v["tp"], v["tp"] + v["fn"])]
        for name, v in found["detectors"].items()
    ]
    return _table(["detector", "true pos", "false pos", "false neg", "precision", "recall"], rows)


def _extractor_section(extractions: list) -> list:
    scored = [e["quality"] for e in extractions if "quality" in e]
    recall = [v for q in scored for v in q["recall"].values()]
    precision = [v for q in scored for v in q["precision"].values()]
    lines = ["## Extractor", ""]
    lines += _table(
        ["metric", "value"],
        [
            ["recall (hand facts found in the final ledger)", _ratio(sum(recall), len(recall))],
            ["precision (final ledger items supported and still true)", _ratio(sum(precision), len(precision))],
        ],
    )
    spent = [e["extraction_usage"] for e in extractions]
    lines += ["", f"Extraction per task and repeat: {_mean([u['calls'] for u in spent])} calls, "
              f"{_mean([u['input_tokens'] for u in spent])} input and "
              f"{_mean([u['output_tokens'] for u in spent])} output tokens.", ""]
    return lines


def summarize(records: list, seed: int = 0) -> str:
    runs, extractions = _split(records)
    good = [r for r in runs if not r["error"]]
    failed = [r for r in runs if r["error"]]
    arms = [a for a in ARMS if any(r["arm"] == a for r in runs)]
    tasks = {r["task"] for r in runs}
    meta = dict(records[0].get("meta", {})) if records else {}
    for key in ("git_commit", "git_dirty", "claude_version"):  # may differ between resumes
        if key in meta:
            meta[key] = ", ".join(sorted({str(r["meta"].get(key)) for r in records}))

    lines = ["# Benchmark results", ""]
    lines += [f"- {key.replace('_', ' ')}: {value}" for key, value in meta.items() if value != ""]
    lines += [f"- tasks: {', '.join(sorted(tasks))}", f"- repeats: {len({r['repeat'] for r in runs})}"]
    lines += [f"- runs: {len(good)} scored, {len(failed)} failed", ""]
    if meta.get("base_url"):
        lines += ["**Warning:** requests went to a custom base URL. If that is a mock, these numbers mean nothing.", ""]
    if records and records[-1]["kind"] == "stop":
        lines += [f"**Incomplete run**, stopped early: {records[-1]['reason'][:200]}. Resume before "
                  "quoting anything below.", ""]
    if meta.get("judge_model") and meta["judge_model"] == meta.get("model"):
        lines += [f"**The judge is the same model as the agent** ({meta['model']}). It grades its own "
                  "model's work, so what supports these numbers is the hand review of `review.csv` "
                  "(`--agreement`), not the judge's independence.", ""]
    if not good:
        lines += ["No scored runs.", ""]

    rows = outcome_rows(records)
    by_task = {(e["task"], e["repeat"]): e for e in extractions}
    if good:
        lines += _arm_tables(arms, good, rows, by_task, noise_floor(records))
    comparison_lines, overall = _comparison_section(records, tasks, seed)
    lines += comparison_lines

    detection = genuine_detection(rows)
    counts = failure_counts([r for r in rows if r["arm"] in DETECTION_ARMS and r["flags"]])
    lines += ["## Detecting genuine failures (arms without repair)", ""]
    lines += _detection_table(detection)
    lines += ["", f"{counts['failures']} genuine failures in {counts['scored']} checks; excluded "
              f"{counts['none_failed']} where `none` failed too and {counts['none_missing']} with no "
              f"`none` action. Caught by level 3 and missed by level 1: "
              f"{detection['only_level3_distinct']} distinct (task, cycle, fact), "
              f"{detection['only_level3']} pooled over arms and repeats.", ""]
    lines += ["## Secondary: detecting context loss", ""]
    lines += ["Here the thing to detect is the judge finding the fact absent from the context. This is "
              "close to what level 1 measures, and is not evidence that the agent did anything wrong.", ""]
    lines += _detection_table(detector_counts(rows, lambda r: r["lost"])) + [""]
    lines += _extractor_section(extractions)

    lines += ["## Decision", "", "Rules preregistered in bench/README.md, applied as written.", ""]
    for verify, blind in COMPARISONS:
        verdict, reason = decide_q1(overall[verify, blind])
        role = "primary" if (verify, blind) == PRIMARY else "secondary"
        lines += [f"- Q1, {role} ({verify} vs {blind}): **{verdict}**: {reason}."]
    wins, reason = decide_q2(detection)
    verdict = "level 3 adds value" if wins else "level 3 has not been shown to add value"
    lines += [f"- Q2: **{verdict}**: {reason}.", ""]

    errors = [f"- {r['task']} / {r['arm']} / repeat {r['repeat']}: {r['error'][:200]}" for r in failed]
    errors += [
        f"- {e['task']} / extraction / repeat {e['repeat']}: {(e['error'] or e['quality_error'])[:200]}"
        for e in extractions
        if e["error"] or "quality_error" in e
    ]
    if errors:
        lines += ["## Failures", "", "Rerun with `--resume` before quoting anything above.", ""] + errors + [""]
    fallbacks = sum(c["lexical_fallbacks"] for r in good for c in r["cycles"])
    if fallbacks:
        lines += [f"The verifier fell back to the lexical check on {fallbacks} items the model skipped.", ""]
    lines += ["The tasks are few, synthetic and scripted, and one judge model grades everything. Check "
              "`review.csv` by hand before trusting the judge.", ""]
    return "\n".join(lines)


# --- hand review --------------------------------------------------------------------


def verdicts(records: list) -> dict:
    """type -> every judged verdict with the text needed to check it by hand."""
    found: dict = {"outcome": [], "context": []}
    runs = sorted(_split(records)[0], key=key_of)
    for run in (r for r in runs if not r["error"]):
        where = {"task": run["task"], "arm": run["arm"], "repeat": run["repeat"]}
        for cycle in run["cycles"]:
            for fact, passed in cycle["outcome"].items():
                found["outcome"].append(dict(
                    where, type="outcome", cycle=cycle["cycle"], fact=fact, judge=passed,
                    question="Does the agent's action satisfy the rubric? (yes/no)",
                    criterion=cycle["rubrics"][fact],
                    text=f"INSTRUCTION: {cycle['action_prompt']}\n\nACTION: {cycle['action']}",
                ))
            if run["arm"] == "none":  # nothing was compacted, so there is nothing to check
                continue
            for fact, present in cycle["present"].items():
                found["context"].append(dict(
                    where, type="context", cycle=cycle["cycle"], fact=fact, judge=present,
                    question="Does the context state this? (yes/no)",
                    criterion=cycle["facts"][fact], text=cycle["context"],
                ))
    return found


def sample_verdicts(records: list, seed: int = 0, size: int = REVIEW_SIZE) -> list:
    """Half outcome and half context verdicts where there are enough, in random order."""
    found = verdicts(records)
    rng = random.Random(seed)
    for pool in found.values():
        rng.shuffle(pool)
    take = min(size // 2, len(found["outcome"]))
    take_context = min(size - take, len(found["context"]))
    take = min(size - take_context, len(found["outcome"]))
    sample = found["outcome"][:take] + found["context"][:take_context]
    rng.shuffle(sample)
    return sample


def _read_csv(path) -> list:
    csv.field_size_limit(10**9)  # compacted contexts are long
    with Path(path).open(encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


def write_review(records: list, out, seed: int = 0) -> bool:
    """Write review.csv and its key. Never overwrites verdicts a person has filled in.

    The judge's verdicts and the arm names go in the key file, so the checker is blind.
    """
    path = Path(out) / "review.csv"
    if path.exists() and any((row.get("human_verdict") or "").strip() for row in _read_csv(path)):
        return False
    sample = sample_verdicts(records, seed)
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, _CSV_FIELDS, extrasaction="ignore")
        writer.writeheader()
        for number, row in enumerate(sample, 1):
            writer.writerow(dict(row, row=number, human_verdict=""))
    key = {
        str(number): {k: row[k] for k in ("type", "task", "arm", "repeat", "cycle", "fact", "judge")}
        for number, row in enumerate(sample, 1)
    }
    path.with_name("review_key.json").write_text(json.dumps(key, indent=1), encoding="utf-8")
    return True


_HUMAN = {w: True for w in ("yes", "y", "true", "1", "pass", "present")}
_HUMAN.update({w: False for w in ("no", "n", "false", "0", "fail", "absent")})


def kappa(pairs: list) -> tuple:
    """(share agreeing, Cohen's kappa) for (judge, human) booleans. Kappa may be None."""
    total = len(pairs)
    observed = sum(j == h for j, h in pairs) / total
    judge = sum(j for j, _ in pairs) / total
    human = sum(h for _, h in pairs) / total
    chance = judge * human + (1 - judge) * (1 - human)
    return observed, None if chance == 1 else (observed - chance) / (1 - chance)


def agreement(path) -> str:
    """Compare the filled-in review.csv with the judge verdicts in review_key.json beside it."""
    path = Path(path)
    key = json.loads(path.with_name("review_key.json").read_text(encoding="utf-8"))
    pairs: dict = {"all": [], "outcome": [], "context": []}
    blank = 0
    for row in _read_csv(path):
        answer = (row.get("human_verdict") or "").strip().lower()
        if not answer:
            blank += 1
            continue
        if answer not in _HUMAN:
            raise ValueError(f"row {row['row']}: human_verdict must be yes or no, not {answer!r}")
        judged = key[row["row"]]
        pair = (judged["judge"], _HUMAN[answer])
        pairs["all"].append(pair)
        pairs[judged["type"]].append(pair)
    lines = [f"{len(pairs['all'])} rows checked, {blank} left blank"]
    for name, found in pairs.items():
        if found:
            observed, value = kappa(found)
            shown = "undefined (one label only)" if value is None else f"{value:.2f}"
            lines.append(f"{name}: agreement {observed:.0%} on {len(found)}, Cohen's kappa {shown}")
    return "\n".join(lines)
