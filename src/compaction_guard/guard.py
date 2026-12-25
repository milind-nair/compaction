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
from .llm import LLM, LLMError, default_llm
from .messages import content_text, render
from .repairer import REPAIR_HEADER, Repair, build_repair, keep_instructions
from .strategies import Summarize, normalize
from .verifier import CheckResult, HybridVerifier, PresenceVerifier, ProbeVerifier

_ALL = 10**9  # render tool results in full when verifying: kept text counts as surviving


@dataclass
class CompactionResult:
    messages: list[dict]
    checked: list[CheckResult] = field(default_factory=list)
    missing: list[CheckResult] = field(default_factory=list)
    repair: Repair = field(default_factory=Repair)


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
    ) -> None:
        if verify not in ("judge", "presence"):
            raise ValueError('verify must be "judge" or "presence"')
        self.llm = llm or default_llm()
        self.strategy = strategy or Summarize()
        self.verifier = HybridVerifier(self.llm) if verify == "judge" else PresenceVerifier()
        self.every_n = max(every_n, 1)
        self.max_repair_chars = max_repair_chars
        self.ledger_path = ledger_path
        if ledger is None:
            ledger = Ledger.load(ledger_path) if ledger_path else Ledger()
        self.ledger = ledger
        self.extractor = Extractor(self.llm)
        self.last_error: LLMError | None = None
        self._pending: list[str] = []
        self._turn = max((item.turn for item in ledger.items.values()), default=0)

    def observe(self, turn) -> None:
        """Record a finished turn: one message or a list of messages."""
        messages = turn if isinstance(turn, list) else [turn]
        text = render([_without_repairs(m) for m in normalize(messages)])
        if not text:
            return
        self._turn += 1
        self._pending.append(text)
        if len(self._pending) >= self.every_n:
            self.flush()

    def flush(self) -> dict | None:
        """Extract from unprocessed turns. Returns the change counts.

        Returns None when the model call fails; the turns are kept for the next
        flush and the error is in ``last_error``.
        """
        if not self._pending:
            return {"added": 0, "updated": 0, "retired": 0, "skipped": 0}
        try:
            counts = self.extractor.extract(self.ledger, "\n\n".join(self._pending), self._turn)
        except LLMError as error:
            self.last_error = error
            return None
        self._pending.clear()
        self.last_error = None
        if self.ledger_path:
            self.ledger.save(self.ledger_path)
        return counts

    def compact(self, messages, system: str = "") -> CompactionResult:
        """Compact, check the result against the ledger, and put back what was lost.

        ``system`` is your system prompt, if any: items stated there are not lost.
        Raises LLMError if a summarizing strategy cannot reach the model.
        """
        self.flush()
        items = self.ledger.active()
        compacted = self.strategy(messages, self.llm, keep_instructions(items))
        compacted = normalize(compacted)
        if not items:
            return CompactionResult(compacted)
        context = "\n\n".join(filter(None, (content_text(system), render(compacted, max_tool_chars=_ALL))))
        checked = self.verifier.check(items, context)
        missing = [result for result in checked if not result.present]
        repair = build_repair([result.item for result in missing], self.max_repair_chars)
        if repair.text:
            compacted = _inject(compacted, repair.text)
        return CompactionResult(compacted, checked, missing, repair)

    def probe(self, messages) -> list[CheckResult]:
        """Ask the model about each item using only these messages. Raises LLMError."""
        self.flush()
        context = render(normalize(messages), max_tool_chars=_ALL)
        return ProbeVerifier(self.llm).check(self.ledger.active(), context)
