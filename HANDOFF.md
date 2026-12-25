# compaction-guard handoff

Written 2026-12-25.

## Where it stands

A first working version is merged into `main` through
[PR 1](https://github.com/milind-nair/compaction/pull/1), under the MIT license. It has
**never run against a real model**, and there are no benchmark results. Work stopped on
request on 2026-12-25.

## What is merged

| Part | Where | What it is |
| --- | --- | --- |
| Core | `src/compaction_guard/` | Ledger, incremental extractor, presence, judge and probe verifiers, budgeted repairer |
| Claude Code plugin | `src/compaction_guard/claude_code/`, `hooks/`, `.claude-plugin/`, `skills/status/` | Hooks, `/compaction-guard:status`, marketplace manifest |
| Python library | `src/compaction_guard/guard.py`, `strategies.py`, `behavior.py`, `examples/` | `observe`, `compact`, `probe`, four compaction strategies, a prototype behavior check |
| Benchmark | `bench/` | Four scripted tasks, seven arms, one judge |
| Tests | `tests/` | Unit tests, and end-to-end tests with the real `claude` CLI and `anthropic` SDK against a mock API |

[`README.md`](README.md) and [`bench/README.md`](bench/README.md) explain how to use and run
each part.

Apart from this file, there is no unmerged or unpushed work from the build.

## The Windows and real-model test: no result

A session was started on a Windows laptop to run the tests, a live plugin run with real
models and a one-task benchmark. It was stopped before it sent back any result, and it
pushed nothing. Its local folder was not inspected afterwards, so it may hold a clone, a
virtual environment, partial benchmark output or uncommitted edits. Treat Windows support
and real-model behavior as untested.

## What was verified

- On a fresh clone at `bfbe8eb`: 70 tests passed and 1 was skipped on Python 3.13, and 66
  passed and 3 were skipped on Python 3.9.
- The one later commit on PR 1 added the license. The wheel build and
  `claude plugin validate` passed on it, and the tests were not rerun.
- The mock tests check the wiring only, not the quality of extraction or judging.
- Installing the plugin from a local marketplace worked. Installing from GitHub has not
  been tried.

## One change from the design

On Claude Code 2.1.358 the order is `PreCompact`, then `SessionStart(compact)`, then
`PostCompact`. The summary does not exist when `SessionStart` runs, so the repair is
delivered by the next `UserPromptSubmit` or `PostToolUse` hook. In a mid-turn automatic
compaction, the first response after it has no repair.

## What is left to do

1. **Run it for real on Windows.** Run `python -m pytest`. Then start a
   `claude --plugin-dir <repo>` session, state a few rules and numbers, and run `/compact`
   with an instruction to omit them. Check `ledger.json`, `reports.json` and the error log
   in the plugin's data folder.
2. **Run the benchmark.** `python bench/run.py --backend cli --limit 1` is about 110
   small-model calls. All four tasks are up to 432.
3. **Answer the design's main question:** does the behavior check catch losses that the
   presence check misses? Publish the result either way.
4. **Measure the extractor** for precision and recall on hand-labeled real sessions.
5. **Compare against a real checkpoint plugin.** The benchmark's `checkpoint_restore` arm
   is our own imitation of that pattern.
6. **Write up and publish.** No write-up, CI workflow or package release exists. The name
   `compaction-guard` was picked during the build and not checked on PyPI.
7. **Optional:** replay ablation, which was not started.

The presence check also matches words only. The design mentioned embeddings.

## Known risks

- On first use in a very long session, the first compaction may be checked before the
  ledger has caught up.
- On Windows, a timed-out `claude.cmd` may leave a child process that hangs the hook until
  Claude Code kills it.
- Each hook, including the one after every tool call, can start up to three interpreters.
  The cost on Windows is unmeasured.
- Sign-in through `CLAUDE_CODE_OAUTH_TOKEN` alone gets no extraction.
- A `claude -p` session that exits can cut off the background ledger update.
- After a manual `/compact`, the keep list is also shown in context, so some repairs
  repeat visible text.
- `AnthropicLLM` sends an effort setting that older models such as Haiku 4.5 reject.

## Working rules

- No commit attribution to Claude. Commit as
  `milind-nair <102248658+milind-nair@users.noreply.github.com>`.
- After a change, verify it with an end-to-end test, then commit and push.
- Changes reach `main` through pull requests.
- A nested `claude` in a Claude Code cloud workspace is not signed in. Use the mock API in
  `tests/e2e/mock_api.py`, or a signed-in machine.
