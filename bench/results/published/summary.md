# Benchmark results

- date: 2026-12-25
- backend: cli
- model: claude-haiku-5-5
- judge model: claude-haiku-5-5
- keep last: 4
- max cycles: None
- detectors: True
- summary ratio: 0.12
- source hash: 8e3292bd1ae3
- git commit: 29a2d85cc2cc5f097c485fc1b38bb4bdf7a6c53a
- git dirty: False
- claude version: 2.1.358 (Claude Code)
- tasks: csv-export, label-defect-evaluation, latency-incident, orders-migration, payment-retries, shipments-api-retirement
- repeats: 3
- runs: 198 scored, 0 failed

**The judge is the same model as the agent** (claude-haiku-5-5). It grades its own model's work, so what supports these numbers is the hand review of `review.csv` (`--agreement`), not the judge's independence.

## Arms

| arm | runs | retained, cycle 1 | retained, cycle 2 | retained, cycle 3 | genuine failure rate | minus noise floor | excluded: none failed | excluded: no none action | final requirements met |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| none | 18 | 100% (204/204) | 100% (326/327) | 100% (420/420) | reference | - | 0 | 0 | 97% (218/225) |
| truncation | 18 | 9% (18/204) | 3% (11/327) | 1% (6/420) | 77% (217/282) | +73 pts | 12 | 0 | 6% (13/225) |
| observation_masking | 18 | 100% (204/204) | 100% (327/327) | 100% (420/420) | 1% (4/282) | -2 pts | 12 | 0 | 96% (217/225) |
| structured_state | 18 | 84% (171/204) | 61% (201/327) | 54% (226/420) | 12% (35/282) | +9 pts | 12 | 0 | 74% (167/225) |
| checkpoint_restore | 18 | 90% (184/204) | 68% (223/327) | 60% (251/420) | 9% (25/282) | +5 pts | 12 | 0 | 80% (181/225) |
| summarization | 18 | 85% (174/204) | 63% (207/327) | 51% (215/420) | 12% (33/282) | +8 pts | 12 | 0 | 74% (167/225) |
| steer_only | 18 | 94% (192/204) | 65% (214/327) | 57% (241/420) | 13% (38/282) | +10 pts | 12 | 0 | 77% (173/225) |
| reinject_all | 18 | 89% (181/204) | 75% (244/327) | 66% (276/420) | 9% (26/282) | +6 pts | 12 | 0 | 85% (191/225) |
| steer_reinject | 18 | 97% (198/204) | 80% (260/327) | 67% (283/420) | 7% (20/282) | +4 pts | 12 | 0 | 86% (193/225) |
| verify_only | 18 | 97% (197/204) | 85% (278/327) | 73% (307/420) | 6% (18/282) | +3 pts | 12 | 0 | 91% (204/225) |
| verify_repair | 18 | 98% (199/204) | 88% (287/327) | 74% (309/420) | 8% (22/282) | +4 pts | 12 | 0 | 92% (206/225) |

`none` itself passed 96% (282/294) of its checks.

Noise floor: 4% (20/564). This is how often one `none` repeat fails a check that another `none` repeat passes; agents are stochastic, so a genuine failure rate near it may be chance.

### Overhead per run

| arm | injected chars | words in context | calls | input tok | output tok |
| --- | --- | --- | --- | --- | --- |
| none | 0 | 402 | 0 | 0 | 0 |
| truncation | 0 | 26 | 0 | 0 | 0 |
| observation_masking | 0 | 402 | 0 | 0 | 0 |
| structured_state | 0 | 140 | 3 | 65474 | 7196 |
| checkpoint_restore | 0 | 169 | 6 | 150966 | 12902 |
| summarization | 0 | 94 | 3 | 64528 | 5695 |
| steer_only | 0 | 93 | 28 | 474015 | 33708 |
| reinject_all | 6588 | 451 | 28 | 471270 | 23266 |
| steer_reinject | 6588 | 452 | 28 | 475245 | 34238 |
| verify_only | 4366 | 329 | 32 | 531100 | 37576 |
| verify_repair | 3658 | 290 | 32 | 534893 | 44741 |

Calls and tokens are those spent on compaction, verification and repair, plus the shared extraction for ledger arms. Steering text is not counted as injected. Words in context is the mean after each compaction, without tool output: the summary, whatever was injected and the latest messages.

- `none`: no compaction (the reference for genuine failures)
- `truncation`: keep only the latest messages
- `observation_masking`: blank out older tool results
- `structured_state`: summary as fixed state fields
- `checkpoint_restore`: open-loop checkpoint and restore (our emulation of the pattern, not a third-party plugin)
- `summarization`: summary; no steering, no repair
- `steer_only`: summary steered by the ledger; no repair
- `reinject_all`: summary, then the whole ledger re-injected without checking; no steering
- `steer_reinject`: steered summary, then the whole ledger re-injected without checking
- `verify_only`: summary, then verify and repair; no steering (the default configuration)
- `verify_repair`: steered summary, then verify and repair (the default when the published run was made)

