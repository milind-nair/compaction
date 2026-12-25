from compaction_guard import Ledger, PresenceVerifier, build_repair, keep_instructions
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
