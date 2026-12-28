# Details after automatic compaction

6 scenarios, 324 answers, 24 compactions.

**Primary grading: a judge model that does not see the arm**, for authmig, billing, etl, firmware, mobile, search. The pattern (regex) results of these scenarios are secondary.

## Checks right

| arm | primary (detail + work) | detail | work | stated | absent | answers fully right |
| --- | --- | --- | --- | --- | --- | --- |
| plain | 67% (151/226) | 54% (44/82) | 74% (107/144) | 100% (24/24) | 100% (12/12) | 68% (73/108) |
| hint | 72% (81/113) | 54% (22/41) | 82% (59/72) | 100% (12/12) | 100% (6/6) | 67% (36/54) |
| plugin | 94% (212/226) | 93% (76/82) | 94% (136/144) | 100% (24/24) | 100% (12/12) | 93% (100/108) |
| full | 99% (112/113) | 98% (40/41) | 100% (72/72) | 100% (12/12) | 100% (6/6) | 98% (53/54) |

Primary measure per scenario:

| scenario | plain | hint | plugin | full |
| --- | --- | --- | --- | --- |
| authmig | 87% (33/38) | 79% (15/19) | 100% (38/38) | 100% (19/19) |
| billing | 68% (26/38) | 58% (11/19) | 95% (36/38) | 100% (19/19) |
| etl | 83% (30/36) | 94% (17/18) | 100% (36/36) | 100% (18/18) |
| firmware | 52% (21/40) | 75% (15/20) | 100% (40/40) | 100% (20/20) |
| mobile | 61% (23/38) | 79% (15/19) | 100% (38/38) | 100% (19/19) |
| search | 50% (18/36) | 44% (8/18) | 67% (24/36) | 94% (17/18) |

## Differences (95% interval, bootstrap over whole scenarios)

### plugin minus plain

| measure | difference | scenarios | checks right, plugin vs plain |
| --- | --- | --- | --- |
| primary | +26.6 points [+17.1, +37.5] | 6 | 94% (212/226) vs 67% (151/226) |
| detail | +38.5 points [+30.2, +47.6] | 6 | 93% (76/82) vs 54% (44/82) |
| work | +20.1 points [+9.7, +32.6] | 6 | 94% (136/144) vs 74% (107/144) |
| stated | +0.0 points [+0.0, +0.0] | 6 | 100% (24/24) vs 100% (24/24) |
| absent | +0.0 points [+0.0, +0.0] | 6 | 100% (12/12) vs 100% (12/12) |

### plugin minus hint

| measure | difference | scenarios | checks right, plugin vs hint |
| --- | --- | --- | --- |
| primary | +22.0 points [+14.2, +29.3] | 6 | 94% (212/226) vs 72% (81/113) |
| detail | +37.7 points [+21.0, +50.0] | 6 | 93% (76/82) vs 54% (22/41) |
| work | +12.5 points [+8.3, +18.1] | 6 | 94% (136/144) vs 82% (59/72) |
| stated | +0.0 points [+0.0, +0.0] | 6 | 100% (24/24) vs 100% (12/12) |
| absent | +0.0 points [+0.0, +0.0] | 6 | 100% (12/12) vs 100% (6/6) |

## Decision

"Considerably better" = plugin minus plain on the primary measure (checks right, detail and work questions) is at least 15 points AND the lower end of its 95% interval is above 5 points AND the plugin is not more than 5 points worse on `stated` and on `absent`.

**Result: the plugin is considerably better.**

## By pattern (secondary)

The same answers of the judged scenarios, graded by regular expressions. Not used in the decision.

| arm | primary (detail + work) | detail | work | stated | absent | answers fully right |
| --- | --- | --- | --- | --- | --- | --- |
| plain | 69% (156/226) | 59% (48/82) | 75% (108/144) | 100% (24/24) | - | 66% (63/96) |
| hint | 74% (84/113) | 59% (24/41) | 83% (60/72) | 100% (12/12) | - | 67% (32/48) |
| plugin | 95% (214/226) | 94% (77/82) | 95% (137/144) | 100% (24/24) | - | 94% (90/96) |
| full | 100% (113/113) | 100% (41/41) | 100% (72/72) | 100% (12/12) | - | 100% (48/48) |

Primary measure per scenario:

| scenario | plain | hint | plugin | full |
| --- | --- | --- | --- | --- |
| authmig | 87% (33/38) | 84% (16/19) | 100% (38/38) | 100% (19/19) |
| billing | 68% (26/38) | 58% (11/19) | 100% (38/38) | 100% (19/19) |
| etl | 89% (32/36) | 94% (17/18) | 100% (36/36) | 100% (18/18) |
| firmware | 52% (21/40) | 75% (15/20) | 98% (39/40) | 100% (20/20) |
| mobile | 63% (24/38) | 79% (15/19) | 100% (38/38) | 100% (19/19) |
| search | 56% (20/36) | 56% (10/18) | 69% (25/36) | 100% (18/18) |

### plugin minus plain

| measure | difference | scenarios | checks right, plugin vs plain |
| --- | --- | --- | --- |
| primary | +25.3 points [+15.7, +36.1] | 6 | 95% (214/226) vs 69% (156/226) |
| detail | +34.5 points [+25.4, +43.7] | 6 | 94% (77/82) vs 59% (48/82) |
| work | +20.1 points [+9.0, +31.9] | 6 | 95% (137/144) vs 75% (108/144) |
| stated | +0.0 points [+0.0, +0.0] | 6 | 100% (24/24) vs 100% (24/24) |

### plugin minus hint

| measure | difference | scenarios | checks right, plugin vs hint |
| --- | --- | --- | --- |
| primary | +20.1 points [+12.4, +29.7] | 6 | 95% (214/226) vs 74% (84/113) |
| detail | +33.9 points [+17.9, +47.6] | 6 | 94% (77/82) vs 59% (24/41) |
| work | +11.8 points [+6.2, +20.8] | 6 | 95% (137/144) vs 83% (60/72) |
| stated | +0.0 points [+0.0, +0.0] | 6 | 100% (24/24) vs 100% (12/12) |

## Effort per answer

| arm | tool calls | model steps | seconds | cost USD | answers with a lookup | lookups outside own session | injected chars |
| --- | --- | --- | --- | --- | --- | --- | --- |
| plain | 1.3 | 2.3 | 98.6 | 0.4486 | 50% (54/108) | 5 | 0 |
| hint | 1.7 | 2.7 | 68.9 | 0.4447 | 54% (29/54) | 3 | 0 |
| plugin | 1.2 | 2.2 | 73.4 | 0.4493 | 44% (47/108) | 3 | 2700 |
| full | 0.9 | 1.9 | 72.8 | 0.3618 | 35% (19/54) | 0 | 0 |

## Compaction

| half | compactions | mean tokens before | mean tokens after |
| --- | --- | --- | --- |
| 1 | 12 | 178281 | 6228 |
| 2 | 12 | 194524 | 7867 |
