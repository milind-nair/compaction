# Does checking a compaction beat blindly restoring everything?

*Draft. Results from one benchmark run on 25 December 2026.*

Long agent sessions eventually run out of context, so the agent summarizes its own history and carries on. Constraints, decisions and unfinished tasks can disappear in that step, and nothing reports the loss.

The common remedy is to save a checkpoint and paste it back afterwards. That spends context on items the summary already kept, and it gives no signal about what was lost.

compaction-guard tests a different approach. A small model keeps a ledger of the items the work depends on. After each compaction, every item is checked against the new context, and only the missing ones are put back.

## What we measured

Six scripted tasks were compacted three times each, under eleven ways of handling compaction, with three repeats. That gave 198 runs and 4,579 model calls. After every compaction the agent was asked to act, and its action was graded against rubrics written in advance.

The rules for declaring a winner were also fixed in advance. Every arm that writes a summary had the same word limit, set at 12% of the dialogue.

| Method | Facts left at the end | Final requirements met | Words in context |
| --- | --- | --- | --- |
| No compaction | 100% | 97% | 402 |
| Clear old tool output, no summary | 100% | 96% | 402 |
| Summary | 51% | 74% | 94 |
| Summary, then restore the whole ledger | 66% | 85% | 451 |
| Summary, then verify and repair | 73% | 91% | 329 |

## Verification ties or wins narrowly

The primary comparison gave both sides a summary steered by a list of items to keep. Verification and blind restoring performed about the same on the graded actions (a difference of -1 point, with a 95% interval from -4 to +2). Verification injected 44% less text. Our rules call this a cheaper tie.

The secondary comparison removed the keep-list from both sides. Verification won by 3 points, with an interval from +1 to +4.

The size of the ledger explains most of the pattern. On the four short tasks the whole ledger fit within the injection budget, and both methods met at least 98% of the final requirements. On the two long tasks it did not fit. Blind restoring had to drop items without knowing which ones mattered, and it met 70% of the requirements against 83% for verification.

## Checking behavior complements checking text

Level 1 looks for each item in the compacted text. Level 3 looks at what the agent did next and flags actions that break an item.

Level 3 found 7 distinct failures that level 1 had missed, across three tasks, which meets the bar we set for adding value. It caught only 31% of all failures, while level 1 caught 89%. Level 3 raised fewer false alarms, with 65% of its flags correct against 37%.

Level 1 in this comparison was plain word matching. The plugin backs it with a small model, and that combination was not scored as a detector.

## What did not work

**The keep-list had no clear benefit.** Telling the summarizer what to keep sounds obviously useful. In an early pilot it did harm, because the summarizer treated the list as an outline and dropped everything else. New wording removed the harm without producing a clear gain. It is now off by default.

**Clearing old tool output beat every form of summarizing.** It lost nothing in our tasks, because everything important had been said in the conversation. When that frees enough room, it is the better first step.

**The ledger is expensive.** Verification used about 32 model calls and 530,000 input tokens per task, against 3 calls and 65,000 tokens for a plain summary. Most of that cost is keeping the ledger current.

## With Claude Code's real /compact, the answers did not improve

The benchmark above uses our own summarizer with a tight word limit. Claude Code writes far longer summaries, about 30,000 characters in this test, so we ran a separate comparison on the real thing.

Six new projects were written by agents that had not seen the plugin. Two projects shared each session, which ran for 80 scripted turns and was compacted twice with the real `/compact`. After each compaction, the agent was asked for a piece of work that needed 16 to 18 earlier facts. Three sessions with three repeats gave 108 graded answers.

| | Required facts right in the answers | Current facts stated in the context |
| --- | --- | --- |
| No compaction | 94% | |
| Plain `/compact` | 92% | 81% |
| `/compact` with the plugin | 93% | 87% |

The plugin came out 1.1 points ahead on the answers, with an interval from -0.6 to +3.3. By the rule we fixed in advance, that shows no difference. Plain `/compact` was already within 2 points of having no compaction at all, so there was very little left to win.

The plugin did leave more facts in the context, by 6 points with an interval from 3 to 10. We had not planned to test that difference, and it did not carry over into clearly better answers. The price was about 93 extra small-model calls per session.

A pilot run also exposed a bug. With a long ledger the check ran out of time and left up to 206 of 286 items to plain word matching. The check now runs its batches at the same time, and in the full run at most 9 of 335 items went unchecked.

## Two smaller checks in real sessions

In a short session, Claude Code's summary lost nothing.

We then pasted notes from two projects into one session, 103 ledger items in total, and ran an ordinary `/compact focus on` one of them. The check flagged 9 items from the other project, including a data type change and a note that contract tests run against recorded fixtures. The plugin restored all 9 with 921 characters, and the agent used them in its next answer. This is one session, so it shows that the mechanism works and says nothing about how often it is needed.

In another session the plugin restored three items that the summary already covered, because the ledger had recorded an exact date where the summary said "Monday".

## Limits

- Six synthetic tasks make for wide intervals and weak generalization.
- The compression was much heavier than in normal use.
- The extractor prompt was tuned on the same tasks, so its 100% recall here is optimistic.
- One small model, Claude Haiku 5.5, played every role, including the judge. Claude checked 60 of the judge's verdicts blind and agreed with 59, and agreed with 40 of 44 in the `/compact` test. No person has reviewed them yet.
- The `/compact` test covers six projects in three sessions. It cannot rule out a small benefit, or a larger one in much longer sessions.
- The checkpoint method was our own emulation of the pattern. No third-party plugin was tested.

## What to take from this

If you use Claude Code with ordinary sessions, its own `/compact` is probably enough. We found no measurable gain in the answers from adding the plugin.

For your own agent loop with short summaries, the choice depends on size. If the full list of critical items fits in your context budget, restoring all of it works well. Verification becomes worthwhile when the list outgrows the budget, because it spends the space on what is missing. It also produces a record of what each compaction lost, which blind restoring cannot provide.

The raw data, the grading and the decision rules are in [`bench/results/published`](../bench/results/published) and [`bench/README.md`](../bench/README.md). The `/compact` test is in [`bench/real_compact`](../bench/real_compact).
