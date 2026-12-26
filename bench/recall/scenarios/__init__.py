"""Long-session recall scenarios. ``dev`` is for tuning; the rest are test."""
import importlib

SCENARIOS = ["dev", "incident", "flaky", "dbmig", "mlexp", "frontend", "infra"]


def load(sid):
    if sid not in SCENARIOS:
        raise KeyError(sid)
    return importlib.import_module("." + sid, __name__).build()
