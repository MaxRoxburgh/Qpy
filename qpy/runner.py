"""The execution engine: a dependency-aware scheduler for script tasks.

The :class:`RunController` runs a list of :class:`~qpy.models.ScriptTask`
objects either sequentially or with bounded parallelism. Key behaviours:

* Independent scripts keep running even when another script fails.
* A task is *skipped* only when one of its declared dependencies did not
  succeed (the dependency failed, was skipped, or was cancelled).
* Each task's stdout and stderr are streamed live to per-task log files, and
  a machine-readable summary is written for the whole run.

The controller runs on a background thread and reports progress through an
``on_event`` callback, so a GUI or CLI can observe it without blocking.
"""

from __future__ import annotations

import json
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable, Dict, List, Optional

from qpy.environments import (
    PythonEnv,
    build_subprocess_env,
    resolve_interpreter,
)
from qpy.models import RunConfig, ScriptTask, Status

# --------------------------------------------------------------------------
# Events
# --------------------------------------------------------------------------

RUN_STARTED = "run_started"
RUN_FINISHED = "run_finished"
TASK_STATUS = "task_status"
TASK_OUTPUT = "task_output"
LOG = "log"


@dataclass
class Event:
    """A progress notification emitted by :class:`RunController`."""

    type: str
    task_id: Optional[str] = None
    status: Optional[Status] = None
    stream: Optional[str] = None  # "stdout" | "stderr"
    text: Optional[str] = None
    data: dict = field(default_factory=dict)


EventCallback = Callable[[Event], None]


class DependencyError(ValueError):
    """Raised when task dependencies are invalid (missing or cyclic)."""


# --------------------------------------------------------------------------
# Validation helpers
# --------------------------------------------------------------------------


def validate_tasks(tasks: List[ScriptTask]) -> None:
    """Validate dependency references and detect cycles.

    Raises :class:`DependencyError` describing the first problem found.
    """
    ids = {t.id for t in tasks}
    by_id = {t.id: t for t in tasks}

    for task in tasks:
        for dep in task.depends_on:
            if dep not in ids:
                raise DependencyError(
                    f"Script '{task.name}' depends on an unknown task id '{dep}'."
                )
            if dep == task.id:
                raise DependencyError(f"Script '{task.name}' cannot depend on itself.")

    # Cycle detection via DFS colouring.
    WHITE, GREY, BLACK = 0, 1, 2
    colour: Dict[str, int] = {t.id: WHITE for t in tasks}
    stack: List[str] = []

    def visit(node: str) -> None:
        colour[node] = GREY
        stack.append(node)
        for dep in by_id[node].depends_on:
            if colour[dep] == GREY:
                cycle = " -> ".join(by_id[i].name for i in stack[stack.index(dep):] + [dep])
                raise DependencyError(f"Dependency cycle detected: {cycle}")
            if colour[dep] == WHITE:
                visit(dep)
        stack.pop()
        colour[node] = BLACK

    for task in tasks:
        if colour[task.id] == WHITE:
            visit(task.id)


# --------------------------------------------------------------------------
# The controller
# --------------------------------------------------------------------------


def _safe_name(name: str) -> str:
    keep = "-_.() "
    cleaned = "".join(c if (c.isalnum() or c in keep) else "_" for c in name).strip()
    return cleaned.replace(" ", "_") or "task"


