"""Validate every scenario.  Usage: python check.py [-v] [id ...]"""
import importlib
import json
import os
import random
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.dont_write_bytecode = True
pkg = __import__(os.path.basename(os.path.dirname(os.path.abspath(__file__))))

TOOLS = ("Bash", "Read", "Grep")
WANT_KINDS = {"detail": 4, "work": 2, "stated": 2, "absent": 1}


def search(patterns, text):
    for p in patterns:
        m = re.search(p, text, re.IGNORECASE)
        if m:
            return m
    return None


def check_second(sid, s):
    """Second set: frozen sessions, expected sentences, sources match the draw."""
    out = []
    module = importlib.import_module(pkg.__name__ + "." + sid)
    session = module.make(vars(module))
    if session.frozen_hash() != module.FROZEN:
        out.append("session changed since it was frozen")
    draws = []
    for half in (0, 1):
        n = len(session.calls(half))
        r = random.Random("draw-" + sid)
        order = [r.sample(range(len(session.calls(h))), len(session.calls(h))) for h in (0, 1)]
        draws.append(order[half])
        if module.DRAW(len(session.calls(0)), len(session.calls(1)))[half] != order[half]:
            out.append("DRAW is not the seeded permutation")
    skipped = {(h, p) for h, p, _ in module.SKIPPED}
    offset = len(s["halves"][0])
    turns = [t for half in s["halves"] for t in half]
    for half in (0, 1):
        usable = [p for p in range(len(draws[half])) if (half, p) not in skipped]
        flat = [(t + (offset if half else 0), c)
                for t, turn in enumerate(s["halves"][half]) for c in range(len(turn["tools"]))]
        mine = [q for q in s["questions"] if q.get("draw", [None])[0] == half]
        got = sorted((q["draw"][1], q["kind"]) for q in mine)
        want = sorted([(usable[0], "detail"), (usable[1], "detail"), (usable[2], "work")])
        if got != want:
            out.append("half %d draw positions %s, expected %s" % (half + 1, got, want))
        for q in mine:
            refs = [tuple(o) for o in q["source_outputs"]]
            if refs[0] != flat[draws[half][q["draw"][1]]]:
                out.append(q["id"] + " first source is not the drawn output")
            if q["kind"] == "detail" and len(refs) != 1:
                out.append(q["id"] + " detail must have one source output")
            if q["kind"] == "work" and not (3 <= len(set(refs)) <= 5):
                out.append(q["id"] + " work needs the drawn output plus 2-4 others")
            text = "\n".join(turns[t]["tools"][c]["output"] for t, c in refs)
            for c in q["checks"]:
                if not search(c["any"], text):
                    out.append("%s not in its source outputs: %s" % (c["id"], c["expected"]))
    typed = "\n".join(t["user"] + "\n" + t["assistant"] for t in turns)
    for q in s["questions"]:
        for c in q["checks"]:
            if not c.get("expected", "").endswith("."):
                out.append(c["id"] + " has no expected sentence")
    return out


