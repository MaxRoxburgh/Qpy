"""Tkinter graphical interface for Qpy.

The GUI is built on the standard-library ``tkinter`` so it runs anywhere
Python does, with no mandatory third-party dependencies. If the optional
``tkinterdnd2`` package is installed, you can also drag script files straight
from the file explorer onto the list; otherwise use the *Add scripts* button.
"""

from __future__ import annotations

import os
import queue
import shlex
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from typing import Dict, List, Optional

from qpy.argspec import ArgSpec, ArgspecError, args_from_values, extract_arguments, values_from_args
from qpy.environments import PythonEnv, discover_environments
from qpy.models import PARALLEL, SEQUENTIAL, RunConfig, ScriptTask, Status
from qpy.project import Project, load_project, save_project
from qpy.runner import (
    LOG,
    RUN_FINISHED,
    RUN_STARTED,
    TASK_OUTPUT,
    TASK_STATUS,
    DependencyError,
    Event,
    RunController,
    validate_tasks,
)

# Optional native drag-and-drop support.
try:  # pragma: no cover - depends on optional package
    from tkinterdnd2 import DND_FILES, TkinterDnD

    _DND_AVAILABLE = True
except Exception:  # pragma: no cover
    _DND_AVAILABLE = False

_STATUS_COLOR = {
    Status.PENDING: "#6b7280",
    Status.RUNNING: "#2563eb",
    Status.SUCCESS: "#16a34a",
    Status.FAILED: "#dc2626",
    Status.SKIPPED: "#d97706",
    Status.CANCELLED: "#6b7280",
}

DEFAULT_ENV_LABEL = "(run default)"
BROWSE_LABEL = "Browse for interpreter…"


def _make_root() -> tk.Tk:
    if _DND_AVAILABLE:
        return TkinterDnD.Tk()
    return tk.Tk()


