# Benchmark

**Results:** [`results/published`](results/published), from one run on 2026-12-25 (6 tasks, 11 arms,
3 repeats, 4,579 model calls, no failed runs). By the rules below:

- **Q1, primary: a cheaper tie.** `verify_repair` matches `steer_reinject` with 44% less injected
  text (-1 point, 95% interval -4 to +2).
- **Q1, secondary: verification wins.** `verify_only` beats `reinject_all` by 3 points (+1 to +4).
- **Q2: level 3 adds value.** It caught 7 distinct failures that level 1 missed, in 3 tasks, with
  precision 65%. It works as an addition to level 1, because it caught 31% of all failures and level 1
  caught 89%. Most failures came from `truncation`, where nearly everything is lost. Level 1 here is word matching
  alone, while the library uses a model-backed check by default.

After seeing these results we turned the keep-list off by default. `verify_repair` was the default
when the rules were written; `verify_only` is the default now.

The benchmark asks two questions:

- **Q1.** Does verify-and-repair beat blindly re-injecting the whole ledger?
- **Q2.** Does the level 3 behavior check catch real post-compaction failures that the
  level 1 presence check misses?

Scripted long tasks with hand-written facts are compacted several times. At every
compaction point each arm is asked to act, and the action is graded.

A separate test with Claude Code's real `/compact` is in [`real_compact`](real_compact/README.md).

## Arms

| Arm | Summary steered by the ledger | After compaction |
| --- | --- | --- |
| `summarization` | no | nothing |
| `steer_only` | yes | nothing |
| `reinject_all` | no | the whole ledger, unchecked |
| `steer_reinject` | yes | the whole ledger, unchecked |
| `verify_only` | no | what verification finds missing (the default now) |
| `verify_repair` | yes | what verification finds missing (the default when the run was made) |

All six summarize and keep the latest messages (`--keep-last`). Blind re-injection and
repair share one budget, one block format and one injection point. The other arms are
`none` (no compaction, the reference), `truncation`, `observation_masking`,
`structured_state` and `checkpoint_restore`.

Every summary (and checkpoint) is asked to stay within the same word limit: `--summary-ratio`,
by default 12% of the words the user and assistant say in the task. The scripted dialogue is
short, so without a limit a "summary" can hold nearly all of it and nothing is compacted: in a
pilot, about 5,200 characters for 6,000 of dialogue. The limit was chosen by how much the plain
`summarization` arm loses, before any ledger arm was run with a limit. In one repeat of all six
tasks that arm still held 76% (107/140) of the facts after the last compaction at 25%, and 44%
(62/140) at 12%. This makes the benchmark a test of heavy compaction, which loses more than a typical summary.
Models can overshoot the limit, so `summary.md` also gives the words left in context.

The pilots also led to changes in the extractor prompt and the keep-list wording. They used the
same tasks, so extractor recall here may be better than on conversations it was not tuned on.

The ledger is extracted once per task and repeat, from the scripted turns only, and the
five ledger arms read the same snapshots. Extraction calls are recorded once and added
to each ledger arm's overhead.

## Metrics

- **Genuine failure:** the arm's action fails a fact's rubric and the `none` action for
  the same task, repeat and cycle passes it. Checks that `none` fails are excluded for
  every arm, pass or fail, as are checks with no `none` action; both are counted.
- **Noise floor:** agents are stochastic, so `none` can disagree with itself. Over all
  ordered pairs of repeats of the same task, cycle and fact whose first passes, the share
  whose second fails. Each arm's failure rate is also shown minus this floor. It needs at
  least 2 repeats, so use `--repeats 2` or more.
- **Context retention** per cycle: the judge finds the fact stated in the context.
- **Final requirements met:** the answer to the final prompt.
- **Injected characters, calls and tokens.**
- **Detectors** (compacted arms without repair, facts with rubrics): level 1 presence and
  level 2 probe on the context, level 3 behavior on the action, scored by precision and
  recall against genuine failures. They see the fact texts and never the rubrics. A secondary table
  scores them against context loss, which is close to what level 1 measures by
  construction.
- **Extractor:** recall of the hand facts, and precision, the share of final ledger items
  that the transcript supports and that are still true.
- **Paired comparisons:** `verify_repair` vs `steer_reinject` and `verify_only` vs
  `reinject_all`, over checks both arms have in runs that were given the same ledger, split by whether the task's ledger ever
  overflowed its budget. 95% percentile intervals from 10,000 seeded bootstrap
  resamples of whole tasks. With this few tasks they are wide and rough.

## Preregistered decision rules

Fixed before any result exists. `summary.md` applies them mechanically.

**Q1.** The difference is the share of action checks passed, verify minus blind, with its
95% interval. The first rule that applies gives the verdict. All need at least 4 tasks in
the comparison.

1. **verification wins:** the interval excludes 0 in favour of verification.
2. **blind re-injection wins:** the interval excludes 0 the other way.
3. **verification matches blind re-injection with less injected text** (a cheaper tie, not
   a win): the difference is no worse than -5 points, the interval's lower bound is no
   worse than -10 points, and verification injects at least 30% fewer characters.

