# compaction-repair

[![PyPI](https://img.shields.io/pypi/v/compaction-repair)](https://pypi.org/project/compaction-repair/)
[![Tests](https://github.com/milind-nair/compaction/actions/workflows/test.yml/badge.svg)](https://github.com/milind-nair/compaction/actions/workflows/test.yml)

After Claude Code compacts a long session, details that only appeared in tool output are gone:
the p95 from the second load test, the exit code, the old config value. The full transcript is
still on disk, but the agent often does not look and answers that it does not know.

The Claude Code plugin here makes those details available again. It keeps a readable copy of
everything from before the compaction and adds the excerpts that match each new prompt. It makes
no model calls.

| After two automatic compactions | Details and work right |
| --- | --- |
| Session never compacted | 99% (112/113) |
| **With the plugin** | **98%** (222/226) |
| Plain Claude Code | 67% (151/226) |
| Plain, told in the system prompt to search the transcript | 72% (81/113) |

That is **+31 points** over plain, 95% interval +21 to +42, on six scripted sessions that were not
used to build it. An earlier test on six other sessions showed a smaller gain (+11 points), below the
bar set for it. [Both tests, their rules and their limits](https://github.com/milind-nair/compaction/tree/main/bench/recall) are in the repo.
Facts that you or the agent say outright survive compaction well without any plugin.

The repo also has a **Python library** for your own agent loop. It checks what survived a compaction
against a ledger of important items and puts back what is missing.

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

Needs Python 3.9 or newer on your `PATH` and no Python packages.

```
/plugin marketplace add milind-nair/compaction
/plugin install compaction-guard@compaction
```

To try a local checkout instead: `claude --plugin-dir /path/to/compaction`.

`/compaction-guard:status` shows where the archive is and how often excerpts were added.

| Hook | What happens |
| --- | --- |
| `SessionStart` (after a compaction, or on resume) | The earlier session is written out as text files, one per tool result, and Claude is told where they are. After an automatic compaction, excerpts for the interrupted request are added too |
| `UserPromptSubmit` | In a session that was compacted, up to 6,000 characters of matching excerpts are added to the prompt |

- The archive is in a `recall` folder next to the session's own transcript. It is a second copy of what
  is already there, including any secrets that tools printed, and the plugin does not delete it.
- Matching is by words, with whole identifiers counting most. It does not know synonyms, but Claude
  can also search the archive itself.
- A session that has not been compacted gets nothing added.

Options (`/plugin configure compaction-guard@compaction`, or `COMPACTION_GUARD_<NAME>`
environment variables):

| Option | Default | Meaning |
| --- | --- | --- |
| `recall` | `on` | The archive and the excerpts |
| `recall_chars` | `6000` | Cap on the excerpts added to a prompt |
| `ledger` | `off` | Verify-and-repair, described below |

### Verify-and-repair (off by default)

With `ledger: on`, a small model keeps a ledger of decisions, constraints and open tasks after each
turn, checks each compaction summary against it, and puts back what is missing. It costs about one
model call per turn. With Claude Code's [real `/compact`](https://github.com/milind-nair/compaction/tree/main/bench/real_compact) it **did not
measurably improve the agent's answers** (93% of required facts right with it, 92% without), so it is
off unless you turn it on.

Its model calls go through your signed-in `claude` CLI, or the Anthropic API if `ANTHROPIC_API_KEY` is
set and the `anthropic` package is installed. If it cannot reach a model, it keeps the unread turns,
tries again after the next one, and tells you once.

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

The plugin's ledger uses level 1 (word matching, then a small model for doubtful items). Levels 2 and 3
are for your own loop. In the benchmark, level 3 caught some failures that level 1's word
matching missed, but only 31% of all failures against 89%, so use it in addition to level 1 and
not in its place.

## Benchmark of verify-and-repair

This is about the library and the plugin's `ledger` option, not about recall.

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
- With the ledger, the check is only as good as the ledger. A small model can miss or distort items.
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
