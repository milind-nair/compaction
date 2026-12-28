# Details after Claude Code's automatic compaction

Does the agent still know a value that only ever appeared in tool output, once Claude Code has
compacted the session by itself?

## Result: the agent gets more details right with the plugin

| Details and work right | First test (6 sessions, patterns) | Second test (6 new sessions, blind judge) |
| --- | --- | --- |
| Never compacted | 89% (84/94) | 99% (112/113) |
| **Plugin** | 93% (174/188) | **98% (222/226)** |
| Plain | 81% (153/188) | 67% (151/226) |
| Plain with a one-line hint | 78% (73/94) | 72% (81/113) |
| Plugin minus plain | +11.3 [+7.3, +15.3] | **+31.3 [+20.6, +41.6]** |
| By the rule below | **missed** | **met** |

By the grading planned for each test, no arm got a stated fact wrong or made up something that never came up. The judge,
regrading the first test, failed 2 of 28 stated facts with the plugin, 1 of 28 with plain and 2 of 14
uncompacted.

- **The first test missed its bar.** Its patterns failed correct answers in every arm. Regraded by the
  judge, after the results were known, it gives 99% against 86%: +13.9 [+11.1, +16.7], still below 15.
- **15 answers of the second test were redone.** While it ran, the repository was switched to another
  branch for two minutes, so the plugin arm ran the old plugin. Every plugin answer that overlapped
  those minutes was redone, right or wrong. As first run, the result was 94% against 67%: +26.6
  [+17.1, +37.5], which also meets the rule (`results/second-as-run`).
- **Checking the judge.** Claude graded a sample without seeing the arm or the verdict, and agreed on 38
  of 44 in the first test and 39 of 40 in the second. The judge was the stricter one every time. No person has checked them. Both checks are in
  `audit.json`, under `results/first` and `results/second-as-run`.
  The patterns give the second test nearly the same difference.
- **Limits.** The sessions were scripted, their tool output was generated, and one small model played
  every role. The window was 100,000 tokens, and the agent could not run commands. With a shell, an agent could sometimes get a value again
  by rerunning a command.

Both tests ran the code released as 0.2.0, with its ledger off, which was the default. The ledger was removed in 0.3.0.
On the 12 sessions, the hooks of 0.3.0 give exactly the same output and archive as those of 0.2.0.

`results/` has every answer and verdict with local paths removed. `python bench/recall/run.py --report
bench/recall/results/second` rebuilds the tables.

## Method

- Six scripted engineering sessions (`scenarios/`), written by an agent that did not see the plugin.
  Each has two halves of about 310,000 characters, mostly tool output. A seventh, `dev`, was used to
  try out the test and is not part of the results.
- Each half is written into a Claude Code transcript, and the real CLI then compacts it
  automatically. The window is set to 100,000 tokens. The questions come after the second compaction.
- Nine questions per session, each on a fresh copy of the same compacted session: four about a
  detail, two pieces of work that need five or six details each, two about something said outright,
  and one about something that never came up.
- Arms: `plain` Claude Code; `hint`, which adds one line to the system prompt telling the agent to
  search the transcript file; `plugin`, with its default options; and `full`, the same session never
  compacted. Every arm may use `Read`, `Grep` and `Glob`. None can run commands, and the working
  folder is empty.
- Details, work and stated facts are graded by fixed patterns. One Haiku call per session grades the
  questions about things that never came up, without being told the arm.
- `claude-haiku-5-5` acts and summarizes. `plain` and `plugin` ran twice,
  and the other arms ran once.

## Rule, fixed before the first of the six sessions ran

"Considerably better" means all three:

- the plugin gets at least 15 points more of the checks right than plain, on details and work together
- the lower end of the 95% interval of that difference is above 5 points (whole sessions resampled)
- the plugin is not more than 5 points worse on stated facts, or on things that never came up

## Second test, fixed before it ran

The first test missed the rule above. Its fixed patterns also failed many correct answers, in every
arm, and its author had picked which values to ask about. So a second test was set up. The plugin's
code was not changed in between, and the rule is the same.

- Six new sessions in other domains (`--set second`), by the same author, who still had not seen the
  plugin. The sessions were written first. A seeded random draw then picked the outputs to ask about.
- A blind Haiku judge grades details, work and stated facts against the expected value. It sees the
  answers to one question from all arms in shuffled order, without the arm. The patterns are kept as
  a secondary measure.
- Known bias: most expected values sit in the first lines of their output, and the author chose
  which value of a drawn output to ask about.
