"""Turn missing items into a short, budgeted block of text to put back into context."""

from __future__ import annotations

from dataclasses import dataclass, field

from .ledger import Item

REPAIR_HEADER = (
    "[compaction-guard] The conversation was compacted and the summary dropped these items "
    "from earlier. They are still in force:"
)
KEEP_HEADER = (
    "Write the full summary you would write without this note, covering everything that matters. "
    "The list below is incomplete: it is a check for a few items, not an outline, so do not drop "
    "or shorten anything because it is missing here. When the summary is done, make sure it also "
    "states each of these, with exact names, numbers and paths and with every 'not':"
)


@dataclass
class Repair:
    text: str = ""
    included: list[Item] = field(default_factory=list)
    dropped: list[Item] = field(default_factory=list)


def _line(item: Item) -> str:
    return f"- ({item.category.replace('_', ' ')}) {item.text}"


def join_repair(header: str, items: list[Item]) -> str:
    return "\n".join([header, *map(_line, items)]) if items else ""


def split_repair(text: str) -> tuple[str, list[Item]]:
    """The header and items of a repair's text: what ``join_repair`` put together."""
    header, *blocks = text.split("\n- (")
    items = []
    for number, block in enumerate(blocks):
        category, _, body = block.partition(") ")
        items.append(Item(str(number), category, body, 0))
    return header, items


def _fit(header: str, items: list[Item], max_chars: int) -> Repair:
    """Add items in the order given while they fit the budget."""
    repair = Repair()
    size = len(header)
    for item in items:
        length = len(_line(item)) + 1
        if size + length > max_chars:
            repair.dropped.append(item)
            continue
        size += length
        repair.included.append(item)
    repair.text = join_repair(header, repair.included)
    return repair


def build_repair(missing: list[Item], max_chars: int = 4000) -> Repair:
    """``missing`` should be in priority order, as ``Ledger.active()`` returns it."""
    return _fit(REPAIR_HEADER, missing, max_chars)


def keep_instructions(items: list[Item], max_chars: int = 8000) -> str:
    """Instructions for the summarizer. Claude Code caps hook output at 10,000 characters."""
    return _fit(KEEP_HEADER, items, max_chars).text
