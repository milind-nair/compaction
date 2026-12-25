# Benchmark

Scripted long tasks with hand-written critical facts, compacted three times each.
Every arm sees the same turns, uses the same model and is scored by the same judge.
Ground truth is the hand-written facts, never the extracted ledger.

```bash
python bench/run.py --backend api --dry-run          # call estimate, no model calls
python bench/run.py --backend cli --limit 1          # one task, using your claude sign-in
python bench/run.py --backend api --repeats 3 --out bench/results/full
```

`--backend api` needs `pip install anthropic` and `ANTHROPIC_API_KEY`; `cli` needs a
signed-in `claude`. Real runs cost money or plan usage, so check the estimate first.
Each run writes `raw.jsonl` (compacted contexts, answers and every verdict) and
`summary.md`.

| Arm | What it does |
| --- | --- |
| `none` | No compaction; the upper bound |
| `truncation` | Keeps only the latest messages |
| `observation_masking` | Blanks older tool results |
| `summarization` | Model-written summary |
| `structured_state` | Summary as fixed state fields |
| `checkpoint_restore` | Open-loop checkpoint and restore. This is our emulation of the pattern, not a third-party plugin |
| `verify_repair` | Summarization plus this project's verify-and-repair layer |

Metrics: fact retention per cycle, task success (the final answer against the facts),
recovery rate, false repair rate, extractor recall, calls and tokens, and how well the
level 1 (presence) and level 3 (behavior) checks detect facts the judge finds missing.
The facts serve as the items for both checks, so extraction errors do not affect that
comparison.

Limits: the agent's turns are scripted, so only compaction, the next actions and the
final answer vary by arm; four tasks is a small sample; one model judges everything.
No results are published here until the benchmark has been run against a real model.

## Adding a task

Add a JSON file to `bench/tasks/`: `turns` (each a `user` line, an `assistant` line and
optional `noise`, which expands into a long tool result), `facts` (`turn` is when the
fact appears, `until` when it stops holding), `compact_after`, one `actions` prompt per
compaction point, and `final`.
