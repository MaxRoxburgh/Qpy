"""Tests for static argparse-flag extraction and args<->values mapping."""

from __future__ import annotations

import textwrap
from pathlib import Path

import pytest

from qpy.argspec import (
    ArgspecError,
    args_from_values,
    extract_arguments,
    values_from_args,
)

SAMPLE = """
import argparse

def main():
    p = argparse.ArgumentParser()
    p.add_argument("dataset", help="input data")
    p.add_argument("--epochs", type=int, default=10, help="how many")
    p.add_argument("--model", choices=["linear", "mlp", "cnn"], default="mlp")
    p.add_argument("-v", "--verbose", action="store_true")
    p.add_argument("--out-dir", default="results")
    return p.parse_args()
"""


def _write(tmp_path: Path, body: str) -> str:
    path = tmp_path / "script.py"
    path.write_text(textwrap.dedent(body), encoding="utf-8")
    return str(path)


def test_extract_basic(tmp_path):
    specs = extract_arguments(_write(tmp_path, SAMPLE))
    by_dest = {s.dest: s for s in specs}

    assert set(by_dest) == {"dataset", "epochs", "model", "verbose", "out_dir"}

    assert by_dest["dataset"].positional is True
    assert by_dest["dataset"].required is True

    assert by_dest["epochs"].takes_value is True
    assert by_dest["epochs"].type == "int"
    assert by_dest["epochs"].default == 10

    assert by_dest["model"].choices == ["linear", "mlp", "cnn"]

    assert by_dest["verbose"].is_flag is True
    assert by_dest["verbose"].option_strings == ["-v", "--verbose"]
    assert by_dest["verbose"].primary_option == "--verbose"

    assert by_dest["out_dir"].dest == "out_dir"
    assert by_dest["out_dir"].primary_option == "--out-dir"


def test_no_argparse_returns_empty(tmp_path):
    assert extract_arguments(_write(tmp_path, "print('hello')")) == []


def test_syntax_error_raises(tmp_path):
    with pytest.raises(ArgspecError):
        extract_arguments(_write(tmp_path, "def (:\n  pass"))


def test_values_from_args_round_trip(tmp_path):
    specs = extract_arguments(_write(tmp_path, SAMPLE))
    args = ["data.csv", "--epochs", "50", "--model", "cnn", "--verbose", "--out-dir", "out"]
    values, extras = values_from_args(specs, args)

    assert values["dataset"] == "data.csv"
    assert values["epochs"] == "50"
    assert values["model"] == "cnn"
    assert values["verbose"] is True
    assert values["out_dir"] == "out"
    assert extras == []


def test_args_from_values_compose(tmp_path):
    specs = extract_arguments(_write(tmp_path, SAMPLE))
    values = {
        "dataset": "data.csv",
        "epochs": "50",
        "model": "cnn",
        "verbose": True,
        "out_dir": "",  # empty -> omitted
    }
    args = args_from_values(specs, values)

    assert args[0] == "data.csv"  # positional first
    assert "--epochs" in args and args[args.index("--epochs") + 1] == "50"
    assert "--model" in args and args[args.index("--model") + 1] == "cnn"
    assert "--verbose" in args
    assert "--out-dir" not in args  # empty value omitted


def test_equals_form_and_extras(tmp_path):
    specs = extract_arguments(_write(tmp_path, SAMPLE))
    values, extras = values_from_args(specs, ["data.csv", "--epochs=7", "--unknown", "x"])
    assert values["epochs"] == "7"
    assert extras == ["--unknown", "x"]

    # Extras are preserved on the way back out.
    composed = args_from_values(specs, values, extras)
    assert "--unknown" in composed and "x" in composed


def test_flag_unchecked_is_omitted(tmp_path):
    specs = extract_arguments(_write(tmp_path, SAMPLE))
    args = args_from_values(specs, {"dataset": "d", "verbose": False})
    assert "--verbose" not in args
