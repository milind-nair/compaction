# Launcher for every hook. Keep it parseable by Python 2: an old or missing
# interpreter must exit without reading stdin, so the next one in the hook
# command can take the input.
import os
import sys

if sys.version_info >= (3, 9):
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), os.pardir, "src"))
    from compaction_guard.claude_code.hooks import main

    main(sys.argv[1:])
sys.exit(0)
