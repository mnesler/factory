"""Phase 7: release (spec Section 23.7). Deploy pipelines are Drone's; these tests drive their scripts and
Factory's release records against local git repos and the fake forge."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from factory.engine import reconciler
from factory.engine.templates import deploy_repo_files
from tests.engine.forge_harness import ISSUE_BODY, REPO, forge_engine
from tests.engine.test_phase5 import forge_script, wait_run


def sh(cmd: str, cwd: Path, env: dict[str, str] | None = None) -> str:
    full = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    full.update({"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
                 "GIT_COMMITTER_EMAIL": "t@t", **(env or {})})
    return subprocess.run(["sh", "-c", cmd], cwd=cwd, env=full, check=True, capture_output=True, text=True).stdout


def deploy_repo(tmp_path: Path) -> tuple[Path, Path]:
    remote = tmp_path / "api-deploy.git"
    sh(f"git init -q --bare -b main {remote.as_posix()}", tmp_path)
    work = tmp_path / "work"
    sh(f"git clone -q {remote.as_posix()} {work.as_posix()}", tmp_path)
    for name, content in deploy_repo_files("api").items():
        (work / name).parent.mkdir(parents=True, exist_ok=True)
        (work / name).write_text(content)
    (work / "image.digest").write_text("registry.localhost/api:aaaaaaa@sha256:" + "1" * 64 + "\n")
    sh("git add -A && git commit -qm scaffold && git push -q origin main", work)
    for env in ("staging", "prod"):
        sh(f"git checkout -q -b {env} main", work)
        (work / f"env/{env}.yaml").write_text((work / f"env/{env}.yaml").read_text() + f"replicas: {3 if env == 'prod' else 2}\n")
        sh(f"git commit -qam 'env config for {env}' && git push -q origin {env}", work)
    sh("git checkout -q main", work)
    return remote, work


def test_promotion_diff_is_exactly_the_digest_line_and_env_survives(tmp_path):
    _remote, work = deploy_repo(tmp_path)
    staging_env = sh("git show origin/staging:env/staging.yaml", work)
    for n, sha in enumerate(["b" * 7, "c" * 7, "d" * 7], start=2):
        sh("git checkout -q main", work)
        (work / "image.digest").write_text(f"registry.localhost/api:{sha}@sha256:{str(n) * 64}\n")
        sh(f"git commit -qam 'Deploy {sha} to dev' && git push -q origin main", work)
        sh("sh scripts/promote.sh main staging", work)
        branch = f"promote/staging/{sha}"
        stat = sh(f"git diff --numstat origin/staging {branch}", work).strip().splitlines()
        assert stat == ["1\t1\timage.digest"]
        sh(f"git push -q origin {branch}:staging", work)  # the promotion PR is merged
        sh("git fetch -q origin", work)
        assert sh("git show origin/staging:env/staging.yaml", work) == staging_env
        assert sh("git show origin/staging:image.digest", work).strip().endswith(str(n) * 64)
    assert "replicas" not in sh("git show origin/main:env/dev.yaml", work)


def test_revert_on_an_environment_branch_redeploys_the_previous_digest(tmp_path):
    _remote, work = deploy_repo(tmp_path)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log = tmp_path / "deploys.log"
    script = f'#!/bin/sh\necho "$IMAGE $GIT_SHA" >> {log.as_posix()}\n'
    (bin_dir / "docker").write_bytes(script.encode())  # LF only, for sh
    (bin_dir / "docker").chmod(0o755)
    env = {"PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}"}
    first = sh("cat image.digest", work).strip()
    sh("sh scripts/deploy.sh dev", work, env)
    (work / "image.digest").write_text("registry.localhost/api:bbbbbbb@sha256:" + "2" * 64 + "\n")
    sh("git commit -qam 'Deploy bbbbbbb to dev'", work)
    sh("sh scripts/deploy.sh dev", work, env)
    sh("git revert --no-edit HEAD", work)  # rollback: revert the last image.digest commit
    sh("sh scripts/deploy.sh dev", work, env)
    deploys = log.read_text().splitlines()
    assert deploys[0] == f"{first} aaaaaaa" and deploys[1].endswith(" bbbbbbb") and deploys[2] == deploys[0]


@pytest.mark.asyncio
async def test_deployments_map_revisions_to_sha_pr_run_and_issue(tmp_home):
    async with forge_engine(tmp_home, forge_script()) as e:
        issue = e.forge.add_issue(REPO, "Add", ISSUE_BODY, ["factory/ready"])
        rid = await wait_run(e, issue.number)
        assert (await e.wait(rid, timeout=120))["status"] == "succeeded"
        fr = e.c.storage.forge_runs.get(rid)
        merged = fr["merged_sha"]
        assert merged == e.forge.branch_sha(REPO, "main")
        image = f"registry.localhost/api:{merged}@sha256:{'9' * 64}"
        e.forge.create_repo("acme/api-deploy", {"image.digest": image + "\n", "env/dev.yaml": "target: docker\n"})
        subprocess.run(["git", "--git-dir", str(e.forge.git_dir("acme/api-deploy")), "branch", "staging", "main"],
                       check=True)
        for branch in ("main", "staging"):
            e.forge.set_status("acme/api-deploy", e.forge.branch_sha("acme/api-deploy", branch), "deploy", "success")
        await reconciler.trigger(REPO, "deploys")
        await e.wait_for(lambda: len(e.c.storage.deployments.list(app=REPO)) == 2, 20)
        rows = {d["environment"]: d for d in e.c.storage.deployments.list(app=REPO)}
        for env in ("dev", "staging"):
            d = rows[env]
            assert (d["git_sha"], d["pr_number"], d["run_id"], d["issue_number"], d["status"]) == (
                merged, fr["pr_number"], rid, issue.number, "healthy")
        await reconciler.trigger(REPO, "deploys-again")
        await e.wait_for(lambda: True, 1)
        assert len(e.c.storage.deployments.list(app=REPO)) == 2  # idempotent
