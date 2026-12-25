"""The SDK adapter: three calls that fit around any message-list agent loop.

    guard = CompactionGuard()
    guard.observe(messages[-2:])           # after each turn
    result = guard.compact(messages)       # when the history gets long
    messages = result.messages
    guard.probe(messages)                  # optional: can the model still use each item?
"""

from __future__ import annotations

from dataclasses import dataclass, field

from .extractor import Extractor
from .ledger import Ledger
from .llm import LLM, BadReply, LLMError, default_llm
from .messages import content_text, render
from .repairer import REPAIR_HEADER, Repair, build_repair, keep_instructions
from .strategies import Summarize, normalize
from .verifier import CheckResult, HybridVerifier, PresenceVerifier, ProbeVerifier

_ALL = 10**9  # render tool results in full when verifying: kept text counts as surviving
_MAX_BAD_REPLIES = 3


@dataclass
class CompactionResult:
    messages: list[dict]
    checked: list[CheckResult] = field(default_factory=list)
    missing: list[CheckResult] = field(default_factory=list)
    repair: Repair = field(default_factory=Repair)
    error: LLMError | None = None  # why the ledger could not be brought up to date
    ledger_behind: bool = False  # recent turns are not in the ledger, so they were not checked


def _without_repairs(message: dict) -> dict:
    """Drop injected repair blocks so the extractor does not read the ledger back."""
    content = message.get("content")
    if not isinstance(content, list):
        return message
    kept = [
        b for b in content
        if not (b.get("type") == "text" and str(b.get("text", "")).startswith(REPAIR_HEADER))
    ]
    return dict(message, content=kept)


def _inject(messages: list[dict], text: str) -> list[dict]:
    """Add the repair to the last user message, or else to the opening one."""
    block = {"type": "text", "text": text}
    if not messages or messages[0].get("role") != "user":
        return [{"role": "user", "content": [block]}] + messages
    index = len(messages) - 1 if messages[-1].get("role") == "user" else 0
    content = messages[index].get("content", "")
    if isinstance(content, str):
        content = [{"type": "text", "text": content}] if content.strip() else []
    out = list(messages)
    out[index] = dict(messages[index], content=list(content) + [block])
    return out


class CompactionGuard:
    def __init__(
        self,
        llm: LLM | None = None,
        strategy=None,
        verify: str = "judge",
        every_n: int = 1,
        max_repair_chars: int = 4000,
        ledger: Ledger | None = None,
        ledger_path=None,
        steer: bool = False,
    ) -> None:
        if verify not in ("judge", "presence"):
            raise ValueError('verify must be "judge" or "presence"')
        self.llm = llm or default_llm()
        self.strategy = strategy or Summarize()
        self.verifier = HybridVerifier(self.llm) if verify == "judge" else PresenceVerifier()
        self.every_n = max(every_n, 1)
        self.max_repair_chars = max_repair_chars
        self.steer = steer  # also tell the strategy which items to keep
        self.ledger_path = ledger_path
        if ledger is None:
            ledger = Ledger.load(ledger_path) if ledger_path else Ledger()
        self.ledger = ledger
        self.extractor = Extractor(self.llm)
        self.last_error: LLMError | None = None
        self.skipped_chunks = 0  # pieces of transcript given up on, never recorded
        self.skipped_chars = 0
        self._pending: list[str] = []  # turns not yet cut into chunks
        self._chunks: list[str] = []  # waiting for extraction, oldest first
        self._bad_replies = 0  # in a row, for the oldest chunk
        self._turn = max((item.turn for item in ledger.items.values()), default=0)

    def observe(self, turn) -> None:
        """Record a finished turn: one message or a list of messages."""
        messages = turn if isinstance(turn, list) else [turn]
        text = render([_without_repairs(m) for m in normalize(messages)])
        if not text:
            return
        self._turn += 1
        self._pending.append(text)
        if self._chunks or len(self._pending) >= self.every_n:
            self.flush()

    def flush(self) -> dict | None:
        """Extract from unprocessed turns. Returns the change counts.

        Returns None when a model call fails; what is not yet recorded is kept for
        the next flush and the error is in ``last_error``. Progress made before the
        failure is kept and saved. A piece of text that gets an unusable reply
        three times in a row is dropped and counted in ``skipped_chunks``.
        """
        self._cut_chunks()
        totals = {"added": 0, "updated": 0, "retired": 0, "skipped": 0}
        while self._chunks:
            try:
                counts = self.extractor.extract(self.ledger, self._chunks[0], self._turn)
            except BadReply as error:
                self.last_error = error
                self._bad_replies += 1
                if self._bad_replies < _MAX_BAD_REPLIES:
                    return None
                self.skipped_chunks += 1
                self.skipped_chars += len(self._chunks.pop(0))
                self._bad_replies = 0
                continue
            except LLMError as error:  # no answer was had: never a reason to drop text
                self.last_error = error
                self._bad_replies = 0
                return None
            self._chunks.pop(0)
            self._bad_replies = 0
            for key, value in counts.items():
                totals[key] += value
            if self.ledger_path:
                self.ledger.save(self.ledger_path)
        self.last_error = None
        return totals

    def _cut_chunks(self) -> None:
        """Cut new turns into pieces of one model call each, which then stay as they are."""
        if not self._pending:
            return
        text = "\n\n".join(self._pending)
        self._pending.clear()
        size = self.extractor.max_chars
        # Join the last waiting piece, unless the model has already choked on it.
        if self._chunks and (len(self._chunks) > 1 or not self._bad_replies):
            if len(self._chunks[-1]) + len(text) + 2 <= size:
                text = f"{self._chunks.pop()}\n\n{text}"
        pieces = (text[start : start + size] for start in range(0, len(text), size))
        self._chunks.extend(piece for piece in pieces if piece.strip())

    def compact(self, messages, system: str = "") -> CompactionResult:
        """Compact, check the result against the ledger, and put back what was lost.

        ``system`` is your system prompt, if any: items stated there are not lost.
        Raises LLMError if a summarizing strategy cannot reach the model. If only the
        ledger update fails, ``ledger_behind`` and ``error`` say so in the result.
        """
        behind = self.flush() is None
        error = self.last_error if behind else None
        items = self.ledger.active()
        compacted = self.strategy(messages, self.llm, keep_instructions(items) if self.steer else "")
        compacted = normalize(compacted)
        if not items:
            return CompactionResult(compacted, error=error, ledger_behind=behind)
        context = "\n\n".join(filter(None, (content_text(system), render(compacted, max_tool_chars=_ALL))))
        checked = self.verifier.check(items, context)
        missing = [result for result in checked if not result.present]
        repair = build_repair([result.item for result in missing], self.max_repair_chars)
        if repair.text:
            compacted = _inject(compacted, repair.text)
        return CompactionResult(compacted, checked, missing, repair, error, behind)

    def probe(self, messages) -> list[CheckResult]:
        """Ask the model about each item using only these messages. Raises LLMError."""
        self.flush()
        context = render(normalize(messages), max_tool_chars=_ALL)
        return ProbeVerifier(self.llm).check(self.ledger.active(), context)
