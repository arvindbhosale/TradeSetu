"""Entry point of the frozen desk backend that the desktop app starts."""

import multiprocessing
import sys

if __name__ == "__main__":
    multiprocessing.freeze_support()     # AI Scan workers are spawned processes; they re-enter here
    if len(sys.argv) > 2 and sys.argv[1] == "--run-script":
        # A Python strategy (Automation → Python scripts) runs on the Python bundled in this program.
        from desk.scripthost import run_script

        run_script(sys.argv[2])
        sys.exit(0)
    from desk.app import main

    main(["--desktop", *sys.argv[1:]])
