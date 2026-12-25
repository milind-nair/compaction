"""The ledger: the list of load-bearing items that must survive compaction."""

from __future__ import annotations

import json
import os
import re
import tempfile
import time
from dataclasses import asdict, dataclass
from pathlib import Path

# Listed in repair priority order: when the repair budget is tight,
# earlier categories are injected first.
CATEGORIES = ("constraint", "decision", "open_task", "preference", "fact")


@dataclass
class Item:
    id: str
    category: str
    text: str
    turn: int
    active: bool = True


def _normalize(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip().rstrip(".").lower()


class Ledger:
    def __init__(self) -> None:
        self.items: dict[str, Item] = {}
        self._next = 1

    def add(self, category: str, text: str, turn: int = 0) -> Item:
        """Add an item. Re-adding an active item's exact text returns it unchanged."""
        text = " ".join(str(text).split())
        if not text:
            raise ValueError("item text is empty")
        if category not in CATEGORIES:
            category = "fact"
        for item in self.items.values():
            if item.active and _normalize(item.text) == _normalize(text):
                return item
        item = Item(f"L{self._next}", category, text, turn)
        self._next += 1
        self.items[item.id] = item
        return item

    def update(self, item_id: str, text: str, turn: int = 0) -> bool:
        """Reword an active item. A retired item stays retired.

        If another active item already says ``text``, this one is retired instead.
        """
        item = self.items.get(item_id)
        text = " ".join(str(text).split())
        if item is None or not item.active or not text:
            return False
        wanted = _normalize(text)
        if any(o is not item and o.active and _normalize(o.text) == wanted for o in self.items.values()):
            item.active = False
        else:
            item.text, item.turn = text, turn
        return True

    def retire(self, item_id: str) -> bool:
        item = self.items.get(item_id)
        if item is None or not item.active:
            return False
        item.active = False
        return True

    def active(self) -> list[Item]:
        """Active items, highest repair priority first and newest first within a category."""
        return sorted(
            (i for i in self.items.values() if i.active),
            key=lambda i: (CATEGORIES.index(i.category), -i.turn, -int(i.id[1:])),
        )

    def apply(self, ops: list, turn: int = 0) -> dict:
        """Apply extractor operations, skipping malformed ones. Returns counts."""
        counts = {"added": 0, "updated": 0, "retired": 0, "skipped": 0}
        for op in ops:
            try:
                kind = op["op"]
                if kind == "add":
                    before = self._next
                    self.add(op.get("category", "fact"), op["text"], turn)
                    counts["added" if self._next > before else "skipped"] += 1
                elif kind == "update" and self.update(op["id"], op["text"], turn):
                    counts["updated"] += 1
                elif kind == "retire" and self.retire(op["id"]):
                    counts["retired"] += 1
                else:
                    counts["skipped"] += 1
            except (KeyError, TypeError, ValueError):
                counts["skipped"] += 1
        return counts

    def to_dict(self) -> dict:
        return {"version": 1, "next": self._next, "items": [asdict(i) for i in self.items.values()]}

    @classmethod
    def from_dict(cls, data: dict) -> "Ledger":
        ledger = cls()
        for raw in data.get("items", []):
            item = Item(**raw)
            ledger.items[item.id] = item
        ledger._next = data.get("next", len(ledger.items) + 1)
        return ledger

    def save(self, path) -> None:
        write_json(path, self.to_dict())

    @classmethod
    def load(cls, path) -> "Ledger":
        """The saved ledger, or an empty one if there is no file. A damaged file raises."""
        try:
            text = _read_text(Path(path))
        except (FileNotFoundError, NotADirectoryError):
            return cls()
        return cls.from_dict(json.loads(text))


def _retry(action):
    """Windows raises PermissionError while another process has the file open; wait up to 1 s."""
    deadline = time.monotonic() + 1.0
    delay = 0.01
    while True:
        try:
            return action()
        except PermissionError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(delay)
            delay = min(delay * 2, 0.1)


def _read_text(path: Path) -> str:
    return _retry(lambda: path.read_text(encoding="utf-8"))


def read_json(path, default):
    """The file's JSON, or ``default`` if it is missing or not valid JSON.

    A file that stays locked raises PermissionError: taking it for empty would
    overwrite what it holds.
    """
    try:
        return json.loads(_read_text(Path(path)))
    except (FileNotFoundError, NotADirectoryError, ValueError):
        return default


def write_json(path, data) -> None:
    write_text(path, json.dumps(data, indent=2, ensure_ascii=False))


def write_text(path, text: str) -> None:
    """Atomically replace a file, so a killed process never leaves half a ledger."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
        _retry(lambda: os.replace(tmp, path))
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
