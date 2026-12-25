"""Render Messages-API style message lists as plain text."""

from __future__ import annotations

import json


def _get(block, key, default=None):
    return block.get(key, default) if isinstance(block, dict) else getattr(block, key, default)


# ``max_tool_chars`` is where a tool call or result is cut; None keeps all of it.


def block_text(block, max_tool_chars: int | None) -> str:
    kind = _get(block, "type")
    if kind == "text":
        return _get(block, "text", "")
    if kind == "tool_use":
        args = json.dumps(_get(block, "input", {}), ensure_ascii=False, default=str)
        return f"[tool call {_get(block, 'name')}: {args[:max_tool_chars]}]"
    if kind == "tool_result":
        content = _get(block, "content", "")
        if not isinstance(content, str):
            content = "\n".join(block_text(part, max_tool_chars) for part in content or [])
        return f"[tool result: {content[:max_tool_chars]}]"
    if kind == "compaction":
        return _get(block, "content", "") or ""
    return ""


def content_text(content, max_tool_chars: int | None = 2000) -> str:
    if isinstance(content, str):
        return content
    return "\n".join(filter(None, (block_text(b, max_tool_chars) for b in content or [])))


def render(messages, max_tool_chars: int | None = 2000) -> str:
    parts = []
    for message in messages:
        text = content_text(_get(message, "content", ""), max_tool_chars)
        if text:
            parts.append(f"{_get(message, 'role', 'user')}: {text}")
    return "\n\n".join(parts)
