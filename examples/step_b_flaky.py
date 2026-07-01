"""Example script B: fails on purpose to show failure handling.

When run in a queue, Qpy keeps going with the other independent scripts even
though this one exits non-zero. Anything that *depends on* B is skipped.
"""

import sys


def main() -> int:
    print("Step B: doing something risky...")
    print("Step B: something went wrong!", file=sys.stderr)
    return 3  # non-zero exit -> Qpy marks this task FAILED


if __name__ == "__main__":
    sys.exit(main())
