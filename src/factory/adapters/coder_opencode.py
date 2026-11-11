"""The `opencode` Coder adapter: `opencode serve` inside the run's sandbox container, driven over HTTP.

The container is the one `ContainerSandbox` keeps for the run, so the agent sees /work and nothing else. The host's
opencode binary is copied into the container, a server is started per node with the permission rules for that node, and
the structured result comes back through OpenCode's `json_schema` response format. Nothing here retries: a session that
fails or hangs is aborted and reported, and Factory decides what to do next.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any

import httpx

from factory.adapters.sandbox_container import ContainerSandbox, SandboxUnavailable
from factory.ports.coder import AGENT_PORT, CoderAttempt, CoderRequest, CoderResult, CoderTool, OnTool

log = logging.getLogger("factory.coder.opencode")

PORT = AGENT_PORT
GUEST_DIR = "/tmp/home"  # the sandbox's HOME, writable by the run's user
GUEST_BIN = f"{GUEST_DIR}/opencode"
PID_FILE = f"{GUEST_DIR}/opencode.pid"

# Git subcommands that rewrite history or the branch: Factory snapshots the work tree and owns the branch.
GIT_HISTORY = ("commit", "push", "pull", "rebase", "reset", "merge", "cherry-pick", "revert", "am", "tag", "stash",
               "switch")
# How many times the agent is asked for its reply: the first time, then once for each thing wrong with it.
ATTEMPTS = 3
ATTEMPT_CHARS = 2000  # of each final reply kept for the run record
# OpenCode's own structured output forces a tool call, which Anthropic refuses for models with mandatory reasoning
# (Sonnet 5.5), so the agent ends with a JSON reply that is checked here.
FINAL_REPLY = (
    "## Final reply\nWhen you are done, reply with only a JSON object that matches this JSON Schema: no prose and no "
    "code fence. There is no `final_result` tool; ignore any instruction to call one.\n\n{schema}")
# Our tool names for OpenCode's, so events look the same whichever engine ran the node.
TOOL_NAMES = {"read": "read_file", "write": "write_file", "edit": "edit_file", "patch": "edit_file",
              "apply_patch": "edit_file", "bash": "shell", "list": "list_dir"}


def find_binary(configured: str = "") -> str:
    for candidate in (configured, shutil.which("opencode") or "", str(Path("~/.opencode/bin/opencode").expanduser())):
        if candidate and Path(candidate).is_file():
            return candidate
    raise SandboxUnavailable("the opencode binary was not found: set [coder] opencode_bin")


def server_config(req: CoderRequest) -> dict[str, Any]:
    """OpenCode config for one node. Every permission is allow or deny: an `ask` would wait for a human forever."""
    return {
        "$schema": "https://opencode.ai/config.json",
        "autoupdate": False,
        "share": "disabled",
        # Factory pins models by dated slug, which OpenCode's catalog does not list: declare the node's model.
        "provider": {"openrouter": {"models": {req.model: {"name": req.model, **(
            {"cost": req.prices} if req.prices else {}), **(
            {"options": {"provider": req.routing}} if req.routing else {})}}}},
        "permission": {
            "question": "deny",  # the agent asking a human, who is not there
            "doom_loop": "deny",
            "external_directory": "deny",
            "read": {"*": "allow", "*.env": "deny", "*.env.*": "deny", "*.env.example": "allow"},
            "bash": {"*": "allow", **{f"git {sub}*": "deny" for sub in GIT_HISTORY}},
            "edit": {"*": "allow", **{p: "deny" for p in req.deny_edit}},
        },
    }


def extract_json(text: str) -> tuple[dict[str, Any] | None, str | None]:
    """The JSON object in an agent's reply (bare, fenced, or inside a little prose) or what is wrong with the reply."""
    body = text.strip()
    if fenced := re.fullmatch(r"```(?:json)?\s*(.*?)\s*```", body, re.S):
        body = fenced.group(1)
    try:
        obj = json.loads(body)
    except ValueError:
        start, end = body.find("{"), body.rfind("}")
        if start < 0 or end <= start:
            return None, "the reply holds no JSON object"
        try:
            obj = json.loads(body[start:end + 1])
        except ValueError as exc:
            return None, f"the reply is not valid JSON ({exc})"
    return (obj, None) if isinstance(obj, dict) else (None, "the reply is not a JSON object")


def reply_text(reply: dict[str, Any]) -> str:
    return "".join(str(p.get("text") or "") for p in reply.get("parts") or [] if p.get("type") == "text")


