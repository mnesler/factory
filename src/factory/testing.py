"""Scripted-model helpers and scenarios for tests (`[models] backend = "scripted"`).

A script is `fn(role, messages, info) -> ModelResponse`. For codergen agents the node ID is read from the
`Node: <id>` line of the instructions; `step` counts model responses in the current session.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from pydantic_ai.messages import ModelMessage, ModelRequest, ModelResponse, TextPart, ToolCallPart, UserPromptPart
from pydantic_ai.models.function import AgentInfo

Handler = Callable[[int, list[ModelMessage], AgentInfo], ModelResponse]


def node_of(info: AgentInfo) -> str:
    m = re.search(r"^Node: (\S+)", info.instructions or "", re.MULTILINE)
    return m.group(1) if m else ""


def step_of(messages: list[ModelMessage]) -> int:
    return sum(isinstance(m, ModelResponse) for m in messages)


def user_text(messages: list[ModelMessage]) -> str:
    out = []
    for m in messages:
        if isinstance(m, ModelRequest):
            for p in m.parts:
                if isinstance(p, UserPromptPart) and isinstance(p.content, str):
                    out.append(p.content)
    return "\n".join(out)


def all_text(messages: list[ModelMessage]) -> str:
    out = []
    for m in messages:
        for p in m.parts:
            content = getattr(p, "content", None)
            if isinstance(content, str):
                out.append(content)
    return "\n".join(out)


def called(messages: list[ModelMessage], tool: str, **match: Any) -> bool:
    for m in messages:
        if isinstance(m, ModelResponse):
            for p in m.parts:
                if isinstance(p, ToolCallPart) and p.tool_name == tool:
                    args = p.args_as_dict()
                    if all(args.get(k) == v for k, v in match.items()):
                        return True
    return False


def call(tool: str, **args: Any) -> ModelResponse:
    return ModelResponse(parts=[ToolCallPart(tool, args)])


def calls(*pairs: tuple[str, dict[str, Any]]) -> ModelResponse:
    return ModelResponse(parts=[ToolCallPart(t, a) for t, a in pairs])


def finish(info: AgentInfo, **output: Any) -> ModelResponse:
    return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, output)])


def outcome(info: AgentInfo, status: str = "SUCCESS", notes: str = "done", **kw: Any) -> ModelResponse:
    return finish(info, status=status, notes=notes, **kw)


def run_key(info: AgentInfo) -> str:
    """The acceptance key from the AuthorAcceptance prompt's acceptance file path."""
    m = re.search(r"\.factory/acceptance/([^.\s]+(?:\.[^.\s]+)*)\.toml", info.instructions or "")
    return m.group(1) if m else ""


def acceptance_key(messages: list[ModelMessage]) -> str:
    m = re.search(r"\.factory/acceptance/(\S+?)\.toml", user_text(messages))
    return m.group(1) if m else ""


def python() -> str:
    """The interpreter as the `sh -c` verify commands will run it: forward slashes, quoted if needed."""
    return shlex.quote(Path(sys.executable).as_posix())


def verify_toml(lint: str | None = None) -> str:
    py = python()
    lines = [
        'tests = ["tests/**"]',
        'test_config = ["conftest.py", "**/conftest.py", "pytest.ini", "pyproject.toml"]',
        "",
    ]
    if lint:
        lines += ["[[commands]]", 'name = "lint"', 'kind = "lint"', f"run = {json.dumps(lint)}", ""]
    lines += ["[[commands]]", 'name = "unit"', 'kind = "test"',
              f"run = {json.dumps(f'{py} -m pytest -q -p no:cacheprovider --junitxml=build/junit.xml')}",
              'report = "build/junit.xml"', ""]
    return "\n".join(lines)


ACCEPTANCE_TEST = '''from calc import add


def test_add():
    assert add(2, 3) == 5


def test_add_negative():
    assert add(-1, 1) == 0
'''

IMPLEMENTATION = "def add(a, b):\n    return a + b\n"


def plan_response(info: AgentInfo, criteria: list[dict[str, str]] | None = None) -> ModelResponse:
    return finish(info, tasks=["write calc.add", "test it"],
                  criteria=criteria or [{"id": "AC1", "text": "add returns the sum of two integers",
                                         "source": "derived"}],
                  build="pytest with --junitxml")


