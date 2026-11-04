"""The `fake` Forge adapter: Gitea semantics over local bare git repos and a JSON state file.

State is file-locked, so the daemon and a test process can share one fake forge. Test helpers (create_repo,
add_issue, comment_as, close_pr, push_external, ...) drive it the way humans would drive Gitea.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import subprocess
import tempfile
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from factory.adapters import _flock
from factory.ports.forge import PR, Comment, Event, Issue, MergeOutcome, Rejected, Status

GIT_ENV = {"GIT_AUTHOR_NAME": "Gitea", "GIT_AUTHOR_EMAIL": "gitea@localhost", "GIT_COMMITTER_NAME": "Gitea",
           "GIT_COMMITTER_EMAIL": "gitea@localhost", "GIT_TERMINAL_PROMPT": "0"}
PERMISSION_ORDER = ["none", "read", "write", "admin"]


def _git(args: list[str], git_dir: Path | None = None, cwd: Path | None = None, input: bytes | None = None,
         check: bool = True) -> subprocess.CompletedProcess[bytes]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_ENV)
    if git_dir is not None:
        env["GIT_DIR"] = str(git_dir)
    proc = subprocess.run(["git", *args], cwd=cwd, env=env, input=input, capture_output=True)
    if check and proc.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)}: {proc.stderr.decode(errors='replace')}")
    return proc


class FakeForge:
    name = "fake"

    def __init__(self, root: Path, draft_prefix: str = "WIP:", secret: str | None = None):
        self.root = root
        self.root.mkdir(parents=True, exist_ok=True)
        self.state_path = root / "state.json"
        self.lock_path = root / "state.lock"
        self.draft_prefix = draft_prefix
        self.secret = secret or os.environ.get("FACTORY_GITEA_WEBHOOK_SECRET", "fake-secret")
        self.calls: list[tuple[str, Any]] = []

    @classmethod
    def persistent(cls, root: Path) -> FakeForge:
        return cls(root)

    # ---------------------------------------------------------------- state
    @contextmanager
    def _state(self, write: bool = True) -> Iterator[dict[str, Any]]:
        with open(self.lock_path, "a+") as lf:
            _flock.lock_exclusive(lf)
            try:
                st = json.loads(self.state_path.read_text()) if self.state_path.exists() else {}
                st.setdefault("repos", {})
                yield st
                if write:
                    tmp = self.state_path.with_suffix(".tmp")
                    tmp.write_text(json.dumps(st, indent=1))
                    os.replace(tmp, self.state_path)
            finally:
                _flock.unlock(lf)

    def _repo(self, st: dict[str, Any], repo: str) -> dict[str, Any]:
        if repo not in st["repos"]:
            raise KeyError(f"no repo {repo}")
        return st["repos"][repo]

    def git_dir(self, repo: str) -> Path:
        return self.root / "git" / f"{repo}.git"

    def _log(self, op: str, **kw: Any) -> None:
        with self._state() as st:
            st.setdefault("effects", []).append({"op": op, **kw})

    # ---------------------------------------------------------------- test helpers
    def create_repo(self, repo: str, files: dict[str, str] | None = None, default_branch: str = "main") -> None:
        gd = self.git_dir(repo)
        gd.parent.mkdir(parents=True, exist_ok=True)
        _git(["init", "-q", "--bare", "-b", default_branch, str(gd)])
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            _git(["init", "-q", "-b", default_branch], cwd=work)
            for name, content in (files or {"README.md": f"# {repo}\n"}).items():
                (work / name).parent.mkdir(parents=True, exist_ok=True)
                (work / name).write_text(content)
            _git(["add", "-A"], cwd=work)
            _git(["commit", "-q", "-m", "init"], cwd=work)
            _git(["push", "-q", str(gd), f"HEAD:refs/heads/{default_branch}"], cwd=work)
        with self._state() as st:
            st["repos"][repo] = {"default_branch": default_branch, "next": 1, "issues": {}, "prs": {}, "comments": [],
                                 "labels": {}, "statuses": {}, "permissions": {}, "hooks": [], "protections": {},
                                 "next_comment": 1}

    def commit_to_branch(self, repo: str, branch: str, files: dict[str, str | None], message: str = "change") -> str:
        """A human commit on `branch` (None deletes a file). Returns the new SHA."""
        gd = self.git_dir(repo)
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            _git(["clone", "-q", "--branch", branch, str(gd), str(work)])
            for name, content in files.items():
                p = work / name
                if content is None:
                    p.unlink(missing_ok=True)
                else:
                    p.parent.mkdir(parents=True, exist_ok=True)
                    p.write_text(content)
            _git(["add", "-A"], cwd=work)
            _git(["commit", "-q", "-m", message], cwd=work)
            _git(["push", "-q", "origin", f"HEAD:refs/heads/{branch}"], cwd=work)
            return _git(["rev-parse", "HEAD"], cwd=work).stdout.decode().strip()

    def add_issue(self, repo: str, title: str, body: str, labels: list[str] | None = None,
                  author: str = "alice") -> Issue:
        return self.create_issue(repo, title, body, labels or [], author=author)

    def comment_as(self, repo: str, number: int, user: str, body: str) -> int:
        with self._state() as st:
            r = self._repo(st, repo)
            cid = r["next_comment"]
            r["next_comment"] += 1
            r["comments"].append({"id": cid, "number": number, "author": user, "body": body, "reactions": []})
            return cid

    def set_permission(self, repo: str, user: str, permission: str) -> None:
        with self._state() as st:
            self._repo(st, repo)["permissions"][user] = permission

    def set_status(self, repo: str, sha: str, context: str, state: str) -> None:
        with self._state() as st:
            self._repo(st, repo)["statuses"].setdefault(sha, {})[context] = state

    def close_pr(self, repo: str, pr: int) -> None:
        with self._state() as st:
            self._repo(st, repo)["prs"][str(pr)]["state"] = "closed"

    def human_merge(self, repo: str, pr: int) -> None:
        p = self.get_pr(repo, pr)
        self.merge_pr(repo, pr, p.head_sha, "squash", "merged by a human", actor="human")

    def human_label(self, repo: str, number: int, add: list[str], remove: list[str]) -> None:
        self.set_labels(repo, number, add, remove, actor="human")

    def effects(self, op: str | None = None) -> list[dict[str, Any]]:
        with self._state(write=False) as st:
            return [e for e in st.get("effects", []) if op is None or e["op"] == op]

    def webhook_request(self, repo: str, event: str, payload: dict[str, Any],
                        delivery: str) -> tuple[dict[str, str], bytes]:
        body = json.dumps({**payload, "repository": {"full_name": repo}}).encode()
        sig = hmac.new(self.secret.encode(), body, hashlib.sha256).hexdigest()
        return {"x-gitea-event": event, "x-gitea-delivery": delivery, "x-gitea-signature": sig,
                "content-type": "application/json"}, body

    # ---------------------------------------------------------------- the port
    def verify_webhook(self, headers: dict[str, str], body: bytes) -> Event | Rejected:
        h = {k.lower(): v for k, v in headers.items()}
        expected = hmac.new(self.secret.encode(), body, hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected, h.get("x-gitea-signature", "")):
            return Rejected("bad signature")
        payload = json.loads(body or b"{}")
        return Event(kind=h.get("x-gitea-event", ""), repo=(payload.get("repository") or {}).get("full_name", ""),
                     delivery_id=h.get("x-gitea-delivery", ""), payload=payload)

    def clone_url(self, repo: str) -> str:
        return str(self.git_dir(repo))

    def default_branch(self, repo: str) -> str:
        with self._state(write=False) as st:
            return self._repo(st, repo)["default_branch"]

    def _issue(self, r: dict[str, Any], repo: str, number: int) -> Issue:
        i = r["issues"][str(number)]
        return Issue(repo, number, i["title"], i["body"], sorted(i["labels"]), i["state"], i.get("author", ""))

    def get_issue(self, repo: str, number: int) -> Issue:
        with self._state(write=False) as st:
            return self._issue(self._repo(st, repo), repo, number)

    def list_issues(self, repo: str, labels: list[str]) -> list[Issue]:
        with self._state(write=False) as st:
            r = self._repo(st, repo)
            out = [self._issue(r, repo, int(n)) for n, i in r["issues"].items()
                   if i["state"] == "open" and set(labels) <= set(i["labels"])]
            return sorted(out, key=lambda i: i.number)

    def create_issue(self, repo: str, title: str, body: str, labels: list[str], author: str = "factory-bot") -> Issue:
        with self._state() as st:
            r = self._repo(st, repo)
            n = r["next"]
            r["next"] += 1
            r["issues"][str(n)] = {"title": title, "body": body, "labels": sorted(set(labels)), "state": "open",
                                   "author": author}
            st.setdefault("effects", []).append({"op": "create_issue", "repo": repo, "number": n})
            return Issue(repo, n, title, body, sorted(set(labels)), "open", author)

    def close_issue(self, repo: str, number: int) -> None:
        with self._state() as st:
            self._repo(st, repo)["issues"][str(number)]["state"] = "closed"

    def set_labels(self, repo: str, number: int, add: list[str], remove: list[str], actor: str = "factory") -> None:
        with self._state() as st:
            r = self._repo(st, repo)
            target = r["issues"].get(str(number)) or r["prs"].get(str(number))
            before = set(target["labels"])
            after = (before - set(remove)) | set(add)
            target["labels"] = sorted(after)
            if after != before and actor == "factory":
                st.setdefault("effects", []).append({"op": "set_labels", "repo": repo, "number": number,
                                                     "labels": sorted(after)})

    def upsert_comment(self, repo: str, number: int, key: str, body: str) -> int:
        marker = f"<!-- factory:{key} -->"
        full = f"{marker}\n{body}"
        with self._state() as st:
            r = self._repo(st, repo)
            for c in r["comments"]:
                if c["number"] == number and marker in c["body"]:
                    c["body"] = full
                    return c["id"]
            cid = r["next_comment"]
            r["next_comment"] += 1
            r["comments"].append({"id": cid, "number": number, "author": "factory-bot", "body": full, "reactions": []})
            st.setdefault("effects", []).append({"op": "comment", "repo": repo, "number": number, "key": key})
            return cid

    def list_comments(self, repo: str, number: int, since_id: int = 0) -> list[Comment]:
        with self._state(write=False) as st:
            r = self._repo(st, repo)
            return [Comment(c["id"], repo, c["number"], c["author"], c["body"]) for c in r["comments"]
                    if c["number"] == number and c["id"] > since_id]

    def comment(self, repo: str, comment_id: int) -> dict[str, Any]:
        with self._state(write=False) as st:
            return next(c for c in self._repo(st, repo)["comments"] if c["id"] == comment_id)

    def react(self, repo: str, comment_id: int, reaction: str) -> None:
        with self._state() as st:
            for c in self._repo(st, repo)["comments"]:
                if c["id"] == comment_id and reaction not in c["reactions"]:
                    c["reactions"].append(reaction)

    def branch_sha(self, repo: str, branch: str) -> str | None:
        proc = _git(["rev-parse", "-q", "--verify", f"refs/heads/{branch}"], self.git_dir(repo), check=False)
        return proc.stdout.decode().strip() or None

    def push(self, repo: str, branch: str, sha: str, expected_sha: str | None, source: Any) -> str:
        current = self.branch_sha(repo, branch)
        if current == sha:
            return "noop"
        if current != expected_sha:
            return "rejected"
        _git(["push", "-q", f"--force-with-lease=refs/heads/{branch}:{expected_sha or ''}", str(self.git_dir(repo)),
              f"{sha}:refs/heads/{branch}"], git_dir=Path(source))
        self._log("push", repo=repo, branch=branch, sha=sha)
        with self._state() as st:
            for p in self._repo(st, repo)["prs"].values():
                if p["head"] == branch and p["state"] == "open":
                    p["head_sha"] = sha
        return "pushed"

    def _mergeable(self, repo: str, base: str, head_sha: str) -> tuple[bool, str | None]:
        gd = self.git_dir(repo)
        base_sha = self.branch_sha(repo, base)
        if _git(["cat-file", "-e", f"{head_sha}^{{commit}}"], gd, check=False).returncode != 0:
            return False, None
        with self._state(write=False) as st:
            protection = self._repo(st, repo)["protections"].get(base) or {}
        if protection.get("block_outdated", True) and \
                _git(["merge-base", "--is-ancestor", base_sha, head_sha], gd, check=False).returncode != 0:
            return False, None  # the PR is behind its base: Gitea's "block on outdated branch"
        required = protection.get("contexts") or []
        if required:  # branch protection: required statuses must be green, for everyone including factory-bot
            states = {s.context: s.state for s in self.get_statuses(repo, head_sha)}
            if any(states.get(ctx) != "success" for ctx in required):
                return False, None
        proc = _git(["merge-tree", "--write-tree", "--no-messages", base_sha, head_sha], gd, check=False)
        if proc.returncode != 0:
            return False, None
        return True, proc.stdout.decode().split()[0]

    def _pr(self, repo: str, num: int, p: dict[str, Any]) -> PR:
        sha = self.branch_sha(repo, p["head"]) or p.get("head_sha", "")
        mergeable = p["state"] == "open" and not p["merged"] and self._mergeable(repo, p["base"], sha)[0]
        title = p["title"]
        return PR(repo, num, p["head"], p["base"], title, p["body"], "closed" if p["merged"] else p["state"],
                  p["merged"], mergeable, sha, draft=title.startswith(self.draft_prefix), merge_sha=p.get("merge_sha"))

    def ensure_pr(self, repo: str, head: str, base: str, title: str, body: str, draft: bool) -> PR:
        with self._state() as st:
            r = self._repo(st, repo)
            for n, p in r["prs"].items():
                if p["head"] == head and p["state"] == "open" and not p["merged"]:
                    num = int(n)
                    break
            else:
                num = r["next"]
                r["next"] += 1
                r["prs"][str(num)] = {"head": head, "base": base, "body": body, "state": "open", "merged": False,
                                      "labels": [], "title": f"{self.draft_prefix} {title}" if draft else title}
                st.setdefault("effects", []).append({"op": "create_pr", "repo": repo, "number": num})
        return self.get_pr(repo, num)

    def update_pr(self, repo: str, pr: int, title: str | None = None, body: str | None = None,
                  draft: bool | None = None) -> PR:
        with self._state() as st:
            p = self._repo(st, repo)["prs"][str(pr)]
            base_title = title if title is not None else re.sub(rf"^{re.escape(self.draft_prefix)}\s*", "", p["title"])
            is_draft = p["title"].startswith(self.draft_prefix) if draft is None else draft
            p["title"] = f"{self.draft_prefix} {base_title}" if is_draft else base_title
            if body is not None:
                p["body"] = body
        return self.get_pr(repo, pr)

    def get_pr(self, repo: str, pr: int) -> PR:
        with self._state(write=False) as st:
            p = dict(self._repo(st, repo)["prs"][str(pr)])
        return self._pr(repo, pr, p)

    def merge_pr(self, repo: str, pr: int, sha: str, style: str, message: str = "",
                 actor: str = "factory") -> MergeOutcome:
        p = self.get_pr(repo, pr)
        if p.merged:
            return MergeOutcome("already_merged")
        if p.head_sha != sha or p.state != "open":
            return MergeOutcome("not_mergeable")
        ok, tree = self._mergeable(repo, p.base, sha)
        if not ok or tree is None:
            return MergeOutcome("not_mergeable")
        gd = self.git_dir(repo)
        base_sha = self.branch_sha(repo, p.base)
        msg = f"{p.title} (#{pr})\n\n{message}"
        commit = _git(["commit-tree", tree, "-p", base_sha, "-m", msg], gd).stdout.decode().strip()
        _git(["update-ref", f"refs/heads/{p.base}", commit, base_sha], gd)
        with self._state() as st:
            r = self._repo(st, repo)
            r["prs"][str(pr)].update(state="closed", merged=True, merge_sha=commit)
            if actor == "factory":
                st.setdefault("effects", []).append({"op": "merge", "repo": repo, "number": pr})
            for m in re.finditer(r"(?i)\b(?:closes|fixes)\s+#(\d+)", p.body):
                if m.group(1) in r["issues"]:
                    r["issues"][m.group(1)]["state"] = "closed"
        return MergeOutcome("merged", commit)

    def get_statuses(self, repo: str, sha: str) -> list[Status]:
        with self._state(write=False) as st:
            return [Status(ctx, state) for ctx, state in self._repo(st, repo)["statuses"].get(sha, {}).items()]

    def user_permission(self, repo: str, user: str) -> str:
        with self._state(write=False) as st:
            return self._repo(st, repo)["permissions"].get(user, "read" if user else "none")

    def search_marker(self, repo: str, marker: str) -> list[Issue | Comment]:
        with self._state(write=False) as st:
            r = self._repo(st, repo)
            found: list[Issue | Comment] = [self._issue(r, repo, int(n)) for n, i in r["issues"].items()
                                            if marker in i["body"]]
            found += [Comment(c["id"], repo, c["number"], c["author"], c["body"]) for c in r["comments"]
                      if marker in c["body"]]
            return found

    def ensure_labels(self, repo: str, labels: list[dict[str, Any]]) -> None:
        with self._state() as st:
            r = self._repo(st, repo)
            for lab in labels:
                r["labels"][lab["name"]] = lab

    def ensure_webhook(self, repo: str, url: str, secret: str) -> None:
        with self._state() as st:
            hooks = self._repo(st, repo)["hooks"]
            if url not in hooks:
                hooks.append(url)

    def protect_branch(self, repo: str, branch: str, required_contexts: list[str], approvals: int) -> None:
        with self._state() as st:
            self._repo(st, repo)["protections"][branch] = {"contexts": required_contexts, "approvals": approvals,
                                                           "block_outdated": True}

    def get_file(self, repo: str, path: str, ref: str | None = None) -> str | None:
        ref = ref or self.default_branch(repo)
        proc = _git(["show", f"refs/heads/{ref}:{path}"], self.git_dir(repo), check=False)
        return proc.stdout.decode() if proc.returncode == 0 else None

    def open_files_pr(self, repo: str, branch: str, title: str, body: str, files: dict[str, str]) -> PR:
        base = self.default_branch(repo)
        if self.branch_sha(repo, branch) is None:
            _git(["branch", branch, base], self.git_dir(repo))
        self.commit_to_branch(repo, branch, dict(files), title)
        return self.ensure_pr(repo, branch, base, title, body, draft=False)

    def labels_of(self, repo: str, number: int) -> list[str]:
        with self._state(write=False) as st:
            r = self._repo(st, repo)
            item = r["issues"].get(str(number)) or r["prs"].get(str(number))
            return sorted(item["labels"])

    def comments_of(self, repo: str, number: int) -> list[dict[str, Any]]:
        with self._state(write=False) as st:
            return [c for c in self._repo(st, repo)["comments"] if c["number"] == number]


def wait(seconds: float) -> None:
    time.sleep(seconds)
