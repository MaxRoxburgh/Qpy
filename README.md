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
3. **Configure a script** — double-click a row to set its arguments, working
   directory, interpreter override, environment variables, dependencies, and
   whether it's enabled.
4. **Choose how to run** — sequential or parallel (with a max-parallel cap), a
   default interpreter, whether to stop on the first failure, and where logs go.
5. **Run** — click ▶ Run. Watch live output in the pane below; pick any script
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

List the interpreters Qpy can see:

```bash
qpy envs --versions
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
    "env_vars": {}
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

The `examples/` folder contains four small scripts (a quick success, a
deliberate failure, a longer job, and a report step) so you can try the failure
handling and dependency behaviour immediately:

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
per-script logging, environment-variable passing, cycle detection, and project
round-tripping.

---

## License

[MIT](LICENSE) © 2026 Max Roxburgh
