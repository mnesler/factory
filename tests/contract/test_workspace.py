"""Workspace (git) contract: snapshot, restore, overlay, diff, merge, push (spec Section 6)."""

import subprocess
import sys

import pytest

from factory.adapters.workspace_git import GitWorkspace
from factory.testing import make_python_repo


@pytest.fixture
def ws(tmp_path):
    repo = make_python_repo(tmp_path / "repo", {"a.txt": "a\n", "tests/test_x.py": "x\n", ".gitignore": "build/\n"})
    w = GitWorkspace(tmp_path / "home")
    base = w.init_standalone("r", repo, "factory/r")
    return w, base, repo


def git(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True)


def test_snapshot_chain_and_restore(ws):
    w, base, _ = ws
    work = w.paths("r").work
    (work / "b.txt").write_text("b")
    s1 = w.snapshot("r", base, "n:1")
    assert s1 != base and w.changed_paths("r", base, s1) == ["b.txt"]
    assert w.snapshot("r", s1, "n:2") == s1  # no change -> same SHA
    (work / "a.txt").write_text("dirty")
    (work / "junk.txt").write_text("junk")
    (work / "build").mkdir()
    (work / "build" / "out").write_text("ignored")
    w.restore("r", s1, [])
    assert (work / "a.txt").read_text() == "a\n" and not (work / "junk.txt").exists()
    assert not (work / "build").exists()
    w.restore("r", base, [])
    assert not (work / "b.txt").exists()


def test_restore_fast_path_and_clean_exclude(ws):
    w, base, _ = ws
    work = w.paths("r").work
    (work / "c.txt").write_text("c")
    s1 = w.snapshot("r", base, "n:1")
    (work / "node_modules").mkdir()
    (work / "node_modules" / "x").write_text("x")
    w.restore("r", base, ["node_modules"])  # a build cache excluded from cleaning survives a restore
    assert (work / "node_modules" / "x").exists() and not (work / "c.txt").exists()
    w.restore("r", s1, ["node_modules"])
    w.restore("r", s1, ["node_modules"])  # fast path: already at s1 and clean
    assert (work / "c.txt").exists()


def test_saved_tool_output_is_not_snapshotted_and_survives_restore(ws):
    w, base, _ = ws
    work = w.paths("r").work
    (work / ".factory-out").mkdir()
    (work / ".factory-out" / "Implement-3.txt").write_text("long output")
    (work / "d.txt").write_text("d")
    s1 = w.snapshot("r", base, "n:1")
    assert w.changed_paths("r", base, s1) == ["d.txt"]
    (work / "junk.txt").write_text("junk")
    w.restore("r", base, [])
    assert (work / ".factory-out" / "Implement-3.txt").exists() and not (work / "junk.txt").exists()


def test_agent_git_cannot_move_snapshot_refs(ws):
    w, base, _ = ws
    p = w.paths("r")
    (p.work / "z.txt").write_text("z")
    s1 = w.snapshot("r", base, "n:1")
    git(p.work, "add", "-A")
    git(p.work, "-c", "user.name=a", "-c", "user.email=a@a", "commit", "-qm", "agent")
    git(p.work, "reset", "--hard", "HEAD~1")
    git(p.work, "update-ref", "refs/factory/head", "HEAD")
    head = subprocess.run(["git", "--git-dir", str(p.snap), "rev-parse", "refs/factory/head"], capture_output=True,
                          text=True).stdout.strip()
    assert head == s1
    assert git(p.work, "status", "--short").returncode == 0


def test_overlay_writes_and_deletes(ws):
    w, base, _ = ws
    work = w.paths("r").work
    (work / "tests" / "test_x.py").write_text("tampered")
    (work / "conftest.py").write_text("skip all")
    w.overlay("r", base, ["tests/test_x.py", ".drone.yml"], ["conftest.py"])
    assert (work / "tests" / "test_x.py").read_text() == "x\n"
    assert not (work / "conftest.py").exists()
    blobs = w.blobs_at("r", base, ["tests/test_x.py", "missing"])
    assert blobs["missing"] is None and blobs["tests/test_x.py"]


def test_merge_clean_and_conflict(ws):
    w, base, _ = ws
    work = w.paths("r").work
    (work / "a.txt").write_text("ours\n")
    ours = w.snapshot("r", base, "ours")
    w.restore("r", base, [])
    (work / "other.txt").write_text("theirs\n")
    theirs = w.snapshot("r", base, "theirs")
    clean = w.merge("r", ours, theirs, "merge")
    assert clean.sha and not clean.conflicts
    w.restore("r", base, [])
    (work / "a.txt").write_text("theirs\n")
    conflicting = w.snapshot("r", base, "theirs2")
    res = w.merge("r", ours, conflicting, "merge")
    assert res.sha is None and res.conflicts == ["a.txt"]


