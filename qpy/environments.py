"""Discovery and resolution of Python / conda environments.

Qpy lets each script pick which interpreter it runs under. This module finds
the interpreters available on the machine (conda environments plus the one
currently running Qpy) and builds a subprocess environment that mimics
``conda activate`` so that packages resolve correctly.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional

_IS_WINDOWS = os.name == "nt"


@dataclass
class PythonEnv:
    """A selectable Python interpreter."""

    name: str
    path: str  # absolute path to the python executable
    kind: str = "conda"  # conda | current | manual
    version: Optional[str] = None

    @property
    def label(self) -> str:
        version = f"  ({self.version})" if self.version else ""
        return f"{self.name}{version}"

    @property
    def prefix(self) -> Path:
        """The environment prefix (root) this interpreter belongs to."""
        exe = Path(self.path)
        if _IS_WINDOWS:
            # <prefix>\python.exe
            return exe.parent
        # <prefix>/bin/python
        return exe.parent.parent


def python_executable_for_prefix(prefix: Path) -> Optional[Path]:
    """Return the python executable inside a conda/venv prefix, if present."""
    candidates = (
        [prefix / "python.exe"] if _IS_WINDOWS else [prefix / "bin" / "python3", prefix / "bin" / "python"]
    )
    for candidate in candidates:
        if candidate.exists():
            return candidate
    return None


def _find_conda_executable() -> Optional[str]:
    """Locate a usable ``conda`` executable."""
    env_exe = os.environ.get("CONDA_EXE")
    if env_exe and Path(env_exe).exists():
        return env_exe

    found = shutil.which("conda")
    if found:
        return found

    # Derive from the running interpreter's base prefix.
    base = Path(sys.base_prefix)
    guesses = (
        [base / "Scripts" / "conda.exe", base / "condabin" / "conda.bat"]
        if _IS_WINDOWS
        else [base / "bin" / "conda", base / "condabin" / "conda"]
    )
    # If we're inside an env, the base install is two levels up from envs/<name>.
    if base.parent.name == "envs":
        root = base.parent.parent
        guesses += (
            [root / "Scripts" / "conda.exe"] if _IS_WINDOWS else [root / "bin" / "conda"]
        )
    for guess in guesses:
        if guess.exists():
            return str(guess)
    return None


def _conda_env_prefixes() -> List[Path]:
    """Return prefixes of every discoverable conda environment."""
    prefixes: List[Path] = []
    seen: set[str] = set()

    def add(prefix: Path) -> None:
        key = str(prefix).lower()
        if key not in seen:
            seen.add(key)
            prefixes.append(prefix)

    conda = _find_conda_executable()
    if conda:
        try:
            out = subprocess.run(
                [conda, "env", "list", "--json"],
                capture_output=True,
                text=True,
                timeout=20,
            )
            if out.returncode == 0:
                for entry in json.loads(out.stdout).get("envs", []):
                    add(Path(entry))
        except (subprocess.SubprocessError, json.JSONDecodeError, OSError):
            pass

    # Fallback / supplement: the plain-text environment registry.
    registry = Path.home() / ".conda" / "environments.txt"
    if registry.exists():
        try:
            for line in registry.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if line:
                    add(Path(line))
        except OSError:
            pass

    return prefixes


def get_python_version(python_path: str, timeout: float = 8.0) -> Optional[str]:
    """Return e.g. ``"Python 3.11.13"`` for an interpreter, or ``None``."""
    try:
        out = subprocess.run(
            [python_path, "--version"],
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except (subprocess.SubprocessError, OSError):
        return None
    version = (out.stdout or out.stderr).strip()
    return version or None


def current_environment() -> PythonEnv:
    """The interpreter currently running Qpy."""
    name = os.environ.get("CONDA_DEFAULT_ENV") or Path(sys.prefix).name or "current"
    return PythonEnv(
        name=f"{name} (running Qpy)",
        path=sys.executable,
        kind="current",
        version=f"Python {sys.version.split()[0]}",
    )


def discover_environments(with_versions: bool = False) -> List[PythonEnv]:
    """Discover selectable interpreters.

    The interpreter running Qpy is always listed first. Conda environments
    follow, sorted by name. Duplicates (by resolved executable path) are
    removed.

    Parameters
    ----------
    with_versions:
        When True, probe each interpreter for its version string. This spawns
        one subprocess per environment, so it is off by default.
    """
    current = current_environment()
    environments: List[PythonEnv] = [current]
    seen = {os.path.normcase(os.path.realpath(current.path))}

    conda_envs: List[PythonEnv] = []
    for prefix in _conda_env_prefixes():
        exe = python_executable_for_prefix(prefix)
        if exe is None:
            continue
        key = os.path.normcase(os.path.realpath(str(exe)))
        if key in seen:
            continue
        seen.add(key)
        conda_envs.append(PythonEnv(name=prefix.name, path=str(exe), kind="conda"))

    conda_envs.sort(key=lambda e: e.name.lower())
    environments.extend(conda_envs)

    if with_versions:
        for env in environments:
            if env.version is None:
                env.version = get_python_version(env.path)

    return environments


def resolve_interpreter(
    identifier: Optional[str], environments: Optional[List[PythonEnv]] = None
) -> str:
    """Resolve an env identifier to a python executable path.

    ``identifier`` may be a conda environment *name*, a path to a python
    executable, or ``None`` (meaning: use the interpreter running Qpy).
    """
    if not identifier:
        return sys.executable

    # A direct path to an executable.
    candidate = Path(identifier)
    if candidate.exists() and candidate.is_file():
        return str(candidate)

    # A path to an environment prefix.
    if candidate.is_dir():
        exe = python_executable_for_prefix(candidate)
        if exe:
            return str(exe)

    # A conda environment name.
    if environments is None:
        environments = discover_environments()
    for env in environments:
        # match against the bare name (strip the "(running Qpy)" suffix)
        bare = env.name.split(" (")[0]
        if identifier in (env.name, bare):
            return env.path

    # Give up gracefully: hand the identifier straight to the OS and let the
    # subprocess call raise a clear error if it is not launchable.
    return identifier


def build_subprocess_env(
    python_path: str,
    extra_vars: Optional[Dict[str, str]] = None,
    unbuffered: bool = True,
    pythonpath_prepend: Optional[List[str]] = None,
) -> Dict[str, str]:
    """Build an environment dict that approximates ``conda activate``.

    We prepend the environment's key directories to ``PATH`` and set
    ``CONDA_PREFIX`` so that native libraries and console scripts inside the
    chosen environment are found, without requiring a full shell activation.

    ``pythonpath_prepend`` entries are added to the front of ``PYTHONPATH`` so
    that ``import`` statements resolve modules relative to a chosen base path.
    """
    env = os.environ.copy()
    exe = Path(python_path)

    if _IS_WINDOWS:
        prefix = exe.parent
        path_dirs = [
            prefix,
            prefix / "Library" / "mingw-w64" / "bin",
            prefix / "Library" / "usr" / "bin",
            prefix / "Library" / "bin",
            prefix / "Scripts",
            prefix / "bin",
        ]
    else:
        prefix = exe.parent.parent
        path_dirs = [exe.parent]  # <prefix>/bin

    if prefix.exists():
        env["CONDA_PREFIX"] = str(prefix)
        existing = env.get("PATH", "")
        env["PATH"] = os.pathsep.join([str(d) for d in path_dirs if d.exists()] + [existing])

    if unbuffered:
        env["PYTHONUNBUFFERED"] = "1"

    if pythonpath_prepend:
        existing = env.get("PYTHONPATH", "")
        parts = [p for p in pythonpath_prepend if p]
        if existing:
            parts.append(existing)
        env["PYTHONPATH"] = os.pathsep.join(parts)

    if extra_vars:
        env.update({str(k): str(v) for k, v in extra_vars.items()})

    return env
