"""The `git` Workspace adapter (spec Section 6).

Each run has a working tree (a normal clone the agent may use) and a bare snapshot repository that
only the daemon touches, operated on as `git --git-dir=snap.git --work-tree=work`.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from pathlib import Path

from factory.adapters import _flock
from factory.domain.truncation import OUTPUT_DIR
from factory.ports.workspace import MergeResult, RunPaths

GIT_ENV = {
    "GIT_AUTHOR_NAME": "Factory",
    "GIT_AUTHOR_EMAIL": "factory@localhost",
    "GIT_COMMITTER_NAME": "Factory",
    "GIT_COMMITTER_EMAIL": "factory@localhost",
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_TERMINAL_PROMPT": "0",
}
EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"


class GitError(RuntimeError):
    pass


def run_git(args: list[str], cwd: Path | None = None, env: dict[str, str] | None = None,
            input: bytes | None = None, check: bool = True) -> subprocess.CompletedProcess[bytes]:
    base = {k: v for k, v in os.environ.items()
            if k not in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY")}
    full_env = {**base, **GIT_ENV, **(env or {})}
    proc = subprocess.run(["git", *args], cwd=cwd, env=full_env, input=input, capture_output=True)
    if check and proc.returncode != 0:
        raise GitError(f"git {' '.join(args)} failed ({proc.returncode}): {proc.stderr.decode(errors='replace')}")
    return proc


class GitWorkspace:
    def __init__(self, home: Path):
        self.home = home
        self.runs_dir = home / "runs"
        self.mirrors_dir = home / "repos"

    # ---- layout
    def paths(self, run_id: str) -> RunPaths:
        safe = run_id.replace("/", "_")
        root = self.runs_dir / safe
        # Every caller may rmtree this root, so it must be a direct child of runs/ ('..' is FACTORY_HOME).
        if not safe or set(safe) == {"."} or root.resolve().parent != self.runs_dir.resolve():
            raise ValueError(f"invalid run ID {run_id!r}")
        return RunPaths(root=root, work=root / "work", snap=root / "snap.git")

    def exists(self, run_id: str) -> bool:
        p = self.paths(run_id)
        return p.work.exists() and p.snap.exists()

    def _snap(self, run_id: str, args: list[str], input: bytes | None = None, check: bool = True,
              index: Path | None = None) -> subprocess.CompletedProcess[bytes]:
        p = self.paths(run_id)
        env = {"GIT_DIR": str(p.snap), "GIT_WORK_TREE": str(p.work)}
        if index:
            env["GIT_INDEX_FILE"] = str(index)
        return run_git(args, cwd=p.work, env=env, input=input, check=check)

    def _out(self, run_id: str, args: list[str]) -> str:
        return self._snap(run_id, args).stdout.decode().strip()

    # ---- creation
    def init_standalone(self, run_id: str, repo: Path | None, branch: str) -> str:
        p = self.paths(run_id)
        if self.exists(run_id):
            return self._recorded_base(run_id)
        self._reset_dirs(p)
        if repo is None:
            run_git(["init", "-q", "-b", "main", str(p.work)])
            run_git(["commit", "-q", "--allow-empty", "-m", "Initial commit"], cwd=p.work)
        else:
            run_git(["clone", "-q", "--local", "--no-hardlinks", str(repo), str(p.work)])
        run_git(["checkout", "-q", "-B", branch], cwd=p.work)
        return self._init_snap(run_id)

    def init_forge(self, run_id: str, mirror_url: str, mirror_key: str, base_branch: str, branch: str) -> str:
        p = self.paths(run_id)
        if self.exists(run_id):
            return self._recorded_base(run_id)
        mirror = self._fetch_mirror(mirror_url, mirror_key)
        self._reset_dirs(p)
        run_git(["clone", "-q", "--no-hardlinks", "--branch", base_branch, str(mirror), str(p.work)])
        run_git(["remote", "set-url", "origin", "file:///dev/null"], cwd=p.work)
        run_git(["checkout", "-q", "-B", branch], cwd=p.work)
        return self._init_snap(run_id)

    def fetch_base(self, run_id: str, mirror_url: str, mirror_key: str, base_branch: str) -> str:
        mirror = self._fetch_mirror(mirror_url, mirror_key)
        sha = run_git(["rev-parse", f"refs/heads/{base_branch}"], env={"GIT_DIR": str(mirror)}).stdout.decode().strip()
        self._snap(run_id, ["fetch", "-q", str(mirror), f"+refs/heads/{base_branch}:refs/factory/base"])
        return sha

    def _fetch_mirror(self, url: str, key: str) -> Path:
        mirror = self.mirrors_dir / f"{key}.git"
        mirror.parent.mkdir(parents=True, exist_ok=True)
        # Runs of one repo share its mirror; two fetches at once fail to lock its refs.
        with open(mirror.with_suffix(".lock"), "a+") as lock:
            _flock.lock_exclusive(lock)
            if not mirror.exists():
                run_git(["clone", "-q", "--mirror", url, str(mirror)])
            else:
                run_git(["remote", "set-url", "origin", url], env={"GIT_DIR": str(mirror)})
                run_git(["fetch", "-q", "--prune", "origin"], env={"GIT_DIR": str(mirror)})
        return mirror

    def _reset_dirs(self, p: RunPaths) -> None:
        if p.root.exists():
            shutil.rmtree(p.root)
        p.root.mkdir(parents=True)

    def _init_snap(self, run_id: str) -> str:
        p = self.paths(run_id)
        run_git(["init", "-q", "--bare", str(p.snap)])
        run_git(["config", "core.bare", "false"], env={"GIT_DIR": str(p.snap)})
        # Objects come from the working clone; afterwards the snapshot repo is self-contained.
        self._snap(run_id, ["fetch", "-q", str(p.work), "+HEAD:refs/factory/base"])
        base = self._out(run_id, ["rev-parse", "refs/factory/base"])
        self._snap(run_id, ["update-ref", "refs/factory/head", base])
        self._snap(run_id, ["update-ref", "refs/factory/start", base])
        self._snap(run_id, ["update-ref", "--no-deref", "HEAD", base])
        self._snap(run_id, ["read-tree", base])
        return base

    def _recorded_base(self, run_id: str) -> str:
        return self._out(run_id, ["rev-parse", "refs/factory/start"])

    # ---- snapshot and restore (Sections 6.2, 6.3)
    def restore(self, run_id: str, sha: str, clean_exclude: list[str]) -> None:
        head = self._snap(run_id, ["rev-parse", "-q", "--verify", "refs/factory/head"], check=False)
        cur = self._snap(run_id, ["rev-parse", "-q", "--verify", "HEAD"], check=False)
        if (head.stdout.decode().strip() == sha and cur.stdout.decode().strip() == sha):
            status = self._snap(run_id, ["status", "--porcelain", "--untracked-files=all"]).stdout
            if not status.strip():
                return
        self._snap(run_id, ["reset", "-q", "--hard", sha])
        args = ["clean", "-q", "-f", "-d", "-x", "-e", ".git", "-e", OUTPUT_DIR]
        for ex in clean_exclude:
            args += ["-e", ex]
        self._snap(run_id, args)

    def snapshot(self, run_id: str, base_sha: str, message: str) -> str:
        return self.commit_worktree(run_id, base_sha, message, move_head=True)

    def _ignore_output_dir(self, run_id: str) -> None:
        exclude = self.paths(run_id).snap / "info" / "exclude"
        line = OUTPUT_DIR + "/"
        if not exclude.exists() or line not in exclude.read_text().splitlines():
            exclude.parent.mkdir(parents=True, exist_ok=True)
            with open(exclude, "a") as f:
                f.write(line + "\n")

    def commit_worktree(self, run_id: str, parent: str, message: str, move_head: bool = True) -> str:
        self._ignore_output_dir(run_id)
        self._snap(run_id, ["add", "-A"])
        tree = self._out(run_id, ["write-tree"])
        if tree == self.tree_of(run_id, parent):
            sha = parent
        else:
            sha = self._out(run_id, ["commit-tree", tree, "-p", parent, "-m", message])
        if move_head:
            self._snap(run_id, ["update-ref", "refs/factory/head", sha])
            self._snap(run_id, ["update-ref", "--no-deref", "HEAD", sha])
        return sha

    def tree_of(self, run_id: str, sha: str) -> str:
        return self._out(run_id, ["rev-parse", f"{sha}^{{tree}}"])

    # ---- reading history
    def files_at(self, run_id: str, sha: str) -> list[str]:
        out = self._snap(run_id, ["ls-tree", "-r", "-z", "--name-only", sha]).stdout.decode()
        return [f for f in out.split("\0") if f]

    def blobs_at(self, run_id: str, sha: str, paths: list[str]) -> dict[str, str | None]:
        result: dict[str, str | None] = {p: None for p in paths}
        if not paths:
            return result
        out = self._snap(run_id, ["ls-tree", "-r", "-z", sha]).stdout.decode()
        wanted = set(paths)
        for entry in out.split("\0"):
            if not entry:
                continue
            meta, _, path = entry.partition("\t")
            if path in wanted:
                result[path] = meta.split()[2]
        return result

    def read_at(self, run_id: str, sha: str, path: str) -> bytes | None:
        proc = self._snap(run_id, ["show", f"{sha}:{path}"], check=False)
        return proc.stdout if proc.returncode == 0 else None

    def changed_paths(self, run_id: str, a: str, b: str) -> list[str]:
        out = self._snap(run_id, ["diff", "--name-only", "-z", "--no-renames", a, b]).stdout.decode()
        return sorted(f for f in out.split("\0") if f)

    def diff(self, run_id: str, a: str, b: str, exclude: list[str] | None = None) -> str:
        args = ["diff", "--no-color", "--no-renames", a, b, "--", "."]
        for ex in exclude or []:
            args.append(f":(exclude,literal){ex}")
        return self._snap(run_id, args).stdout.decode(errors="replace")

    def log_subjects(self, run_id: str, sha: str, n: int = 10) -> list[str]:
        p = self.paths(run_id)
        proc = run_git(["log", f"-{n}", "--format=%s"], cwd=p.work, check=False)
        return proc.stdout.decode(errors="replace").splitlines() if proc.returncode == 0 else []

    def head(self, run_id: str) -> str | None:
        proc = self._snap(run_id, ["rev-parse", "-q", "--verify", "refs/factory/head"], check=False)
        return proc.stdout.decode().strip() or None

    def log(self, run_id: str, base: str, head: str, limit: int = 200) -> list[dict[str, object]]:
        out = self._snap(run_id, ["-c", "core.quotePath=false", "log", "--topo-order", f"-{limit}", "--no-renames",
                                  "--numstat", "--summary", "--format=%x1e%H%x1f%P%x1f%cI%x1f%s",
                                  f"{base}..{head}"]).stdout.decode(errors="replace")
        commits: list[dict[str, object]] = []
        for record in out.split("\x1e")[1:]:
            header, _, body = record.partition("\n")
            sha, parents, at, subject = header.split("\x1f", 3)
            commits.append({"sha": sha, "parents": parents.split(), "at": at, "subject": subject,
                            "files": _parse_stat(body)})
        return commits

    def diff_stat(self, run_id: str, a: str, b: str) -> list[dict[str, object]]:
        out = self._snap(run_id, ["-c", "core.quotePath=false", "diff", "--no-renames", "--numstat", "--summary",
                                  a, b]).stdout.decode(errors="replace")
        return _parse_stat(out)

    def merge_base_is(self, run_id: str, ancestor: str, sha: str) -> bool:
        return self._snap(run_id, ["merge-base", "--is-ancestor", ancestor, sha], check=False).returncode == 0

    # ---- overlay and merge
    def overlay(self, run_id: str, lock_sha: str, paths: list[str], absent: list[str]) -> None:
        p = self.paths(run_id)
        present = self.blobs_at(run_id, lock_sha, paths)
        for path, blob in present.items():
            target = p.work / path
            if blob is None:
                if target.is_file() or target.is_symlink():
                    target.unlink()
                continue
            data = self._snap(run_id, ["cat-file", "blob", blob]).stdout
            target.parent.mkdir(parents=True, exist_ok=True)
            if target.is_symlink():
                target.unlink()
            target.write_bytes(data)
        for path in absent:
            target = p.work / path
            if target.is_file() or target.is_symlink():
                target.unlink()

    def merge(self, run_id: str, ours: str, theirs: str, message: str) -> MergeResult:
        proc = self._snap(run_id, ["merge-tree", "--write-tree", "--name-only", "--no-messages", ours, theirs],
                          check=False)
        lines = proc.stdout.decode().splitlines()
        if proc.returncode == 0:
            tree = lines[0].strip()
            sha = self._out(run_id, ["commit-tree", tree, "-p", ours, "-p", theirs, "-m", message])
            return MergeResult(sha, [])
        if proc.returncode == 1:
            tree = lines[0].strip()
            conflicts = sorted({ln.strip() for ln in lines[1:] if ln.strip()})
            marked = self._out(run_id, ["commit-tree", tree, "-p", ours, "-p", theirs, "-m", f"{message} (conflicted)"])
            return MergeResult(None, conflicts, marked)
        raise GitError(proc.stderr.decode(errors="replace"))

    # ---- delivery
    def export_patch(self, run_id: str, base: str, sha: str) -> str:
        return self._snap(run_id, ["diff", "--binary", "--no-color", base, sha]).stdout.decode(errors="replace")

    def export_to_repo(self, run_id: str, sha: str, target: Path, branch: str) -> None:
        p = self.paths(run_id)
        run_git(["fetch", "-q", str(p.snap), f"+{sha}:refs/heads/{branch}"], cwd=target,
                env={"GIT_DIR": str(target / ".git")} if (target / ".git").exists() else None)

    def push(self, run_id: str, url: str, branch: str, sha: str, expected_sha: str | None) -> str:
        current = self.remote_sha(run_id, url, branch)
        if current == sha:
            return "noop"
        if current != expected_sha:
            return "rejected"
        lease = f"--force-with-lease=refs/heads/{branch}:{expected_sha or ''}"
        proc = self._snap(run_id, ["push", "-q", lease, url, f"{sha}:refs/heads/{branch}"], check=False)
        if proc.returncode != 0:
            if self.remote_sha(run_id, url, branch) == sha:
                return "noop"
            return "rejected"
        return "pushed"

    def remote_sha(self, run_id: str, url: str, branch: str) -> str | None:
        proc = self._snap(run_id, ["ls-remote", url, f"refs/heads/{branch}"], check=False)
        line = proc.stdout.decode().strip()
        return line.split()[0] if line else None

    def fetch_sha(self, run_id: str, url: str, branch: str) -> str | None:
        proc = self._snap(run_id, ["fetch", "-q", url, f"+refs/heads/{branch}:refs/factory/remote"], check=False)
        if proc.returncode != 0:
            return None
        return self._out(run_id, ["rev-parse", "refs/factory/remote"])

    def remove(self, run_id: str) -> None:
        p = self.paths(run_id)
        if p.root.exists():
            shutil.rmtree(p.root, ignore_errors=True)


def _parse_stat(text: str) -> list[dict[str, object]]:
    """Parse `--numstat --summary` output into per-file rows, sorted by path."""
    files: dict[str, dict[str, object]] = {}
    for line in text.splitlines():
        if "\t" in line:
            adds, dels, path = line.split("\t", 2)
            files[path] = {"path": path, "status": "M", "additions": None if adds == "-" else int(adds),
                           "deletions": None if dels == "-" else int(dels)}
        elif line.startswith((" create mode ", " delete mode ")):
            path = line.split(" ", 4)[4]
            if path in files:
                files[path]["status"] = "A" if line.startswith(" create") else "D"
    return [files[k] for k in sorted(files)]


def make_temp_index() -> Path:
    fd, name = tempfile.mkstemp(prefix="factory-index-")
    os.close(fd)
    os.unlink(name)
    return Path(name)
