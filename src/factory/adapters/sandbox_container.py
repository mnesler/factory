"""The `container` Sandbox adapter (Docker or Podman CLI), the default (spec Section 6.4).

One long-lived container per run, the working tree bind-mounted at /work and nothing else from the host.
It runs as the daemon's UID/GID. Network is off unless allowed; an allow-list is enforced through an egress
proxy container that is the sandbox's only route out.
"""

from __future__ import annotations

import contextlib
import hashlib
import os
import shutil
import subprocess
from pathlib import Path

from factory.adapters.sandbox_none import RunProcesses, run_process, stopped_result
from factory.ports.sandbox import ExecResult, SandboxSpec


class SandboxUnavailable(RuntimeError):
    pass


def detect_runtime(preferred: str = "") -> str | None:
    for candidate in ([preferred] if preferred else []) + ["podman", "docker"]:
        if candidate and shutil.which(candidate):
            try:
                ok = subprocess.run([candidate, "info"], capture_output=True, timeout=20).returncode == 0
            except (OSError, subprocess.TimeoutExpired):
                ok = False
            if ok:
                return candidate
    return None


class ContainerSandbox:
    name = "container"

    def __init__(self, runtime: str = "", proxy_image: str = "ubuntu/squid:latest"):
        self._preferred = runtime
        self._runtime: str | None = None
        self.proxy_image = proxy_image
        self.procs = RunProcesses()

    @property
    def runtime(self) -> str:
        if self._runtime is None:
            self._runtime = detect_runtime(self._preferred)
            if self._runtime is None:
                raise SandboxUnavailable("no working container runtime (docker or podman) was found")
        return self._runtime

    @staticmethod
    def container_name(run_id: str) -> str:
        return "factory-" + hashlib.sha256(run_id.encode()).hexdigest()[:16]

    def _cli(self, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
        proc = subprocess.run([self.runtime, *args], capture_output=True, text=True)
        if check and proc.returncode != 0:
            raise SandboxUnavailable(f"{self.runtime} {' '.join(args[:2])} failed: {proc.stderr.strip()}")
        return proc

    def _running(self, name: str) -> bool:
        proc = self._cli("inspect", "-f", "{{.State.Running}}", name, check=False)
        return proc.returncode == 0 and proc.stdout.strip() == "true"

    def ensure(self, spec: SandboxSpec) -> None:
        name = self.container_name(spec.run_id)
        if self._running(name):
            return
        self._cli("rm", "-f", name, check=False)
        args = ["run", "-d", "--name", name, "--label", f"factory.run={spec.run_id}",
                "-v", work_mount(spec.work_dir), "-w", "/work", "-e", "HOME=/tmp/home"]
        if self.runtime == "podman":
            args += ["--userns=keep-id"]
        elif hasattr(os, "getuid"):  # Docker Desktop on Windows has no host uid to map
            args += ["--user", f"{os.getuid()}:{os.getgid()}"]
        args += self._network_args(spec)
        for port in spec.publish:
            args += ["-p", f"127.0.0.1::{port}"]
        args += [spec.image, "sleep", "infinity"]
        self._cli(*args)
        self._cli("exec", name, "mkdir", "-p", "/tmp/home", check=False)

    def host_port(self, run_id: str, port: int) -> int | None:
        """The 127.0.0.1 port the host reaches the container's `port` on, None if it was not published."""
        proc = self._cli("port", self.container_name(run_id), f"{port}/tcp", check=False)
        lines = proc.stdout.strip().splitlines() if proc.returncode == 0 else []
        found = lines[0].rsplit(":", 1)[-1] if lines else ""
        return int(found) if found.isdigit() else None

    def _network_args(self, spec: SandboxSpec) -> list[str]:
        net = spec.network
        if net == "on":
            return []
        if net == "off" or not net:
            return ["--network", "none"]
        # Allow-list: an internal network whose only egress is a filtering proxy.
        name = self.container_name(spec.run_id)
        netname = f"{name}-net"
        proxy = f"{name}-proxy"
        if self._cli("network", "inspect", netname, check=False).returncode != 0:
            self._cli("network", "create", "--internal", netname)
        if not self._running(proxy):
            self._cli("rm", "-f", proxy, check=False)
            conf = proxy_config(list(net))
            conf_path = spec.work_dir.parent / "squid.conf"
            conf_path.write_text(conf)
            self._cli("run", "-d", "--name", proxy, "-v", f"{conf_path}:/etc/squid/squid.conf:ro,z",
                      self.proxy_image)
            self._cli("network", "connect", "--alias", "egress-proxy", netname, proxy)
        return ["--network", netname, "-e", "HTTP_PROXY=http://egress-proxy:3128",
                "-e", "HTTPS_PROXY=http://egress-proxy:3128", "-e", "http_proxy=http://egress-proxy:3128",
                "-e", "https_proxy=http://egress-proxy:3128"]

    async def exec(self, spec: SandboxSpec, command: str, timeout_ms: int = 120_000) -> ExecResult:
        self.ensure(spec)
        name = self.container_name(spec.run_id)
        secs = max(1, (timeout_ms + 999) // 1000)
        # `timeout` signals the command's process group: SIGTERM, then SIGKILL 2 s later.
        argv = [self.runtime, "exec", "-w", "/work", name, "timeout", "-k", "2", str(secs), "sh", "-c", command]
        if spec.run_id in self.procs.stopped:
            return stopped_result()
        result = await run_process(argv, None, {"PATH": os.environ.get("PATH", "/usr/bin:/bin")},
                                   timeout_ms + 10_000, procs=self.procs, run_id=spec.run_id)
        if result.exit_code == 124 and not result.timed_out:
            result.timed_out = True
            result.output += (f"\n[Command timed out after {timeout_ms} ms and was terminated. "
                              "If it needs longer, re-run it with a larger timeout_ms (max 600000).]")
        return result

    def interrupt(self, run_id: str) -> None:
        # Ending the `exec` client leaves its command running in the container, so signal everything in it but init.
        self.procs.interrupt(run_id)
        with contextlib.suppress(Exception):
            self._cli("exec", self.container_name(run_id), "kill", "-TERM", "-1", check=False)

    def teardown(self, run_id: str) -> None:
        self.procs.forget(run_id)
        name = self.container_name(run_id)
        try:
            self._cli("rm", "-f", name, f"{name}-proxy", check=False)
            self._cli("network", "rm", f"{name}-net", check=False)
        except SandboxUnavailable:
            pass


def proxy_config(hosts: list[str]) -> str:
    domains = " ".join(hosts)
    return (
        "http_port 3128\n"
        f"acl allowed dstdomain {domains}\n"
        "acl SSL_ports port 443\n"
        "acl CONNECT method CONNECT\n"
        "http_access deny CONNECT !SSL_ports\n"
        "http_access allow allowed\n"
        "http_access deny all\n"
        "cache deny all\n"
    )


def work_mount(path: Path) -> str:
    # `z` relabels the directory for SELinux (Fedora): without it the container is denied access to its own /work.
    # It is ignored where SELinux is off.
    return f"{path}:/work:rw,z"
