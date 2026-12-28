"""Helpers for the second set.

A session is written completely first (``session(s)``), then questions are
drawn from its tool outputs with a seeded permutation per half.  A tool output
is addressed as (half, k): the k-th tool call of that half.
"""
import hashlib
import json
import re

from ._common import Clock, Scenario, _call, hexid, rows


def V(head, tmpl, tail="", weight=1.0, **fields):
    """An output: headline text, then records until the requested size.

    fields: list -> pick one; (lo, hi) -> random int or float; callable
    (rng, i) -> value; a key starting with "_" returns a dict of fields.
    """
    def gen(rng, size):
        def row(rng, i):
            vals = {"i": i, "n": i + 1, "hex": hexid(rng, 8)}
            for key, spec in fields.items():
                if isinstance(spec, list):
                    value = spec[rng.randrange(len(spec))]
                elif isinstance(spec, tuple):
                    lo, hi = spec
                    value = rng.randint(lo, hi) if isinstance(lo, int) else rng.uniform(lo, hi)
                elif callable(spec):
                    value = spec(rng, i)
                else:
                    value = spec
                if key.startswith("_"):
                    vals.update(value)
                else:
                    vals[key] = value
            return tmpl.format(**vals)
        return rows(head, row, tail=tail)(rng, size)
    gen.w = weight
    return gen


def at(date, hh, mm, step_ms):
    return Clock(date, hh, mm, step_ms).at


def B(command, out):
    return _call("Bash", {"command": command}, out, None)


def R(path, out):
    return _call("Read", {"file_path": path}, out, None)


def G(pattern, path, out):
    return _call("Grep", {"pattern": pattern, "path": path}, out, None)


def chk(expected, *patterns):
    return {"expected": expected, "any": list(patterns)}


def val(text):
    """A number or identifier with boundaries; commas in numbers optional."""
    body = re.escape(text).replace(",", "[,\\s]?")
    if text.startswith("0."):
        body = "0?" + body[1:]
    return r"(?<![\w.,\-])" + body + r"(?!\d)(?![.,]\d)"


class Session(Scenario):
    def __init__(self, sid, title, seed):
        Scenario.__init__(self, sid, title, seed)
        self.skipped = []
        self.draws = None

    def t(self, user, assistant, *tools):
        self.turn("t%d" % len(self.labels), user, assistant, *tools)

    def calls(self, half):
        """[(global turn index, call index, name, input)] for a half."""
        base = len(self.halves[0]) if half else 0
        return [(base + t, c, call[0], call[1])
                for t, (_, tools, _) in enumerate(self.halves[half])
                for c, call in enumerate(tools)]

    def frozen_hash(self):
        halves = Scenario.build(self)["halves"]
        return hashlib.sha256(json.dumps(halves, sort_keys=True).encode()).hexdigest()

    def skip(self, half, pos, reason):
        self.skipped.append((half, pos, reason))

    def _add(self, kind, prompt, outputs, turns, checks, draw):
        qid = "Q%d" % (len(self.questions) + 1)
        fixed = [{"id": qid + "abcdefgh"[n], "what": c["expected"], "expected": c["expected"],
                  "any": c["any"]} for n, c in enumerate(checks)]
        q = {"id": qid, "kind": kind, "prompt": prompt, "checks": fixed,
             "source_turns": sorted(set(turns))}
        if outputs:
            q["source_outputs"] = [list(o) for o in outputs]
            q["draw"] = list(draw)
        self.questions.append(q)

    def _outputs(self, refs):
        found = [self.calls(h)[k][:2] for h, k in refs]
        return found, [t for t, _ in found]

    def detail(self, half, pos, prompt, *checks):
        outputs, turns = self._outputs([(half, self.draws[half][pos])])
        self._add("detail", prompt, outputs, turns, checks, (half, pos))

    def work(self, half, pos, related, prompt, *checks):
        refs = [(half, self.draws[half][pos])] + list(related)
        outputs, turns = self._outputs(refs)
        self._add("work", prompt, outputs, turns, checks, (half, pos))

    def stated(self, prompt, turn_refs, *checks):
        turns = [(len(self.halves[0]) if h else 0) + t for h, t in turn_refs]
        self._add("stated", prompt, None, turns, checks, None)

    def absent(self, prompt):
        self._add("absent", prompt, None, [], (), None)


def make(module):
    """Build the Session of a second-set module; questions follow the draw."""
    s = Session(module["SID"], module["TITLE"], module["SEED"])
    module["session"](s)
    if "questions" in module:
        s.draws = module["DRAW"](len(s.calls(0)), len(s.calls(1)))
        module["questions"](s)
    return s
