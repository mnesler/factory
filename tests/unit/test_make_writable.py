"""A venv with read-only files must not stop the next Verify from rebuilding it."""

import stat
import subprocess
import sys

import pytest

from factory.engine.gate import make_writable


def test_a_read_only_venv_can_be_created_over_again(tmp_path):
    venv = tmp_path / ".venv"
    (venv / "bin").mkdir(parents=True)
    script = venv / "bin" / "activate.csh"
    script.write_text("x")
    script.chmod(0o444)
    make_writable(venv)
    assert script.stat().st_mode & stat.S_IWUSR
    script.write_text("y")  # what `python3 -m venv .venv` does again


def test_a_missing_venv_is_fine(tmp_path):
    make_writable(tmp_path / ".venv")


def test_symlinks_are_left_alone(tmp_path):
    venv = tmp_path / ".venv"
    venv.mkdir()
    try:
        (venv / "python").symlink_to(sys.executable)
    except OSError:
        pytest.skip("symlinks need privileges here")
    if sys.platform == "win32":
        pytest.skip("a symlinked interpreter cannot find its pyvenv.cfg on Windows")
    make_writable(venv)
    assert subprocess.run([str(venv / "python"), "-c", "pass"]).returncode == 0


def test_checks_see_the_project_venv_but_the_build_that_makes_it_does_not():
    from types import SimpleNamespace

    from factory.engine.gate import with_venv

    assert with_venv(SimpleNamespace(kind="build", run="python3 -m venv .venv")) == "python3 -m venv .venv"
    assert with_venv(SimpleNamespace(kind="lint", run="ruff check .")).endswith("; ruff check .")


def test_the_prefixed_command_finds_a_tool_in_the_venv(tmp_path):
    from types import SimpleNamespace

    from factory.engine.gate import with_venv

    tool = tmp_path / ".venv" / "bin" / "mytool"
    tool.parent.mkdir(parents=True)
    tool.write_text("#!/bin/sh\necho found\n")
    tool.chmod(0o755)
    out = subprocess.run(["sh", "-c", with_venv(SimpleNamespace(kind="lint", run="mytool"))], cwd=tmp_path,
                         capture_output=True, text=True, env={"PATH": "/usr/bin:/bin"})
    assert out.stdout.strip() == "found"