def author(info: AgentInfo, messages: list[ModelMessage], step: int, test_body: str = ACCEPTANCE_TEST,
           with_verify: bool = True) -> ModelResponse:
    key = acceptance_key(messages)
    if step == 0:
        pairs = [("write_file", {"path": "tests/test_calc.py", "content": test_body}),
                 ("write_file", {"path": f".factory/acceptance/{key}.toml",
                                 "content": '[criteria]\nAC1 = ["tests/test_calc.py::test_add", '
                                            '"tests/test_calc.py::test_add_negative"]\n'})]
        if with_verify:
            pairs.append(("write_file", {"path": ".factory/verify.toml", "content": verify_toml()}))
        return calls(*pairs)
    return outcome(info, notes="acceptance tests written")


def happy_path(role: str, messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
    """Plan -> AuthorAcceptance -> CheckRed (red) -> Implement -> Verify -> Exit."""
    node, step = node_of(info), step_of(messages)
    if node == "Plan":
        return plan_response(info)
    if node == "AuthorAcceptance":
        return author(info, messages, step)
    if node == "Implement":
        if step == 0:
            return call("write_file", path="calc.py", content=IMPLEMENTATION)
        if step == 1:
            delay = float(os.environ.get("FACTORY_TEST_SHELL_SLEEP", "0"))
            if delay:
                return call("shell", command=f"touch started.marker; sleep {delay}; echo slept")
            return call("shell", command="echo implemented")
        return outcome(info, notes="implemented")
    if role in ("tier1", "tier2"):
        return finish(info, action="continue", rationale="scripted", confidence=0.5)
    if role == "review":
        return finish(info, decision="approve", findings=[], rationale="looks good")
    if role == "postmortem":
        return finish(info, outcome_quality="clean", root_cause="flaky", narrative="scripted", lessons=[])
    return ModelResponse(parts=[TextPart("unexpected request")])


def wait_for(predicate: Callable[[], Any], timeout: float = 60, interval: float = 0.1) -> Any:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(interval)
    raise TimeoutError("condition not met in time")


def make_python_repo(path: Path, files: dict[str, str] | None = None) -> Path:
    import subprocess

    path.mkdir(parents=True, exist_ok=True)
    files = files or {"README.md": "# demo\n", ".gitignore": "build/\n__pycache__/\n.pytest_cache/\n"}
    for name, content in files.items():
        (path / name).parent.mkdir(parents=True, exist_ok=True)
        (path / name).write_text(content)
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    subprocess.run("git init -q -b main && git add -A && git -c user.name=t -c user.email=t@t commit -qm init",
                   shell=True, cwd=path, check=True, env=env)
    return path


def steer_crash(role: str, messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
    """Implement explores until it sees CRASH-STEER; the first request that sees it blocks (to be killed)."""
    node, step = node_of(info), step_of(messages)
    if node != "Implement":
        return happy_path(role, messages, info)
    out_dir = Path(os.environ["FACTORY_TEST_OUT"])
    text = user_text(messages)
    with (out_dir / "requests.log").open("a") as f:
        from dbos import DBOS

        f.write(f"{os.getpid()} wf={DBOS.workflow_id} step={step} seen={text.count('CRASH-STEER')} "
                f"msgs={len(messages)}\n")
    if "CRASH-STEER" in text:
        marker = out_dir / "steer-seen"
        if not marker.exists():
            marker.write_text("1")
            time.sleep(30)  # killed here: drain_handoffs is recorded, the model request is not
        (out_dir / "steer-count").write_text(str(text.count("CRASH-STEER")))
        if not called(messages, "write_file", path="calc.py"):
            return call("write_file", path="calc.py", content=IMPLEMENTATION)
        return outcome(info, notes="steered")
    time.sleep(0.3)
    return call("list_dir", path=".") if step % 2 else call("glob", pattern=f"**/*.{step}")


def failing_with_lesson(role: str, messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
    """Implement fails; the post-mortem proposes one project note citing the first event in its pack."""
    if role == "postmortem":
        ids = re.findall(r"^#(\d+) ", user_text(messages), re.MULTILINE)
        return finish(info, outcome_quality="failed", root_cause="repo_setup", first_bad_event=int(ids[0]),
                      narrative="Implement gave up: the repository has no calc module.",
                      lessons=[{"kind": "project_note", "evidence": [int(ids[0])],
                                "text": "Put arithmetic helpers in calc.py at the repository root."}])
    if node_of(info) == "Implement":
        return outcome(info, status="FAIL", failure_reason="cannot do it")
    return happy_path(role, messages, info)