class QpyApp:
    """The main application window."""

    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.root.title("Qpy — Python script queue runner")
        self.root.geometry("1080x720")
        self.root.minsize(860, 560)

        self.tasks: List[ScriptTask] = []
        self.config = RunConfig()
        self.environments: List[PythonEnv] = []
        self.controller: Optional[RunController] = None
        self.project_path: Optional[str] = None

        # Live output buffers, keyed by task id (plus "__combined__").
        self._buffers: Dict[str, List[str]] = {"__combined__": []}
        self._events: "queue.Queue[Event]" = queue.Queue()

        # Internal-drag reorder state.
        self._drag_iid: Optional[str] = None

        self._build_menu()
        self._build_widgets()
        self.refresh_environments()
        self._poll_events()

    # ------------------------------------------------------------------
    # UI construction
    # ------------------------------------------------------------------

    def _build_menu(self) -> None:
        menubar = tk.Menu(self.root)

        filemenu = tk.Menu(menubar, tearoff=0)
        filemenu.add_command(label="New project", command=self.new_project, accelerator="Ctrl+N")
        filemenu.add_command(label="Open project…", command=self.open_project, accelerator="Ctrl+O")
        filemenu.add_command(label="Save project", command=self.save_project, accelerator="Ctrl+S")
        filemenu.add_command(label="Save project as…", command=self.save_project_as)
        filemenu.add_separator()
        filemenu.add_command(label="Add scripts…", command=self.add_scripts)
        filemenu.add_separator()
        filemenu.add_command(label="Exit", command=self.on_close)
        menubar.add_cascade(label="File", menu=filemenu)

        helpmenu = tk.Menu(menubar, tearoff=0)
        helpmenu.add_command(label="About Qpy", command=self._show_about)
        menubar.add_cascade(label="Help", menu=helpmenu)

        self.root.config(menu=menubar)
        self.root.bind("<Control-n>", lambda e: self.new_project())
        self.root.bind("<Control-o>", lambda e: self.open_project())
        self.root.bind("<Control-s>", lambda e: self.save_project())
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)

    def _build_widgets(self) -> None:
        # A vertical paned window: script list on top, output at the bottom.
        outer = ttk.Frame(self.root, padding=6)
        outer.pack(fill=tk.BOTH, expand=True)

        toolbar = ttk.Frame(outer)
        toolbar.pack(fill=tk.X, pady=(0, 6))
        ttk.Button(toolbar, text="Add scripts", command=self.add_scripts).pack(side=tk.LEFT)
        ttk.Button(toolbar, text="Edit", command=self.edit_selected).pack(side=tk.LEFT, padx=2)
        ttk.Button(toolbar, text="Set flags…", command=self.set_flags_selected).pack(side=tk.LEFT, padx=2)
        ttk.Button(toolbar, text="Remove", command=self.remove_selected).pack(side=tk.LEFT, padx=2)
        ttk.Separator(toolbar, orient=tk.VERTICAL).pack(side=tk.LEFT, fill=tk.Y, padx=6)
        ttk.Button(toolbar, text="▲ Up", command=lambda: self.move_selected(-1)).pack(side=tk.LEFT)
        ttk.Button(toolbar, text="▼ Down", command=lambda: self.move_selected(1)).pack(side=tk.LEFT, padx=2)
        ttk.Separator(toolbar, orient=tk.VERTICAL).pack(side=tk.LEFT, fill=tk.Y, padx=6)
        ttk.Button(toolbar, text="Enable/Disable", command=self.toggle_selected).pack(side=tk.LEFT)
        ttk.Button(toolbar, text="Clear all", command=self.clear_all).pack(side=tk.LEFT, padx=2)

        paned = ttk.Panedwindow(outer, orient=tk.VERTICAL)
        paned.pack(fill=tk.BOTH, expand=True)

        # --- script table ---
        list_frame = ttk.Frame(paned)
        paned.add(list_frame, weight=3)

        columns = ("env", "deps", "status", "code", "dur")
        self.tree = ttk.Treeview(
            list_frame, columns=columns, show="tree headings", selectmode="extended"
        )
        self.tree.heading("#0", text="#  Script")
        self.tree.heading("env", text="Interpreter")
        self.tree.heading("deps", text="Depends on")
        self.tree.heading("status", text="Status")
        self.tree.heading("code", text="Exit")
        self.tree.heading("dur", text="Time")
        self.tree.column("#0", width=320, minwidth=180, stretch=True)
        self.tree.column("env", width=170, stretch=False)
        self.tree.column("deps", width=160, stretch=False)
        self.tree.column("status", width=90, anchor=tk.CENTER, stretch=False)
        self.tree.column("code", width=55, anchor=tk.CENTER, stretch=False)
        self.tree.column("dur", width=70, anchor=tk.E, stretch=False)

        vsb = ttk.Scrollbar(list_frame, orient=tk.VERTICAL, command=self.tree.yview)
        self.tree.configure(yscrollcommand=vsb.set)
        self.tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        vsb.pack(side=tk.RIGHT, fill=tk.Y)

        for status, color in _STATUS_COLOR.items():
            self.tree.tag_configure(status.value, foreground=color)
        self.tree.tag_configure("disabled", foreground="#9ca3af")

        self.tree.bind("<Double-1>", lambda e: self.edit_selected())
        self.tree.bind("<Delete>", lambda e: self.remove_selected())
        # Internal drag-to-reorder.
        self.tree.bind("<ButtonPress-1>", self._on_drag_start)
        self.tree.bind("<B1-Motion>", self._on_drag_motion)
        self.tree.bind("<ButtonRelease-1>", self._on_drag_end)

        if _DND_AVAILABLE:
            self.tree.drop_target_register(DND_FILES)
            self.tree.dnd_bind("<<Drop>>", self._on_os_drop)

        # --- output pane ---
        out_frame = ttk.Frame(paned)
        paned.add(out_frame, weight=2)

        out_top = ttk.Frame(out_frame)
        out_top.pack(fill=tk.X)
        ttk.Label(out_top, text="Output:").pack(side=tk.LEFT)
        self.output_selector = ttk.Combobox(out_top, state="readonly", width=40)
        self.output_selector.pack(side=tk.LEFT, padx=4)
        self.output_selector.bind("<<ComboboxSelected>>", lambda e: self._render_output())
        self.autoscroll = tk.BooleanVar(value=True)
        ttk.Checkbutton(out_top, text="Auto-scroll", variable=self.autoscroll).pack(side=tk.LEFT)
        ttk.Button(out_top, text="Open log folder", command=self._open_log_folder).pack(side=tk.RIGHT)

        self.output = tk.Text(out_frame, height=12, wrap=tk.NONE, state=tk.DISABLED,
                              background="#111827", foreground="#e5e7eb", insertbackground="#e5e7eb")
        osb = ttk.Scrollbar(out_frame, orient=tk.VERTICAL, command=self.output.yview)
        self.output.configure(yscrollcommand=osb.set)
        self.output.pack(side=tk.LEFT, fill=tk.BOTH, expand=True, pady=(4, 0))
        osb.pack(side=tk.RIGHT, fill=tk.Y, pady=(4, 0))
        self._selected_output_key = "__combined__"

        # --- status bar (created before the config bar, which may write to it) ---
        self.status_var = tk.StringVar(value="Ready.")
        status = ttk.Label(self.root, textvariable=self.status_var, relief=tk.SUNKEN, anchor=tk.W, padding=(6, 2))
        status.pack(side=tk.BOTTOM, fill=tk.X)

        # --- run configuration bar ---
        self._build_config_bar(outer)

    def _build_config_bar(self, parent: ttk.Frame) -> None:
        bar = ttk.LabelFrame(parent, text="Run configuration", padding=6)
        bar.pack(fill=tk.X, pady=(6, 0))

        # Row 1: mode + workers + default env
        row1 = ttk.Frame(bar)
        row1.pack(fill=tk.X)

        self.mode_var = tk.StringVar(value=self.config.mode)
        ttk.Label(row1, text="Mode:").pack(side=tk.LEFT)
        ttk.Radiobutton(row1, text="Sequential", value=SEQUENTIAL, variable=self.mode_var,
                        command=self._on_mode_change).pack(side=tk.LEFT)
        ttk.Radiobutton(row1, text="Parallel", value=PARALLEL, variable=self.mode_var,
                        command=self._on_mode_change).pack(side=tk.LEFT)

        ttk.Label(row1, text="  Max parallel:").pack(side=tk.LEFT)
        self.workers_var = tk.IntVar(value=self.config.max_workers)
        self.workers_spin = ttk.Spinbox(row1, from_=1, to=64, width=4, textvariable=self.workers_var)
        self.workers_spin.pack(side=tk.LEFT)

        ttk.Label(row1, text="   Default interpreter:").pack(side=tk.LEFT)
        self.env_combo = ttk.Combobox(row1, state="readonly", width=32)
        self.env_combo.pack(side=tk.LEFT, padx=2)
        ttk.Button(row1, text="Refresh", command=self.refresh_environments, width=8).pack(side=tk.LEFT)

        # Row 2: options + log dir
        row2 = ttk.Frame(bar)
        row2.pack(fill=tk.X, pady=(6, 0))

        self.stop_var = tk.BooleanVar(value=self.config.stop_on_failure)
        ttk.Checkbutton(row2, text="Stop on first failure", variable=self.stop_var).pack(side=tk.LEFT)
        self.unbuffered_var = tk.BooleanVar(value=self.config.unbuffered)
        ttk.Checkbutton(row2, text="Unbuffered output", variable=self.unbuffered_var).pack(side=tk.LEFT, padx=8)

        ttk.Label(row2, text="Log folder:").pack(side=tk.LEFT)
        self.logdir_var = tk.StringVar(value=self.config.log_root)
        ttk.Entry(row2, textvariable=self.logdir_var, width=28).pack(side=tk.LEFT, padx=2)
        ttk.Button(row2, text="…", width=3, command=self._browse_logdir).pack(side=tk.LEFT)

        # Row 2b: base directory that scripts run from
        row2b = ttk.Frame(bar)
        row2b.pack(fill=tk.X, pady=(6, 0))
        ttk.Label(row2b, text="Base directory (run scripts from):").pack(side=tk.LEFT)
        self.basedir_var = tk.StringVar(value=self.config.base_dir or "")
        ttk.Entry(row2b, textvariable=self.basedir_var, width=40).pack(side=tk.LEFT, padx=2)
        ttk.Button(row2b, text="…", width=3, command=self._browse_basedir).pack(side=tk.LEFT)
        ttk.Button(row2b, text="Clear", width=6,
                   command=lambda: self.basedir_var.set("")).pack(side=tk.LEFT, padx=2)
        self.pythonpath_var = tk.BooleanVar(value=self.config.add_cwd_to_pythonpath)
        ttk.Checkbutton(row2b, text="Add to PYTHONPATH (for imports)",
                        variable=self.pythonpath_var).pack(side=tk.LEFT, padx=8)

        # Row 3: run controls
        row3 = ttk.Frame(bar)
        row3.pack(fill=tk.X, pady=(6, 0))
        self.run_btn = ttk.Button(row3, text="▶  Run", command=self.run)
        self.run_btn.pack(side=tk.LEFT)
        self.stop_btn = ttk.Button(row3, text="■  Stop", command=self.stop, state=tk.DISABLED)
        self.stop_btn.pack(side=tk.LEFT, padx=4)
        self.progress = ttk.Progressbar(row3, mode="determinate")
        self.progress.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=8)

        self._on_mode_change()
        if not _DND_AVAILABLE:
            self.status_var.set(
                "Ready.  (Install 'tkinterdnd2' to drag files from the explorer.)"
            )

    # ------------------------------------------------------------------
    # Environments
    # ------------------------------------------------------------------

    def refresh_environments(self) -> None:
        self.status_var.set("Discovering Python environments…")
        self.root.update_idletasks()
        self.environments = discover_environments(with_versions=True)

        self._env_label_to_id: Dict[str, Optional[str]] = {DEFAULT_ENV_LABEL: None}
        labels = [DEFAULT_ENV_LABEL]
        for env in self.environments:
            self._env_label_to_id[env.label] = self._identifier_for(env)
            labels.append(env.label)

        self.env_combo["values"] = labels
        # Preserve current selection if possible; else default to running env.
        current = self.config.default_env
        chosen = DEFAULT_ENV_LABEL
        for label, ident in self._env_label_to_id.items():
            if ident == current and current is not None:
                chosen = label
                break
        self.env_combo.set(chosen)
        self.status_var.set(f"Found {len(self.environments)} interpreter(s).")

    @staticmethod
    def _identifier_for(env: PythonEnv) -> str:
        # Conda envs are referenced portably by name; others by path.
        return env.name if env.kind == "conda" else env.path

    def _env_labels_for_editor(self) -> List[str]:
        return [DEFAULT_ENV_LABEL] + [e.label for e in self.environments] + [BROWSE_LABEL]

    # ------------------------------------------------------------------
    # Script list operations
    # ------------------------------------------------------------------

    def add_scripts(self) -> None:
        paths = filedialog.askopenfilenames(
            title="Add Python scripts",
            filetypes=[("Python scripts", "*.py"), ("All files", "*.*")],
        )
        self._add_paths(paths)

    def _add_paths(self, paths) -> None:
        added = 0
        for p in paths:
            path = Path(p)
            if path.suffix.lower() != ".py":
                continue
            self.tasks.append(ScriptTask(path=str(path)))
            added += 1
        if added:
            self.refresh_tree()
            self.status_var.set(f"Added {added} script(s).")

    def remove_selected(self) -> None:
        ids = set(self.tree.selection())
        if not ids:
            return
        self.tasks = [t for t in self.tasks if t.id not in ids]
        # Drop dangling dependencies.
        for task in self.tasks:
            task.depends_on = [d for d in task.depends_on if d not in ids]
        self.refresh_tree()

    def clear_all(self) -> None:
        if self.tasks and messagebox.askyesno("Clear all", "Remove all scripts from the list?"):
            self.tasks.clear()
            self.refresh_tree()

    def move_selected(self, delta: int) -> None:
        ids = self.tree.selection()
        if not ids:
            return
        indices = sorted(self.tasks.index(self._task(i)) for i in ids)
        if delta < 0 and indices[0] == 0:
            return
        if delta > 0 and indices[-1] == len(self.tasks) - 1:
            return
        order = indices if delta < 0 else list(reversed(indices))
        for idx in order:
            self.tasks[idx], self.tasks[idx + delta] = self.tasks[idx + delta], self.tasks[idx]
        self.refresh_tree()
        self.tree.selection_set(ids)

    def toggle_selected(self) -> None:
        for iid in self.tree.selection():
            task = self._task(iid)
            task.enabled = not task.enabled
        self.refresh_tree()

    def edit_selected(self) -> None:
        selection = self.tree.selection()
        if not selection:
            return
        task = self._task(selection[0])
        TaskEditor(self.root, self, task)

    def set_flags_selected(self) -> None:
        selection = self.tree.selection()
        if not selection:
            messagebox.showinfo("Set flags", "Select a script first.")
            return
        if len(selection) > 1:
            messagebox.showinfo("Set flags", "Select a single script to set its flags.")
            return
        task = self._task(selection[0])
        new_args = FlagsDialog.edit(self.root, task.path, task.args)
        if new_args is not None:
            task.args = new_args
            self.refresh_tree()
            self.status_var.set(f"Updated flags for {task.name}.")

    def _task(self, iid: str) -> ScriptTask:
        for task in self.tasks:
            if task.id == iid:
                return task
        raise KeyError(iid)

    # --- internal drag reorder ---

    def _on_drag_start(self, event) -> None:
        self._drag_iid = self.tree.identify_row(event.y)

    def _on_drag_motion(self, event) -> None:
        if not self._drag_iid:
            return
        target = self.tree.identify_row(event.y)
        if not target or target == self._drag_iid:
            return
        src = self.tasks.index(self._task(self._drag_iid))
        dst = self.tasks.index(self._task(target))
        self.tasks.insert(dst, self.tasks.pop(src))
        self.refresh_tree()
        self.tree.selection_set(self._drag_iid)

    def _on_drag_end(self, _event) -> None:
        self._drag_iid = None

    def _on_os_drop(self, event) -> None:  # pragma: no cover - requires tkinterdnd2
        paths = self.root.tk.splitlist(event.data)
        self._add_paths(paths)

    # ------------------------------------------------------------------
    # Rendering the tree
    # ------------------------------------------------------------------

    def refresh_tree(self) -> None:
        names = {t.id: t.name for t in self.tasks}
        selection = self.tree.selection()
        self.tree.delete(*self.tree.get_children())
        for i, task in enumerate(self.tasks, start=1):
            deps = ", ".join(names.get(d, "?") for d in task.depends_on)
            env = task.env or "(default)"
            code = "" if task.return_code is None else str(task.return_code)
            dur = f"{task.duration:.1f}s" if task.duration else ""
            label = f"{i}.  {task.name}" + ("" if task.enabled else "  (disabled)")
            tags = [task.status.value]
            if not task.enabled:
                tags.append("disabled")
            self.tree.insert(
                "", tk.END, iid=task.id, text=label,
                values=(env, deps, task.status.value, code, dur), tags=tags,
            )
        self.tree.selection_set([i for i in selection if self.tree.exists(i)])
        self._refresh_output_selector()

    # ------------------------------------------------------------------
    # Output pane
    # ------------------------------------------------------------------

    def _refresh_output_selector(self) -> None:
        labels = ["Combined output"]
        self._output_label_to_key = {"Combined output": "__combined__"}
        for task in self.tasks:
            label = f"{task.name}"
            # De-duplicate identical names.
            if label in self._output_label_to_key:
                label = f"{task.name} [{task.id}]"
            labels.append(label)
            self._output_label_to_key[label] = task.id
        self.output_selector["values"] = labels
        if not self.output_selector.get():
            self.output_selector.set("Combined output")

    def _current_output_key(self) -> str:
        label = self.output_selector.get() or "Combined output"
        return getattr(self, "_output_label_to_key", {}).get(label, "__combined__")

    def _render_output(self) -> None:
        key = self._current_output_key()
        self._selected_output_key = key
        text = "".join(self._buffers.get(key, []))
        self.output.configure(state=tk.NORMAL)
        self.output.delete("1.0", tk.END)
        self.output.insert(tk.END, text)
        self.output.configure(state=tk.DISABLED)
        if self.autoscroll.get():
            self.output.see(tk.END)

    def _append_output(self, key: str, text: str) -> None:
        self._buffers.setdefault(key, []).append(text)
        self._buffers["__combined__"].append(text)
        if self._selected_output_key in (key, "__combined__"):
            self.output.configure(state=tk.NORMAL)
            self.output.insert(tk.END, text)
            self.output.configure(state=tk.DISABLED)
            if self.autoscroll.get():
                self.output.see(tk.END)

    def _open_log_folder(self) -> None:
        run_dir = self.controller.run_dir if self.controller else None
        target = run_dir or Path(self.logdir_var.get())
        target = Path(target)
        if not target.exists():
            messagebox.showinfo("Logs", "No logs yet - run something first.")
            return
        _open_in_file_manager(target)

    # ------------------------------------------------------------------
    # Running
    # ------------------------------------------------------------------

    def _sync_config_from_ui(self) -> None:
        self.config.mode = self.mode_var.get()
        try:
            self.config.max_workers = max(1, int(self.workers_var.get()))
        except (tk.TclError, ValueError):
            self.config.max_workers = 4
        self.config.stop_on_failure = self.stop_var.get()
        self.config.unbuffered = self.unbuffered_var.get()
        self.config.log_root = self.logdir_var.get() or "logs"
        self.config.default_env = self._env_label_to_id.get(self.env_combo.get())
        self.config.base_dir = self.basedir_var.get().strip() or None
        self.config.add_cwd_to_pythonpath = self.pythonpath_var.get()

    def run(self) -> None:
        if self.controller and self.controller.is_running():
            return
        if not any(t.enabled for t in self.tasks):
            messagebox.showinfo("Nothing to run", "Add at least one enabled script.")
            return

        self._sync_config_from_ui()
        try:
            validate_tasks(self.tasks)
        except DependencyError as exc:
            messagebox.showerror("Dependency problem", str(exc))
            return

        # Reset output buffers and status.
        self._buffers = {"__combined__": []}
        for task in self.tasks:
            self._buffers[task.id] = []
            task.reset()
        self._render_output()
        self.progress.configure(maximum=max(1, sum(1 for t in self.tasks if t.enabled)), value=0)

        self.controller = RunController(
            self.tasks, self.config, environments=self.environments, on_event=self._events.put
        )
        try:
            self.controller.start()
        except DependencyError as exc:
            messagebox.showerror("Dependency problem", str(exc))
            return

        self.run_btn.configure(state=tk.DISABLED)
        self.stop_btn.configure(state=tk.NORMAL)
        self.status_var.set("Running…")
        self.refresh_tree()

    def stop(self) -> None:
        if self.controller:
            self.status_var.set("Stopping…")
            threading.Thread(target=self.controller.stop, daemon=True).start()

    # ------------------------------------------------------------------
    # Event pump (runs on the Tk main thread)
    # ------------------------------------------------------------------

    def _poll_events(self) -> None:
        try:
            while True:
                event = self._events.get_nowait()
                self._handle_event(event)
        except queue.Empty:
            pass
        self.root.after(60, self._poll_events)

    def _handle_event(self, event: Event) -> None:
        if event.type == TASK_OUTPUT:
            self._append_output(event.task_id, event.text or "")
        elif event.type == TASK_STATUS:
            self._update_task_row(event.task_id)
            if event.status and event.status.is_terminal:
                done = sum(1 for t in self.tasks if t.status.is_terminal and t.enabled)
                self.progress.configure(value=done)
        elif event.type == RUN_STARTED:
            self.status_var.set(f"Running… logs in {event.data.get('run_dir')}")
        elif event.type == LOG:
            self._append_output("__combined__", (event.text or "") + "\n")
        elif event.type == RUN_FINISHED:
            self._on_run_finished(event)

    def _update_task_row(self, task_id: Optional[str]) -> None:
        if not task_id or not self.tree.exists(task_id):
            return
        task = self._task(task_id)
        code = "" if task.return_code is None else str(task.return_code)
        dur = f"{task.duration:.1f}s" if task.duration else ""
        tags = [task.status.value]
        if not task.enabled:
            tags.append("disabled")
        self.tree.item(
            task_id,
            values=(task.env or "(default)",
                    ", ".join(self._task(d).name for d in task.depends_on if self._has_task(d)),
                    task.status.value, code, dur),
            tags=tags,
        )

    def _has_task(self, task_id: str) -> bool:
        return any(t.id == task_id for t in self.tasks)

    def _on_run_finished(self, event: Event) -> None:
        self.run_btn.configure(state=tk.NORMAL)
        self.stop_btn.configure(state=tk.DISABLED)
        counts = event.data.get("counts", {})
        summary = ", ".join(f"{v} {k}" for k, v in counts.items())
        run_dir = event.data.get("run_dir")
        self.status_var.set(f"Finished: {summary}   |   logs: {run_dir}")

    # ------------------------------------------------------------------
    # Config bar callbacks
    # ------------------------------------------------------------------

    def _on_mode_change(self) -> None:
        state = tk.NORMAL if self.mode_var.get() == PARALLEL else tk.DISABLED
        self.workers_spin.configure(state=state)

    def _browse_logdir(self) -> None:
        chosen = filedialog.askdirectory(title="Choose a log folder")
        if chosen:
            self.logdir_var.set(chosen)

    def _browse_basedir(self) -> None:
        chosen = filedialog.askdirectory(title="Choose a base directory to run scripts from")
        if chosen:
            self.basedir_var.set(chosen)

    # ------------------------------------------------------------------
    # Project persistence
    # ------------------------------------------------------------------

    def _project(self) -> Project:
        self._sync_config_from_ui()
        return Project(tasks=list(self.tasks), config=self.config)

    def new_project(self) -> None:
        if self.tasks and not messagebox.askyesno("New project", "Discard the current list?"):
            return
        self.tasks.clear()
        self.project_path = None
        self.refresh_tree()
        self.root.title("Qpy — Python script queue runner")

    def open_project(self) -> None:
        path = filedialog.askopenfilename(
            title="Open Qpy project",
            filetypes=[("Qpy project", "*.qpy.json *.json"), ("All files", "*.*")],
        )
        if not path:
            return
        try:
            project = load_project(path)
        except (OSError, ValueError) as exc:
            messagebox.showerror("Open project", f"Could not load project:\n{exc}")
            return
        self.tasks = project.tasks
        self.config = project.config
        self.project_path = path
        self._apply_config_to_ui()
        self.refresh_tree()
        self.root.title(f"Qpy — {Path(path).name}")

    def save_project(self) -> None:
        if not self.project_path:
            self.save_project_as()
            return
        save_project(self._project(), self.project_path)
        self.status_var.set(f"Saved {self.project_path}")

    def save_project_as(self) -> None:
        path = filedialog.asksaveasfilename(
            title="Save Qpy project",
            defaultextension=".qpy.json",
            filetypes=[("Qpy project", "*.qpy.json"), ("All files", "*.*")],
        )
        if not path:
            return
        self.project_path = path
        save_project(self._project(), path)
        self.root.title(f"Qpy — {Path(path).name}")
        self.status_var.set(f"Saved {path}")

    def _apply_config_to_ui(self) -> None:
        self.mode_var.set(self.config.mode)
        self.workers_var.set(self.config.max_workers)
        self.stop_var.set(self.config.stop_on_failure)
        self.unbuffered_var.set(self.config.unbuffered)
        self.logdir_var.set(self.config.log_root)
        self.basedir_var.set(self.config.base_dir or "")
        self.pythonpath_var.set(self.config.add_cwd_to_pythonpath)
        self._on_mode_change()
        self.refresh_environments()

    # ------------------------------------------------------------------
    # Misc
    # ------------------------------------------------------------------

    def _show_about(self) -> None:
        from qpy import __version__

        messagebox.showinfo(
            "About Qpy",
            f"Qpy {__version__}\n\n"
            "Queue and run Python scripts sequentially or in parallel,\n"
            "with per-script logs and manual dependencies.\n\n"
            "MIT licensed.",
        )

    def on_close(self) -> None:
        if self.controller and self.controller.is_running():
            if not messagebox.askyesno("Quit", "A run is in progress. Stop it and quit?"):
                return
            self.controller.stop()
        self.root.destroy()


