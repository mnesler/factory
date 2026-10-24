"""A scripted Coder for engine tests: it edits the work tree and returns structured results, like an agent would."""

from __future__ import annotations

import re
from collections.abc import Callable

from factory.ports.coder import CoderAttempt, CoderRequest, CoderResult, CoderTool, OnTool
from factory.testing import ACCEPTANCE_TEST, IMPLEMENTATION, verify_toml

PLAN = {"tasks": ["write calc.add", "test it"], "build": "pytest with --junitxml",
        "criteria": [{"id": "AC1", "text": "add returns the sum of two integers", "source": "derived"}]}
OK = {"status": "SUCCESS", "notes": "done"}


class FakeCoder:
    name = "fake"
    needs_container = False

    def __init__(self, implement: Callable[[CoderRequest], CoderResult] | None = None):
        self.requests: list[CoderRequest] = []
        self.implement = implement

    async def run(self, req: CoderRequest, on_tool: OnTool) -> CoderResult:
        self.requests.append(req)
        work = req.sandbox.work_dir
        tokens = {"input": 100, "output": 10, "requests": 2}
        if "tasks" in req.schema["properties"]:
            return CoderResult(output=PLAN, tokens=tokens, attempts=[
                CoderAttempt("I will keep going", "the reply holds no JSON object"), CoderAttempt("{}", None)])
        if req.node_id == "AuthorAcceptance":
            key = re.search(r"\.factory/acceptance/(\S+?)\.toml", req.prompt).group(1)
            files = {"tests/test_calc.py": ACCEPTANCE_TEST,
                     f".factory/acceptance/{key}.toml": '[criteria]\nAC1 = ["tests/test_calc.py::test_add", '
                                                         '"tests/test_calc.py::test_add_negative"]\n',
                     ".factory/verify.toml": verify_toml()}
            for path, text in files.items():
                (work / path).parent.mkdir(parents=True, exist_ok=True)
                (work / path).write_text(text)
            tool = CoderTool("write_file", {"filePath": "tests/test_calc.py"}, "wrote", False)
            await on_tool(tool)
            return CoderResult(output=OK, tokens=tokens, tools=[tool], cost=0.01)
        if req.node_id == "Implement":
            if self.implement:
                return self.implement(req)
            (work / "calc.py").write_text(IMPLEMENTATION)
            tool = CoderTool("edit_file", {"filePath": "calc.py"}, "Edit applied successfully.", False)
            await on_tool(tool)
            return CoderResult(output=OK, tokens=tokens, tools=[tool], cost=0.02)
        return CoderResult(output=OK, tokens=tokens)
