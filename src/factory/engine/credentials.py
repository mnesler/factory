"""SaaS credentials (see `factory.domain.credentials`): status, write-only entry, and the deploy pipeline sync.

Values pass through the daemon once, on their way to Drone. They are not stored, logged or returned; the
audit trail in run_events keeps who set which secret, when, and a short fingerprint.
"""

from __future__ import annotations

import secrets as _secrets
from typing import Any

from factory.domain.credentials import (
    ENVS,
    MANIFEST_PATH,
    PIPELINE_SECRETS,
    Manifest,
    ManifestError,
    drone_name,
    fingerprint,
    parse_manifest,
)
from factory.engine.release import deploy_repo_for
from factory.engine.runtime import c
from factory.engine.templates import deploy_drone_with_credentials, deploy_script

MAX_VALUE = 64 * 1024
SYNC_BRANCH = "factory/credentials"


class CredentialError(ValueError):
    pass


def _ports() -> tuple[Any, Any]:
    cont = c()
    if cont.forge is None or cont.ci is None:
        raise CredentialError("credentials need forge mode and a CI backend")
    return cont.forge, cont.ci


def _manifest(forge: Any, app: str) -> tuple[Manifest, str | None]:
    try:
        return parse_manifest(forge.get_file(app, MANIFEST_PATH)), None
    except ManifestError as e:
        return Manifest(), str(e)


def _audit() -> dict[tuple[str, str], dict[str, Any]]:
    """The latest set or delete per (repo, secret)."""
    latest: dict[tuple[str, str], dict[str, Any]] = {}
    for e in c().storage.events.list(None, 0, 100_000, ["credential_set", "credential_deleted"]):
        p = e["payload"]
        latest[(p["repo"], p["secret"])] = {"at": e["created_at"], "by": p.get("by", ""),
                                            "fingerprint": p.get("fingerprint", ""), "kind": e["kind"]}
    return latest


def _entry(present: list[str] | None, audit: dict[tuple[str, str], dict[str, Any]], repo: str,
           secret: str) -> dict[str, Any]:
    a = audit.get((repo, secret))
    out: dict[str, Any] = {"secret": secret, "set": bool(present) and secret in present}
    if a and a["kind"] == "credential_set" and out["set"]:
        out.update(set_at=a["at"], set_by=a["by"], fingerprint=a["fingerprint"])
    return out


def status(app: str) -> dict[str, Any]:
    forge, ci = _ports()
    deploy = deploy_repo_for(app)
    manifest, error = _manifest(forge, app)
    have = {"app": ci.list_secrets(app), "deploy": ci.list_secrets(deploy)}
    audit = _audit()
    env_rows = [{
        "name": s.name, "description": s.description, "optional": s.optional,
        "values": {env: _entry(have["deploy"], audit, deploy, drone_name(env, s.name)) if env in s.envs else None
                   for env in ENVS},
    } for s in manifest.secrets]
    declared = {drone_name(env, s.name) for s in manifest.secrets for env in s.envs}
    orphans = sorted(n for n in have["deploy"] or [] if n.startswith("env__") and n not in declared)
    pipeline = [{"name": p.name, "repo": p.repo, "repo_name": app if p.repo == "app" else deploy,
                 "description": p.description, "optional": p.optional,
                 **_entry(have[p.repo], audit, app if p.repo == "app" else deploy, p.name)}
                for p in PIPELINE_SECRETS]
    drone_yml = forge.get_file(deploy, ".drone.yml") if have["deploy"] is not None else None
    synced = None
    if drone_yml is not None:
        try:
            synced = deploy_drone_with_credentials(drone_yml, manifest).strip() == drone_yml.strip()
        except ValueError:
            synced = False
    return {"app": app, "deploy_repo": deploy, "manifest_path": MANIFEST_PATH, "manifest_error": error,
            "in_ci": {k: v is not None for k, v in have.items()}, "envs": list(ENVS), "env": env_rows,
            "orphans": orphans, "pipeline": pipeline, "pipeline_synced": synced}


