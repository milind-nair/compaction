# Launcher for every hook. Keep it parseable by Python 2: an old or missing
# interpreter must exit non-zero without reading stdin, so the next one in the
# hook command can take the input. A supported one always exits 0.
import os
import sys

if sys.version_info < (3, 9):
    sys.exit(1)

try:
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), os.pardir, "src"))
    from compaction_repair.claude_code.hooks import main

    main(sys.argv[1:])
except Exception:  # a failing hook must not disturb the session, or run twice
    # The hook command discards stderr, so an import error goes to the plugin's log.
    import traceback

    try:
        folder = os.environ.get("COMPACTION_GUARD_DATA") or os.environ.get("CLAUDE_PLUGIN_DATA")
        folder = folder or os.path.join(os.path.expanduser("~"), ".compaction-guard")
        if not os.path.isdir(folder):
            os.makedirs(folder)
        with open(os.path.join(folder, "errors.log"), "a") as log:
            log.write(traceback.format_exc() + "\n")
    except Exception:
        traceback.print_exc()
sys.exit(0)
