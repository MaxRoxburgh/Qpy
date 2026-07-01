"""Command-line interface for Qpy.

Examples
--------
Run three scripts sequentially with the ``research`` conda env::

    qpy run a.py b.py c.py --env research

Run in parallel (max 3 at once), continuing past failures::

    qpy run experiments/*.py --parallel 3

List the interpreters Qpy can see::

    qpy envs

Launch the graphical interface::

    qpy gui
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import List, Optional

from qpy.environments import discover_environments
from qpy.models import PARALLEL, ScriptTask, Status
from qpy.project import load_project, save_project, Project
from qpy.runner import Event, RunController, TASK_OUTPUT, TASK_STATUS, DependencyError

_STATUS_MARK = {
    Status.SUCCESS: "OK ",
    Status.FAILED: "FAIL",
    Status.SKIPPED: "SKIP",
    Status.CANCELLED: "STOP",
    Status.RUNNING: "... ",
    Status.PENDING: "    ",
}


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="qpy",
        description="Queue and run Python scripts sequentially or in parallel.",
    )
    parser.add_argument("--version", action="store_true", help="print version and exit")
    sub = parser.add_subparsers(dest="command")

    # run ---------------------------------------------------------------
    run = sub.add_parser("run", help="run scripts or a saved project")
    run.add_argument("scripts", nargs="*", help="paths to .py scripts")
    run.add_argument("--project", "-p", help="load scripts/config from a .qpy.json file")
    run.add_argument(
        "--parallel",
        "-j",
        type=int,
        metavar="N",
        help="run up to N scripts at once (default: sequential)",
    )
    run.add_argument("--env", "-e", help="default conda env name or python path")
    run.add_argument(
        "--base-dir",
        "-b",
        help="run scripts from this directory (relative paths/DBs resolve here)",
    )
    run.add_argument(
        "--no-pythonpath",
        action="store_true",
        help="don't add the base directory to PYTHONPATH",
    )
    run.add_argument("--log-dir", default="logs", help="root directory for logs (default: logs)")
    run.add_argument(
        "--stop-on-failure",
        action="store_true",
        help="stop launching new scripts after the first failure",
    )
    run.add_argument(
        "--quiet",
        "-q",
        action="store_true",
        help="don't stream script output to the console (logs are still written)",
    )
    run.add_argument("--save", help="save the assembled project to this .qpy.json path and exit")

    # envs --------------------------------------------------------------
    envs = sub.add_parser("envs", help="list discoverable Python environments")
    envs.add_argument(
        "--versions", action="store_true", help="probe each interpreter for its version"
    )

    # flags -------------------------------------------------------------
    flags = sub.add_parser(
        "flags", help="show the command-line arguments a script declares (argparse)"
    )
    flags.add_argument("script", help="path to a .py script")

    # gui ---------------------------------------------------------------
    sub.add_parser("gui", help="launch the graphical interface")

    return parser


def _console_reporter(quiet: bool):
    """Return an on_event callback that prints progress to the console."""
    names: dict = {}

    def report(event: Event) -> None:
        if event.type == TASK_OUTPUT and not quiet:
            prefix = names.get(event.task_id, "?")
            sys.stdout.write(f"[{prefix}] {event.text}")
        elif event.type == TASK_STATUS:
            status = event.status
            if status in (Status.RUNNING, Status.SUCCESS, Status.FAILED, Status.SKIPPED, Status.CANCELLED):
                mark = _STATUS_MARK.get(status, "    ")
                name = names.get(event.task_id, event.task_id)
                err = (event.data or {}).get("error")
                tail = f"  ({err})" if err and status is not Status.RUNNING else ""
                print(f"  [{mark}] {name}{tail}", flush=True)

    return report, names


def _cmd_run(args: argparse.Namespace) -> int:
    # Assemble the project ---------------------------------------------
    if args.project:
        project = load_project(args.project)
    else:
        project = Project()

    for script in args.scripts:
        path = Path(script)
        if not path.exists():
            print(f"warning: script not found: {script}", file=sys.stderr)
        project.tasks.append(ScriptTask(path=str(path)))

    if not project.tasks:
        print("error: no scripts to run (pass script paths or --project)", file=sys.stderr)
        return 2

    # Apply command-line overrides to the config -----------------------
    cfg = project.config
    if args.parallel is not None:
        cfg.mode = PARALLEL
        cfg.max_workers = max(1, args.parallel)
    if args.env is not None:
        cfg.default_env = args.env
    if args.base_dir is not None:
        cfg.base_dir = args.base_dir
    if args.no_pythonpath:
        cfg.add_cwd_to_pythonpath = False
    if args.log_dir is not None:
        cfg.log_root = args.log_dir
    if args.stop_on_failure:
        cfg.stop_on_failure = True

    if args.save:
        save_project(project, args.save)
        print(f"saved project to {args.save}")
        return 0

    # Run ---------------------------------------------------------------
    report, names = _console_reporter(args.quiet)
    for task in project.tasks:
        names[task.id] = task.name

    controller = RunController(
        project.tasks, cfg, environments=discover_environments(), on_event=report
    )

    mode = "parallel (max %d)" % cfg.effective_workers if cfg.mode == PARALLEL else "sequential"
    print(f"Running {len(project.tasks)} script(s), {mode}...\n")

    try:
        controller.start()
    except DependencyError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    try:
        while not controller.wait(timeout=0.3):
            pass
    except KeyboardInterrupt:
        print("\nInterrupted - stopping...", file=sys.stderr)
        controller.stop()
        controller.wait()

    summary = controller.summary()
    counts = summary["counts"]
    print(f"\nDone. Logs: {summary['run_dir']}")
    print("  " + ", ".join(f"{v} {k}" for k, v in counts.items()))
    # Exit non-zero if anything failed.
    return 1 if counts.get("failed") else 0


def _cmd_envs(args: argparse.Namespace) -> int:
    envs = discover_environments(with_versions=args.versions)
    print(f"Discovered {len(envs)} environment(s):\n")
    for env in envs:
        version = f"  {env.version}" if env.version else ""
        print(f"  {env.name:<28} [{env.kind}]{version}")
        print(f"    {env.path}")
    return 0


def _cmd_flags(args: argparse.Namespace) -> int:
    from qpy.argspec import ArgspecError, extract_arguments

    try:
        specs = extract_arguments(args.script)
    except ArgspecError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    if not specs:
        print(f"No argparse arguments detected in {args.script}.")
        return 0

    print(f"Arguments declared by {args.script}:\n")
    for spec in specs:
        kind = "positional" if spec.positional else ", ".join(spec.option_strings)
        bits = []
        if spec.is_flag:
            bits.append("flag")
        if spec.required:
            bits.append("required")
        if spec.choices:
            bits.append("choices=" + "/".join(spec.choices))
        if spec.default not in (None, ""):
            bits.append(f"default={spec.default}")
        meta = f"  ({', '.join(bits)})" if bits else ""
        print(f"  {kind}{meta}")
        if spec.help:
            print(f"      {spec.help}")
    return 0


def _cmd_gui(_args: argparse.Namespace) -> int:
    try:
        from qpy.gui import main as gui_main
    except Exception as exc:  # pragma: no cover
        print(f"error: could not start the GUI: {exc}", file=sys.stderr)
        return 1
    gui_main()
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)

    if args.version:
        from qpy import __version__

        print(f"qpy {__version__}")
        return 0

    if args.command == "run":
        return _cmd_run(args)
    if args.command == "envs":
        return _cmd_envs(args)
    if args.command == "flags":
        return _cmd_flags(args)
    if args.command == "gui":
        return _cmd_gui(args)

    # No subcommand: launch the GUI by default.
    return _cmd_gui(args)


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
