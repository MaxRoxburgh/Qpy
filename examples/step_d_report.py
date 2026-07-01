"""Example script D: a 'report' step you might mark as depending on A.

If A fails, mark D as depending on A in the GUI (or in a project file) and D
will be skipped instead of running against missing inputs.
"""

import os
import sys


def main() -> int:
    print("Step D: building report...")
    # Demonstrates reading an environment variable / flag set by Qpy.
    label = os.environ.get("QPY_RUN_LABEL", "(none)")
    print(f"  D sees QPY_RUN_LABEL={label}")
    print("Step D: report ready.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
