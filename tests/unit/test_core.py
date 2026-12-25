import json
import re
import subprocess
import sys

from compaction_guard import ClaudeCLI, LLM, HybridVerifier, Ledger, LLMError, PresenceVerifier, build_repair, keep_instructions
from compaction_guard.llm import parse_json


def make(*texts, category="fact"):
    ledger = Ledger()
    for text in texts:
        ledger.add(category, text)
    return ledger


def present(item_text, context):
    return PresenceVerifier().check(make(item_text).active(), context)[0].present


def test_ledger_ops_roundtrip(tmp_path):
    ledger = Ledger()
    counts = ledger.apply(
        [
            {"op": "add", "category": "constraint", "text": "Never push to main."},
            {"op": "add", "category": "constraint", "text": "never push to main"},
            {"op": "add", "category": "fact", "text": "The API port is 8443."},
            {"op": "update", "id": "L2", "text": "The API port is 9443."},
            {"op": "retire", "id": "nope"},
            "garbage",
        ],
        turn=1,
    )
    assert counts == {"added": 2, "updated": 1, "retired": 0, "skipped": 3}
    ledger.save(tmp_path / "ledger.json")
    loaded = Ledger.load(tmp_path / "ledger.json")
    assert [i.text for i in loaded.active()] == ["Never push to main.", "The API port is 9443."]
    assert loaded.add("fact", "New one").id == "L3"


def test_presence_finds_paraphrase_and_exact():
    assert present("The retry limit is 5 attempts.", "Summary: we set the retry limit to 5 attempts in the client.")


def test_presence_rejects_wrong_number_and_lost_negation():
    assert not present("The retry limit is 5 attempts.", "The retry limit is 50 attempts.")
    assert not present("Do not use Redis for the job queue.", "We use Redis for the job queue.")
    assert present("Do not use Redis for the job queue.", "Redis was rejected; do not use it for the job queue.")


def test_presence_requires_identifiers():
    assert not present("The bug is in `parse_header` in src/http/parse.py.", "There is a bug in the header parsing code.")
    assert present("The bug is in `parse_header` in src/http/parse.py.", "Bug located: parse_header (src/http/parse.py).")


def test_repair_respects_budget_and_priority():
    ledger = make("x" * 100, "y" * 100)
    ledger.add("constraint", "z" * 100)
    repair = build_repair(ledger.active(), max_chars=300)
    assert [i.text[0] for i in repair.included] == ["z"]
    assert len(repair.dropped) == 2 and len(repair.text) <= 300
    assert build_repair([]).text == "" and keep_instructions([]) == ""


def test_parse_json_tolerates_fences_and_prose():
    assert parse_json('Sure {oops}\n```json\n{"ops": []}\n```') == {"ops": []}


def test_presence_is_not_fooled_by_a_surviving_file_name():
    item = "Duplicate charges are caused by charge_client.py retrying after a read timeout."
    context = "Edited charge_client.py. Duplicate work was noted. Tests time out after a while."
    assert not present(item, context)


def test_judge_overrules_a_lexical_match_and_falls_back_when_it_fails():
    class Judge(LLM):
        def complete(self, system, prompt, **kwargs):
            return '{"results": [{"id": "L1", "present": false, "reason": "cause is gone"}]}'

    class Broken(LLM):
        def complete(self, system, prompt, **kwargs):
            raise LLMError("down")

    items = make("The retry limit is 5.").active()
    context = "The retry limit is 5."
    assert HybridVerifier(Judge()).check(items, context)[0].present is False
    assert HybridVerifier(Broken()).check(items, context)[0].present is True


def test_judge_batches_long_ledgers():
    seen = []

    class Judge(LLM):
        def complete(self, system, prompt, **kwargs):
            ids = re.findall(r"^(L\d+):", prompt, re.M)
            seen.append(len(ids))
            return json.dumps({"results": [{"id": i, "present": True} for i in ids]})

    items = make(*[f"Fact number {n} holds." for n in range(95)]).active()
    results = HybridVerifier(Judge()).check(items, "something unrelated")
    assert seen == [40, 40, 15] and all(r.present for r in results)


def test_cli_backend_reads_verbose_event_lists(monkeypatch):
    class Done:
        returncode, stderr = 0, b""
        stdout = json.dumps(
            [{"type": "system"}, {"type": "result", "result": "hi", "usage": {"input_tokens": 3}}]
        ).encode()

    monkeypatch.setattr(subprocess, "run", lambda *a, **k: Done())
    llm = ClaudeCLI(executable="claude")
    assert llm.complete("s", "p") == "hi" and llm.usage.input_tokens == 3


def test_cli_backend_sends_newlines_unchanged(monkeypatch):
    """Text mode would turn every newline into CRLF on Windows."""
    echo = (
        "import json, sys; "
        "print(json.dumps({'result': sys.stdin.buffer.read().decode('utf-8'), 'usage': {}}))"
    )
    run = subprocess.run
    monkeypatch.setattr(subprocess, "run", lambda command, **k: run([sys.executable, "-c", echo], **k))
    prompt = "<items>\nL1: caf\u00e9 \u00ac\nL2: two\n</items>"
    assert ClaudeCLI(executable="claude").complete("system", prompt) == prompt
