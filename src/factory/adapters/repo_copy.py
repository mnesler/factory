"""Copy a forge repo for a fresh round of runs: `factory forge copy-repo` (development tooling).

The copy starts from one commit of the source, gets the source's labels, webhooks, branch protection, SonarQube
project and Drone settings, and copies chosen issues open and without Factory's labels, keeping their numbers so
"Depends on #N" lines still point at the right issue. Every step skips what already exists, so a failed copy can be
run again.

Needs admin access: the Gitea and SonarQube admin passwords come from FACTORY_GITEA_ADMIN_PASSWORD and
FACTORY_SONAR_ADMIN_PASSWORD, or from the stack's logins file ($FACTORY_HOME/stack-logins.txt); Drone uses
FACTORY_DRONE_TOKEN.
"""

from __future__ import annotations

import base64
import os
import re
import subprocess
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx

from factory.adapters import http

FACTORY_LABELS = ("factory/", "factory-state/")
SIGNATURE = re.compile(r"\n---\nkind: signature\nhmac: [0-9a-f]+\n\n\.\.\.\n?$")


class CopyError(RuntimeError):
    pass


def stack_password(logins: Path, service: str) -> str:
    """The `password:` line of a service's block in the stack's logins file ("Gitea (http://...)" opens a block)."""
    if not logins.exists():
        return ""
    inside = False
    for line in logins.read_text().splitlines():
        if line and not line.startswith((" ", "\t")) and "(" in line:
            inside = line.startswith(f"{service} (")
        elif inside and line.strip().startswith("password:"):
            return line.split(":", 1)[1].strip()
    return ""


def sonar_properties(text: str, key: str, name: str) -> str:
    text = re.sub(r"(?m)^sonar\.projectKey=.*$", f"sonar.projectKey={key}", text)
    return re.sub(r"(?m)^sonar\.projectName=.*$", f"sonar.projectName={name}", text)


class _Api:
    def __init__(self, base: str, transport: httpx.BaseTransport | None = None, **kw: Any):
        self.http = httpx.Client(base_url=base, transport=transport, timeout=60, **kw) if transport \
            else http.client(base_url=base, timeout=60, **kw)

    def __call__(self, method: str, path: str, ok: tuple[int, ...] = (), **kw: Any) -> Any:
        r = self.http.request(method, path, **kw)
        if r.status_code in ok:
            return None
        if r.status_code >= 400:
            raise CopyError(f"{method} {self.http.base_url}{path}: {r.status_code} {r.text[:300]}")
        return r.json() if r.content else None


