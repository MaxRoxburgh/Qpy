"""Tests for the Qpy execution engine.

These use real subprocesses (the interpreter running the tests) so that the
scheduler, streaming, logging and dependency logic are all exercised end to
end. They avoid any GUI or conda dependencies.
"""

from __future__ import annotations

import sys
import textwrap
from pathlib import Path

import pytest

from qpy.models import PARALLEL, SEQUENTIAL, RunConfig, ScriptTask, Status
from qpy.project import Project, load_project, save_project
from qpy.runner import DependencyError, RunController, validate_tasks


def _write(tmp_path: Path, name: str, body: str) -> str:
    path = tmp_path / name
    path.write_text(textwrap.dedent(body), encoding="utf-8")
    return str(path)


def _run(tasks, config, tmp_path) -> RunController:
    config.default_env = sys.executable  # use the test interpreter
    controller = RunController(tasks, config)
    controller.start()
    assert controller.wait(timeout=60), "run did not finish in time"
    return controller


def test_sequential_success_and_failure_isolation(tmp_path):
    ok1 = ScriptTask(path=_write(tmp_path, "ok1.py", "print('hello 1')"))
    boom = ScriptTask(path=_write(tmp_path, "boom.py", "import sys; sys.exit(2)"))
    ok2 = ScriptTask(path=_write(tmp_path, "ok2.py", "print('hello 2')"))

    cfg = RunConfig(mode=SEQUENTIAL, log_root=str(tmp_path / "logs"))
    _run([ok1, boom, ok2], cfg, tmp_path)

    # A failure in the middle must not stop the independent later script.
    assert ok1.status is Status.SUCCESS
    assert boom.status is Status.FAILED
    assert boom.return_code == 2
    assert ok2.status is Status.SUCCESS


def test_dependency_skips_dependents_on_failure(tmp_path):
    prep = ScriptTask(path=_write(tmp_path, "prep.py", "import sys; sys.exit(1)"), name="prep")
    dependent = ScriptTask(
        path=_write(tmp_path, "dep.py", "print('should not run')"), name="dependent"
    )
    dependent.depends_on = [prep.id]
    independent = ScriptTask(path=_write(tmp_path, "indep.py", "print('runs anyway')"))

    cfg = RunConfig(mode=SEQUENTIAL, log_root=str(tmp_path / "logs"))
    _run([prep, dependent, independent], cfg, tmp_path)

    assert prep.status is Status.FAILED
    assert dependent.status is Status.SKIPPED
    assert independent.status is Status.SUCCESS


def test_dependent_runs_when_dependency_succeeds(tmp_path):
    prep = ScriptTask(path=_write(tmp_path, "prep.py", "print('ok')"), name="prep")
    dependent = ScriptTask(path=_write(tmp_path, "dep.py", "print('go')"), name="dependent")
    dependent.depends_on = [prep.id]

    cfg = RunConfig(mode=PARALLEL, max_workers=4, log_root=str(tmp_path / "logs"))
    _run([dependent, prep], cfg, tmp_path)  # order shouldn't matter for deps

    assert prep.status is Status.SUCCESS
    assert dependent.status is Status.SUCCESS
    # The dependent must not start before the dependency finished.
    assert dependent.started_at >= prep.ended_at


def test_per_script_logs_written(tmp_path):
    task = ScriptTask(
        path=_write(
            tmp_path,
            "noisy.py",
            """
            import sys
            print('to stdout')
            print('to stderr', file=sys.stderr)
            """,
        )
    )
    cfg = RunConfig(mode=SEQUENTIAL, log_root=str(tmp_path / "logs"))
    controller = _run([task], cfg, tmp_path)

    log_dir = Path(task.log_dir)
    assert (log_dir / "stdout.log").read_text(encoding="utf-8").strip() == "to stdout"
    assert (log_dir / "stderr.log").read_text(encoding="utf-8").strip() == "to stderr"
    merged = (log_dir / "output.log").read_text(encoding="utf-8")
    assert "to stdout" in merged and "to stderr" in merged
    assert (log_dir / "meta.json").exists()
    assert (Path(controller.run_dir) / "summary.json").exists()