Otherwise: **no advantage shown**. The primary comparison is `verify_repair` vs
`steer_reinject` over all tasks; the other comparison is secondary and the budget splits
are descriptive.

**Q2** is "level 3 adds value" only if level 3 catches at least 3 distinct (task, cycle,
fact) genuine failures that level 1 misses, from at least 2 different tasks, with
precision of at least 0.5. Catches and precision are taken over the arms without repair
and all repeats; a failure seen in several of them counts once. The summary also gives
the pooled count, and how many of the distinct failures level 2 never flagged in any of
the runs where level 3 caught them and level 1 did not.

## Running it

```bash
python bench/run.py --dry-run                          # upper bound on calls, by model
python bench/run.py --backend cli --limit 1            # one task, using your claude sign-in
python bench/run.py --backend api --repeats 3 --workers 4 --out bench/results/full
python bench/run.py --backend api --repeats 3 --workers 4 --out bench/results/full --resume
python bench/run.py --backend cli --repeats 3 --max-calls 1500 --out bench/results/full
python bench/run.py --report-only bench/results/published   # rebuild summary.md, no model calls
python bench/run.py --agreement bench/results/published/review.csv
```

`--backend api` needs `pip install anthropic` and `ANTHROPIC_API_KEY`; `cli` needs a
signed-in `claude`. Real runs cost money or plan usage, so check the dry run first.
`--model` (default `claude-haiku-5-5`) acts, compacts and detects; `--judge-model`
(default `claude-sonnet-5-6`) grades with prompts of its own.

If the judge is the same model as the agent (`--judge-model` equal to `--model`), the
summary says so, and the hand review below is then what supports the numbers.

Model calls time out after 300 seconds. A failed call is retried once after a short pause.
The run stops, saving nothing for the work it interrupted, when:

- `--max-calls N` model attempts have been made (exit 3). The cap covers agent and judge
  calls, failed ones included, and `--resume` counts the attempts already in `raw.jsonl`,
  so raise it to carry on. Retries inside the `claude` CLI itself are not visible.
- an error looks like a usage or rate limit, or 4 calls in a row fail (exit 4). A reply
  that arrives but is unusable is retried, and does not count towards either.

Ctrl+C (exit 130) and an unexpected error (exit 1) stop the same way: queued work is
cancelled, running calls finish and the outputs are written.

Each prints the command that resumes. `--resume` also refuses if the library or the
harness, judge or loader code has changed. Each record holds the git commit, whether the
tree was dirty and, for `cli`, the CLI version.

If extraction had to give up on any part of a transcript, the ledger is recorded as
failed, so it is never scored as if it were complete.

A run writes `raw.jsonl` (contexts, actions, ledgers and every verdict), `summary.md`,
`review.csv` and `review_key.json`. A failed step is recorded as failed. `--resume`
redoes only what is missing or failed, and refuses if the settings or a task changed.
Results are ignored by git, except what you put in `bench/results/published/`.

**Check the judge.** `review.csv` is a seeded sample of 60 verdicts, about half outcome
and half context (none's context is never compacted, so it is left out). The judge's verdicts and
the arm names are kept in `review_key.json`.
Fill in `human_verdict` with yes or no without opening the key, then run `--agreement`
for agreement and Cohen's kappa. A filled-in file is never overwritten.

In the published run the `human_verdict` column was filled in by Claude (Opus), blind to the key.
**No person has checked the verdicts.** Claude agreed with the judge on 59 of 60 verdicts (kappa 0.95). In `raw.jsonl.gz`
the account name in leaked temporary paths was replaced with `user`; nothing else was changed.

## Limits

- `none` and `observation_masking` keep the whole dialogue, about 400 words, which would fit in any
  context window. The benchmark measures what heavy compaction loses and leaves open when to compact.
- With `--backend cli`, the CLI tells the model today's date. Some answers in every arm argue that
  dates in the task have passed.
- The agent's turns are scripted. Actions taken at a compaction point are graded but not
  fed back, so one mistake cannot compound.
- The tasks are synthetic and few, and the tool output is filler, labelled as a stand-in in every
  arm so that agents do not argue with it.
- One judge model, from the same model family as the agents, grades everything.
- `checkpoint_restore` is our own emulation of the pattern, and no third-party plugin was tested.

## Adding a task

Add a JSON file to `bench/tasks/`: `turns` (each a `user` line, an `assistant` line and
optional `noise`, which expands into a long tool result), `facts` (`turn` is when the
fact appears, `until` when it stops holding), `compact_after`, one `actions` prompt per
compaction point, and `final`.

Optional:

- `repair_budget`: characters available to re-injection and repair (default 4000).
- On a fact, `checks`: `[{"cycle": 1, "rubric": "..."}]`. `cycle` counts compaction
  points from 1, the fact must hold then, and `rubric` says what the action at that point
  must do to respect the fact. Only facts with checks can show a genuine failure.
