# Getting back what Claude Code's compaction drops

When a Claude Code session outgrows its context window, Claude Code replaces the conversation with a summary and carries on. We wanted to know what that costs, and whether a plugin could win it back.

## What goes missing

The summary is good at keeping what was said. When a fact had been stated outright in the conversation, plain Claude Code almost always still had it after two compactions.

Most of the losses are in tool output. Test logs, query results, config files and command output make up the bulk of a session, and the summary keeps only a small part of them. When you later ask for the p95 from the second load test, the number is no longer in context.

It still exists, because Claude Code saves the full transcript on disk. In half of our questions, though, the agent answered without looking anything up. Adding a line to the system prompt that told it to search the transcript helped only a little.

## What the plugin does

After a compaction, compaction-repair writes the earlier session out as plain text files, one per tool result, and tells Claude where they are. Each time you send a prompt, it searches those files for matching passages and adds up to 6,000 characters of them.

The search matches words, gives whole identifiers the most weight and makes no model calls. A session that has not been compacted gets nothing added.

## How we tested it

We used six scripted engineering sessions, written by an agent that had not seen the plugin. Each one was long enough for the real Claude Code to compact it twice by itself. After the second compaction we asked for details that had only appeared in tool output, and for pieces of work that needed several of them.

The rule for success was fixed before any session ran. The plugin had to be at least 15 points better than plain Claude Code, with the lower end of the 95% interval above 5 points, and it could not be more than 5 points worse on stated facts or on things that had never come up.

A random draw picked which outputs to ask about, and a judge model graded the answers without knowing which setup produced them.

## Results

| After two automatic compactions | Details and work right |
| --- | --- |
| Session never compacted | 99% (112/113) |
| **With the plugin** | **98%** (222/226) |
| Plain Claude Code | 67% (151/226) |
| Plain, told in the system prompt to search the transcript | 72% (81/113) |

The plugin was 31 points better than plain Claude Code, with an interval from 21 to 42. It came within about a point of a session that had never been compacted. Every setup got all the stated facts right, and none of them made up an answer about something that had never come up.

The cost per answer was the same with and without the plugin, at about $0.45 in API prices. The plugin added about 2,900 characters to each prompt on average.

## An earlier test showed a smaller gain

The results above are from the second test. The first used six other sessions and gave 93% against 81%, a gain of 11 points with an interval from 7 to 15, which missed our 15-point bar.

Its grading relied on fixed text patterns, which failed correct answers in every setup, and the author of the sessions had chosen which values to ask about. We fixed both problems, left the plugin's code alone and ran new sessions under the same rule. Grading the first test again with the judge gives a gain of 14 points, which is still under the bar. In that regrade the judge also failed 2 of 28 stated facts with the plugin and 1 of 28 without it.

Both tests clearly favor the plugin, but the size of the gain depends on the session, so we would not promise 31 points to everyone.

We also redid 15 plugin answers in the second test, because the repository was briefly switched to another branch while they ran and they had used an old version of the plugin. With the original answers left in, the gain is 27 points and still meets the rule.

## Limits

- The sessions were scripted and their tool output was generated.
- Claude Haiku 5.5 played every role, including the judge. Claude checked a sample of the verdicts blind and agreed with 39 of 40 in the second test and 38 of 44 in the first. No person has checked them.
- The context window was set to 100,000 tokens so that compaction happened sooner.
- The agent could read and search files but could not run commands. With a shell, it could sometimes get a value back by running the command again.
- The search does not know synonyms, so a question that shares no words with the output may find nothing.

## What we tried first

Earlier versions of the plugin asked a small model to keep a list of decisions and constraints, checked each summary against the list, and put back what was missing. With Claude Code's real `/compact` this made no measurable difference, at 93% of facts right against 92%, because the summary already keeps that kind of information. We removed it from the plugin after version 0.2.0.

The Python library still works that way, because it is meant for agent loops that write much shorter summaries. Its results are in [`bench/README.md`](../bench/README.md), and the `/compact` test is in [`bench/real_compact`](../bench/real_compact).

## Data

Every answer and verdict from both recall tests, the method and the rules are in [`bench/recall`](../bench/recall).
