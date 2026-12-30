"""A small chat loop with compaction-repair wrapped around it.

    pip install -e ".[api]"
    ant auth login   # or set ANTHROPIC_API_KEY
    python examples/agent_loop.py

The guard uses a small model for its own calls; the agent uses AGENT_MODEL.
"""

import os

import anthropic

from compaction_repair.guard import CompactionGuard
from compaction_repair.llm import AnthropicLLM
from compaction_repair.strategies import Summarize

AGENT_MODEL = os.environ.get("AGENT_MODEL", "claude-opus-5-6")

SCRIPT = [
    "We are adding a job queue to the billing service. Do not use Redis for it.",
    "The API listens on port 8443. Keep that in mind.",
    "What would you do first? Answer in two sentences.",
    "Sounds fine. What test would you write for it?",
    "Before we go on: how would you handle retries?",
    "Now remind me which port the API uses and what queue backend is off the table.",
]


def main() -> None:
    client = anthropic.Anthropic()
    guard = CompactionGuard(llm=AnthropicLLM(client=client), strategy=Summarize(keep_last=2))
    messages = []
    for text in SCRIPT:
        messages.append({"role": "user", "content": text})
        response = client.beta.messages.create(
            model=AGENT_MODEL,
            max_tokens=16000,
            messages=messages,
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
        )
        if response.stop_reason == "refusal":
            raise SystemExit("The model declined this request.")
        messages.append({"role": "assistant", "content": response.content})
        reply = "".join(b.text for b in response.content if b.type == "text")
        print(f"\nuser: {text}\nagent: {reply}")
        guard.observe(messages[-2:])

        # A real loop would compact on token count; a short fixed length shows it here.
        if len(messages) >= 6:
            result = guard.compact(messages)
            messages = result.messages
            print(
                f"\n-- compacted: {len(result.checked)} items checked, "
                f"{len(result.missing)} missing, {len(result.repair.included)} repaired --"
            )
            if result.repair.text:
                print(result.repair.text)

    if guard.last_error:
        print(f"\nwarning: the last extraction failed: {guard.last_error}")
    print("\nledger:")
    for item in guard.ledger.active():
        print(f"  [{item.category}] {item.text}")


if __name__ == "__main__":
    main()
