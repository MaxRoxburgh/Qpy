"""Example script C: a longer-running, successful step.

Use this to watch live output streaming and to try the Stop button.
Accepts an optional integer number of seconds as the first argument.
"""

import sys
import time


def main() -> int:
    seconds = int(sys.argv[1]) if len(sys.argv) > 1 else 5
    print(f"Step C: working for ~{seconds}s...")
    for i in range(seconds):
        print(f"  C tick {i + 1}/{seconds}", flush=True)
        time.sleep(1)
    print("Step C: finished.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
