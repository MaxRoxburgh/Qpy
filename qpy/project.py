"""Save and load Qpy projects (a set of scripts plus run configuration)."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import List

from qpy.models import RunConfig, ScriptTask

PROJECT_VERSION = 1


@dataclass
class Project:
    """A reusable collection of tasks and their run configuration."""

    tasks: List[ScriptTask] = field(default_factory=list)
    config: RunConfig = field(default_factory=RunConfig)

    def to_dict(self) -> dict:
        return {
            "qpy_project_version": PROJECT_VERSION,
            "config": self.config.to_dict(),
            "tasks": [t.to_dict() for t in self.tasks],
        }

    @classmethod
    def from_dict(cls, data: dict) -> "Project":
        return cls(
            tasks=[ScriptTask.from_dict(t) for t in data.get("tasks", [])],
            config=RunConfig.from_dict(data.get("config", {})),
        )


def save_project(project: Project, path: str | Path) -> None:
    path = Path(path)
    path.write_text(json.dumps(project.to_dict(), indent=2), encoding="utf-8")


def load_project(path: str | Path) -> Project:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    return Project.from_dict(data)
