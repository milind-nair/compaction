"""Checks what survived context compaction and puts back what was lost."""

from .behavior import BehaviorChecker
from .extractor import Extractor
from .guard import CompactionGuard, CompactionResult
from .ledger import CATEGORIES, Item, Ledger
from .llm import LLM, AnthropicLLM, ClaudeCLI, LLMError, Usage, default_llm
from .repairer import Repair, build_repair, keep_instructions
from .strategies import MaskObservations, StructuredState, Summarize, Truncate
from .verifier import CheckResult, HybridVerifier, PresenceVerifier, ProbeVerifier

__version__ = "0.4.0"

__all__ = [
    "CATEGORIES", "Item", "Ledger", "LLM", "AnthropicLLM", "ClaudeCLI", "LLMError", "Usage",
    "default_llm", "Extractor", "CheckResult", "PresenceVerifier", "HybridVerifier",
    "ProbeVerifier", "Repair", "build_repair", "keep_instructions", "BehaviorChecker",
    "CompactionGuard", "CompactionResult", "Truncate", "MaskObservations", "Summarize",
    "StructuredState",
]
