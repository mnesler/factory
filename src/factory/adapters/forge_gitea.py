"""The `gitea` Forge adapter (Gitea REST API v1, authenticated as `factory-bot`)."""

from __future__ import annotations

import base64
import contextlib
import hashlib
import hmac
import json
import os
import re
import subprocess
import time
from typing import Any
from urllib.parse import quote, urlsplit, urlunsplit

from factory.adapters import _gitauth, http
from factory.ports.forge import PR, Comment, Event, Issue, MergeOutcome, Rejected, Status


class GiteaError(RuntimeError):
    pass


MERGEABLE_WAIT = 10.0  # seconds to let Gitea finish its mergeability check after a push

class GiteaForge:
    name = "gitea"

    def __init__(self, url: str, draft_prefix: str = "WIP:", bot_user: str = "factory-bot",
                 token: str | None = None, secret: str | None = None):
        self.url = url.rstrip("/")
        self.draft_prefix = draft_prefix
        self.bot_user = bot_user
        self.token = token or os.environ.get("FACTORY_GITEA_TOKEN", "")
        self.secret = secret or os.environ.get("FACTORY_GITEA_WEBHOOK_SECRET", "")
        self.http = http.client(base_url=f"{self.url}/api/v1", timeout=30,
                                headers={"Authorization": f"token {self.token}"} if self.token else {})
        self._label_ids: dict[str, dict[str, int]] = {}

    # ---------------------------------------------------------------- HTTP
    def _req(self, method: str, path: str, ok404: bool = False, **kw: Any) -> Any:
        r = self.http.request(method, path, **kw)
        if ok404 and r.status_code == 404:
            return None
        if r.status_code >= 400:
            raise GiteaError(f"{method} {path}: {r.status_code} {r.text[:500]}")
        return r.json() if r.content and "json" in r.headers.get("content-type", "") else None

    def _pages(self, path: str, **params: Any) -> list[Any]:
        out, page = [], 1
        while True:
            batch = self._req("GET", path, params={**params, "page": page, "limit": 50}) or []
            out.extend(batch)
            if len(batch) < 50:
                return out
            page += 1

    @staticmethod
    def _split(repo: str) -> str:
        owner, name = repo.split("/", 1)
        return f"/repos/{quote(owner)}/{quote(name)}"

    # ---------------------------------------------------------------- webhooks
    def verify_webhook(self, headers: dict[str, str], body: bytes) -> Event | Rejected:
        h = {k.lower(): v for k, v in headers.items()}
        if not self.secret:
            return Rejected("FACTORY_GITEA_WEBHOOK_SECRET is not set")
        expected = hmac.new(self.secret.encode(), body, hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected, h.get("x-gitea-signature", "")):
            return Rejected("bad signature")
        payload = json.loads(body or b"{}")
        return Event(kind=h.get("x-gitea-event", ""), repo=(payload.get("repository") or {}).get("full_name", ""),
                     delivery_id=h.get("x-gitea-delivery", ""), payload=payload)

    # ---------------------------------------------------------------- repos
    def clone_url(self, repo: str) -> str:
        parts = urlsplit(self.url)
        netloc = f"{self.bot_user}:{self.token}@{parts.netloc}" if self.token else parts.netloc
        return urlunsplit((parts.scheme, netloc, f"{parts.path}/{repo}.git", "", ""))

    def default_branch(self, repo: str) -> str:
        return self._req("GET", self._split(repo))["default_branch"]

    def branch_sha(self, repo: str, branch: str) -> str | None:
        b = self._req("GET", f"{self._split(repo)}/branches/{quote(branch, safe='')}", ok404=True)
        return b["commit"]["id"] if b else None

    # ---------------------------------------------------------------- issues
    def _issue(self, repo: str, i: dict[str, Any]) -> Issue:
        labels = sorted(lab["name"] for lab in i.get("labels") or [])
        return Issue(repo, i["number"], i["title"], i.get("body") or "", labels,
                     i["state"], (i.get("user") or {}).get("login", ""))

    def get_issue(self, repo: str, number: int) -> Issue:
        return self._issue(repo, self._req("GET", f"{self._split(repo)}/issues/{number}"))

    def list_issues(self, repo: str, labels: list[str]) -> list[Issue]:
        items = self._pages(f"{self._split(repo)}/issues", state="open", type="issues", labels=",".join(labels))
        return [self._issue(repo, i) for i in items if set(labels) <= {lab["name"] for lab in i.get("labels") or []}]

    def create_issue(self, repo: str, title: str, body: str, labels: list[str]) -> Issue:
        ids = [self._label_id(repo, lab) for lab in labels]
        return self._issue(repo, self._req("POST", f"{self._split(repo)}/issues",
                                           json={"title": title, "body": body, "labels": [i for i in ids if i]}))

    def close_issue(self, repo: str, number: int) -> None:
        self._req("PATCH", f"{self._split(repo)}/issues/{number}", json={"state": "closed"})

    def _labels(self, repo: str, refresh: bool = False) -> dict[str, int]:
        if refresh or repo not in self._label_ids:
            self._label_ids[repo] = {lab["name"]: lab["id"] for lab in self._pages(f"{self._split(repo)}/labels")}
        return self._label_ids[repo]

    def _label_id(self, repo: str, name: str) -> int | None:
        ids = self._labels(repo)
        if name not in ids:
            ids = self._labels(repo, refresh=True)
        return ids.get(name)

    def set_labels(self, repo: str, number: int, add: list[str], remove: list[str]) -> None:
        current = {lab["name"] for lab in self._req("GET", f"{self._split(repo)}/issues/{number}/labels") or []}
        desired = (current - set(remove)) | set(add)
        if desired == current:
            return
        ids = [self._label_id(repo, n) for n in sorted(desired)]
        self._req("PUT", f"{self._split(repo)}/issues/{number}/labels", json={"labels": [i for i in ids if i]})

    def upsert_comment(self, repo: str, number: int, key: str, body: str) -> int:
        marker = f"<!-- factory:{key} -->"
        full = f"{marker}\n{body}"
        for c in self._pages(f"{self._split(repo)}/issues/{number}/comments"):
            if marker in (c.get("body") or ""):
                if c["body"] != full:
                    self._req("PATCH", f"{self._split(repo)}/issues/comments/{c['id']}", json={"body": full})
                return c["id"]
        return self._req("POST", f"{self._split(repo)}/issues/{number}/comments", json={"body": full})["id"]

    def list_comments(self, repo: str, number: int, since_id: int = 0) -> list[Comment]:
        return [Comment(c["id"], repo, number, (c.get("user") or {}).get("login", ""), c.get("body") or "")
                for c in self._pages(f"{self._split(repo)}/issues/{number}/comments") if c["id"] > since_id]

    def react(self, repo: str, comment_id: int, reaction: str) -> None:
        with contextlib.suppress(GiteaError):  # already reacted
            self._req("POST", f"{self._split(repo)}/issues/comments/{comment_id}/reactions", json={"content": reaction})

    # ---------------------------------------------------------------- git push
    def push(self, repo: str, branch: str, sha: str, expected_sha: str | None, source: Any) -> str:
        current = self.branch_sha(repo, branch)
        if current == sha:
            return "noop"
        if current != expected_sha:
            return "rejected"
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        env.update({"GIT_DIR": str(source), "GIT_TERMINAL_PROMPT": "0"})
        lease = f"--force-with-lease=refs/heads/{branch}:{expected_sha or ''}"
        args, env = _gitauth.hide_credentials(["push", "-q", lease, self.clone_url(repo), f"{sha}:refs/heads/{branch}"],
                                              env)
        proc = subprocess.run(["git", *args], env=env, capture_output=True)
        if proc.returncode != 0:
            return "noop" if self.branch_sha(repo, branch) == sha else "rejected"
        return "pushed"

    # ---------------------------------------------------------------- pull requests
    def _strip(self, title: str) -> str:
        return re.sub(rf"^{re.escape(self.draft_prefix)}\s*", "", title)

    def _pr(self, repo: str, p: dict[str, Any]) -> PR:
        return PR(repo, p["number"], p["head"]["ref"], p["base"]["ref"], p["title"], p.get("body") or "",
                  p["state"], bool(p.get("merged")), bool(p.get("mergeable")), p["head"]["sha"],
                  draft=p["title"].startswith(self.draft_prefix), merge_sha=p.get("merge_commit_sha"))

    def ensure_pr(self, repo: str, head: str, base: str, title: str, body: str, draft: bool) -> PR:
        for p in self._pages(f"{self._split(repo)}/pulls", state="open"):
            if p["head"]["ref"] == head:
                return self._pr(repo, p)
        t = f"{self.draft_prefix} {title}" if draft else title
        return self._pr(repo, self._req("POST", f"{self._split(repo)}/pulls",
                                        json={"head": head, "base": base, "title": t, "body": body}))

    def update_pr(self, repo: str, pr: int, title: str | None = None, body: str | None = None,
                  draft: bool | None = None) -> PR:
        cur = self.get_pr(repo, pr)
        base_title = title if title is not None else self._strip(cur.title)
        is_draft = cur.draft if draft is None else draft
        patch: dict[str, Any] = {"title": f"{self.draft_prefix} {base_title}" if is_draft else base_title}
        if body is not None:
            patch["body"] = body
        return self._pr(repo, self._req("PATCH", f"{self._split(repo)}/pulls/{pr}", json=patch))

    def get_pr(self, repo: str, pr: int) -> PR:
        return self._pr(repo, self._req("GET", f"{self._split(repo)}/pulls/{pr}"))

    def merge_pr(self, repo: str, pr: int, sha: str, style: str, message: str = "") -> MergeOutcome:
        cur = self.get_pr(repo, pr)
        # Gitea computes `mergeable` in the background after a push and reports false until it has; give it a moment.
        deadline = time.monotonic() + MERGEABLE_WAIT
        while cur.head_sha == sha and not cur.merged and not cur.mergeable and time.monotonic() < deadline:
            time.sleep(0.5)
            cur = self.get_pr(repo, pr)
        if cur.merged:
            return MergeOutcome("already_merged")
        if cur.head_sha != sha or not cur.mergeable:
            return MergeOutcome("not_mergeable")
        r = self.http.post(f"{self._split(repo)}/pulls/{pr}/merge",
                           json={"Do": style, "head_commit_id": sha, "merge_message_field": message})
        if r.status_code in (405, 409):
            return MergeOutcome("already_merged") if self.get_pr(repo, pr).merged else MergeOutcome("not_mergeable")
        if r.status_code >= 400:
            raise GiteaError(f"merge {repo}#{pr}: {r.status_code} {r.text[:300]}")
        return MergeOutcome("merged")

    def get_statuses(self, repo: str, sha: str) -> list[Status]:
        items = self._req("GET", f"{self._split(repo)}/commits/{sha}/statuses") or []
        latest: dict[str, Status] = {}
        for s in sorted(items, key=lambda s: s.get("id", 0)):
            latest[s["context"]] = Status(s["context"], s["status"], s.get("target_url", ""))
        return list(latest.values())

    def user_permission(self, repo: str, user: str) -> str:
        r = self._req("GET", f"{self._split(repo)}/collaborators/{quote(user)}/permission", ok404=True)
        return (r or {}).get("permission", "none")

    def search_marker(self, repo: str, marker: str) -> list[Issue | Comment]:
        """Issues whose body carries `marker`. Gitea indexes issues asynchronously, so one created moments ago may
        not be found yet; callers check Factory's own tables first and use this as the fallback."""
        found: list[Issue | Comment] = []
        for i in self._pages(f"{self._split(repo)}/issues", state="all", type="issues", q=marker):
            if marker in (i.get("body") or ""):
                found.append(self._issue(repo, i))
        return found

    # ---------------------------------------------------------------- onboarding
    def ensure_labels(self, repo: str, labels: list[dict[str, Any]]) -> None:
        existing = self._labels(repo, refresh=True)
        for lab in labels:
            if lab["name"] not in existing:
                self._req("POST", f"{self._split(repo)}/labels", json={
                    "name": lab["name"], "color": lab.get("color", "#cccccc"),
                    "description": lab.get("description", ""),
                    "exclusive": bool(lab.get("exclusive"))})
        self._labels(repo, refresh=True)

    def ensure_webhook(self, repo: str, url: str, secret: str) -> None:
        for h in self._req("GET", f"{self._split(repo)}/hooks") or []:
            if (h.get("config") or {}).get("url") == url:
                return
        self._req("POST", f"{self._split(repo)}/hooks", json={
            "type": "gitea", "active": True, "events": ["issues", "issue_comment", "pull_request", "push", "status"],
            "config": {"url": url, "content_type": "json", "secret": secret}})

    def protect_branch(self, repo: str, branch: str, required_contexts: list[str], approvals: int) -> None:
        body = {"branch_name": branch, "rule_name": branch, "enable_status_check": True,
                "status_check_contexts": required_contexts, "required_approvals": approvals,
                "block_on_rejected_reviews": True, "block_on_outdated_branch": True, "enable_push": False}
        existing = self._req("GET", f"{self._split(repo)}/branch_protections/{quote(branch)}", ok404=True)
        if existing:
            self._req("PATCH", f"{self._split(repo)}/branch_protections/{quote(branch)}", json=body)
        else:
            self._req("POST", f"{self._split(repo)}/branch_protections", json=body)

    def get_file(self, repo: str, path: str, ref: str | None = None) -> str | None:
        params = {"ref": ref} if ref else None
        r = self._req("GET", f"{self._split(repo)}/contents/{quote(path)}", ok404=True, params=params)
        return base64.b64decode(r["content"]).decode() if r and r.get("content") is not None else None

    def open_files_pr(self, repo: str, branch: str, title: str, body: str, files: dict[str, str]) -> PR:
        """Open a PR adding `files`; if the branch already exists, bring its copies up to date instead."""
        base = self.default_branch(repo)
        exists = self.branch_sha(repo, branch) is not None
        ref = branch if exists else base
        changes = []
        for path, content in files.items():
            existing = self._req("GET", f"{self._split(repo)}/contents/{quote(path)}", ok404=True,
                                 params={"ref": ref})
            encoded = base64.b64encode(content.encode()).decode()
            if existing and existing.get("content", "").replace("\n", "") == encoded:
                continue
            changes.append({"operation": "update" if existing else "create", "path": path, "content": encoded,
                            **({"sha": existing["sha"]} if existing else {})})
        if changes:
            target = {"branch": branch} if exists else {"branch": base, "new_branch": branch}
            self._req("POST", f"{self._split(repo)}/contents", json={**target, "message": title, "files": changes})
        return self.ensure_pr(repo, branch, base, title, body, draft=False)