# ----------------------------------------------------------------------
# Task editor dialog
# ----------------------------------------------------------------------


class TaskEditor(tk.Toplevel):
    """Modal editor for a single script task."""

    def __init__(self, master, app: QpyApp, task: ScriptTask) -> None:
        super().__init__(master)
        self.app = app
        self.task = task
        self.title(f"Edit — {task.name}")
        self.transient(master)
        self.resizable(False, False)
        self.grab_set()

        pad = {"padx": 6, "pady": 4}
        frm = ttk.Frame(self, padding=10)
        frm.pack(fill=tk.BOTH, expand=True)

        row = 0
        ttk.Label(frm, text="Display name:").grid(row=row, column=0, sticky=tk.W, **pad)
        self.name_var = tk.StringVar(value=task.name)
        ttk.Entry(frm, textvariable=self.name_var, width=48).grid(row=row, column=1, columnspan=2, sticky=tk.EW, **pad)

        row += 1
        ttk.Label(frm, text="Script path:").grid(row=row, column=0, sticky=tk.W, **pad)
        self.path_var = tk.StringVar(value=task.path)
        ttk.Entry(frm, textvariable=self.path_var, width=40).grid(row=row, column=1, sticky=tk.EW, **pad)
        ttk.Button(frm, text="…", width=3, command=self._browse_script).grid(row=row, column=2, **pad)

        row += 1
        ttk.Label(frm, text="Arguments:").grid(row=row, column=0, sticky=tk.W, **pad)
        self.args_var = tk.StringVar(value=" ".join(shlex.quote(a) for a in task.args))
        ttk.Entry(frm, textvariable=self.args_var, width=40).grid(row=row, column=1, sticky=tk.EW, **pad)
        ttk.Button(frm, text="Flags…", command=self._configure_flags).grid(row=row, column=2, **pad)

        row += 1
        ttk.Label(frm, text="Run from\n(base dir):").grid(row=row, column=0, sticky=tk.W, **pad)
        self.cwd_var = tk.StringVar(value=task.cwd or "")
        ttk.Entry(frm, textvariable=self.cwd_var, width=40).grid(row=row, column=1, sticky=tk.EW, **pad)
        ttk.Button(frm, text="…", width=3, command=self._browse_cwd).grid(row=row, column=2, **pad)

        row += 1
        ttk.Label(frm, text="Interpreter:").grid(row=row, column=0, sticky=tk.W, **pad)
        self.env_combo = ttk.Combobox(frm, state="readonly", width=45,
                                      values=app._env_labels_for_editor())
        self.env_combo.grid(row=row, column=1, columnspan=2, sticky=tk.EW, **pad)
        self.env_combo.set(self._label_for_current_env())
        self.env_combo.bind("<<ComboboxSelected>>", self._on_env_pick)
        self._manual_env = task.env if task.env and task.env not in app._env_label_to_id.values() else None

        row += 1
        ttk.Label(frm, text="Env vars\n(KEY=VALUE\nper line):").grid(row=row, column=0, sticky=tk.W, **pad)
        self.envvars_text = tk.Text(frm, width=48, height=3)
        self.envvars_text.insert("1.0", "\n".join(f"{k}={v}" for k, v in task.env_vars.items()))
        self.envvars_text.grid(row=row, column=1, columnspan=2, sticky=tk.EW, **pad)

        row += 1
        ttk.Label(frm, text="Depends on:").grid(row=row, column=0, sticky=tk.NW, **pad)
        dep_frame = ttk.Frame(frm)
        dep_frame.grid(row=row, column=1, columnspan=2, sticky=tk.EW, **pad)
        self.dep_list = tk.Listbox(dep_frame, selectmode=tk.MULTIPLE, height=5, exportselection=False)
        self.dep_list.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        dsb = ttk.Scrollbar(dep_frame, orient=tk.VERTICAL, command=self.dep_list.yview)
        self.dep_list.configure(yscrollcommand=dsb.set)
        dsb.pack(side=tk.RIGHT, fill=tk.Y)
        self._dep_ids: List[str] = []
        for other in app.tasks:
            if other.id == task.id:
                continue
            self._dep_ids.append(other.id)
            self.dep_list.insert(tk.END, other.name)
            if other.id in task.depends_on:
                self.dep_list.selection_set(tk.END)

        row += 1
        self.enabled_var = tk.BooleanVar(value=task.enabled)
        ttk.Checkbutton(frm, text="Enabled (uncheck to skip this script)",
                        variable=self.enabled_var).grid(row=row, column=1, sticky=tk.W, **pad)

        row += 1
        btns = ttk.Frame(frm)
        btns.grid(row=row, column=0, columnspan=3, sticky=tk.E, pady=(10, 0))
        ttk.Button(btns, text="Cancel", command=self.destroy).pack(side=tk.RIGHT, padx=4)
        ttk.Button(btns, text="Save", command=self._save).pack(side=tk.RIGHT)

        frm.columnconfigure(1, weight=1)

    def _label_for_current_env(self) -> str:
        if not self.task.env:
            return DEFAULT_ENV_LABEL
        for label, ident in self.app._env_label_to_id.items():
            if ident == self.task.env:
                return label
        return f"(custom) {self.task.env}"

    def _on_env_pick(self, _event) -> None:
        if self.env_combo.get() == BROWSE_LABEL:
            path = filedialog.askopenfilename(title="Select a python executable")
            if path:
                self._manual_env = path
                self.env_combo.set(f"(custom) {path}")
            else:
                self.env_combo.set(self._label_for_current_env())

    def _browse_script(self) -> None:
        path = filedialog.askopenfilename(filetypes=[("Python", "*.py"), ("All files", "*.*")])
        if path:
            self.path_var.set(path)

    def _browse_cwd(self) -> None:
        path = filedialog.askdirectory()
        if path:
            self.cwd_var.set(path)

    def _configure_flags(self) -> None:
        path = self.path_var.get().strip()
        if not path:
            messagebox.showerror("Flags", "Set the script path first.", parent=self)
            return
        try:
            current = shlex.split(self.args_var.get())
        except ValueError:
            current = []
        new_args = FlagsDialog.edit(self, path, current)
        if new_args is not None:
            self.args_var.set(" ".join(shlex.quote(a) for a in new_args))

    def _resolve_env_choice(self) -> Optional[str]:
        label = self.env_combo.get()
        if label == DEFAULT_ENV_LABEL:
            return None
        if label.startswith("(custom) "):
            return self._manual_env
        return self.app._env_label_to_id.get(label)

    def _save(self) -> None:
        path = self.path_var.get().strip()
        if not path:
            messagebox.showerror("Edit", "A script path is required.", parent=self)
            return
        self.task.path = path
        self.task.name = self.name_var.get().strip() or Path(path).name
        try:
            self.task.args = shlex.split(self.args_var.get())
        except ValueError as exc:
            messagebox.showerror("Edit", f"Could not parse arguments:\n{exc}", parent=self)
            return
        self.task.cwd = self.cwd_var.get().strip() or None
        self.task.env = self._resolve_env_choice()

        env_vars: Dict[str, str] = {}
        for line in self.envvars_text.get("1.0", tk.END).splitlines():
            line = line.strip()
            if not line or "=" not in line:
                continue
            key, _, value = line.partition("=")
            env_vars[key.strip()] = value.strip()
        self.task.env_vars = env_vars

        self.task.depends_on = [
            self._dep_ids[i] for i in self.dep_list.curselection()
        ]
        self.task.enabled = self.enabled_var.get()

        self.app.refresh_tree()
        self.destroy()


