"""Example script E: takes command-line flags via argparse.

Select this script in the GUI and click **Set flags…** (or *Flags…* in the
editor) to fill in these arguments with a form instead of typing them by hand.
Qpy reads the arguments below without running the script.

    qpy flags examples/step_e_configurable.py
"""

import argparse
import os
import sys


def main() -> int:
    parser = argparse.ArgumentParser(description="A configurable example step.")
    parser.add_argument("dataset", help="path to the input dataset")
    parser.add_argument("--epochs", type=int, default=10, help="number of epochs to run")
    parser.add_argument("--lr", type=float, default=0.01, help="learning rate")
    parser.add_argument(
        "--model",
        choices=["linear", "mlp", "cnn"],
        default="mlp",
        help="which model to train",
    )
    parser.add_argument("--verbose", action="store_true", help="print extra detail")
    parser.add_argument("--out-dir", default="results", help="where to write outputs")
    args = parser.parse_args()

    print(f"Working directory: {os.getcwd()}")
    print(f"dataset = {args.dataset}")
    print(f"epochs  = {args.epochs}")
    print(f"lr      = {args.lr}")
    print(f"model   = {args.model}")
    print(f"verbose = {args.verbose}")
    print(f"out_dir = {args.out_dir}")
    if args.verbose:
        print("(verbose mode on)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