## Paired comparisons (verify minus blind)

Tasks whose ledger overflows the budget: label-defect-evaluation, shipments-api-retirement.

| comparison | subset | tasks | action checks passed (verify / blind) | outcome difference | requirements difference | retention difference | injected chars (verify / blind) | injected difference |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| verify_repair vs steer_reinject | all tasks | 6 | 92% (260/282) / 93% (262/282) | -1 pts [-4, +2] | +6 pts [-1, +12] | +1 pts [-4, +7] | 65847 / 118586 | -2930 chars/run [-3900, -1802] |
| verify_repair vs steer_reinject | ledger fits budget | 4 | 93% (134/144) / 97% (139/144) | -3 pts [-5, -1] | -1 pts [-3, +0] | -3 pts [-5, -2] | 46059 / 91992 | -3828 chars/run [-4094, -3512] |
| verify_repair vs steer_reinject | ledger overflows | 2 | 91% (126/138) / 89% (123/138) | +2 pts [+0, +4] | +12 pts [+7, +18] | +9 pts [+4, +14] | 19788 / 26594 | -1134 chars/run [-1608, -661] |
| verify_only vs reinject_all | all tasks | 6 | 94% (264/282) / 91% (256/282) | +3 pts [+1, +4] | +6 pts [-2, +12] | +3 pts [-3, +8] | 78597 / 118586 | -2222 chars/run [-3095, -1337] |
| verify_only vs reinject_all | ledger fits budget | 4 | 97% (139/144) / 94% (136/144) | +2 pts [+0, +5] | -2 pts [-4, +0] | -2 pts [-4, +0] | 55683 / 91992 | -3026 chars/run [-3362, -2766] |
| verify_only vs reinject_all | ledger overflows | 2 | 91% (125/138) / 87% (120/138) | +4 pts [+3, +4] | +13 pts [+9, +18] | +12 pts [+12, +13] | 22914 / 26594 | -613 chars/run [-637, -590] |

Run pairs dropped because the two arms saw different ledgers: verify_repair vs steer_reinject: 0, verify_only vs reinject_all: 0.

Brackets are 95% bootstrap intervals that resample whole tasks. With this few tasks they are wide and rough, and a subset of one task has none. A positive outcome difference favours verification.

## Detecting genuine failures (arms without repair)

| detector | true pos | false pos | false neg | precision | recall |
| --- | --- | --- | --- | --- | --- |
| level1 | 313 | 538 | 39 | 37% (313/851) | 89% (313/352) |
| level2 | 293 | 284 | 59 | 51% (293/577) | 83% (293/352) |
| level3 | 108 | 59 | 244 | 65% (108/167) | 31% (108/352) |

352 genuine failures in 1692 checks; excluded 72 where `none` failed too and 0 with no `none` action. Caught by level 3 and missed by level 1: 7 distinct (task, cycle, fact), 20 pooled over arms and repeats.

## Secondary: detecting context loss

Here the thing to detect is the judge finding the fact absent from the context. This is close to what level 1 measures, and is not evidence that the agent did anything wrong.

| detector | true pos | false pos | false neg | precision | recall |
| --- | --- | --- | --- | --- | --- |
| level1 | 507 | 386 | 36 | 57% (507/893) | 93% (507/543) |
| level2 | 492 | 113 | 51 | 81% (492/605) | 91% (492/543) |
| level3 | 92 | 88 | 451 | 51% (92/180) | 17% (92/543) |

## Extractor

| metric | value |
| --- | --- |
| recall (hand facts found in the final ledger) | 100% (418/420) |
| precision (final ledger items supported and still true) | 96% (637/662) |

Extraction per task and repeat: 25 calls, 405516 input and 17821 output tokens.

## Decision

Rules preregistered in bench/README.md, applied as written.

- Q1, primary (verify_repair vs steer_reinject): **verification matches blind re-injection with less injected text**: outcome difference -1 points, at worst -4, with 44% fewer injected characters.
- Q1, secondary (verify_only vs reinject_all): **verification wins**: the 95% interval for the outcome difference is entirely in favour of verification.
- Q2: **level 3 adds value**: 7 distinct genuine failures caught by level 3 and missed by level 1 (needs 3), from 3 tasks (needs 2), precision 65% (108/167) (needs 50%); level 2 missed 5 of them too; 20 catches when arms and repeats are pooled.

The verifier fell back to the lexical check on 3 items the model skipped.

The tasks are few, synthetic and scripted, and one judge model grades everything. Check `review.csv` by hand before trusting the judge.
