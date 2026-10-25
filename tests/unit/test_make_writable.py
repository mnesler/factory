"""A venv with read-only files must not stop the next Verify from rebuilding it."""

import stat
import subprocess
import sys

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
    (venv / "python").symlink_to(sys.executable)
    make_writable(venv)
    assert subprocess.run([str(venv / "python"), "-c", "pass"]).returncode == 0