def validate(sid, verbose):
    problems, notes = [], []
    s = pkg.load(sid)
    if json.dumps(s, sort_keys=True) != json.dumps(pkg.load(sid), sort_keys=True):
        problems.append("two builds differ")
    if s["id"] != sid:
        problems.append("id mismatch")
    if len(s["halves"]) != 2:
        problems.append("need two halves")

    turns = [t for half in s["halves"] for t in half]
    first = len(s["halves"][0])
    sizes, counts = [], []
    for h, half in enumerate(s["halves"]):
        chars, calls, with_tools, outs = 0, 0, 0, []
        for t in half:
            chars += len(t["user"]) + len(t["assistant"])
            with_tools += 1 if 1 <= len(t["tools"]) <= 3 else 0
            if len(t["tools"]) > 3:
                problems.append("turn with more than 3 tool calls")
            for c in t["tools"]:
                if c["name"] not in TOOLS:
                    problems.append("unknown tool " + c["name"])
                chars += len(c["output"])
                calls += 1
                outs.append(len(c["output"]))
        sizes.append(chars)
        counts.append((len(half), calls, outs))
        if not 290000 <= chars <= 330000:
            problems.append("half %d has %d chars" % (h + 1, chars))
        if not 18 <= len(half) <= 25:
            problems.append("half %d has %d turns" % (h + 1, len(half)))
        if with_tools < 0.8 * len(half):
            problems.append("half %d: too few turns with tools" % (h + 1))

    typed = "\n".join(t["user"] + "\n" + t["assistant"] for t in turns)
    ids, kinds = [], {}
    for q in s["questions"]:
        ids.append(q["id"])
        kinds[q["kind"]] = kinds.get(q["kind"], 0) + 1
        src = q["source_turns"]
        if any(i < 0 or i >= len(turns) for i in src):
            problems.append(q["id"] + " bad source turn")
            continue
        outputs = "\n".join(c["output"] for i in src for c in turns[i]["tools"])
        spoken = "\n".join(turns[i]["user"] + "\n" + turns[i]["assistant"] for i in src)
        if q["kind"] == "absent":
            if q["checks"]:
                problems.append(q["id"] + " absent question has checks")
            continue
        if not q["checks"]:
            problems.append(q["id"] + " has no checks")
        if q["kind"] == "work" and not 5 <= len(q["checks"]) <= 6:
            problems.append("%s work needs 5-6 checks" % q["id"])
        if q["kind"] == "detail" and len(q["checks"]) > 2:
            problems.append(q["id"] + " detail needs 1-2 checks")
        for c in q["checks"]:
            ids.append(c["id"])
            if q["kind"] in ("detail", "work"):
                if not search(c["any"], outputs):
                    problems.append("%s not found in source outputs: %s" % (c["id"], c["what"]))
                m = search(c["any"], typed)
                if m:
                    problems.append("%s appears in conversation text: %r" % (c["id"], m.group(0)))
                m = search(c["any"], q["prompt"])
                if m:
                    problems.append("%s appears in the prompt: %r" % (c["id"], m.group(0)))
                others = [i for i, t in enumerate(turns) if i not in src
                          and search(c["any"], "\n".join(x["output"] for x in t["tools"]))]
                if others:
                    notes.append("%s also matches outputs of turns %s" % (c["id"], others[:8]))
            else:
                if not search(c["any"], spoken):
                    problems.append("%s not found in source conversation: %s" % (c["id"], c["what"]))
    if len(ids) != len(set(ids)):
        problems.append("duplicate ids")
    if len(s["questions"]) != 9 or kinds != WANT_KINDS:
        problems.append("question mix is %s" % kinds)

    if sid in pkg.SETS["second"]:
        problems += check_second(sid, s)

    srcs = [i for q in s["questions"] for i in q["source_turns"]]
    row = {
        "id": sid,
        "turns": "%d+%d" % (counts[0][0], counts[1][0]),
        "calls": "%d+%d" % (counts[0][1], counts[1][1]),
        "chars1": sizes[0], "chars2": sizes[1],
        "outmed": sorted(counts[0][2] + counts[1][2])[(counts[0][1] + counts[1][1]) // 2],
        "checks": sum(len(q["checks"]) for q in s["questions"]),
        "src": "%d/%d" % (sum(i < first for i in srcs), sum(i >= first for i in srcs)),
        "problems": len(problems),
    }
    return row, problems, notes


def main(argv):
    verbose = "-v" in argv
    wanted = [a for a in argv if a != "-v"] or pkg.SCENARIOS + pkg.SETS["second"]
    fmt = "%-10s %-6s %-6s %8s %8s %7s %6s %7s %8s"
    print(fmt % ("id", "turns", "calls", "chars_h1", "chars_h2", "med_out",
                 "checks", "src1/2", "problems"))
    bad = []
    for sid in wanted:
        row, problems, notes = validate(sid, verbose)
        print(fmt % (row["id"], row["turns"], row["calls"], row["chars1"], row["chars2"],
                     row["outmed"], row["checks"], row["src"], row["problems"]))
        bad += ["%s: %s" % (sid, p) for p in problems]
        if verbose:
            for n in notes:
                print("   note", n)
    for line in bad:
        print("PROBLEM", line)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
