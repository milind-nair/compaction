# compaction-repair

[![PyPI](https://img.shields.io/pypi/v/compaction-repair)](https://pypi.org/project/compaction-repair/)
[![Tests](https://github.com/milind-nair/compaction-repair/actions/workflows/test.yml/badge.svg)](https://github.com/milind-nair/compaction-repair/actions/workflows/test.yml)

After Claude Code compacts a long session, details that only appeared in tool output are gone:
the p95 from the second load test, the exit code, the old config value. The full transcript is
still on disk, but the agent often does not look and answers that it does not know.

The Claude Code plugin here makes those details available again. It keeps a readable copy of
everything from before the compaction and adds the excerpts that match each new prompt, without
making any model calls.

| After two automatic compactions | Details and work right |
| --- | --- |
| Session never compacted | 99% (112/113) |
| **With the plugin** | **98%** (222/226) |
| Plain Claude Code | 67% (151/226) |
| Plain, told in the system prompt to search the transcript | 72% (81/113) |

The plugin gains **31 points** over plain Claude Code, with a 95% interval of 21 to 42, on six
scripted sessions that were not used to build it. An earlier test on six other sessions showed a smaller gain (+11 points), below the
bar set for it. [Both tests, their rules and their limits](https://github.com/milind-nair/compaction-repair/tree/main/bench/recall) are in the repo.
Facts that you or the agent say outright survive compaction well without any plugin.

The repo also has a **Python library** for your own agent loop. It checks what survived a compaction
against a ledger of important items and puts back what is missing.

## Install

The plugin and the library share the name `compaction-repair`, and each works without the other:

| For | What | Install |
| --- | --- | --- |
| Claude Code | A [plugin](#claude-code-plugin) | `/plugin marketplace add milind-nair/compaction-repair`, then `/plugin install compaction-repair@compaction` |
| Your own agent loop | A [Python library](#python-library) | `pip install "compaction-repair[api]"` |

The plugin was called `compaction-guard` up to version 0.3.0. The PyPI package with that name is a
different project by another author.

## Claude Code plugin

The plugin needs Python 3.9 or newer on your `PATH` and no Python packages.

```
/plugin marketplace add milind-nair/compaction-repair
/plugin install compaction-repair@compaction
```

To try a local checkout instead, run `claude --plugin-dir /path/to/compaction`.

`/compaction-repair:status` shows where the archive is and how often excerpts were added.

| Hook | What happens |
| --- | --- |
| `SessionStart` (after a compaction, or on resume) | The earlier session is written out as text files, one per tool result, and Claude is told where they are. After an automatic compaction, excerpts for the interrupted request are added too |
| `UserPromptSubmit` | In a session that was compacted, up to 6,000 characters of matching excerpts are added to the prompt |

- The archive is in a `recall` folder next to the session's own transcript. It is a second copy of what
  is already there, including any secrets that tools printed, and the plugin does not delete it.
- Matching is by words, with whole identifiers counting most. Synonyms are not recognized, but Claude
  can also search the archive itself.
- A session that has not been compacted gets nothing added.

Options (`/plugin configure compaction-repair@compaction`, or `COMPACTION_GUARD_<NAME>`
environment variables):

| Option | Default | Meaning |
| --- | --- | --- |
| `recall` | `on` | The archive and the excerpts |
| `recall_chars` | `6000` | Cap on the excerpts added to a prompt |

### Limits

- The tests used scripted sessions and one small model, Claude Haiku 5.5, so expect the gain to vary.
- Claude Code hooks can put text into context but cannot make the agent use it.
- Excerpts stay in the conversation. They are marked as a record of the past, but an old value can
  still sit next to a newer one.
- On Windows without Git Bash, idle hooks still start Python.

A longer account of the problem and the tests is in
[`docs/write-up.md`](https://github.com/milind-nair/compaction-repair/blob/main/docs/write-up.md).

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
A runnable loop is in [`examples/agent_loop.py`](https://github.com/milind-nair/compaction-repair/blob/main/examples/agent_loop.py).

The library checks a compaction at three levels: whether an item is still stated (`PresenceVerifier`,
`HybridVerifier`), whether a model can answer a question about it (`ProbeVerifier`), and whether the
agent's next actions respect it (`BehaviorChecker`, a prototype).

It is meant for loops that write short summaries. On six scripted tasks compacted very hard, a
summary that was verified and repaired met 91% of the final requirements, against 74% for the summary
alone and 85% when the whole ledger was put back unchecked. It used about 32 model calls per task,
and the summary alone used 3. The [method, results and limits](https://github.com/milind-nair/compaction-repair/blob/main/bench/README.md) are in the repo. If clearing old tool
output (`MaskObservations`) frees enough room, do that first, because it lost nothing in those tasks.

## Development

```bash
pip install -e ".[dev]"
python -m pytest
```

The end-to-end tests run the real `anthropic` SDK and the real `claude` CLI against a local
mock of the Messages API ([`tests/e2e/mock_api.py`](https://github.com/milind-nair/compaction-repair/blob/main/tests/e2e/mock_api.py)), so they need no
credentials and cost nothing. The Claude Code tests are skipped when `claude` is not
installed. These tests cover the wiring only, and the benchmarks measure how well a model extracts
and judges.

To release, update the version in `pyproject.toml`, `src/compaction_repair/__init__.py` and
`.claude-plugin/plugin.json`, merge that to `main`, and push a tag such as `v0.3.0` on it. The
[`publish`](https://github.com/milind-nair/compaction-repair/blob/main/.github/workflows/publish.yml) workflow tests that commit and publishes it to PyPI.

## License

[MIT](https://github.com/milind-nair/compaction-repair/blob/main/LICENSE)
