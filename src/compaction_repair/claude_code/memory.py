"""The instruction files Claude Code puts back into context after a compaction."""

from __future__ import annotations

import os
import re
from pathlib import Path

MAX_CHARS = 60_000


def loaded_memory(project_dir: str) -> str:
    """CLAUDE.md from the user config dir, the project directory and each parent.

    Deliberately skips @imports, .claude/rules and nested directories: wrongly
    believing an item is loaded leaves it lost, while missing one only costs a
    redundant repair. HTML comments are dropped for the same reason: Claude Code
    does not load them.
    """
    config = os.environ.get("CLAUDE_CONFIG_DIR")
    paths = [(Path(config) if config else Path.home() / ".claude") / "CLAUDE.md"]
    if project_dir:
        project = Path(project_dir).resolve()
        for folder in (project, *project.parents):
            paths += [folder / "CLAUDE.md", folder / ".claude" / "CLAUDE.md", folder / "CLAUDE.local.md"]
    seen: set = set()
    texts = []
    for path in paths:
        try:
            real = path.resolve()
            if real in seen:
                continue
            seen.add(real)
            text = real.read_text(encoding="utf-8-sig")
        except (OSError, ValueError, RuntimeError):  # missing, unreadable, not UTF-8, link loop
            continue
        texts.append(re.sub(r"<!--.*?-->", "", text, flags=re.S))
    return "\n\n".join(texts)[:MAX_CHARS]
