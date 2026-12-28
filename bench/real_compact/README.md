# With and without the plugin, on Claude Code's real `/compact`

The main benchmark uses our own summarizer with a tight word limit. This test uses the real
`claude` CLI, its real `/compact`, and the plugin's real hooks.

This tested the plugin's ledger, an earlier feature that was removed after version 0.2.0. The runner
needs that version: check out `675ab55` to use it. `--report` works on any version.

## Result: no difference shown

| | Required facts right in the answers | Current facts stated in the context |
| --- | --- | --- |
| No compaction | 94% | |
| Plain `/compact` | 92% | 81% |
| `/compact` with the plugin | 93% | 87% |

- Plugin minus plain, on the answers: **+1.1 points [-0.6, +3.3]**. After the first compaction +1.9
  [-0.9, +5.3], after the second +0.3 [-1.3, +2.3].
- Plain `/compact` was within 2 points of no compaction, so there was little left to gain.
- The plugin left more facts in the context: +6.0 points [+2.9, +9.5]. This interval was not planned.
- The plugin made about 93 extra small-model calls per session of 80 turns.
- The agent looked something up in 2 of 36 answers with the plugin and in none without it.
- The judge left at most 9 of 335 items without a verdict.

[`results/summary.md`](results/summary.md) has the tables. `results/raw.jsonl.gz` has every prompt,
answer, summary, repair and verdict, with local paths removed. `python bench/real_compact/run.py
--report bench/real_compact/results` rebuilds the tables.

**Checking the judge.** Claude graded 44 verdicts without seeing the arm or the verdict, half of them
from facts the judge had failed, using the passages closest to each fact. It agreed on 40, and the
judge was the stricter one in the other 4 (`results/review.json`). No person has checked them.

**Limits.** The test used six scripted projects in three sessions, with one small model in every role
and model-written tool output. It cannot rule out a small benefit, or a larger one in much longer sessions.

## Method

- Six projects of 40 scripted turns, written by agents that did not see the plugin or know what
  was tested. The extractor was never tuned on them. Two projects at a time share one session, in
  blocks of five turns, so a session has 80 turns.
- The tool outputs in `projects/outputs.json` were written by Haiku from the scripts alone (`outputs.py`).
  It copied a local user name into some of them, which was replaced with `dev` after the run.
- The scripted turns are written into a Claude Code transcript. After each one the plugin's `Stop`
  hook runs as it would in a live session.
- After 40 turns the CLI resumes the session and runs `/compact` with no instructions. The
  compacted session is then copied. One copy goes on with the plugin and its repair, the other
  without. Both start from the same summary. The default configuration sends the summarizer no
  text, so that summary is what plain `/compact` gives.
- Each copy gets 40 more turns and a second `/compact` of its own.
- After each compaction, and for each project, a fresh copy is asked for a piece of work that
  needs 16 to 18 earlier facts. The agent may use `Read` and `Grep`, so it can look things up in
  the full transcript that Claude Code points it to.
- `full` answers the same questions with no compaction, as the reference.
- `claude-haiku-5-5` does everything: it acts, summarizes, extracts and judges.
- Each session has three repeats, which share one extraction of the first 40 turns.

## The pilot, and what it changed

One repeat of session `a` was run first. Its answers are not part of the results. It led to two
changes, both made before the full run. The rules below did not change.

- Tool outputs were random filler, and the model noticed: summaries and answers in every arm were
  full of warnings that the work was unverified. Believable outputs replaced the filler.
- A bug in the plugin: with a long ledger, the judge ran out of time and gave no verdict for 89 of
  160 items, then 206 of 286. Word matching decided those, so items could be repaired that were not
  lost. The plugin now judges its batches at the same time.

The pilot's scores were seen before the full run (92% with the plugin, 93% without), and session
`a` was the one it used.

## Rules, fixed before the first run

The measure is the share of required facts that the answers get right, with the plugin minus
without it, over both compactions. The 95% interval comes from resampling whole projects.

- **The plugin helps** if the interval is entirely above 0.
- **The plugin hurts** if it is entirely below 0.
- Otherwise **no difference shown**.

Secondary, descriptive only: each compaction on its own, the share of all current facts stated in
the context, how often the agent looked something up, and what the plugin costs.