def test_env_vars_passed_to_script(tmp_path):
    task = ScriptTask(
        path=_write(tmp_path, "envcheck.py", "import os; print(os.environ['QPY_TEST_FLAG'])"),
        env_vars={"QPY_TEST_FLAG": "banana"},
    )
    cfg = RunConfig(mode=SEQUENTIAL, log_root=str(tmp_path / "logs"))
    _run([task], cfg, tmp_path)

    assert task.status is Status.SUCCESS
    out = (Path(task.log_dir) / "stdout.log").read_text(encoding="utf-8").strip()
    assert out == "banana"


def test_disabled_task_is_skipped(tmp_path):
    disabled = ScriptTask(path=_write(tmp_path, "x.py", "print('x')"), enabled=False)
    active = ScriptTask(path=_write(tmp_path, "y.py", "print('y')"))
    cfg = RunConfig(log_root=str(tmp_path / "logs"))
    _run([disabled, active], cfg, tmp_path)

    assert disabled.status is Status.SKIPPED
    assert active.status is Status.SUCCESS


def test_base_dir_sets_working_directory(tmp_path):
    base = tmp_path / "workarea"
    base.mkdir()
    # The script writes a file using a *relative* path; it should land in base.
    script = ScriptTask(
        path=_write(
            tmp_path,
            "writer.py",
            """
            import os
            print('cwd', os.getcwd())
            open('created_here.txt', 'w').close()
            """,
        )
    )
    cfg = RunConfig(base_dir=str(base), log_root=str(tmp_path / "logs"))
    _run([script], cfg, tmp_path)

    assert script.status is Status.SUCCESS
    assert (base / "created_here.txt").exists()


def test_per_task_cwd_overrides_base_dir(tmp_path):
    base = tmp_path / "base"
    override = tmp_path / "override"
    base.mkdir()
    override.mkdir()
    script = ScriptTask(
        path=_write(tmp_path, "w.py", "open('here.txt', 'w').close()"),
        cwd=str(override),
    )
    cfg = RunConfig(base_dir=str(base), log_root=str(tmp_path / "logs"))
    _run([script], cfg, tmp_path)

    assert (override / "here.txt").exists()
    assert not (base / "here.txt").exists()


def test_base_dir_added_to_pythonpath(tmp_path):
    base = tmp_path / "libarea"
    base.mkdir()
    (base / "mymod.py").write_text("VALUE = 'imported-ok'\n", encoding="utf-8")
    # Script lives elsewhere but imports a module that only exists in base.
    script = ScriptTask(
        path=_write(tmp_path, "importer.py", "import mymod; print(mymod.VALUE)")
    )
    cfg = RunConfig(base_dir=str(base), add_cwd_to_pythonpath=True, log_root=str(tmp_path / "logs"))
    _run([script], cfg, tmp_path)

    assert script.status is Status.SUCCESS
    out = (Path(script.log_dir) / "stdout.log").read_text(encoding="utf-8").strip()
    assert out == "imported-ok"


def test_cycle_detection():
    a = ScriptTask(path="a.py", name="a")
    b = ScriptTask(path="b.py", name="b")
    a.depends_on = [b.id]
    b.depends_on = [a.id]
    with pytest.raises(DependencyError):
        validate_tasks([a, b])


def test_unknown_dependency_detected():
    a = ScriptTask(path="a.py")
    a.depends_on = ["does-not-exist"]
    with pytest.raises(DependencyError):
        validate_tasks([a])


def test_project_round_trip(tmp_path):
    a = ScriptTask(path="a.py", name="a", args=["--x", "1"], env="research")
    b = ScriptTask(path="b.py", name="b")
    b.depends_on = [a.id]
    project = Project(tasks=[a, b], config=RunConfig(mode=PARALLEL, max_workers=3))

    dest = tmp_path / "proj.qpy.json"
    save_project(project, dest)
    loaded = load_project(dest)

    assert [t.name for t in loaded.tasks] == ["a", "b"]
    assert loaded.tasks[0].args == ["--x", "1"]
    assert loaded.tasks[0].env == "research"
    assert loaded.tasks[1].depends_on == [a.id]
    assert loaded.config.mode == PARALLEL
    assert loaded.config.max_workers == 3