def tool_from_part(part: dict[str, Any]) -> CoderTool | None:
    """A finished tool call from a message part, None while it is still pending or running."""
    state = part.get("state") or {}
    if part.get("type") != "tool" or state.get("status") not in ("completed", "error"):
        return None
    name = str(part.get("tool") or "")
    t = state.get("time") or {}
    ms = int(t["end"] - t["start"]) if "start" in t and "end" in t else None
    failed = state.get("status") == "error"
    return CoderTool(tool=TOOL_NAMES.get(name, name), args=state.get("input") or {},
                     output=str(state.get("error") if failed else state.get("output") or ""),
                     error=failed or bool((state.get("metadata") or {}).get("exit") not in (None, 0)),
                     duration_ms=ms)


def usage_of(infos: list[dict[str, Any]]) -> tuple[dict[str, int], float]:
    """Tokens and cost over the session's assistant messages (`info` objects). Cached input counts as input."""
    tokens = {"input": 0, "output": 0, "requests": 0}
    cost = 0.0
    for info in infos:
        if info.get("role") != "assistant":
            continue
        t = info.get("tokens") or {}
        cache = t.get("cache") or {}
        tokens["input"] += int(t.get("input") or 0) + int(cache.get("read") or 0) + int(cache.get("write") or 0)
        tokens["output"] += int(t.get("output") or 0)
        tokens["requests"] += 1
        cost += float(info.get("cost") or 0)
    return tokens, cost


