"""Forge contract (spec Section 3.7): each Section 3.6 effect, re-executed, produces exactly one result.

The `gitea` suite is opt-in: set FACTORY_TEST_GITEA_URL, FACTORY_GITEA_TOKEN and FACTORY_TEST_GITEA_REPO
(a disposable repo with a README on `main`) against `stack/compose.yaml`.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import subprocess
import time
import uuid
from pathlib import Path

import pytest

from factory.adapters.forge_fake import FakeForge
from factory.adapters.forge_gitea import GiteaForge
from factory.ports.forge import Rejected

GITEA = os.environ.get("FACTORY_TEST_GITEA_URL")


def adapters():
    yield pytest.param("fake", id="fake")
    yield pytest.param("gitea", id="gitea", marks=[pytest.mark.gitea, pytest.mark.skipif(
        not GITEA, reason="gitea suite needs FACTORY_TEST_GITEA_URL (stack/compose.yaml)")])


@pytest.fixture(params=list(adapters()))
def forge(request, tmp_path):
    if request.param == "fake":
        f = FakeForge(tmp_path / "forge", secret="s3cret")
        f.create_repo("acme/api", {"README.md": "# api\n"})
        f.ensure_labels("acme/api", [{"name": n} for n in ("a", "b", "c")])
        return f, "acme/api"
    f = GiteaForge(GITEA, secret="s3cret")
    repo = os.environ["FACTORY_TEST_GITEA_REPO"]
    f.ensure_labels(repo, [{"name": n} for n in ("a", "b", "c")])
    return f, repo


def snap_repo(tmp_path: Path, forge, repo: str) -> tuple[Path, str]:
    """A bare repo holding a commit on top of `main`, to push from."""
    work = tmp_path / f"w-{uuid.uuid4().hex[:6]}"
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update({"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"})
    subprocess.run(["git", "clone", "-q", forge.clone_url(repo), str(work)], check=True, env=env)
    (work / f"f-{uuid.uuid4().hex[:6]}.txt").write_text("x")
    subprocess.run("git add -A && git commit -qm change", shell=True, cwd=work, check=True, env=env)
    sha = subprocess.run(["git", "rev-parse", "HEAD"], cwd=work, capture_output=True, text=True).stdout.strip()
    return work / ".git", sha


def test_labels_are_set_based(forge):
    f, repo = forge
    issue = f.create_issue(repo, "labels", "body", [])
    for _ in range(2):
        f.set_labels(repo, issue.number, ["a", "b"], ["c"])
    f.set_labels(repo, issue.number, ["c"], ["a"])
    assert sorted(f.get_issue(repo, issue.number).labels) == ["b", "c"]


def test_comment_upsert_edits_in_place(forge):
    f, repo = forge
    issue = f.create_issue(repo, "comments", "body", [])
    a = f.upsert_comment(repo, issue.number, "run:plan", "v1")
    b = f.upsert_comment(repo, issue.number, "run:plan", "v2")
    comments = [cm for cm in f.list_comments(repo, issue.number) if "factory:run:plan" in cm.body]
    assert a == b and len(comments) == 1 and comments[0].body.endswith("v2")


def test_push_lease_pr_and_merge_are_idempotent(forge, tmp_path):
    f, repo = forge
    source, sha = snap_repo(tmp_path, f, repo)
    branch = f"factory/t-{uuid.uuid4().hex[:6]}"
    assert f.push(repo, branch, sha, None, source) == "pushed"
    assert f.push(repo, branch, sha, None, source) == "noop"
    assert f.push(repo, branch, sha, "0" * 40, source) == "noop"  # already there
    pr1 = f.ensure_pr(repo, branch, "main", "contract", "body", draft=True)
    pr2 = f.ensure_pr(repo, branch, "main", "contract", "body", draft=True)
    assert pr1.number == pr2.number and pr1.draft
    ready = f.update_pr(repo, pr1.number, draft=False)
    assert not ready.draft and not ready.title.startswith("WIP:")
    first = f.merge_pr(repo, pr1.number, sha, "squash", "Factory-Run: t")
    assert first.result == "merged"
    assert f.merge_pr(repo, pr1.number, sha, "squash").result == "already_merged"


def test_marker_search_finds_issues(forge):
    f, repo = forge
    marker = f"<!-- factory:incident:{uuid.uuid4().hex[:8]} -->"
    assert f.search_marker(repo, marker) == []
    issue = f.create_issue(repo, "incident", f"{marker}\nboom", [])
    # Gitea's issue indexer is eventually consistent: a new issue becomes searchable within seconds.
    deadline = time.monotonic() + 15
    while not (hits := f.search_marker(repo, marker)) and time.monotonic() < deadline:
        time.sleep(0.5)
    assert [h.number for h in hits] == [issue.number]


def test_webhook_verification(forge):
    f, repo = forge
    body = json.dumps({"repository": {"full_name": repo}}).encode()
    good = {"X-Gitea-Signature": hmac.new(b"s3cret", body, hashlib.sha256).hexdigest(), "X-Gitea-Event": "issues",
            "X-Gitea-Delivery": "d1"}
    event = f.verify_webhook(good, body)
    assert not isinstance(event, Rejected) and event.repo == repo and event.delivery_id == "d1"
    assert isinstance(f.verify_webhook({**good, "X-Gitea-Signature": "bad"}, body), Rejected)


def test_files_pr_reopened_with_new_content_updates_its_branch(forge):
    f, repo = forge
    branch = f"onboard-{uuid.uuid4().hex[:6]}"
    pr = f.open_files_pr(repo, branch, "Onboard", "body", {"ci.yml": "v: 1\n", "keep.txt": "same\n"})
    again = f.open_files_pr(repo, branch, "Onboard", "body", {"ci.yml": "v: 2\n", "keep.txt": "same\n"})
    assert again.number == pr.number
    assert f.get_file(repo, "ci.yml", ref=branch) == "v: 2\n"
    assert f.get_file(repo, "keep.txt", ref=branch) == "same\n"
