"""SaaS credentials: the manifest, the deploy pipeline's generated block, and scripts/app_env.py."""

import json
import os
import subprocess
import sys

import pytest
import yaml

from factory.domain.credentials import ManifestError, fingerprint, parse_manifest
from factory.engine.templates import deploy_drone_with_credentials, deploy_repo_files, deploy_script

MANIFEST = """
[CLERK_SECRET_KEY]
description = "Clerk backend key"

[GOOGLE_MAPS_API_KEY]
envs = ["staging", "prod"]
optional = true
"""


def test_manifest_defaults_and_validation():
    m = parse_manifest(MANIFEST)
    assert [s.name for s in m.secrets] == ["CLERK_SECRET_KEY", "GOOGLE_MAPS_API_KEY"]
    assert m.get("CLERK_SECRET_KEY").envs == ("dev", "staging", "prod")
    assert m.get("GOOGLE_MAPS_API_KEY").optional and m.get("GOOGLE_MAPS_API_KEY").envs == ("staging", "prod")
    assert parse_manifest(None).secrets == []
    for bad in ("[lower_case]\n", "[GOOGLE_CREDENTIALS]\n", '[X]\nenvs = ["qa"]\n', "X = 1\n", "[X\n"):
        with pytest.raises(ManifestError):
            parse_manifest(bad)


def test_fingerprint_hides_short_values():
    assert fingerprint("sk_test_0123456789abcd") == "…abcd"
    assert fingerprint("short") == ""


def test_generated_block_lists_every_secret_per_environment_and_is_idempotent():
    template = deploy_repo_files("api")[".drone.yml"]
    out = deploy_drone_with_credentials(template, parse_manifest(MANIFEST))
    env = next(s for s in yaml.safe_load(out)["steps"] if s["name"] == "deploy")["environment"]
    assert env["FACTORY_SECRETS_dev"] == "CLERK_SECRET_KEY"
    assert env["FACTORY_SECRETS_prod"] == "CLERK_SECRET_KEY GOOGLE_MAPS_API_KEY?"
    assert env["FS__staging__GOOGLE_MAPS_API_KEY"] == {"from_secret": "env__staging__GOOGLE_MAPS_API_KEY"}
    assert "FS__dev__GOOGLE_MAPS_API_KEY" not in env
    assert env["GOOGLE_CREDENTIALS"] == {"from_secret": "gcp_deploy_credentials"}
    assert deploy_drone_with_credentials(out, parse_manifest(MANIFEST)) == out
    emptied = deploy_drone_with_credentials(out, parse_manifest(""))
    assert "FS__" not in emptied and emptied.count("BEGIN factory credentials") == 1


def test_block_is_inserted_into_an_older_pipeline_without_markers():
    template = deploy_repo_files("api")[".drone.yml"]
    old = "\n".join(line for line in template.splitlines() if "factory credentials" not in line) + "\n"
    out = deploy_drone_with_credentials(old, parse_manifest(MANIFEST))
    env = next(s for s in yaml.safe_load(out)["steps"] if s["name"] == "deploy")["environment"]
    assert "FS__dev__CLERK_SECRET_KEY" in env
    with pytest.raises(ValueError):
        deploy_drone_with_credentials("kind: pipeline\n", parse_manifest(MANIFEST))


def app_env(tmp_path, args, env):
    script = tmp_path / "app_env.py"
    script.write_text(deploy_script("app_env.py"))
    return subprocess.run([sys.executable, str(script), *args], capture_output=True, text=True,
                          env={"PATH": os.environ["PATH"], **env})


def test_app_env_compose_override_escapes_dollars_and_skips_unset_optional(tmp_path):
    out = tmp_path / "override.json"
    res = app_env(tmp_path, ["prod", "compose", str(out)],
                  {"FACTORY_SECRETS_prod": "CLERK_SECRET_KEY GOOGLE_MAPS_API_KEY?",
                   "FS__prod__CLERK_SECRET_KEY": "sk_$live", "FS__staging__CLERK_SECRET_KEY": "other"})
    assert res.returncode == 0, res.stderr
    assert json.loads(out.read_text()) == {"services": {"app": {"environment": {"CLERK_SECRET_KEY": "sk_$$live"}}}}


def test_app_env_fails_the_deploy_when_a_required_value_is_missing(tmp_path):
    res = app_env(tmp_path, ["dev", "compose", str(tmp_path / "o.json")],
                  {"FACTORY_SECRETS_dev": "CLERK_SECRET_KEY", "FS__dev__CLERK_SECRET_KEY": ""})
    assert res.returncode != 0 and "CLERK_SECRET_KEY" in res.stderr and "Credentials page" in res.stderr


def test_app_env_adds_env_to_the_cloud_run_container(tmp_path):
    spec = tmp_path / "service.yaml"
    spec.write_text(deploy_repo_files("api")["service.yaml"])
    value = 'multi\nline "quoted"'
    res = app_env(tmp_path, ["staging", "cloudrun", str(spec)],
                  {"FACTORY_SECRETS_staging": "A_KEY", "FS__staging__A_KEY": value})
    assert res.returncode == 0, res.stderr
    container = yaml.safe_load(spec.read_text())["spec"]["template"]["spec"]["containers"][0]
    assert container["env"] == [{"name": "A_KEY", "value": value}]
    assert container["startupProbe"] and container["ports"]