class OpenCodeCoder:
    name = "opencode"
    needs_container = True

    def __init__(self, sandbox: ContainerSandbox, binary: str = ""):
        self.sandbox = sandbox
        self.binary = binary

    # ---- the container

    def _docker(self, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
        return self.sandbox._cli(*args, check=check)

    def _install(self, name: str) -> None:
        if self._docker("exec", name, "test", "-x", GUEST_BIN, check=False).returncode == 0:
            return
        self._docker("exec", name, "mkdir", "-p", GUEST_DIR)
        self._docker("cp", find_binary(self.binary), f"{name}:{GUEST_BIN}")

    def _start(self, run_id: str, name: str, config: dict[str, Any]) -> str:
        """Start the server in the container and return its base URL."""
        self._stop(name)
        script = (f"echo $$ > {PID_FILE}; "
                  f"exec {GUEST_BIN} serve --hostname 0.0.0.0 --port {PORT} >{GUEST_DIR}/oc.log 2>&1")
        env = ["-e", f"HOME={GUEST_DIR}", "-e", f"OPENCODE_CONFIG_CONTENT={json.dumps(config)}"]
        if os.environ.get("OPENROUTER_API_KEY"):
            # Documented exception to "no credentials in the sandbox" (spec 3.5, issue #71): agent commands inherit
            # this and the container has network access, so use a dedicated, spend-limited key.
            log.warning("run %s: passing OPENROUTER_API_KEY into the sandbox for the opencode engine", run_id)
            env += ["-e", "OPENROUTER_API_KEY"]  # by name: the value stays out of the process list
        self._docker("exec", "-d", *env, name, "sh", "-c", script)
        host_port = self.sandbox.host_port(run_id, PORT)
        if host_port is None:
            raise SandboxUnavailable("the sandbox container does not publish the agent port: it was created without "
                                     f"[coder] engine = \"opencode\"; remove container {name} and start the node again")
        return f"http://127.0.0.1:{host_port}"

    def _stop(self, name: str) -> None:
        kill = f"[ -f {PID_FILE} ] && kill $(cat {PID_FILE}) 2>/dev/null; rm -f {PID_FILE}"
        self._docker("exec", name, "sh", "-c", kill, check=False)

    # ---- the session

    async def run(self, req: CoderRequest, on_tool: OnTool) -> CoderResult:
        name = self.sandbox.container_name(req.run_id)
        await asyncio.to_thread(self.sandbox.ensure, req.sandbox)
        await asyncio.to_thread(self._install, name)
        base = await asyncio.to_thread(self._start, req.run_id, name, server_config(req))
        try:
            async with httpx.AsyncClient(base_url=base, timeout=httpx.Timeout(30.0, read=None)) as http:
                await self._wait_healthy(http)
                return await self._session(http, req, on_tool)
        finally:
            await asyncio.to_thread(self._stop, name)

    @staticmethod
    async def _wait_healthy(http: httpx.AsyncClient) -> None:
        deadline = time.monotonic() + 60
        while True:
            try:
                if (await http.get("/global/health", timeout=3)).json().get("healthy"):
                    return
            except (httpx.HTTPError, ValueError):
                pass
            if time.monotonic() > deadline:
                raise SandboxUnavailable("the agent server in the sandbox did not come up in 60 s")
            await asyncio.sleep(0.5)

    async def _session(self, http: httpx.AsyncClient, req: CoderRequest, on_tool: OnTool) -> CoderResult:
        created = await http.post("/session", json={"title": f"{req.run_id}/{req.node_id}"})
        sid = created.raise_for_status().json()["id"]
        result = CoderResult()
        seen: set[str] = set()
        stuck: list[str] = []  # why the session was cut short, set by the event reader
        assistants: dict[str, dict[str, Any]] = {}  # the latest `info` of each assistant message, by id

        async def abort(reason: str) -> None:
            stuck.append(reason)
            try:
                await http.post(f"/session/{sid}/abort", timeout=10)
            except httpx.HTTPError:
                log.warning("abort of session %s failed", sid)

        async def finished(part: dict[str, Any]) -> None:
            tool = tool_from_part(part)
            if tool is not None and part.get("id") not in seen:
                seen.add(part["id"])
                result.tools.append(tool)
                await on_tool(tool)

        async def read_events() -> None:
            async with http.stream("GET", "/event", timeout=httpx.Timeout(30.0, read=None)) as resp:
                async for line in resp.aiter_lines():
                    if not line.startswith("data:"):
                        continue
                    try:
                        event = json.loads(line[5:])
                    except ValueError:
                        continue
                    props = event.get("properties") or {}
                    kind = event.get("type")
                    owner = (props.get("sessionID") or (props.get("info") or {}).get("sessionID")
                             or (props.get("part") or {}).get("sessionID"))
                    if owner not in (sid, None):
                        continue
                    if kind == "message.part.updated":
                        await finished(props.get("part") or {})
                    elif kind in ("question.asked", "permission.asked"):
                        await abort(f"the agent stopped to ask for human input ({kind}); Factory has no one to answer")
                    elif kind == "message.updated":
                        info = props.get("info") or {}
                        assistants[info.get("id", "")] = info
                        out = int((info.get("tokens") or {}).get("output") or 0)
                        if info.get("role") == "assistant" and out > req.max_output_tokens:
                            await abort(f"a single response wrote {out} tokens, past the {req.max_output_tokens} cap")

        model = {"providerID": "openrouter", "modelID": req.model}
        body: dict[str, Any] = {
            "model": model, "parts": [{"type": "text", "text": req.prompt}],
            "system": f"{req.instructions}\n\n{FINAL_REPLY.format(schema=json.dumps(req.schema))}"}
        deadline = time.monotonic() + req.timeout_s
        problem = "the agent ended without a reply"
        reader = asyncio.create_task(read_events())
        try:
            for _ in range(ATTEMPTS):
                try:
                    resp = await asyncio.wait_for(http.post(f"/session/{sid}/message", json=body),
                                                  max(1.0, deadline - time.monotonic()))
                except TimeoutError:
                    await abort(f"the node ran past its {int(req.timeout_s)} s limit")
                    break
                except httpx.HTTPError as exc:
                    result.error = f"the agent server failed: {exc}"
                    break
                if resp.status_code >= 400:
                    result.error = f"the agent server answered {resp.status_code}: {resp.text[:500]}"
                    break
                reply = resp.json() if resp.content else {}
                # The message list endpoint is not used: OpenCode 1.18 cannot list sessions that sent a `format`.
                info = reply.get("info") or {}
                if info.get("id"):
                    assistants[info["id"]] = info
                for part in reply.get("parts") or []:
                    await finished(part)
                if err := info.get("error"):
                    result.error = f"{err.get('name')}: {(err.get('data') or {}).get('message', '')}"
                    break
                if stuck:
                    break
                text = reply_text(reply)
                obj, problem = extract_json(text)
                if obj is not None and req.check is not None:
                    problem = req.check(obj)
                result.attempts.append(CoderAttempt(text[:ATTEMPT_CHARS], problem))
                if problem is None:
                    result.output = obj
                    break
                body = {"model": model, "parts": [{"type": "text", "text": (
                    f"Your reply was not accepted: {problem}. Reply again with only the JSON object.")}]}
        except asyncio.CancelledError:
            await abort("cancelled")
            raise
        finally:
            await asyncio.sleep(0.2)  # let the last events arrive
            reader.cancel()
            await asyncio.gather(reader, return_exceptions=True)

        result.tokens, result.cost = usage_of(list(assistants.values()))
        if stuck:
            result.aborted, result.error = True, stuck[0]
        elif result.output is None and not result.error:
            result.error = f"the agent's reply was never accepted: {problem}"
        return result