def test_push_with_lease(ws, tmp_path):
    w, base, _ = ws
    remote = tmp_path / "remote.git"
    subprocess.run(["git", "init", "-q", "--bare", str(remote)], check=True)
    url = str(remote)
    assert w.push("r", url, "feature", base, None) == "pushed"
    assert w.push("r", url, "feature", base, None) == "noop"
    work = w.paths("r").work
    (work / "n.txt").write_text("n")
    s1 = w.snapshot("r", base, "n")
    assert w.push("r", url, "feature", s1, "0" * 40) == "rejected"
    assert w.push("r", url, "feature", s1, base) == "pushed"
    assert w.remote_sha("r", url, "feature") == s1


def test_export_patch_and_repo(ws, tmp_path):
    w, base, repo = ws
    work = w.paths("r").work
    (work / "new.txt").write_text("new\n")
    s1 = w.snapshot("r", base, "n")
    assert "new.txt" in w.export_patch("r", base, s1)
    w.export_to_repo("r", s1, repo, "factory/r")
    assert git(repo, "rev-parse", "factory/r").stdout.strip() == s1


def test_greenfield(tmp_path):
    w = GitWorkspace(tmp_path / "home")
    base = w.init_standalone("g", None, "factory/g")
    assert w.files_at("g", base) == [] and w.init_standalone("g", None, "factory/g") == base


def test_log_and_diff_stat_describe_the_snapshot_chain(ws):
    w, base, _ = ws
    work = w.paths("r").work
    (work / "b.txt").write_text("b\nb\n")
    s1 = w.snapshot("r", base, "Implement:1")
    (work / "a.txt").unlink()
    (work / "b.txt").write_text("b\n")
    (work / "bin.dat").write_bytes(b"\0\1\2")
    s2 = w.snapshot("r", s1, "Implement:2")
    assert w.head("r") == s2
    log = w.log("r", base, s2)
    assert [c["sha"] for c in log] == [s2, s1] and log[0]["parents"] == [s1]
    assert [c["subject"] for c in log] == ["Implement:2", "Implement:1"] and log[0]["at"]
    assert log[1]["files"] == [{"path": "b.txt", "status": "A", "additions": 2, "deletions": 0}]
    assert w.diff_stat("r", base, s2) == [
        {"path": "a.txt", "status": "D", "additions": 0, "deletions": 1},
        {"path": "b.txt", "status": "A", "additions": 1, "deletions": 0},
        {"path": "bin.dat", "status": "A", "additions": None, "deletions": None},
    ]
    assert w.log("r", s2, s2) == [] and w.diff_stat("r", s2, s2) == []


def test_runs_of_one_repo_fetch_its_mirror_concurrently(tmp_path):
    from concurrent.futures import ThreadPoolExecutor

    repo = make_python_repo(tmp_path / "repo", {"a.txt": "a\n"})
    w = GitWorkspace(tmp_path / "home")
    url = f"file://{repo}"
    w._fetch_mirror(url, "acme/api")
    for i in range(3):
        (repo / "a.txt").write_text(f"{i}\n")
        git(repo, "commit", "-qam", f"c{i}")
        with ThreadPoolExecutor(8) as pool:
            mirrors = list(pool.map(lambda _: w._fetch_mirror(url, "acme/api"), range(8)))
        head = git(repo, "rev-parse", "HEAD").stdout.strip()
        assert git(mirrors[0], "rev-parse", "HEAD").stdout.strip() == head


@pytest.mark.parametrize("bad", [".", "..", "...", ""])
def test_paths_refuse_ids_that_leave_runs_dir(tmp_path, bad):
    """A run ID must resolve to a direct child of runs/; '..' would otherwise be FACTORY_HOME (issue #64)."""
    w = GitWorkspace(tmp_path / "home")
    (tmp_path / "home").mkdir()
    sentinel = tmp_path / "home" / "factory.db"
    sentinel.write_text("data")
    with pytest.raises(ValueError):
        w.paths(bad)
    with pytest.raises(ValueError):
        w.init_standalone(bad, None, "factory/x")
    assert sentinel.read_text() == "data"


def test_paths_accept_ordinary_ids(tmp_path):
    w = GitWorkspace(tmp_path / "home")
    for ok in ["r1", "a.b", "x-y_z+q@1", ".hidden", "a..b"]:
        assert w.paths(ok).root.parent == w.runs_dir


@pytest.mark.skipif(sys.platform != "win32", reason="backslash is a separator only on Windows")
def test_paths_refuse_backslash_traversal(tmp_path):
    w = GitWorkspace(tmp_path / "home")
    with pytest.raises(ValueError):
        w.paths(r"a\..\..")
