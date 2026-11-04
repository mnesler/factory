"""The run's changes as git history for the UI: snapshot log, changed files, delivery events."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi import HTTPException

from factory.daemon.routes import _sha
from factory.engine import service
from factory.testing import make_python_repo
from tests.engine.harness import Engine
from tests.engine.scripts import Script


@pytest.mark.asyncio
async def test_git_view_lists_snapshot_commits_and_changed_files(tmp_home, tmp_path, monkeypatch):
    monkeypatch.setenv("WSL_DISTRO_NAME", "Ubuntu")
    repo = make_python_repo(tmp_path / "repo")
    async with Engine(tmp_home, Script()) as e:
        rid = await e.start(repo=str(repo), run_id="gitview")
        assert (await e.wait(rid))["status"] == "succeeded"
        view = await service.git_view(rid)
        run = e.run(rid)
        assert view["base"] == run["base_sha"] and view["head"] == run["head_sha"] and view["lock"] == run["lock_sha"]
        assert Path(view["work_dir"]).parts[-2:] == ("gitview", "work") and view["repo_path"] == str(repo)
        assert view["editor_url"] == "vscode://vscode-remote/wsl+Ubuntu{path}:{line}"
        nodes = {c["subject"].split(":")[0] for c in view["commits"]}
        assert {"AuthorAcceptance", "Implement"} <= nodes
        assert view["commits"][0]["sha"] == view["head"] and not view["truncated"]
        assert "calc.py" in [f["path"] for f in view["files"]]
        assert all(f["status"] in ("A", "M", "D") for f in view["files"])

        assert (await service.git_view(rid, limit=1))["truncated"]
        await service.apply(rid, patch=str(tmp_path / "x.patch"))
        applied = e.events(rid, "applied")
        assert len(applied) == 1 and applied[0]["payload"]["bytes"] > 0
        assert [r["applied"] for r in await service.list_runs() if r["id"] == rid] == [True]


@pytest.mark.asyncio
async def test_git_view_before_a_workspace_exists(tmp_home):
    async with Engine(tmp_home, Script()):
        with pytest.raises(service.ServiceError):
            await service.git_view("nope")


def test_client_revisions_must_be_hex():
    assert _sha("abc1234") == "abc1234"
    for bad in ("--output=/tmp/x", "HEAD", "abc..def", ""):
        with pytest.raises(HTTPException):
            _sha(bad)

