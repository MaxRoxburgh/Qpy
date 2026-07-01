"""Data models for Qpy: script tasks, run configuration, and status."""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, List, Optional


class Status(str, Enum):
    """Lifecycle state of a single script task."""

    PENDING = "pending"
    RUNNING = "running"
    SUCCESS = "success"
    FAILED = "failed"
    SKIPPED = "skipped"
    CANCELLED = "cancelled"

    @property
    def is_terminal(self) -> bool:
        return self in (
            Status.SUCCESS,
            Status.FAILED,
            Status.SKIPPED,
            Status.CANCELLED,
        )

    @property
    def is_success(self) -> bool:
        return self is Status.SUCCESS


# Execution modes.
SEQUENTIAL = "sequential"
PARALLEL = "parallel"


def _new_id() -> str:
    return uuid.uuid4().hex[:8]


@dataclass
class ScriptTask:
    """A single Python script queued for execution.

    Persistent configuration is captured by :meth:`to_dict`. Runtime fields
    (``status``, ``return_code``, timing, ``log_dir``) are reset on each run
    and are *not* part of the saved project.
    """

    path: str
    name: str = ""
    args: List[str] = field(default_factory=list)
    # ``env`` identifies the interpreter to use: either a conda env name, or a
    # full path to a python executable. ``None`` means "use the run default".
    env: Optional[str] = None
    cwd: Optional[str] = None
    env_vars: Dict[str, str] = field(default_factory=dict)
    depends_on: List[str] = field(default_factory=list)
    enabled: bool = True
    id: str = field(default_factory=_new_id)

    # --- runtime state (not persisted) ---------------------------------
    status: Status = field(default=Status.PENDING, compare=False)
    return_code: Optional[int] = field(default=None, compare=False)
    started_at: Optional[float] = field(default=None, compare=False)
    ended_at: Optional[float] = field(default=None, compare=False)
    log_dir: Optional[str] = field(default=None, compare=False)
    error: Optional[str] = field(default=None, compare=False)

    def __post_init__(self) -> None:
        if not self.name:
            # Default the display name to the script's file name.
            from os.path import basename

            self.name = basename(self.path) or self.path

    @property
    def duration(self) -> Optional[float]:
        if self.started_at is None or self.ended_at is None:
            return None
        return self.ended_at - self.started_at

    def reset(self) -> None:
        """Clear runtime state ahead of a new run."""
        self.status = Status.PENDING
        self.return_code = None
        self.started_at = None
        self.ended_at = None
        self.log_dir = None
        self.error = None

    # --- serialisation -------------------------------------------------
    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "path": self.path,
            "name": self.name,
            "args": list(self.args),
            "env": self.env,
            "cwd": self.cwd,
            "env_vars": dict(self.env_vars),
            "depends_on": list(self.depends_on),
            "enabled": self.enabled,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "ScriptTask":
        return cls(
            path=data["path"],
            name=data.get("name", ""),
            args=list(data.get("args", [])),
            env=data.get("env"),
            cwd=data.get("cwd"),
            env_vars=dict(data.get("env_vars", {})),
            depends_on=list(data.get("depends_on", [])),
            enabled=data.get("enabled", True),
            id=data.get("id") or _new_id(),
        )


@dataclass
class RunConfig:
    """Settings that apply to a whole run."""

    mode: str = SEQUENTIAL
    max_workers: int = 4
    # Default interpreter for tasks that don't override ``env`` (conda env
    # name or path to a python executable). ``None`` -> the interpreter that
    # is running Qpy.
    default_env: Optional[str] = None
    # If True, stop launching new tasks once any task fails. By default Qpy
    # keeps going so independent experiments still complete.
    stop_on_failure: bool = False
    log_root: str = "logs"
    unbuffered: bool = True
    env_vars: Dict[str, str] = field(default_factory=dict)
    # Default working directory ("base path") for tasks that don't set their
    # own ``cwd``. Scripts run from here, so relative file/folder/database
    # paths resolve against it. ``None`` -> each script's own folder.
    base_dir: Optional[str] = None
    # Prepend each task's working directory to PYTHONPATH so ``import`` finds
    # modules relative to the base path.
    add_cwd_to_pythonpath: bool = True

    @property
    def effective_workers(self) -> int:
        if self.mode == SEQUENTIAL:
            return 1
        return max(1, int(self.max_workers))

    def to_dict(self) -> Dict[str, Any]:
        return {
            "mode": self.mode,
            "max_workers": self.max_workers,
            "default_env": self.default_env,
            "stop_on_failure": self.stop_on_failure,
            "log_root": self.log_root,
            "unbuffered": self.unbuffered,
            "env_vars": dict(self.env_vars),
            "base_dir": self.base_dir,
            "add_cwd_to_pythonpath": self.add_cwd_to_pythonpath,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "RunConfig":
        return cls(
            mode=data.get("mode", SEQUENTIAL),
            max_workers=int(data.get("max_workers", 4)),
            default_env=data.get("default_env"),
            stop_on_failure=data.get("stop_on_failure", False),
            log_root=data.get("log_root", "logs"),
            unbuffered=data.get("unbuffered", True),
            env_vars=dict(data.get("env_vars", {})),
            base_dir=data.get("base_dir"),
            add_cwd_to_pythonpath=data.get("add_cwd_to_pythonpath", True),
        )
