# compaction-repair

[![PyPI](https://img.shields.io/pypi/v/compaction-repair)](https://pypi.org/project/compaction-repair/)
[![Tests](https://github.com/milind-nair/compaction/actions/workflows/test.yml/badge.svg)](https://github.com/milind-nair/compaction/actions/workflows/test.yml)

Make an agent's critical context survive compaction, by **verifying what survived and
repairing what did not**.

Long agent sessions lose decisions, constraints and unfinished tasks when the context is
compacted, and the loss is silent. Saving a checkpoint and restoring it afterwards does not
tell you whether it worked. This keeps a ledger of load-bearing items, checks every
compaction against it, and puts back only what is missing.

In [our benchmark](#benchmark) this kept more than a plain summary, and beat re-injecting the
whole ledger when the ledger was too big to re-inject. When everything fits, re-injecting all of
it works just as well, and clearing old tool output without summarizing worked better still.

That benchmark compresses far harder than Claude Code does. With Claude Code's
[real `/compact`](https://github.com/milind-nair/compaction/tree/main/bench/real_compact), the plugin **did not measurably improve the agent's answers**:
93% of the required facts were right with it and 92% without.

```
turns ──▶ extractor ──▶ ledger ──▶ verifier ──▶ repairer ──▶ back into context
          (small model)            ▲
                        compacted context
```

## Install

There are two ways to use it, and they have different names:

| For | Name | Install |
| --- | --- | --- |
| Your own agent loop | `compaction-repair`, a [Python library](#python-library) | `pip install "compaction-repair[api]"` |
| Claude Code | `compaction-guard`, a [plugin](#claude-code-plugin) | `/plugin marketplace add milind-nair/compaction`, then `/plugin install compaction-guard@compaction` |

The plugin does not need the Python package. The `compaction-guard` package on PyPI is a
different project by another author.

## Python library

The core runs on Python 3.9 or newer and needs no other packages. The `api` extra adds the
Anthropic SDK and needs Python 3.10 or newer.

```bash
pip install "compaction-repair[api]"
```

Model calls use the Anthropic API if `ANTHROPIC_API_KEY` is set and the SDK is installed, and
your signed-in `claude` CLI otherwise. `messages` is a list in the Anthropic Messages format.

```python
from compaction_repair import CompactionGuard, Summarize

guard = CompactionGuard(strategy=Summarize(keep_last=4))

guard.observe(messages[-2:])          # after each turn
result = guard.compact(messages)      # when the history gets long
messages = result.messages            # compacted, with anything lost put back
for check in result.missing:
    print("was lost:", check.item.text)

guard.probe(messages)                 # optional: can the model still use each item?
```

Compaction strategies are pluggable: `Truncate`, `MaskObservations`, `Summarize`,
`StructuredState`, or any callable `(messages, llm, instructions="") -> messages`.
A runnable loop is in [`examples/agent_loop.py`](https://github.com/milind-nair/compaction/blob/main/examples/agent_loop.py).

## Claude Code plugin

Needs Python 3.9 or newer on your `PATH` and no Python packages. Model calls go through
your signed-in `claude` CLI (found on `PATH`, as the CLI running your session, or in
`~/.local/bin`), or the Anthropic API if `ANTHROPIC_API_KEY` is set and the `anthropic`
package is installed.

```
/plugin marketplace add milind-nair/compaction
/plugin install compaction-guard@compaction
```

To try a local checkout instead: `claude --plugin-dir /path/to/compaction`.

`/compaction-guard:status` shows the ledger and what the last compaction lost.

| Hook | What happens |
| --- | --- |
| `Stop` (async) | A small model updates the ledger from the new part of the transcript |
| `PreCompact` | The ledger catches up. With `steer: on`, the summarizer also gets a keep-list |
| `PostCompact` | Each item is checked against the summary; missing ones become a pending repair |
| `UserPromptSubmit`, `PostToolBatch` | The pending repair is injected, once |

The repair is not injected by `SessionStart`, because Claude Code (observed on 2.1.358)
runs `SessionStart` for a compaction *before* `PostCompact`, when the summary does not exist
yet. So after an automatic compaction in the middle of a turn, the repair arrives with the
next tool result, not with the very first response.

Items that `CLAUDE.md` or the messages Claude Code keeps word for word still state are not
repaired. If the plugin cannot reach a model, it keeps the unread turns, tries again after
the next one, and tells you once. An idle hook does not start Python.

Options (`/plugin configure compaction-guard@compaction`, or `COMPACTION_GUARD_<NAME>`
environment variables):

| Option | Default | Meaning |
| --- | --- | --- |
| `verifier` | `judge` | `judge` asks a small model; `presence` is word matching with no model call |
| `every_n` | `1` | Update the ledger every N turns. Compaction always catches up first |
| `max_repair_chars` | `4000` | Cap on injected text |
| `steer` | `off` | `on` gives the summarizer a list of items to keep. It showed no clear benefit in the benchmark |
| `model` | `claude-haiku-5-5` | Model for extraction and judging |

## Three levels of check

| Level | Question | Where |
| --- | --- | --- |
| 1. Presence | Is the item still stated in the compacted context? | `PresenceVerifier`, `HybridVerifier` |
| 2. Probe | Can a model answer a question about it from that context alone? | `ProbeVerifier`, `guard.probe()` |
| 3. Behavior | Do the agent's next actions respect it? | `BehaviorChecker` (prototype) |

The plugin uses level 1 (word matching, then a small model for doubtful items). Levels 2 and 3
are for your own loop. In the benchmark, level 3 caught some failures that level 1's word
matching missed, but only 31% of all failures against 89%, so use it in addition to level 1 and
not in its place.

## Benchmark

`bench/` compares eleven ways to handle compaction on scripted long tasks. It asks whether
verify-and-repair beats re-injecting the whole ledger unchecked, and whether level 3 catches
real failures that level 1 misses. The decision rules were fixed before any results existed.

Published run: 6 tasks, 11 arms, 3 repeats, everything on `claude-haiku-5-5`, including the judge.

| Arm | Facts left after the last compaction | Final requirements met | Words in context |
| --- | --- | --- | --- |
| No compaction | 100% | 97% | 402 |
| Clear old tool output, no summary | 100% | 96% | 402 |
| Summary | 51% | 74% | 94 |
| Summary, then re-inject the whole ledger | 66% | 85% | 451 |
| **Summary, then verify and repair (default)** | 73% | 91% | 329 |
| Same, with the keep-list (`steer: on`) | 74% | 92% | 290 |

- **Verify-and-repair against blind re-injection.** With the keep-list in both arms, which was the
  primary comparison, it was a tie on actions (-1 point, 95% interval -4 to +2) with 44% less
  injected text. Without the keep-list, the secondary comparison, verification won by a little
  (+3 points, +1 to +4).
- **The gain comes from ledgers that do not fit.** On the two long tasks, whose ledgers were over
  budget, verification met 83% of final requirements against 70%. On the four short ones, both met
  98% or more.
- **The keep-list made no clear difference**, so it is now off by default. It was on when the
  primary comparison was set.
- **Level 3 adds something to level 1's word matching but does not replace it.** It caught 7
  distinct failures that level 1 missed, in 3 tasks.
- **It costs more.** About 32 model calls and 530,000 input tokens per task, against 3 calls and
  65,000 for a plain summary. Most of that is keeping the ledger up to date.
- **If clearing tool output frees enough room, do that first.** It lost nothing here, because
  everything that mattered had been said in the conversation.

The tasks are few, synthetic and compressed much harder than usual, and the extractor was tuned
on them. The judge is the same model as the agent. Claude, not a person, checked 60 of its
verdicts blind and agreed with 59. Raw data and the full tables are in
[`bench/results/published`](https://github.com/milind-nair/compaction/tree/main/bench/results/published), the method and its limits in
[`bench/README.md`](https://github.com/milind-nair/compaction/blob/main/bench/README.md), and a longer account in
[`docs/write-up.md`](https://github.com/milind-nair/compaction/blob/main/docs/write-up.md).

```bash
python bench/run.py --backend cli --dry-run    # how many model calls a run takes
python bench/run.py --backend cli --limit 1
```

## Limits

- Claude Code hooks can put text into context but cannot make the agent act on it.
- The check is only as good as the ledger. A small model can miss or distort items.
- Claude Code's own summaries are thorough. In short sessions they often lose nothing, and the
  plugin then has little to do. It can also repeat an item that the summary already covers.
- An injected repair stays in the conversation. If a value in it changes later, the old value is
  still visible next to the new one.
- After a manual `/compact`, Claude Code also shows the `PreCompact` output in context, so
  with `steer: on` some repairs there repeat text that is already visible.
- Sign-in through `CLAUDE_CODE_OAUTH_TOKEN` alone is not passed to hooks, so no
  extraction happens with it.
- A `claude -p` session that exits can cut off the background ledger update.
- When the plugin first runs in a session that is already very long, the first compaction
  may be checked before the ledger has caught up with the newest turns.
- If you rewind a conversation, items from the abandoned branch can stay in the ledger.
- `CLAUDE.md` imports, `.claude/rules` and `claudeMdExcludes` are not taken into account.
- On Windows without Git Bash, idle hooks still start Python.
- On Windows, the plugin cannot read a session whose transcript path is longer than 260
  characters, unless long paths are turned on. Very deeply nested project folders can cause this.

## Development

```bash
pip install -e ".[dev]"
python -m pytest
```

The end-to-end tests run the real `anthropic` SDK and the real `claude` CLI against a local
mock of the Messages API ([`tests/e2e/mock_api.py`](https://github.com/milind-nair/compaction/blob/main/tests/e2e/mock_api.py)), so they need no
credentials and cost nothing. The Claude Code tests are skipped when `claude` is not
installed. They test the wiring, not the quality of a model's extraction or judging.

## License

[MIT](https://github.com/milind-nair/compaction/blob/main/LICENSE)
