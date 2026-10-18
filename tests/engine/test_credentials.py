"""Credentials against the fake forge and fake CI: status, write-only entry, audit and the pipeline sync."""

from __future__ import annotations

import hashlib

import pytest
import yaml

from factory.container import container
from factory.engine import credentials
from factory.engine.credentials import CredentialError
from factory.engine.templates import deploy_repo_files
from tests.engine.forge_harness import REPO, forge_engine
from tests.engine.test_phase5 import forge_script

DEPLOY = f"{REPO}-deploy"
MANIFEST = '[CLERK_SECRET_KEY]\ndescription = "Clerk"\n\n[MAPS_KEY]\nenvs = ["prod"]\noptional = true\n'


def setup(e) -> None:
    e.forge.create_repo(DEPLOY, deploy_repo_files("api"))
    e.forge.commit_to_branch(REPO, "main", {".factory/secrets.toml": MANIFEST})


async def test_values_go_to_drone_only_and_status_reports_them(tmp_home):
    async with forge_engine(tmp_home, forge_script()) as e:
        setup(e)
        st = credentials.status(REPO)
        assert [r["name"] for r in st["env"]] == ["CLERK_SECRET_KEY", "MAPS_KEY"]
        assert st["env"][1]["values"]["dev"] is None and not st["env"][0]["values"]["dev"]["set"]
        assert st["pipeline_synced"] is False

        value = "sk_test_0123456789abcdef"
        res = credentials.set_value(REPO, "CLERK_SECRET_KEY", value + "\n", env="staging", by="max")
        assert res == {"repo": DEPLOY, "secret": "env__staging__CLERK_SECRET_KEY", "fingerprint": "…cdef"}
        stored = e.ci.secret_digest(DEPLOY, "env__staging__CLERK_SECRET_KEY")
        assert stored == {"sha256": hashlib.sha256(value.encode()).hexdigest(), "pull_request": False}

        row = credentials.status(REPO)["env"][0]["values"]["staging"]
        assert row["set"] and row["set_by"] == "max" and row["fingerprint"] == "…cdef"
        events = container().storage.events.list(None, 0, 1000, ["credential_set"])
        assert value not in str(events) and value not in str(credentials.status(REPO))

        with pytest.raises(CredentialError):
            credentials.set_value(REPO, "MAPS_KEY", "x", env="dev")  # not declared for dev
        with pytest.raises(CredentialError):
            credentials.set_value(REPO, "UNDECLARED", "x", env="dev")
        with pytest.raises(CredentialError):
            credentials.set_value(REPO, "registry_password", "x", repo="deploy")

        credentials.set_value(REPO, "sonar_token", "tok", repo="app")
        assert e.ci.secret_digest(REPO, "sonar_token")["pull_request"] is True
        credentials.set_value(REPO, "registry_password", "pw", repo="app")
        assert e.ci.secret_digest(REPO, "registry_password")["pull_request"] is False

        credentials.delete_value(REPO, "CLERK_SECRET_KEY", env="staging")
        assert not credentials.status(REPO)["env"][0]["values"]["staging"]["set"]


async def test_removed_declarations_show_as_orphans(tmp_home):
    async with forge_engine(tmp_home, forge_script()) as e:
        setup(e)
        credentials.set_value(REPO, "MAPS_KEY", "v", env="prod")
        e.forge.commit_to_branch(REPO, "main", {".factory/secrets.toml": '[CLERK_SECRET_KEY]\n'})
        assert credentials.status(REPO)["orphans"] == ["env__prod__MAPS_KEY"]
        credentials.delete_value(REPO, "env__prod__MAPS_KEY")
        assert credentials.status(REPO)["orphans"] == []


async def test_sync_opens_a_deploy_repo_pr_and_then_reports_synced(tmp_home):
    async with forge_engine(tmp_home, forge_script()) as e:
        setup(e)
        res = credentials.sync_pipeline(REPO)
        assert res["changed"] and res["files"] == [".drone.yml"]
        pr = e.forge.get_pr(DEPLOY, res["pr"])
        assert pr.head == credentials.SYNC_BRANCH
        new = e.forge.get_file(DEPLOY, ".drone.yml", credentials.SYNC_BRANCH)
        env = next(s for s in yaml.safe_load(new)["steps"] if s["name"] == "deploy")["environment"]
        assert env["FS__prod__MAPS_KEY"] == {"from_secret": "env__prod__MAPS_KEY"}
        e.forge.human_merge(DEPLOY, res["pr"])
        assert credentials.status(REPO)["pipeline_synced"] is True
        assert credentials.sync_pipeline(REPO) == {"changed": False}


async def test_a_broken_manifest_is_reported_not_raised(tmp_home):
    async with forge_engine(tmp_home, forge_script()) as e:
        setup(e)
        e.forge.commit_to_branch(REPO, "main", {".factory/secrets.toml": "[lower]\n"})
        st = credentials.status(REPO)
        assert st["manifest_error"] and st["env"] == []
        with pytest.raises(CredentialError):
            credentials.sync_pipeline(REPO)
