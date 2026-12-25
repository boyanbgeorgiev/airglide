import sys

if len(sys.argv) > 1 and sys.argv[1] in ("run", "runs"):
    # Handing a task over: no Qt, no claiming the app's name, just the runs folder and a nudge.
    from .runs import cli
    sys.exit(cli(sys.argv[1:]))

from .app import main

sys.exit(main(sys.argv))