class RunController:
    """Schedules and runs a list of tasks on a background thread."""

    def __init__(
        self,
        tasks: List[ScriptTask],
        config: RunConfig,
        environments: Optional[List[PythonEnv]] = None,
        on_event: Optional[EventCallback] = None,
    ) -> None:
        self.tasks = tasks
        self.config = config
        self.environments = environments
        self._on_event = on_event

        self._cond = threading.Condition()
        self._cancel = False
        self._failure_seen = False
        self._submitted: set[str] = set()
        self._procs: Dict[str, subprocess.Popen] = {}
        self._thread: Optional[threading.Thread] = None
        self._run_dir: Optional[Path] = None

    # -- public API ----------------------------------------------------

    @property
    def run_dir(self) -> Optional[Path]:
        return self._run_dir

    def start(self) -> None:
        """Validate, then begin running on a background thread."""
        validate_tasks(self.tasks)
        for task in self.tasks:
            task.reset()
        self._cancel = False
        self._failure_seen = False
        self._submitted.clear()
        self._procs.clear()
        self._thread = threading.Thread(target=self._schedule, name="qpy-scheduler", daemon=True)
        self._thread.start()

    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def wait(self, timeout: Optional[float] = None) -> bool:
        """Block until the run finishes. Returns True if it finished."""
        if self._thread is None:
            return True
        self._thread.join(timeout)
        return not self._thread.is_alive()

    def stop(self) -> None:
        """Request cancellation and terminate any running subprocesses."""
        with self._cond:
            self._cancel = True
            procs = list(self._procs.values())
            self._cond.notify_all()
        for proc in procs:
            _terminate(proc)

    # -- scheduling ----------------------------------------------------

    def _emit(self, event: Event) -> None:
        if self._on_event is not None:
            try:
                self._on_event(event)
            except Exception:  # pragma: no cover - never let UI errors abort a run
                pass

    def _set_status(self, task: ScriptTask, status: Status, error: Optional[str] = None) -> None:
        task.status = status
        if error:
            task.error = error
        self._emit(Event(TASK_STATUS, task_id=task.id, status=status, data={"error": error}))

    def _deps_ok(self, task: ScriptTask, by_id: Dict[str, ScriptTask]) -> bool:
        return all(by_id[dep].status.is_success for dep in task.depends_on)

    def _propagate_skips(self, by_id: Dict[str, ScriptTask]) -> None:
        """Skip pending tasks whose dependency did not (or cannot) succeed."""
        changed = True
        while changed:
            changed = False
            for task in self.tasks:
                if task.status is not Status.PENDING:
                    continue
                for dep in task.depends_on:
                    dep_task = by_id[dep]
                    if dep_task.status.is_terminal and not dep_task.status.is_success:
                        self._set_status(
                            task,
                            Status.SKIPPED,
                            error=f"skipped: dependency '{dep_task.name}' did not succeed",
                        )
                        changed = True
                        break

    def _schedule(self) -> None:
        by_id = {t.id: t for t in self.tasks}
        self._run_dir = _new_run_dir(self.config.log_root)
        self._emit(Event(RUN_STARTED, data={"run_dir": str(self._run_dir)}))
        self._emit(Event(LOG, text=f"Run started - logs in {self._run_dir}"))

        # Disabled tasks never run; mark them up front so dependents skip too.
        with self._cond:
            for task in self.tasks:
                if not task.enabled:
                    self._set_status(task, Status.SKIPPED, error="disabled")

        executor = ThreadPoolExecutor(max_workers=self.config.effective_workers)
        try:
            while True:
                with self._cond:
                    if self._cancel:
                        break

                    self._propagate_skips(by_id)

                    if all(t.status.is_terminal for t in self.tasks):
                        break

                    launch: List[ScriptTask] = []
                    blocked_by_failure = self.config.stop_on_failure and self._failure_seen
                    if not blocked_by_failure:
                        for task in self.tasks:  # preserves user ordering
                            if (
                                task.status is Status.PENDING
                                and task.id not in self._submitted
                                and self._deps_ok(task, by_id)
                            ):
                                launch.append(task)

                    for task in launch:
                        self._submitted.add(task.id)
                        executor.submit(self._run_task, task)

                    running = any(t.status is Status.RUNNING for t in self.tasks)
                    if not launch and not running:
                        if blocked_by_failure or all(
                            t.status.is_terminal or t.id in self._submitted for t in self.tasks
                        ):
                            # Nothing left we are willing/able to start.
                            if blocked_by_failure:
                                break
                    # Wait for a task to change state (or a periodic re-check).
                    self._cond.wait(timeout=0.5)
        finally:
            executor.shutdown(wait=True)

        # Finalise any tasks left pending/running (e.g. after cancellation).
        with self._cond:
            for task in self.tasks:
                if not task.status.is_terminal:
                    self._set_status(task, Status.CANCELLED, error="cancelled")

        self._write_summary()
        summary = self.summary()
        self._emit(Event(LOG, text=_summary_line(summary)))
        self._emit(Event(RUN_FINISHED, data=summary))

    # -- task execution ------------------------------------------------

    def _run_task(self, task: ScriptTask) -> None:
        assert self._run_dir is not None
        order = self.tasks.index(task) + 1
        task_dir = self._run_dir / f"{order:02d}_{_safe_name(task.name)}"
        task_dir.mkdir(parents=True, exist_ok=True)
        task.log_dir = str(task_dir)

        python_path = resolve_interpreter(
            task.env or self.config.default_env, self.environments
        )

        # Pass the script as an absolute path so it is found regardless of the
        # working directory we launch it in.
        script_path = Path(task.path)
        abs_script = str(script_path.resolve())

        # Working directory ("base path") precedence: the task's own setting,
        # then the run-wide base directory, then the script's own folder. This
        # is where relative files/folders/databases are created and read.
        cwd = task.cwd or self.config.base_dir or str(script_path.resolve().parent)
        cwd = str(Path(cwd).resolve())

        pythonpath_prepend = [cwd] if self.config.add_cwd_to_pythonpath else None
        extra_vars = {**self.config.env_vars, **task.env_vars}
        child_env = build_subprocess_env(
            python_path,
            extra_vars=extra_vars,
            unbuffered=self.config.unbuffered,
            pythonpath_prepend=pythonpath_prepend,
        )

        cmd = [python_path]
        if self.config.unbuffered:
            cmd.append("-u")
        cmd.append(abs_script)
        cmd.extend(task.args)

        with self._cond:
            if self._cancel:
                self._set_status(task, Status.CANCELLED, error="cancelled before start")
                self._cond.notify_all()
                return
            task.started_at = time.time()
            self._set_status(task, Status.RUNNING)

        stdout_path = task_dir / "stdout.log"
        stderr_path = task_dir / "stderr.log"
        merged_path = task_dir / "output.log"
        merged_lock = threading.Lock()

        return_code: Optional[int] = None
        error: Optional[str] = None

        try:
            with open(stdout_path, "w", encoding="utf-8") as f_out, open(
                stderr_path, "w", encoding="utf-8"
            ) as f_err, open(merged_path, "w", encoding="utf-8") as f_merged:

                proc = subprocess.Popen(
                    cmd,
                    cwd=cwd,
                    env=child_env,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    bufsize=1,
                    creationflags=_CREATE_NEW_PROCESS_GROUP,
                )
                with self._cond:
                    self._procs[task.id] = proc

                def pump(stream, stream_name: str, sink) -> None:
                    for line in iter(stream.readline, ""):
                        sink.write(line)
                        sink.flush()
                        with merged_lock:
                            f_merged.write(line)
                            f_merged.flush()
                        self._emit(
                            Event(
                                TASK_OUTPUT,
                                task_id=task.id,
                                stream=stream_name,
                                text=line,
                            )
                        )
                    stream.close()

                t_err = threading.Thread(
                    target=pump, args=(proc.stderr, "stderr", f_err), daemon=True
                )
                t_err.start()
                pump(proc.stdout, "stdout", f_out)  # runs in this worker thread
                t_err.join()
                return_code = proc.wait()
        except OSError as exc:
            error = f"failed to launch: {exc}"
        finally:
            with self._cond:
                self._procs.pop(task.id, None)

        task.ended_at = time.time()
        task.return_code = return_code

        with self._cond:
            if self._cancel and (return_code is None or return_code < 0):
                self._set_status(task, Status.CANCELLED, error="cancelled")
            elif error is not None:
                self._failure_seen = True
                self._set_status(task, Status.FAILED, error=error)
            elif return_code == 0:
                self._set_status(task, Status.SUCCESS)
            else:
                self._failure_seen = True
                self._set_status(
                    task, Status.FAILED, error=f"exit code {return_code}"
                )
            _write_task_meta(task_dir, task, cmd, cwd, python_path)
            self._cond.notify_all()

    # -- summary -------------------------------------------------------

    def summary(self) -> dict:
        counts: Dict[str, int] = {}
        for task in self.tasks:
            counts[task.status.value] = counts.get(task.status.value, 0) + 1
        return {
            "run_dir": str(self._run_dir) if self._run_dir else None,
            "cancelled": self._cancel,
            "counts": counts,
            "tasks": [
                {
                    "id": t.id,
                    "name": t.name,
                    "path": t.path,
                    "status": t.status.value,
                    "return_code": t.return_code,
                    "duration_sec": round(t.duration, 3) if t.duration else None,
                    "error": t.error,
                    "log_dir": t.log_dir,
                }
                for t in self.tasks
            ],
        }

    def _write_summary(self) -> None:
        if self._run_dir is None:
            return
        payload = {
            "started": datetime.now().isoformat(timespec="seconds"),
            "config": self.config.to_dict(),
            **self.summary(),
        }
        try:
            (self._run_dir / "summary.json").write_text(
                json.dumps(payload, indent=2), encoding="utf-8"
            )
        except OSError:
            pass


