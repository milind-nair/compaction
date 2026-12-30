---
description: Show where compaction-repair keeps the archive of this session and how often it added excerpts. Use when the user asks about compaction-repair or its archive.
---

Run this command and show the user its output as it is. If `python3` is not available, use `python` or `py -3`.

```
python3 "${CLAUDE_PLUGIN_ROOT}/hooks/run.py" status --data-dir "${CLAUDE_PLUGIN_DATA}" --session "${CLAUDE_SESSION_ID}"
```
