"""Long-session recall scenarios. ``dev`` is for tuning; SETS lists the test sets."""
import importlib

SCENARIOS = ["dev", "incident", "flaky", "dbmig", "mlexp", "frontend", "infra"]

SETS = {"first": ["incident", "flaky", "dbmig", "mlexp", "frontend", "infra"],
        "second": ["mobile", "billing", "search", "firmware", "authmig", "etl"]}


def load(sid):
    if sid not in SCENARIOS and sid not in SETS["second"]:
        raise KeyError(sid)
    return importlib.import_module("." + sid, __name__).build()
