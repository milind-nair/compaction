"""Turn raw run records into the markdown summary."""

from __future__ import annotations

from .harness import ARMS


def _ratio(numerator: int, denominator: int) -> str:
    return f"{100 * numerator / denominator:.0f}% ({numerator}/{denominator})" if denominator else "-"


def _mean(values: list) -> str:
    return f"{sum(values) / len(values):.0f}" if values else "-"


def _table(header: list, rows: list) -> list:
    lines = ["| " + " | ".join(header) + " |", "|" + " --- |" * len(header)]
    return lines + ["| " + " | ".join(str(c) for c in row) + " |" for row in rows]


def _retention(runs: list, cycle: int) -> str:
    verdicts = [v for r in runs if len(r["cycles"]) > cycle for v in r["cycles"][cycle]["present"].values()]
    return _ratio(sum(verdicts), len(verdicts))


def repair_counts(records: list) -> dict:
    lost = recovered = injected = needless = dropped = 0
    for record in records:
        for cycle in record["cycles"]:
            before = cycle.get("present_before_repair")
            if before is None:
                continue
            gone = [key for key, found in before.items() if not found]
            lost += len(gone)
            recovered += sum(cycle["present"][key] for key in gone)
            injected += len(cycle["injected"])
            needless += len(cycle["needless"])
            dropped += cycle["budget_dropped"]
    return {"lost": lost, "recovered": recovered, "injected": injected, "needless": needless, "dropped": dropped}


def detection_counts(records: list) -> dict:
    """Confusion counts for each detector, with a lost fact as the positive case."""
    names = ("level1", "level3", "level1 or level3")
    counts = {name: {"tp": 0, "fp": 0, "fn": 0} for name in names}
    extra = 0
    for record in records:
        for cycle in record["cycles"]:
            for row in (cycle.get("detection") or {}).get("facts", {}).values():
                flags = (row["level1"], row["level3"], row["level1"] or row["level3"])
                for name, flagged in zip(names, flags):
                    if flagged:
                        counts[name]["tp" if row["lost"] else "fp"] += 1
                    elif row["lost"]:
                        counts[name]["fn"] += 1
                extra += row["lost"] and row["level3"] and not row["level1"]
    return {"detectors": counts, "caught_only_by_level3": extra}


def summarize(records: list, meta: dict) -> str:
    good = [r for r in records if not r["error"]]
    failed = [r for r in records if r["error"]]
    arms = [a for a in ARMS if any(r["arm"] == a for r in records)]
    cycles = max((len(r["cycles"]) for r in good), default=0)

    lines = ["# Benchmark results", ""]
    lines += [f"- {key.replace('_', ' ')}: {value}" for key, value in meta.items()]
    if meta.get("base_url"):
        lines += ["", "**Warning:** requests went to a custom base URL. If that is a mock, these numbers mean nothing."]
    lines += [f"- runs: {len(good)} scored, {len(failed)} failed", ""]

    lines += ["## Retention and task success", ""]
    rows = []
    for arm in arms:
        runs = [r for r in good if r["arm"] == arm]
        required = [v for r in runs for v in r["requirements"].values()]
        usage = [r["compaction_usage"] for r in runs]
        rows.append(
            [arm, len(runs)]
            + [_retention(runs, c) for c in range(cycles)]
            + [
                _ratio(sum(r["success"] for r in runs), len(runs)),
                _ratio(sum(required), len(required)),
                _mean([u["calls"] for u in usage]),
                _mean([u["input_tokens"] for u in usage]),
                _mean([u["output_tokens"] for u in usage]),
            ]
        )
    header = ["arm", "runs"] + [f"retained, cycle {c + 1}" for c in range(cycles)]
    header += ["tasks fully correct", "requirements met", "calls/run", "input tok/run", "output tok/run"]
    lines += _table(header, rows) if rows else ["No scored runs."]
    lines += ["", "Calls and tokens are those spent on compaction, extraction, verification and repair; "
              "compare `verify_repair` with `summarization` for the layer's overhead.", ""]
    lines += [f"- `{arm}`: {ARMS[arm]}" for arm in arms]

    repaired = [r for r in good if r["arm"] == "verify_repair"]
    if repaired:
        c = repair_counts(repaired)
        recall = [v for r in repaired for v in r["extractor_recall"].values()]
        lines += ["", "## Repair", ""]
        lines += _table(
            ["metric", "value"],
            [
                ["recovery rate (lost facts present after repair)", _ratio(c["recovered"], c["lost"])],
                ["false repair rate (injected items already present)", _ratio(c["needless"], c["injected"])],
                ["items dropped by the repair budget", c["dropped"]],
                ["extractor recall (facts found in the final ledger)", _ratio(sum(recall), len(recall))],
            ],
        )

    detection = detection_counts(good)
    if any(sum(v.values()) for v in detection["detectors"].values()):
        lines += ["", "## Detecting lost facts: level 1 against level 3", ""]
        rows = [
            [name, v["tp"], v["fp"], v["fn"], _ratio(v["tp"], v["tp"] + v["fp"]), _ratio(v["tp"], v["tp"] + v["fn"])]
            for name, v in detection["detectors"].items()
        ]
        lines += _table(["detector", "true pos", "false pos", "false neg", "precision", "recall"], rows)
        lines += ["", f"Losses that level 3 caught and level 1 missed: {detection['caught_only_by_level3']}.",
                  "A loss is the judge finding the hand-written fact absent from the compacted context."]

    if failed:
        lines += ["", "## Failed runs", ""]
        lines += [f"- {r['task']} / {r['arm']}: {r['error'][:200]}" for r in failed]
    lines += ["", "The tasks are few and scripted, and one model judges everything. Read differences "
              "of a few points as noise and check the raw records.", ""]
    return "\n".join(lines)
