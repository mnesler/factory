"""Opt-in smoke test with a real model through OpenRouter (spec Section 23.11).

Runs only with FACTORY_TEST_REAL_MODEL=1 and OPENROUTER_API_KEY. It spends OpenRouter credit.
Uses a small Python goal with the `none` sandbox unless FACTORY_TEST_SANDBOX=container.
"""

from __future__ import annotations

import os
import subprocess
import sys

import pytest

from factory.testing import make_python_repo
from tests.daemon_harness import Daemon, write_config

pytestmark = [pytest.mark.realmodel, pytest.mark.skipif(
    os.environ.get("FACTORY_TEST_REAL_MODEL") != "1" or not os.environ.get("OPENROUTER_API_KEY"),
    reason="set FACTORY_TEST_REAL_MODEL=1 and OPENROUTER_API_KEY to run the real-model smoke test")]


@pytest.mark.timeout(2000)
def test_standalone_goal_with_a_real_model(tmp_path):
    repo = make_python_repo(tmp_path / "repo")
    home = tmp_path / "home"
    port = write_config(home)
    cfg = (home / "config.toml").read_text().replace('backend = "scripted"\nscript = "factory.testing:happy_path"',
                                                    'backend = "openrouter"')
    (home / "config.toml").write_text(cfg)
    d = Daemon(home, port).start()
    try:
        sandbox = os.environ.get("FACTORY_TEST_SANDBOX", "none")
        rid = d.call("POST", "/api/runs", json={
            "goal": "Create a Python module wordcount.py with count_words(text) returning a dict of word -> count "
                    "(case-insensitive, punctuation stripped). Use pytest.", "repo": str(repo),
            "sandbox": sandbox})["run_id"]
        # A human pause would wait forever here, so treat it as a failure and show why.
        run = d.wait_for(lambda: (r := d.run(rid)) and (r["status"] in ("succeeded", "failed", "stopped")
                                                       or (r.get("pause") or {}).get("kind") == "human") and r,
                         1800, f"{rid} to finish or pause")
        assert run["status"] == "succeeded", run
        patch = tmp_path / "out.patch"
        d.call("POST", f"/api/runs/{rid}/apply", json={"patch": str(patch)})
        subprocess.run(["git", "apply", str(patch)], cwd=repo, check=True)
        assert subprocess.run([sys.executable, "-m", "pytest", "-q"], cwd=repo).returncode == 0
    finally:
        d.stop()
