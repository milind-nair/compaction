# compaction-guard

Make an agent's critical context survive compaction, by **verifying what survived and
repairing what did not**.

Long agent sessions lose decisions, constraints and unfinished tasks when the context is
compacted, and the loss is silent. Saving a checkpoint and restoring it afterwards does not
tell you whether it worked. This keeps a ledger of load-bearing items, checks every
compaction against it, and puts back only what is missing.

```
turns ──▶ extractor ──▶ ledger ──▶ verifier ──▶ repairer ──▶ back into context
          (small model)            ▲
                        compacted context
```

It has a framework-agnostic core and two adapters: a **Claude Code plugin** built on hooks,
and a **Python library** for your own agent loop.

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
| `PreCompact` | The ledger catches up, and the summarizer is told what it must keep |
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
| `steer` | `on` | `off` gives the summarizer no keep-list before a compaction |
| `model` | `claude-haiku-5-5` | Model for extraction and judging |

## Python library

The core runs on Python 3.9 or newer. The `api` extra, the Anthropic SDK, needs 3.10 or newer.

```bash
pip install "compaction-guard[api] @ git+https://github.com/milind-nair/compaction"
```

```python
from compaction_guard import CompactionGuard, Summarize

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
A runnable loop is in [`examples/agent_loop.py`](examples/agent_loop.py).

## Three levels of check

| Level | Question | Where |
| --- | --- | --- |
| 1. Presence | Is the item still stated in the compacted context? | `PresenceVerifier`, `HybridVerifier` |
| 2. Probe | Can a model answer a question about it from that context alone? | `ProbeVerifier`, `guard.probe()` |
| 3. Behavior | Do the agent's next actions respect it? | `BehaviorChecker` (prototype) |

## Benchmark

`bench/` compares eleven ways to handle compaction on scripted long tasks. It asks whether
verify-and-repair beats re-injecting the whole ledger unchecked, and whether level 3 catches
real failures that level 1 misses. The decision rules were fixed before any results existed.
See [`bench/README.md`](bench/README.md).

```bash
python bench/run.py --backend cli --dry-run    # how many model calls a run takes
python bench/run.py --backend cli --limit 1
```

**There are no published results yet.**

## Limits

- Claude Code hooks can put text into context but cannot make the agent act on it.
- The check is only as good as the ledger. A small model can miss or distort items.
- After a manual `/compact`, Claude Code also shows the `PreCompact` output in context, so
  some repairs there repeat text that is already visible. `steer: off` avoids that.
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
mock of the Messages API ([`tests/e2e/mock_api.py`](tests/e2e/mock_api.py)), so they need no
credentials and cost nothing. The Claude Code tests are skipped when `claude` is not
installed. They test the wiring, not the quality of a model's extraction or judging.

## License

[MIT](LICENSE)
