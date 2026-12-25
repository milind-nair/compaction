"""Verify what survived compaction, and repair what did not."""

from .extractor import Extractor
from .ledger import CATEGORIES, Item, Ledger
from .llm import LLM, AnthropicLLM, ClaudeCLI, LLMError, Usage, default_llm
from .repairer import Repair, build_repair, keep_instructions
from .verifier import CheckResult, HybridVerifier, PresenceVerifier, ProbeVerifier

__version__ = "0.1.0"

__all__ = [
    "CATEGORIES", "Item", "Ledger", "LLM", "AnthropicLLM", "ClaudeCLI", "LLMError", "Usage",
    "default_llm", "Extractor", "CheckResult", "PresenceVerifier", "HybridVerifier",
    "ProbeVerifier", "Repair", "build_repair", "keep_instructions",
]
