---
description: Show what compaction-guard is tracking in this session and what the last compaction lost. Use when the user asks about compaction-guard, its ledger, or what compaction dropped.
---

Run this command and show the user its output as it is. If `python3` is not available, use `python` or `py -3`.

```
python3 "${CLAUDE_PLUGIN_ROOT}/hooks/run.py" status --data-dir "${CLAUDE_PLUGIN_DATA}" --session "${CLAUDE_SESSION_ID}"
```
