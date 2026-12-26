# Details after Claude Code's automatic compaction

Does the agent still know a value that only ever appeared in tool output, once Claude Code has
compacted the session by itself?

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
- `claude-haiku-5-5` acts and summarizes. Two repeats of `plain` and `plugin`, one of the others.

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