class RepoCopier:
    def __init__(self, gitea_url: str, drone_url: str, sonar_url: str, *, gitea_password: str, drone_token: str,
                 sonar_password: str = "", bot_user: str = "factory-bot", admin_user: str = "factory-admin",
                 webhook_secret: str = "", log: Callable[[str], None] = print,
                 transport: httpx.BaseTransport | None = None, git: Callable[..., None] | None = None):
        self.gitea_url = gitea_url.rstrip("/")
        self.drone_url = drone_url.rstrip("/")
        self.gitea = _Api(f"{self.gitea_url}/api/v1", transport, auth=(admin_user, gitea_password))
        self.drone = _Api(f"{drone_url.rstrip('/')}/api", transport, headers={"Authorization": f"Bearer {drone_token}"})
        self.sonar = _Api(f"{sonar_url.rstrip('/')}/api", transport, auth=("admin", sonar_password)) \
            if sonar_url and sonar_password else None
        self.admin_user, self.gitea_password, self.bot_user = admin_user, gitea_password, bot_user
        self.webhook_secret, self.log = webhook_secret, log
        self.git = git or self._git

    # ------------------------------------------------------------------ steps

    def copy(self, source: str, name: str, ref: str, issues: list[int], description: str = "",
             remove: list[str] | None = None) -> str:
        owner = source.split("/", 1)[0]
        target = f"{owner}/{name}"
        self.repo(source, target, description)
        token = self.sonar_project(source, target)
        self.drone_repo(source, target, token)
        self.baseline(source, target, ref, remove or [])
        self.issues(source, target, issues)
        self.hooks_and_protection(source, target)
        return target

    def repo(self, source: str, target: str, description: str) -> None:
        name = target.split("/", 1)[1]
        if self.gitea("GET", f"/repos/{target}", ok=(404,)) is None:
            src = self.gitea("GET", f"/repos/{source}")
            self.gitea("POST", "/user/repos", json={
                "name": name, "private": src.get("private", False), "default_branch": "main",
                "description": description or f"Copy of {source} for a fresh round of runs"})
            self.log(f"created {target}")
        self.gitea("PUT", f"/repos/{target}/collaborators/{self.bot_user}", json={"permission": "write"})
        have = {lbl["name"] for lbl in self.gitea("GET", f"/repos/{target}/labels", params={"limit": 100})}
        added = 0
        for lbl in self.gitea("GET", f"/repos/{source}/labels", params={"limit": 100}):
            if lbl["name"] not in have:
                self.gitea("POST", f"/repos/{target}/labels",
                           json={k: lbl[k] for k in ("name", "color", "description", "exclusive") if k in lbl})
                added += 1
        self.log(f"{self.bot_user} can write; {added} label(s) added")

    def sonar_project(self, source: str, target: str) -> str | None:
        """Create the target's SonarQube project like the source's; returns a new CI token, or None if it existed."""
        if self.sonar is None:
            self.log("SonarQube skipped (no URL or admin password)")
            return None
        src_key, key = source.replace("/", "_"), target.replace("/", "_")
        found = self.sonar("GET", "/projects/search", params={"projects": key})["components"]
        if found:
            self.log(f"SonarQube project {key} exists")
            return None
        self.sonar("POST", "/projects/create", data={"project": key, "name": target, "mainBranch": "main"})
        gate = self.sonar("GET", "/qualitygates/get_by_project", params={"project": src_key}, ok=(404,))
        if gate:
            self.sonar("POST", "/qualitygates/select",
                       data={"gateName": gate["qualityGate"]["name"], "projectKey": key})
        users = self.sonar("GET", "/permissions/users", params={"projectKey": src_key, "ps": 100})["users"]
        ci_user = ""
        for u in users:
            for perm in u.get("permissions", []):
                self.sonar("POST", "/permissions/add_user", data={"projectKey": key, "login": u["login"],
                                                                   "permission": perm})
            if "scan" in u.get("permissions", []) and u["login"] != "admin":
                ci_user = u["login"]
        self.log(f"SonarQube project {key} created (gate {gate['qualityGate']['name'] if gate else 'default'})")
        if not ci_user:
            return None
        token = self.sonar("POST", "/user_tokens/generate", data={"login": ci_user, "name": f"{key}-ci"})["token"]
        return token

    def drone_repo(self, source: str, target: str, sonar_token: str | None) -> None:
        self.drone("POST", "/user/repos", params={"async": "false"})
        repo = self.drone("POST", f"/repos/{target}", ok=(409,))  # 409: already active
        src = self.drone("GET", f"/repos/{source}", ok=(404,)) or {}
        patch = {k: src[k] for k in ("protected", "timeout") if k in src}
        if patch:
            self.drone("PATCH", f"/repos/{target}", json=patch)
        if sonar_token:
            self.drone("POST", f"/repos/{target}/secrets",
                       json={"name": "sonar_token", "data": sonar_token, "pull_request": True})
        self.log(f"Drone {'activated' if repo else 'already active'}: {patch or 'default settings'}"
                 f"{', sonar_token secret set' if sonar_token else ''}")

    def baseline(self, source: str, target: str, ref: str, remove: list[str]) -> None:
        if self.gitea("GET", f"/repos/{target}/branches/main", ok=(404,)) is not None:
            self.log("main exists, baseline skipped")
            return
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp) / "repo"
            self.git("clone", "-q", f"{self.gitea_url}/{source}.git", str(work))
            self.git("-C", str(work), "checkout", "-q", "-B", "main", ref)
            changed = False
            for path in remove:  # leftovers of earlier runs, such as tests locked for another goal
                if (work / path).exists():
                    self.git("-C", str(work), "rm", "-r", "-q", path)
                    changed = True
            props = work / "sonar-project.properties"
            if props.exists():
                new = sonar_properties(props.read_text(), target.replace("/", "_"), target)
                changed |= new != props.read_text()
                props.write_text(new)
            pipeline = work / ".drone.yml"
            if pipeline.exists() and SIGNATURE.search(pipeline.read_text()):
                body = SIGNATURE.sub("\n", pipeline.read_text())
                sig = self.drone("POST", f"/repos/{target}/sign", json={"data": body})["data"]
                pipeline.write_text(body + f"---\nkind: signature\nhmac: {sig}\n\n...\n")
                changed = True
            if changed:
                self.git("-C", str(work), "-c", f"user.name={self.admin_user}",
                         "-c", f"user.email={self.admin_user}@localhost", "commit", "-q", "-a",
                         "-m", f"Baseline for {target}: copied from {source} at {ref}"
                         + (f", without {', '.join(remove)}" if remove else ""))
            self.git("-C", str(work), "push", "-q", f"{self.gitea_url}/{target}.git", "HEAD:main")
        self.log(f"main pushed from {source}@{ref}")

    def issues(self, source: str, target: str, numbers: list[int]) -> None:
        existing = self.gitea("GET", f"/repos/{target}/issues", params={"state": "all", "type": "issues", "limit": 50})
        if existing:
            self.log(f"{target} already has issues, skipped")
            return
        labels = {lbl["name"]: lbl["id"] for lbl in self.gitea("GET", f"/repos/{target}/labels", params={"limit": 100})}
        nxt = 1
        for n in numbers:
            while nxt < n:  # a placeholder so the copied issue keeps its number
                p = self.gitea("POST", f"/repos/{target}/issues", json={
                    "title": f"Placeholder (keeps copied issue numbers equal to {source}'s)",
                    "body": f"Created by `factory forge copy-repo` so issues copied from {source} keep their numbers. "
                            "Not for Factory."})
                self.gitea("PATCH", f"/repos/{target}/issues/{p['number']}", json={"state": "closed"})
                nxt = p["number"] + 1
            src = self.gitea("GET", f"/repos/{source}/issues/{n}")
            keep = [labels[lbl["name"]] for lbl in src["labels"]
                    if not lbl["name"].startswith(FACTORY_LABELS) and lbl["name"] in labels]
            new = self.gitea("POST", f"/repos/{target}/issues",
                             json={"title": src["title"], "body": src["body"], "labels": keep})
            if new["number"] != n:
                raise CopyError(f"{source}#{n} became {target}#{new['number']}: the numbers no longer match")
            nxt = n + 1
            self.log(f"#{n} {src['title']}")

    def hooks_and_protection(self, source: str, target: str) -> None:
        have = {h["config"]["url"] for h in self.gitea("GET", f"/repos/{target}/hooks")}
        for h in self.gitea("GET", f"/repos/{source}/hooks"):
            url = h["config"]["url"]
            # Drone installs its own hook, with the repo's own secret, when it activates the repo.
            if url in have or url.startswith(self.drone_url):
                continue
            cfg = {"url": url, "content_type": h["config"].get("content_type", "json")}
            if "factory" in url and self.webhook_secret:
                cfg["secret"] = self.webhook_secret
            self.gitea("POST", f"/repos/{target}/hooks",
                       json={"type": h["type"], "config": cfg, "events": h["events"], "active": True})
            self.log(f"webhook {url.split('?', 1)[0]}")  # a query string can carry a secret
        if not self.gitea("GET", f"/repos/{target}/branch_protections"):
            for p in self.gitea("GET", f"/repos/{source}/branch_protections"):
                self.gitea("POST", f"/repos/{target}/branch_protections",
                           json={k: v for k, v in p.items() if k not in ("created_at", "updated_at")})
                self.log(f"protected {p.get('rule_name') or p.get('branch_name')}")

    # ------------------------------------------------------------------ git

    def _git(self, *args: str) -> None:
        auth = base64.b64encode(f"{self.admin_user}:{self.gitea_password}".encode()).decode()
        env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
        res = subprocess.run(["git", "-c", f"http.extraHeader=Authorization: Basic {auth}", *args],
                             capture_output=True, text=True, env=env)
        if res.returncode:
            raise CopyError(f"git {args[0] if args[0] != '-C' else args[2]} failed: {res.stderr.strip()[:500]}")
