"""Qpy - a queue runner for Python experiment scripts.

Load a set of Python scripts, arrange them, wire up optional dependencies,
then run them one after another (or in parallel) while collecting each
script's output into its own log file. Independent scripts keep running even
if an earlier one fails; only the *dependents* of a failed script are skipped.

Public API::

    from qpy import ScriptTask, RunConfig, RunController, discover_environments
"""

from qpy.models import RunConfig, ScriptTask, Status
from qpy.environments import PythonEnv, discover_environments
from qpy.runner import Event, RunController
from qpy.project import Project, load_project, save_project

__version__ = "0.1.0"

__all__ = [
    "ScriptTask",
    "RunConfig",
    "Status",
    "PythonEnv",
    "discover_environments",
    "Event",
    "RunController",
    "Project",
    "load_project",
    "save_project",
    "__version__",
]
