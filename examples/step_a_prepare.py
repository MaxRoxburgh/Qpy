"""Example script A: a quick, successful 'preparation' step.

Later example scripts can be made to depend on this one in the GUI so that,
if it fails, its dependents are skipped rather than run with bad inputs.
"""

import sys
import time


def main() -> int:
    print("Step A: preparing data...")
    for i in range(3):
        print(f"  A progress {i + 1}/3")
        time.sleep(0.3)
    print("Step A: done.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
