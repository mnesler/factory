"""Import contracts: only bootstrap imports adapters; domain and engine import no drivers (spec Section 3.4)."""

import shutil
import subprocess
import sys
from pathlib import Path


def test_import_linter_contracts_hold():
    root = Path(__file__).resolve().parents[1]
    exe = shutil.which("lint-imports") or str(Path(sys.executable).parent / "lint-imports")
    proc = subprocess.run([exe], cwd=root, capture_output=True, text=True)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "2 kept, 0 broken" in proc.stdout
