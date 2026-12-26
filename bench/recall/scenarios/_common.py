"""Shared helpers for the scenario modules (stdlib only, deterministic).

A scenario is a list of turns in two halves. Tool outputs are either literal
strings or generators ``gen(rng, size) -> str``.  At build time the characters
left over in each half (after user/assistant text and literal outputs) are
shared among the generators by weight, so the half size is controlled here.
"""
import json
import random
import re

HALF_TARGET = 309000


# ---------------------------------------------------------------- tool calls

def _call(name, inp, out, w):
    """w weights a generator's share of the half; generators may carry one."""
    return (name, inp, out, getattr(out, "w", 1.0) if w is None else w)


def bash(command, out, w=None):
    return _call("Bash", {"command": command}, out, w)


def read(path, out, w=None):
    return _call("Read", {"file_path": path}, out, w)


def grep(pattern, path, out, w=None):
    return _call("Grep", {"pattern": pattern, "path": path}, out, w)


# ---------------------------------------------------------------- generators

def rows(head, row, tail="", mid=(), sep="\n", w=1.0):
    """head, then row(rng, i) until the size is reached, then tail.

    mid is a list of (fraction, text) inserted once the output has grown past
    that fraction of the requested size.
    """
    def gen(rng, size):
        parts = [head] if head else []
        used = len(head) + len(tail) + sum(len(t) for _, t in mid)
        pending = sorted(mid)
        i = 0
        while used < size:
            # entries at 0.95 and above close the output, after the last row
            while pending and pending[0][0] < 0.95 and used >= pending[0][0] * size:
                parts.append(pending.pop(0)[1])
            line = row(rng, i)
            parts.append(line)
            used += len(line) + len(sep)
            i += 1
        parts.extend(t for _, t in pending)
        if tail:
            parts.append(tail)
        return sep.join(parts)
    gen.w = w
    return gen


def jsonl_array(head_obj, key, item, tail_obj=None, w=1.0):
    """A JSON document {**head_obj, key: [item(rng, i), ...], **tail_obj}."""
    head = "{"
    for k, v in head_obj.items():
        head += "\n  %s: %s," % (json.dumps(k), json.dumps(v))
    head += "\n  %s: [" % json.dumps(key)
    tail = "\n  ]"
    for k, v in (tail_obj or {}).items():
        tail += ",\n  %s: %s" % (json.dumps(k), json.dumps(v))
    tail += "\n}"

    def gen(rng, size):
        items = []
        used = len(head) + len(tail)
        i = 0
        while used < size:
            s = "\n    " + json.dumps(item(rng, i))
            items.append(s)
            used += len(s) + 1
            i += 1
        return head + ",".join(items) + tail
    gen.w = w
    return gen


