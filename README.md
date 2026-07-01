# Qpy

**Queue and run Python scripts sequentially or in parallel — with per-script logs, live output, selectable conda environments, and manual dependencies.**

Qpy is for the situation where you have a handful of experiment scripts ready
to go and you want to run them as a batch:

- Run them **one after another**, or **in parallel** with a cap on how many run
  at once (so you don't saturate the machine like opening ten terminals would).
- If one script **fails, the others keep running** — a broken experiment no
  longer takes the rest down with it.
- When a later script genuinely needs an earlier one, add a **dependency** so
  the later script is *skipped* (not run on bad inputs) if its dependency fails.
- Every script's **stdout and stderr are captured to its own log files**, plus a
  machine-readable run summary.
- Pick which **Python / conda environment** each script runs under from a
  dropdown of the environments discovered on your machine.

It ships with both a **graphical interface** (drag, drop, reorder, click Run)
and a **command-line interface**. The core has **no third-party dependencies** —
just the Python standard library (including `tkinter`, which comes with CPython
and Anaconda).

---

## Install

```bash
git clone https://github.com/MaxRoxburgh/Qpy.git
cd Qpy
pip install -e .
```

That gives you two entry points:

| Command    | What it does                    |
|------------|---------------------------------|
| `qpy`      | the command-line interface      |
| `qpy-gui`  | launches the graphical interface (same as `qpy gui`) |

You can also run it without installing:

```bash
python -m qpy gui
```

### Optional extras

```bash
pip install -e ".[dnd]"   # enables dragging files from the file explorer into the GUI
pip install -e ".[dev]"   # pytest, for running the test suite
```

The GUI works fine without `tkinterdnd2`; you just add scripts with the
**Add scripts** button instead of dragging them in.

---

## The GUI

```bash
qpy gui
```

1. **Add scripts** — click *Add scripts* (or drag `.py` files onto the list if
   `tkinterdnd2` is installed).
2. **Reorder** — drag rows, or use the ▲/▼ buttons. This is the order they run
   in sequential mode.
3. **Configure a script** — double-click a row to set its arguments, base
   directory, interpreter override, environment variables, dependencies, and
   whether it's enabled.
4. **Set flags with a form** — select a script and click **Set flags…** (or
   *Flags…* in the editor). Qpy reads the script's `argparse` arguments and
   gives you a form — checkboxes for switches, dropdowns for `choices`, text
   boxes for the rest — with a live preview of the resulting command line. The
   script is parsed statically and is **never executed** to do this.
5. **Choose how to run** — sequential or parallel (with a max-parallel cap), a
   default interpreter, a base directory to run from, whether to stop on the
   first failure, and where logs go.
6. **Run** — click ▶ Run. Watch live output in the pane below; pick any script
   from the *Output* dropdown to see just its output. Each row shows its status,
   exit code, and duration as it goes.

Use **File → Save project** to store the whole setup (scripts, order,
dependencies, run settings) as a `.qpy.json` file you can reopen later.

---

## The CLI

Run a few scripts sequentially (the default):

```bash
qpy run experiment1.py experiment2.py experiment3.py
```

Run in parallel, at most 3 at a time, using the `research` conda env:

```bash
qpy run experiments/*.py --parallel 3 --env research
```

Stop launching new scripts after the first failure (off by default):

```bash
qpy run a.py b.py c.py --stop-on-failure
```

Run every script from a shared base directory, so their relative paths (data
files, output folders, sqlite databases) all resolve against it:

```bash
qpy run experiments/*.py --base-dir /data/project-root
```

List the interpreters Qpy can see:

```bash
qpy envs --versions
```

Show the flags a script declares (parsed statically, without running it):

```bash
qpy flags examples/step_e_configurable.py
```

Load a saved project and run it (CLI flags override the saved config):

```bash
qpy run --project my_experiments.qpy.json --parallel 4
```

Assemble scripts into a project file without running them:

```bash
qpy run a.py b.py --parallel 2 --save my_experiments.qpy.json
```

`qpy run` exits non-zero if any script failed, so it plays nicely with CI and
shell `&&` chains.

### `qpy run` options

| Option                 | Meaning                                                        |
|------------------------|----------------------------------------------------------------|
| `scripts...`           | one or more `.py` files to run                                  |
| `-p, --project FILE`   | load scripts and config from a `.qpy.json` file                |
| `-j, --parallel N`     | run up to N scripts at once (omit for sequential)              |
| `-e, --env NAME/PATH`  | default conda env name or path to a python executable          |
| `-b, --base-dir DIR`   | run scripts from this directory (relative paths resolve here)  |
| `--no-pythonpath`      | don't add the base directory to `PYTHONPATH`                   |
| `--log-dir DIR`        | root folder for logs (default: `logs`)                         |
| `--stop-on-failure`    | stop starting new scripts after the first failure             |
| `-q, --quiet`          | don't echo script output to the console (logs still written)   |
| `--save FILE`          | save the assembled project to `FILE` and exit without running  |

---

## How dependencies work

Every script runs **independently by default**. A failure in one does not affect
the others.

When a script genuinely depends on an earlier one, declare it (double-click the
row in the GUI, or set `depends_on` in the project file). Then:

- A script runs only once **all** its dependencies have **succeeded**.
- If any dependency **fails, is skipped, or is cancelled**, the dependent is
  **skipped** — it never runs on incomplete inputs.
- Scripts with no dependency relationship never block each other.

Dependencies form a graph; Qpy detects cycles and missing references before a
run starts.

---

## Selecting Python environments

Qpy discovers your conda environments (via `conda env list`, falling back to
`~/.conda/environments.txt`) plus the interpreter currently running Qpy. Pick a
**default interpreter** for the whole run, and optionally **override it
per-script**.

When it launches a script, Qpy sets `CONDA_PREFIX` and prepends the
environment's directories to `PATH` — approximating `conda activate` — so native
libraries and console scripts inside that environment resolve correctly, without
needing a shell activation step.

---

## Setting a script's flags

Rather than typing argument strings by hand, select a script and click
**Set flags…**. Qpy statically reads the arguments the script declares with
`argparse` and builds a form:

- `action="store_true"` switches become **checkboxes**,
- arguments with `choices=[...]` become **dropdowns**,
- everything else becomes a **text box**, showing the declared type and default,
- positional arguments are included too.

A live preview shows the exact command line that will be produced, and an
*extra raw arguments* box lets you add anything the form doesn't cover. The
script is only *parsed* — it is never imported or run — so there are no side
effects. From the CLI, `qpy flags <script.py>` prints the same information.

---

## Base directory (where scripts run from)

By default each script runs from **its own folder**, so a script that opens
`data/input.csv` finds the file sitting next to it.

Set a **base directory** (globally in the run configuration, per-script in the
editor, or `--base-dir` on the CLI) to run scripts from somewhere else — useful
when several scripts should read and write against one shared project root, and
create their output folders and databases in the same place. Precedence is:
per-script setting → run-wide base directory → the script's own folder.

Qpy also prepends the working directory to `PYTHONPATH` (toggle: *Add to
PYTHONPATH* / `--no-pythonpath`) so `import` statements can resolve modules that
live in the base directory.

---

## Logs

Each run creates a timestamped folder under your log directory:

```
logs/
└── run_20260701_133135/
    ├── summary.json              # config + status/exit code/duration for every task
    ├── 01_step_a_prepare/
    │   ├── stdout.log            # captured standard output
    │   ├── stderr.log            # captured standard error
    │   ├── output.log            # both, interleaved as they were produced
    │   └── meta.json             # command, interpreter, cwd, exit code, timing
    ├── 02_step_b_flaky/
    │   └── ...
    └── 03_step_d_report/
        └── ...
```

Scripts are launched with `python -u` and `PYTHONUNBUFFERED=1` by default so
output is captured live rather than in one lump at the end.

---

## Project file format

A `.qpy.json` project is plain JSON — easy to keep in version control or edit by
hand:

```json
{
  "qpy_project_version": 1,
  "config": {
    "mode": "parallel",
    "max_workers": 3,
    "default_env": "research",
    "stop_on_failure": false,
    "log_root": "logs",
    "unbuffered": true,
    "env_vars": {},
    "base_dir": null,
    "add_cwd_to_pythonpath": true
  },
  "tasks": [
    { "id": "a1b2c3d4", "path": "prepare.py", "name": "prepare", "args": [],
      "env": null, "cwd": null, "env_vars": {}, "depends_on": [], "enabled": true },
    { "id": "e5f6a7b8", "path": "report.py", "name": "report", "args": ["--fast"],
      "env": "research", "cwd": null, "env_vars": {"QPY_RUN_LABEL": "nightly"},
      "depends_on": ["a1b2c3d4"], "enabled": true }
  ]
}
```

---

## Examples

The `examples/` folder contains a few small scripts — a quick success, a
deliberate failure, a longer job, a report step, and a `configurable` script
with argparse flags (try **Set flags…** on it) — so you can explore the failure
handling, dependencies, and flag form immediately:

```bash
qpy run examples/step_a_prepare.py examples/step_b_flaky.py examples/step_d_report.py
```

You'll see script A succeed, script B fail, and script D still run — because
they're independent.

---

## Development

```bash
pip install -e ".[dev]"
pytest
```

The test suite exercises the scheduler end-to-end with real subprocesses:
sequential and parallel execution, failure isolation, dependency skipping,
per-script logging, environment-variable passing, base-directory and
`PYTHONPATH` handling, static flag extraction and args round-tripping, cycle
detection, and project round-tripping.

---

## License

[MIT](LICENSE) © 2026 Max Roxburgh
