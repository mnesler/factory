"""The `[coder] engine` switch: an off-the-shelf agent serves codergen nodes through the same result contract."""

from __future__ import annotations

import pytest

from factory.ports.coder import CoderResult
from factory.testing import make_python_repo
from tests.engine.fake_coder import FakeCoder
from tests.engine.harness import Engine
from tests.engine.scripts import Script

pytestmark = pytest.mark.asyncio

OPENCODE = {"coder": {"engine": "opencode"}}


@pytest.fixture
def repo(tmp_path):
    return make_python_repo(tmp_path / "repo")


async def test_a_run_goes_through_the_coder_and_never_the_models_codergen_loop(tmp_home, repo):
    coder, script = FakeCoder(), Script()
    async with Engine(tmp_home, script, OPENCODE, coders={"opencode": coder}) as e:
        rid = await e.start(repo=str(repo), run_id="coded")
        assert (await e.wait(rid))["status"] == "succeeded"
        assert e.node_sequence(rid) == ["Start", "Plan", "AuthorAcceptance", "CheckRed", "Implement", "Verify"]
        assert [r.node_id for r in coder.requests] == ["Plan", "AuthorAcceptance", "Implement"]
        assert not [c for c in script.calls if c[0] == "codergen"]  # Factory's own loop never ran
        tools = e.events(rid, "tool_call")
        assert [t["payload"]["tool"] for t in tools] == ["write_file", "edit_file"]
        usage = e.events(rid, "coder_usage")
        assert [u["node_id"] for u in usage] == ["Plan", "AuthorAcceptance", "Implement"]
        assert e.run(rid)["tokens"]["requests"] == 6


async def test_the_agent_is_told_the_tool_it_has_and_which_files_are_locked(tmp_home, repo):
    coder = FakeCoder()
    async with Engine(tmp_home, Script(), OPENCODE, coders={"opencode": coder}) as e:
        rid = await e.start(repo=str(repo))
        await e.wait(rid)
        plan, author, implement = coder.requests
        assert "`StructuredOutput`" in implement.instructions and "`final_result`" not in implement.instructions
        assert "$ref" not in str(implement.schema) and "$ref" not in str(plan.schema)
        assert author.deny_edit == ()  # the acceptance author writes the locked files
        assert "tests/test_calc.py" in implement.deny_edit and "pytest.ini" in implement.deny_edit


async def test_an_agent_that_returns_no_result_fails_the_node_without_aborting_the_run(tmp_home, repo):
    coder = FakeCoder(implement=lambda req: CoderResult(error="StructuredOutputError: schema mismatch"))
    async with Engine(tmp_home, Script(), OPENCODE, coders={"opencode": coder}) as e:
        rid = await e.start(repo=str(repo))
        pause = await e.wait_pause(rid)
        assert pause["signal"] == "stage_fail" and pause["node_id"] == "Implement"
        assert "StructuredOutputError: schema mismatch" in pause["summary"]


async def test_an_aborted_session_ends_the_run(tmp_home, repo):
    coder = FakeCoder(implement=lambda req: CoderResult(aborted=True, error="the node ran past its 3600 s limit"))
    async with Engine(tmp_home, Script(), OPENCODE, coders={"opencode": coder}) as e:
        rid = await e.start(repo=str(repo))
        res = await e.wait(rid)
        assert res["status"] == "stopped" and "3600 s limit" in str(e.run(rid)["error"])


async def test_an_agent_that_needs_the_container_refuses_the_host_sandbox(tmp_home, repo):
    coder = FakeCoder()
    coder.needs_container = True
    async with Engine(tmp_home, Script(), OPENCODE, coders={"opencode": coder}) as e:
        rid = await e.start(repo=str(repo))
        res = await e.wait(rid)
        assert res["status"] == "failed"
        assert coder.requests == [] or coder.requests[0].node_id != "Plan"
        assert "needs the container sandbox" in e.describe(rid)