# --------------------------------------------------------------------------
# Module-level helpers
# --------------------------------------------------------------------------

if sys.platform == "win32":  # pragma: no cover - platform specific
    _CREATE_NEW_PROCESS_GROUP = subprocess.CREATE_NEW_PROCESS_GROUP
else:
    _CREATE_NEW_PROCESS_GROUP = 0


def _terminate(proc: subprocess.Popen) -> None:
    """Terminate a process (and its children where possible)."""
    if proc.poll() is not None:
        return
    try:
        if sys.platform == "win32":
            # Kill the whole tree; scripts often spawn workers of their own.
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                capture_output=True,
                timeout=10,
            )
        else:
            proc.terminate()
    except (OSError, subprocess.SubprocessError):
        pass
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        try:
            proc.kill()
        except OSError:
            pass


def _new_run_dir(log_root) -> Path:
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    run_dir = Path(log_root) / f"run_{ts}"
    # Avoid collisions if two runs start in the same second.
    suffix = 1
    unique = run_dir
    while unique.exists():
        suffix += 1
        unique = Path(log_root) / f"run_{ts}_{suffix}"
    unique.mkdir(parents=True, exist_ok=True)
    return unique


def _write_task_meta(
    task_dir: Path, task: ScriptTask, cmd: List[str], cwd: str, python_path: str
) -> None:
    meta = {
        "name": task.name,
        "path": task.path,
        "command": cmd,
        "python": python_path,
        "cwd": cwd,
        "args": task.args,
        "env_vars": task.env_vars,
        "depends_on": task.depends_on,
        "status": task.status.value,
        "return_code": task.return_code,
        "started_at": task.started_at,
        "ended_at": task.ended_at,
        "duration_sec": round(task.duration, 3) if task.duration else None,
        "error": task.error,
    }
    try:
        (task_dir / "meta.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
    except OSError:
        pass


def _summary_line(summary: dict) -> str:
    counts = summary.get("counts", {})
    parts = [f"{v} {k}" for k, v in counts.items()]
    return "Run finished: " + (", ".join(parts) if parts else "no tasks")