# ----------------------------------------------------------------------
# Flags dialog
# ----------------------------------------------------------------------


class FlagsDialog(tk.Toplevel):
    """A form for setting a script's command-line flags.

    The script is parsed statically (never executed) for the arguments it
    declares via argparse. Each argument gets an appropriate widget, pre-filled
    from the current argument list. On *OK* it returns a freshly composed
    argument list; on *Cancel* it returns ``None``.
    """

    def __init__(self, master, script_path: str, current_args: List[str]) -> None:
        super().__init__(master)
        self.title(f"Flags — {Path(script_path).name}")
        self.transient(master)
        self.resizable(False, True)
        self.grab_set()
        self.result: Optional[List[str]] = None

        self._specs: List[ArgSpec] = []
        self._widgets: Dict[str, object] = {}

        outer = ttk.Frame(self, padding=10)
        outer.pack(fill=tk.BOTH, expand=True)

        try:
            self._specs = extract_arguments(script_path)
            error = None
        except ArgspecError as exc:
            error = str(exc)

        if error:
            ttk.Label(outer, text=f"Could not read flags:\n{error}",
                      foreground="#dc2626", justify=tk.LEFT).pack(anchor=tk.W)
        elif not self._specs:
            ttk.Label(
                outer,
                text="No argparse arguments were detected in this script.\n"
                     "You can still pass raw arguments below.",
                justify=tk.LEFT,
            ).pack(anchor=tk.W, pady=(0, 6))

        values, extras = values_from_args(self._specs, current_args)

        if self._specs:
            canvas = tk.Canvas(outer, highlightthickness=0, height=min(360, 60 + 46 * len(self._specs)))
            scroll = ttk.Scrollbar(outer, orient=tk.VERTICAL, command=canvas.yview)
            form = ttk.Frame(canvas)
            form.bind("<Configure>", lambda e: canvas.configure(scrollregion=canvas.bbox("all")))
            canvas.create_window((0, 0), window=form, anchor="nw")
            canvas.configure(yscrollcommand=scroll.set)
            canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
            scroll.pack(side=tk.RIGHT, fill=tk.Y)
            self._build_form(form, values)

        # Raw extra arguments (unknown flags, or anything the form can't cover).
        raw = ttk.Frame(outer)
        raw.pack(fill=tk.X, pady=(8, 0))
        ttk.Label(raw, text="Extra raw arguments:").pack(side=tk.LEFT)
        self._extra_var = tk.StringVar(value=" ".join(shlex.quote(a) for a in extras))
        ttk.Entry(raw, textvariable=self._extra_var, width=30).pack(side=tk.LEFT, fill=tk.X, expand=True, padx=4)

        # Live preview of the resulting command-line.
        self._preview_var = tk.StringVar()
        ttk.Label(outer, textvariable=self._preview_var, foreground="#6b7280",
                  wraplength=460, justify=tk.LEFT).pack(anchor=tk.W, pady=(8, 0))

        btns = ttk.Frame(outer)
        btns.pack(fill=tk.X, pady=(10, 0))
        ttk.Button(btns, text="Cancel", command=self._cancel).pack(side=tk.RIGHT, padx=4)
        ttk.Button(btns, text="OK", command=self._ok).pack(side=tk.RIGHT)

        self._update_preview()
        self.bind("<Return>", lambda e: self._ok())
        self.bind("<Escape>", lambda e: self._cancel())

    def _build_form(self, form: ttk.Frame, values: Dict[str, object]) -> None:
        for r, spec in enumerate(self._specs):
            label = spec.label + ("  *" if spec.required else "")
            ttk.Label(form, text=label).grid(row=r, column=0, sticky=tk.W, padx=4, pady=3)

            current = values.get(spec.dest)
            if spec.is_flag:
                var = tk.BooleanVar(value=bool(current))
                var.trace_add("write", lambda *_: self._update_preview())
                ttk.Checkbutton(form, variable=var).grid(row=r, column=1, sticky=tk.W, padx=4)
                self._widgets[spec.dest] = ("flag", var)
            elif spec.choices:
                var = tk.StringVar(value=str(current) if current not in (None, "") else "")
                var.trace_add("write", lambda *_: self._update_preview())
                choices = ([""] if not spec.required else []) + list(spec.choices)
                ttk.Combobox(form, textvariable=var, values=choices, state="readonly",
                             width=28).grid(row=r, column=1, sticky=tk.EW, padx=4)
                self._widgets[spec.dest] = ("value", var)
            else:
                var = tk.StringVar(value=str(current) if current not in (None,) else "")
                var.trace_add("write", lambda *_: self._update_preview())
                ttk.Entry(form, textvariable=var, width=30).grid(row=r, column=1, sticky=tk.EW, padx=4)
                self._widgets[spec.dest] = ("value", var)

            hint_bits = []
            if spec.type:
                hint_bits.append(spec.type)
            if spec.default not in (None, ""):
                hint_bits.append(f"default: {spec.default}")
            hint = spec.help or ""
            if hint_bits:
                hint = (hint + "  " if hint else "") + "(" + ", ".join(hint_bits) + ")"
            if hint:
                ttk.Label(form, text=hint, foreground="#6b7280", wraplength=240,
                          justify=tk.LEFT).grid(row=r, column=2, sticky=tk.W, padx=4)
        form.columnconfigure(1, weight=1)

    def _collect_values(self) -> Dict[str, object]:
        result: Dict[str, object] = {}
        for dest, (kind, var) in self._widgets.items():
            result[dest] = var.get()
        return result

    def _extras(self) -> List[str]:
        try:
            return shlex.split(self._extra_var.get())
        except ValueError:
            return []

    def _compose(self) -> List[str]:
        return args_from_values(self._specs, self._collect_values(), self._extras())

    def _update_preview(self, *_args) -> None:
        args = self._compose()
        shown = " ".join(shlex.quote(a) for a in args) if args else "(no arguments)"
        self._preview_var.set("Result:  " + shown)

    def _ok(self) -> None:
        self.result = self._compose()
        self.destroy()

    def _cancel(self) -> None:
        self.result = None
        self.destroy()

    @classmethod
    def edit(cls, master, script_path: str, current_args: List[str]) -> Optional[List[str]]:
        """Open the dialog modally and return the new args, or ``None``."""
        dialog = cls(master, script_path, current_args)
        master.wait_window(dialog)
        return dialog.result


def _open_in_file_manager(path: Path) -> None:
    try:
        if os.name == "nt":
            os.startfile(str(path))  # noqa: S606 - intentional, opens Explorer
        elif os.uname().sysname == "Darwin":  # pragma: no cover
            import subprocess

            subprocess.Popen(["open", str(path)])
        else:  # pragma: no cover
            import subprocess

            subprocess.Popen(["xdg-open", str(path)])
    except Exception:  # pragma: no cover
        pass


def main() -> None:
    root = _make_root()
    QpyApp(root)
    root.mainloop()


if __name__ == "__main__":  # pragma: no cover
    main()
