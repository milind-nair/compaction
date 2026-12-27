# Details after automatic compaction

6 scenarios, 324 answers, 24 compactions.

Grading: patterns; `absent` by a judge model that does not see the arm.

## Checks right

| arm | primary (detail + work) | detail | work | stated | absent | answers fully right |
| --- | --- | --- | --- | --- | --- | --- |
| plain | 81% (153/188) | 75% (36/48) | 84% (117/140) | 100% (28/28) | 100% (12/12) | 77% (83/108) |
| hint | 78% (73/94) | 75% (18/24) | 79% (55/70) | 100% (14/14) | 100% (6/6) | 74% (40/54) |
| plugin | 93% (174/188) | 100% (48/48) | 90% (126/140) | 100% (28/28) | 100% (12/12) | 91% (98/108) |
| full | 89% (84/94) | 100% (24/24) | 86% (60/70) | 100% (14/14) | 100% (6/6) | 91% (49/54) |

Primary measure per scenario:

| scenario | plain | hint | plugin | full |
| --- | --- | --- | --- | --- |
| dbmig | 94% (30/32) | 94% (15/16) | 97% (31/32) | 100% (16/16) |
| flaky | 80% (24/30) | 67% (10/15) | 97% (29/30) | 80% (12/15) |
| frontend | 84% (27/32) | 75% (12/16) | 97% (31/32) | 100% (16/16) |
| incident | 83% (25/30) | 80% (12/15) | 100% (30/30) | 93% (14/15) |
| infra | 78% (25/32) | 81% (13/16) | 84% (27/32) | 94% (15/16) |
| mlexp | 69% (22/32) | 69% (11/16) | 81% (26/32) | 69% (11/16) |

## Differences (95% interval, bootstrap over whole scenarios)

### plugin minus plain

| measure | difference | scenarios | checks right, plugin vs plain |
| --- | --- | --- | --- |
| primary | +11.3 points [+7.3, +15.3] | 6 | 93% (174/188) vs 81% (153/188) |
| detail | +25.0 points [+6.2, +45.8] | 6 | 100% (48/48) vs 75% (36/48) |
| work | +6.7 points [+0.7, +12.8] | 6 | 90% (126/140) vs 84% (117/140) |
| stated | +0.0 points [+0.0, +0.0] | 6 | 100% (28/28) vs 100% (28/28) |
| absent | +0.0 points [+0.0, +0.0] | 6 | 100% (12/12) vs 100% (12/12) |

### plugin minus hint

| measure | difference | scenarios | checks right, plugin vs hint |
| --- | --- | --- | --- |
| primary | +15.1 points [+7.5, +22.7] | 6 | 93% (174/188) vs 78% (73/94) |
| detail | +25.0 points [+4.2, +50.0] | 6 | 100% (48/48) vs 75% (18/24) |
| work | +11.9 points [+2.8, +24.2] | 6 | 90% (126/140) vs 79% (55/70) |
| stated | +0.0 points [+0.0, +0.0] | 6 | 100% (28/28) vs 100% (14/14) |
| absent | +0.0 points [+0.0, +0.0] | 6 | 100% (12/12) vs 100% (6/6) |

## Decision

"Considerably better" = plugin minus plain on the primary measure (checks right, detail and work questions) is at least 15 points AND the lower end of its 95% interval is above 5 points AND the plugin is not more than 5 points worse on `stated` and on `absent`.

**Result: the plugin is NOT shown to be considerably better.**

## Regraded after the results were known (not the planned measure)

A judge model that does not see the arm graded `detail`, `work` and `stated` again, from each check's description. `absent` is unchanged. The planned result above stands.

| arm | primary (detail + work) | detail | work | stated | absent | answers fully right |
| --- | --- | --- | --- | --- | --- | --- |
| plain | 86% (161/188) | 73% (35/48) | 90% (126/140) | 96% (27/28) | 100% (12/12) | 79% (85/108) |
| hint | 83% (78/94) | 71% (17/24) | 87% (61/70) | 93% (13/14) | 100% (6/6) | 74% (40/54) |
| plugin | 99% (187/188) | 100% (48/48) | 99% (139/140) | 93% (26/28) | 100% (12/12) | 97% (105/108) |
| full | 100% (94/94) | 100% (24/24) | 100% (70/70) | 86% (12/14) | 100% (6/6) | 96% (52/54) |

Primary measure per scenario:

| scenario | plain | hint | plugin | full |
| --- | --- | --- | --- | --- |
| dbmig | 91% (29/32) | 94% (15/16) | 100% (32/32) | 100% (16/16) |
| flaky | 83% (25/30) | 80% (12/15) | 100% (30/30) | 100% (15/15) |
| frontend | 78% (25/32) | 69% (11/16) | 97% (31/32) | 100% (16/16) |
| incident | 83% (25/30) | 80% (12/15) | 100% (30/30) | 100% (15/15) |
| infra | 91% (29/32) | 88% (14/16) | 100% (32/32) | 100% (16/16) |
| mlexp | 88% (28/32) | 88% (14/16) | 100% (32/32) | 100% (16/16) |

### plugin minus plain

| measure | difference | scenarios | checks right, plugin vs plain |
| --- | --- | --- | --- |
| primary | +13.9 points [+11.1, +16.7] | 6 | 99% (187/188) vs 86% (161/188) |
| detail | +27.1 points [+10.4, +45.8] | 6 | 100% (48/48) vs 73% (35/48) |
| work | +9.5 points [+4.4, +14.1] | 6 | 99% (139/140) vs 90% (126/140) |
| stated | -4.2 points [-12.5, +0.0] | 6 | 93% (26/28) vs 96% (27/28) |
| absent | +0.0 points [+0.0, +0.0] | 6 | 100% (12/12) vs 100% (12/12) |

### plugin minus hint

| measure | difference | scenarios | checks right, plugin vs hint |
| --- | --- | --- | --- |
| primary | +16.6 points [+10.9, +22.7] | 6 | 99% (187/188) vs 83% (78/94) |
| detail | +29.2 points [+8.3, +50.0] | 6 | 100% (48/48) vs 71% (17/24) |
| work | +12.3 points [+6.5, +17.0] | 6 | 99% (139/140) vs 87% (61/70) |
| stated | -1.4 points [-12.5, +8.3] | 6 | 93% (26/28) vs 93% (13/14) |
| absent | +0.0 points [+0.0, +0.0] | 6 | 100% (12/12) vs 100% (6/6) |

## Effort per answer

| arm | tool calls | model steps | seconds | cost USD | answers with a lookup | lookups outside own session | injected chars |
| --- | --- | --- | --- | --- | --- | --- | --- |
| plain | 0.6 | 1.6 | 7.2 | 0.3901 | 29% (31/108) | 0 | 0 |
| hint | 0.8 | 1.8 | 7.1 | 0.3825 | 30% (16/54) | 2 | 0 |
| plugin | 1.4 | 2.4 | 13.0 | 0.3914 | 57% (62/108) | 2 | 2508 |
| full | 0.7 | 1.7 | 16.2 | 0.3110 | 26% (14/54) | 0 | 0 |

## Compaction

| half | compactions | mean tokens before | mean tokens after |
| --- | --- | --- | --- |
| 1 | 12 | 151658 | 5644 |
| 2 | 12 | 165666 | 7647 |