class Clock:
    """Monotonic timestamps for log rows; one instance per output."""

    def __init__(self, date, hh, mm, step_ms=900):
        self.date = date
        self.start = (hh * 3600 + mm * 60) * 1000
        self.step = step_ms

    def at(self, rng, i):
        t = self.start + i * self.step + rng.randrange(max(1, self.step))
        ms = t % 1000
        s = t // 1000
        return "%sT%02d:%02d:%02d.%03dZ" % (
            self.date, (s // 3600) % 24, (s // 60) % 60, s % 60, ms)


def hexid(rng, n=8):
    return "".join(rng.choice("0123456789abcdef") for _ in range(n))


def pick(rng, seq):
    return seq[rng.randrange(len(seq))]


# ---------------------------------------------------------- source code text

_VERBS = ["load", "build", "parse", "resolve", "merge", "format", "validate",
          "collect", "apply", "normalize", "serialize", "fetch", "prune",
          "index", "render", "encode", "group", "filter", "expand", "check"]


def py_source(header, nouns, mid=(), w=1.0):
    """A plausible Python module of roughly the requested size."""
    def row(rng, i):
        verb = _VERBS[(i * 7 + rng.randrange(3)) % len(_VERBS)]
        noun = nouns[(i * 3 + i // len(nouns)) % len(nouns)]
        name = "%s_%s" % (verb, noun)
        if i >= len(_VERBS):
            name += "_%s" % pick(rng, ["batch", "v2", "cached", "safe", "lazy"])
        kind = rng.randrange(4)
        if kind == 0:
            return (
                "def %s(items, *, strict=False):\n"
                "    \"\"\"Return the %s records that pass basic checks.\"\"\"\n"
                "    out = []\n"
                "    for item in items:\n"
                "        if item.get(\"%s_id\") is None:\n"
                "            if strict:\n"
                "                raise ValueError(\"%s without id\")\n"
                "            continue\n"
                "        out.append(item)\n"
                "    return out\n" % (name, noun, noun, noun))
        if kind == 1:
            return (
                "def %s(ctx, key):\n"
                "    cached = ctx.cache.get((\"%s\", key))\n"
                "    if cached is not None:\n"
                "        return cached\n"
                "    value = ctx.store.lookup(\"%s\", key)\n"
                "    ctx.cache.set((\"%s\", key), value, ttl=%d)\n"
                "    return value\n" % (name, noun, noun, noun,
                                        rng.choice([30, 60, 120, 300, 900])))
        if kind == 2:
            return (
                "def %s(rows):\n"
                "    totals = {}\n"
                "    for row in rows:\n"
                "        bucket = row[\"%s\"]\n"
                "        totals[bucket] = totals.get(bucket, 0) + row.get(\"count\", 1)\n"
                "    return sorted(totals.items(), key=lambda kv: (-kv[1], kv[0]))\n"
                % (name, noun))
        return (
            "def %s(payload, defaults=None):\n"
            "    result = dict(defaults or {})\n"
            "    for field, value in payload.items():\n"
            "        if value in (None, \"\"):\n"
            "            continue\n"
            "        result[field.strip().lower()] = value\n"
            "    result.setdefault(\"kind\", \"%s\")\n"
            "    return result\n" % (name, noun))
    return rows(header, row, mid=mid, w=w)


def ts_source(header, nouns, mid=(), w=1.0):
    """A plausible TypeScript module of roughly the requested size."""
    def row(rng, i):
        verb = _VERBS[(i * 7 + rng.randrange(3)) % len(_VERBS)]
        noun = nouns[(i * 3 + i // len(nouns)) % len(nouns)]
        cap = noun[0].upper() + noun[1:]
        name = verb + cap + ("" if i < len(_VERBS) else str(i))
        kind = rng.randrange(3)
        if kind == 0:
            return (
                "export function %s(input: %s[], limit = %d): %s[] {\n"
                "  return input\n"
                "    .filter((entry) => entry.visible !== false)\n"
                "    .sort((a, b) => a.position - b.position)\n"
                "    .slice(0, limit);\n"
                "}\n" % (name, cap, rng.choice([10, 12, 20, 24, 50]), cap))
        if kind == 1:
            return (
                "export async function %s(id: string, signal?: AbortSignal) {\n"
                "  const res = await http.get(`/v1/%ss/${id}`, { signal });\n"
                "  if (!res.ok) {\n"
                "    throw new ApiError(res.status, \"%s request failed\");\n"
                "  }\n"
                "  return (await res.json()) as %s;\n"
                "}\n" % (name, noun, noun, cap))
        return (
            "export const %s = (state: RootState) => {\n"
            "  const byId = state.%s.byId;\n"
            "  return state.%s.order.map((id) => byId[id]).filter(Boolean);\n"
            "};\n" % (name, noun, noun))
    return rows(header, row, mid=mid, w=w)


# -------------------------------------------------------------- check regexes

def num(n):
    """An integer, with or without thousands separators."""
    s = "{:,}".format(n).replace(",", "[,\\s]?")
    return r"(?<![\w.,\-])" + s + r"(?!\d)(?![.,]\d)"


def dec(text):
    """A decimal number given as text, e.g. '2.31' or '0.8342'."""
    body = re.escape(text)
    if text.startswith("0."):
        body = "0?" + re.escape(text[1:])
    return r"(?<![\d.,])" + body + r"(?!\d)"


def lit(text):
    """An identifier that must not be part of a longer identifier."""
    return r"(?<![\w\-])" + re.escape(text) + r"(?![\w\-])"


def chk(cid, what, *patterns):
    return {"id": cid, "what": what, "any": list(patterns)}


# ------------------------------------------------------------------- builder

class Scenario:
    def __init__(self, sid, title, seed):
        self.sid = sid
        self.title = title
        self.seed = seed
        self.halves = [[], []]
        self.labels = {}
        self.half = 0
        self.questions = []
        self.sides = [[], []]

    def side(self, *calls):
        """Exploratory calls for the current half, spread over its turns in order."""
        self.sides[self.half].extend(calls)

    def _spread(self, h):
        turns = [(u, list(t), a) for u, t, a in self.halves[h]]
        queue = list(self.sides[h])
        for limit in (2, 3):
            open_turns = [i for i, (_, t, _) in enumerate(turns) if len(t) < limit]
            take, queue = queue[:len(open_turns)], queue[len(open_turns):]
            for n, call in enumerate(take):
                i = open_turns[n * len(open_turns) // len(take)]
                turns[i][1].append(call)
        if queue:
            raise ValueError("too many side calls in half %d" % (h + 1))
        return turns

    def second_half(self):
        self.half = 1

    def turn(self, label, user, assistant, *tools):
        if label in self.labels:
            raise ValueError("duplicate label " + label)
        index = len(self.halves[0]) + (len(self.halves[1]) if self.half else 0)
        self.labels[label] = index
        self.halves[self.half].append((user, list(tools), assistant))

    def ask(self, kind, prompt, sources, *checks):
        qid = "Q%d" % (len(self.questions) + 1)
        fixed = []
        for n, c in enumerate(checks):
            fixed.append({"id": qid + "abcdefgh"[n], "what": c["what"], "any": c["any"]})
        self.questions.append({
            "id": qid, "kind": kind, "prompt": prompt, "checks": fixed,
            "source_turns": sorted(self.labels[s] for s in sources)})

    def detail(self, prompt, sources, *checks):
        self.ask("detail", prompt, sources, *checks)

    def work(self, prompt, sources, *checks):
        self.ask("work", prompt, sources, *checks)

    def stated(self, prompt, sources, *checks):
        self.ask("stated", prompt, sources, *checks)

    def absent(self, prompt):
        self.ask("absent", prompt, [])

    def build(self):
        halves = []
        for h in range(2):
            turns = self._spread(h)
            fixed, weights = 0, 0.0
            for user, tools, assistant in turns:
                fixed += len(user) + len(assistant)
                for _, inp, out, w in tools:
                    fixed += len(json.dumps(inp))
                    if callable(out):
                        weights += w
                    else:
                        fixed += len(out)
            unit = (HALF_TARGET - fixed) / weights
            built = []
            for t, (user, tools, assistant) in enumerate(turns):
                calls = []
                for c, (name, inp, out, w) in enumerate(tools):
                    if callable(out):
                        rng = random.Random("%s/%s/%d/%d/%d" % (self.sid, self.seed, h, t, c))
                        out = out(rng, int(unit * w))
                    calls.append({"name": name, "input": dict(inp), "output": out})
                built.append({"user": user, "tools": calls, "assistant": assistant})
            halves.append(built)
        return {"id": self.sid, "title": self.title, "halves": halves,
                "questions": json.loads(json.dumps(self.questions))}


def dur(minutes, seconds):
    """A duration written as 38m12s, 38:12, 38 min 12 s or 2292 s."""
    total = minutes * 60 + seconds
    return [r"(?<![\d:.])%d\s*(m|min|mins|minutes?)[\s,]*(and\s*)?%02d(?!\d)" % (minutes, seconds),
            r"(?<![\d:.])%d:%02d(?![\d:])" % (minutes, seconds),
            num(total) + r"\s*(s\b|sec)"]


# --------------------------------------------- more file types for side reads

def go_source(header, nouns):
    def row(rng, i):
        noun = nouns[(i + i // len(nouns)) % len(nouns)]
        cap = noun[0].upper() + noun[1:]
        verb = _VERBS[(i * 7 + rng.randrange(3)) % len(_VERBS)].title()
        kind = rng.randrange(3)
        if kind == 0:
            return ("// %s%s%d returns the %s entries that are still live.\n"
                    "func (s *Store) %s%s%d(ctx context.Context, ids []string) ([]*%s, error) {\n"
                    "\tout := make([]*%s, 0, len(ids))\n\tfor _, id := range ids {\n"
                    "\t\titem, err := s.get%s(ctx, id)\n\t\tif errors.Is(err, ErrNotFound) {\n"
                    "\t\t\tcontinue\n\t\t} else if err != nil {\n"
                    "\t\t\treturn nil, fmt.Errorf(\"%s %%s: %%w\", id, err)\n\t\t}\n"
                    "\t\tout = append(out, item)\n\t}\n\treturn out, nil\n}\n"
                    % (verb, cap, i, noun, verb, cap, i, cap, cap, cap, noun))
        if kind == 1:
            return ("func %s%sKey%d(tenant, id string) string {\n"
                    "\treturn strings.Join([]string{\"%s\", tenant, id}, \"/\")\n}\n" % (verb, cap, i, noun))
        return ("func (w *Worker) %s%sLoop%d(ctx context.Context) error {\n"
                "\tticker := w.clock.NewTicker(%d * time.Second)\n\tdefer ticker.Stop()\n"
                "\tfor {\n\t\tselect {\n\t\tcase <-ctx.Done():\n\t\t\treturn ctx.Err()\n"
                "\t\tcase <-ticker.C():\n\t\t\tif err := w.flush%s(ctx); err != nil {\n"
                "\t\t\t\tw.log.Warn(\"%s flush failed\", \"err\", err)\n\t\t\t}\n\t\t}\n\t}\n}\n"
                % (verb, cap, i, rng.choice([5, 15, 30, 60]), cap, noun))
    return rows(header, row)


def sql_source(header, nouns):
    def row(rng, i):
        noun = nouns[(i + i // len(nouns)) % len(nouns)]
        return ("-- %04d: %s maintenance\n"
                "CREATE TABLE IF NOT EXISTS %s_audit_%d (\n    id          bigserial PRIMARY KEY,\n"
                "    %s_id      bigint NOT NULL,\n    action      text NOT NULL,\n"
                "    actor       text,\n    created_at  timestamptz NOT NULL DEFAULT now()\n);\n"
                "CREATE INDEX IF NOT EXISTS %s_audit_%d_ref ON %s_audit_%d (%s_id, created_at DESC);\n"
                % (100 + i, noun, noun, i, noun, noun, i, noun, i, noun))
    return rows(header, row)


def tf_source(header, nouns):
    def row(rng, i):
        noun = nouns[(i + i // len(nouns)) % len(nouns)]
        kind = pick(rng, ["aws_sqs_queue", "aws_cloudwatch_log_group", "aws_ssm_parameter"])
        extra = {"aws_sqs_queue": "  visibility_timeout_seconds = %d" % rng.choice([30, 60, 120]),
                 "aws_cloudwatch_log_group": "  retention_in_days = %d" % rng.choice([14, 30, 90]),
                 "aws_ssm_parameter": "  type  = \"String\"\n  value = var.%s_endpoint" % noun}[kind]
        return ("resource \"%s\" \"%s_%d\" {\n  name = \"${var.env}-%s-%d\"\n%s\n"
                "  tags = merge(local.common_tags, { service = \"%s\" })\n}\n"
                % (kind, noun, i, noun, i, extra, noun))
    return rows(header, row)


def yaml_source(header, nouns):
    def row(rng, i):
        noun = nouns[(i + i // len(nouns)) % len(nouns)]
        return ("%s_%d:\n  enabled: %s\n  owner: team-%s\n  interval_seconds: %d\n"
                "  labels: [%s, %s]" % (noun, i, pick(rng, ["true", "true", "false"]),
                                        pick(rng, ["core", "platform", "data", "web"]),
                                        rng.choice([15, 30, 60, 300]), noun,
                                        pick(rng, ["batch", "online", "internal", "critical"])))
    return rows(header, row)


def code(spec):
    """Read call for 'path:noun,noun', generated according to the extension."""
    path, nouns = spec.split(":")
    nouns = nouns.split(",")
    ext = path.rsplit(".", 1)[-1]
    if ext == "py":
        gen = py_source("from app.core import settings\n", nouns)
    elif ext in ("ts", "tsx"):
        gen = ts_source("import { http, ApiError } from '../http';\n", nouns)
    elif ext == "go":
        gen = go_source("package %s\n" % path.split("/")[-2], nouns)
    elif ext == "sql":
        gen = sql_source("-- %s" % path, nouns)
    elif ext == "tf":
        gen = tf_source("# %s" % path, nouns)
    else:
        gen = yaml_source("# %s" % path, nouns)
    return read(path, gen)


def codes(*specs):
    return [code(s) for s in specs]