def _target(app: str, name: str, env: str | None, repo: str | None) -> tuple[str, str, bool]:
    """(Drone repo, Drone secret name, pull_request) for a credential the UI may write."""
    forge, _ = _ports()
    if env is not None:
        manifest, error = _manifest(forge, app)
        spec = manifest.get(name)
        if error or spec is None or env not in spec.envs:
            raise CredentialError(error or f"{name} is not declared for {env} in {app}'s {MANIFEST_PATH}")
        return deploy_repo_for(app), drone_name(env, name), False
    if name.startswith("env__"):  # an orphan from a removed manifest entry; deletable only
        return deploy_repo_for(app), name, False
    p = next((p for p in PIPELINE_SECRETS if p.name == name and p.repo == repo), None)
    if p is None:
        raise CredentialError(f"{name} is not a pipeline secret of the {repo} repo")
    return (app if p.repo == "app" else deploy_repo_for(app)), p.name, p.pull_request


def set_value(app: str, name: str, value: str, env: str | None = None, repo: str | None = None,
              by: str = "") -> dict[str, Any]:
    value = value.strip()
    if not value or len(value) > MAX_VALUE:
        raise CredentialError(f"the value must be 1 to {MAX_VALUE} characters")
    if name.startswith("env__"):
        raise CredentialError("set a declared credential by name and environment")
    drone_repo, secret, pull_request = _target(app, name, env, repo)
    _, ci = _ports()
    if ci.list_secrets(drone_repo) is None:
        raise CredentialError(f"{drone_repo} is not active in CI; activate it in Drone first")
    ci.set_secret(drone_repo, secret, value, pull_request)
    fp = fingerprint(value)
    c().storage.events.append(None, None, "credential_set",
                              {"repo": drone_repo, "secret": secret, "fingerprint": fp, "by": by or "ui"},
                              f"credential:{drone_repo}:{secret}:{_secrets.token_hex(8)}")
    return {"repo": drone_repo, "secret": secret, "fingerprint": fp}


def delete_value(app: str, name: str, env: str | None = None, repo: str | None = None,
                 by: str = "") -> dict[str, Any]:
    drone_repo, secret, _ = _target(app, name, env, repo)
    _, ci = _ports()
    ci.delete_secret(drone_repo, secret)
    c().storage.events.append(None, None, "credential_deleted",
                              {"repo": drone_repo, "secret": secret, "by": by or "ui"},
                              f"credential:{drone_repo}:{secret}:{_secrets.token_hex(8)}")
    return {"repo": drone_repo, "secret": secret, "deleted": True}


def sync_pipeline(app: str) -> dict[str, Any]:
    """Open a PR on the deploy repo that passes the declared credentials to its deploy step."""
    forge, _ = _ports()
    deploy = deploy_repo_for(app)
    manifest, error = _manifest(forge, app)
    if error:
        raise CredentialError(error)
    current = forge.get_file(deploy, ".drone.yml")
    if current is None:
        raise CredentialError(f"{deploy} has no .drone.yml")
    try:
        files = {".drone.yml": deploy_drone_with_credentials(current, manifest)}
    except ValueError as e:
        raise CredentialError(str(e)) from e
    if forge.get_file(deploy, "scripts/app_env.py") != deploy_script("app_env.py"):
        files["scripts/app_env.py"] = deploy_script("app_env.py")
    if "app_env.py" not in (forge.get_file(deploy, "scripts/deploy.sh") or ""):
        files["scripts/deploy.sh"] = deploy_script("deploy.sh")
    if files[".drone.yml"].strip() == current.strip() and len(files) == 1:
        return {"changed": False}
    names = ", ".join(s.name for s in manifest.secrets) or "none"
    body = (f"Generated by Factory from `{app}`'s `{MANIFEST_PATH}` (declared: {names}).\n\n"
            "Drone only injects secrets a pipeline names, so the deploy step lists each declared credential "
            "for each environment; `scripts/app_env.py` passes the ones for the environment being deployed "
            "to the app and fails the deploy when a required one is not set. Values are set on Factory's "
            "Credentials page and live only in Drone.")
    pr = forge.open_files_pr(deploy, SYNC_BRANCH, "Update deploy credentials", body, files)
    return {"changed": True, "pr": pr.number, "files": sorted(files)}


def apps() -> list[str]:
    return list(c().config.forge.repos) if c().forge is not None else []
