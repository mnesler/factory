"""OpenCode adapter pieces that need no container: config, schema, and event parsing."""

from __future__ import annotations

from pathlib import Path

from factory.adapters.coder_opencode import GIT_HISTORY, server_config, tool_from_part, usage_of
from factory.domain.issue import PlanOutput
from factory.domain.outcome import Outcome
from factory.engine.coder import deny_paths, inline_refs
from factory.ports.coder import CoderRequest
from factory.ports.sandbox import SandboxSpec


def request(**kw) -> CoderRequest:
    spec = SandboxSpec(run_id="r", work_dir=Path("/w"), image="img", network="on")
    return CoderRequest(run_id="r", node_id="Implement", model="m", instructions="i", prompt="p", schema={}, sandbox=spec,
                        **kw)


def test_inline_refs_leaves_a_schema_with_no_refs_or_defs():
    for model in (Outcome, PlanOutput):
        schema = inline_refs(model.model_json_schema())
        assert "$ref" not in str(schema) and "$defs" not in schema
    plan = inline_refs(PlanOutput.model_json_schema())
    assert plan["properties"]["criteria"]["items"]["properties"]["id"] == {"type": "string"}
    assert plan["required"] == ["tasks", "criteria", "build"]


def test_no_permission_is_left_to_ask_because_nobody_is_there_to_answer():
    perm = server_config(request(deny_edit=("tests/test_calc.py", "pytest.ini")))["permission"]
    assert perm["question"] == "deny" and perm["doom_loop"] == "deny" and perm["external_directory"] == "deny"
    assert perm["edit"] == {"*": "allow", "tests/test_calc.py": "deny", "pytest.ini": "deny"}
    assert perm["bash"]["*"] == "allow" and all(perm["bash"][f"git {s}*"] == "deny" for s in GIT_HISTORY)
    assert perm["read"]["*.env"] == "deny" and perm["read"]["*.env.example"] == "allow"
    assert "ask" not in str(perm)


def test_deny_paths_joins_the_locked_files_and_the_test_configuration():
    assert deny_paths(None) == ()
    lock = {"paths": ["tests/a.py", "tests/b.py"], "test_config": ["pytest.ini", "tests/a.py"]}
    assert deny_paths(lock) == ("tests/a.py", "tests/b.py", "pytest.ini")


def test_tool_parts_become_factory_tool_calls_only_once_finished():
    base = {"type": "tool", "id": "p1", "tool": "bash"}
    assert tool_from_part({**base, "state": {"status": "running", "input": {}}}) is None
    assert tool_from_part({"type": "text"}) is None
    done = tool_from_part({**base, "state": {"status": "completed", "input": {"command": "ls"}, "output": "a\n",
                                              "time": {"start": 10, "end": 35}}})
    assert (done.tool, done.args, done.output, done.error, done.duration_ms) == ("shell", {"command": "ls"}, "a\n",
                                                                                False, 25)
    refused = tool_from_part({"type": "tool", "id": "p2", "tool": "edit",
                              "state": {"status": "error", "input": {"filePath": "x"}, "error": "denied by rule"}})
    assert refused.tool == "edit_file" and refused.error and refused.output == "denied by rule"


def test_usage_sums_assistant_messages_and_counts_cached_input():
    infos = [
        {"role": "user"},
        {"role": "assistant", "cost": 0.5, "tokens": {"input": 100, "output": 10, "cache": {"read": 900, "write": 40}}},
        {"role": "assistant", "cost": 0.25, "tokens": {"input": 50, "output": 5, "cache": {"read": 0, "write": 0}}},
    ]
    tokens, cost = usage_of(infos)
    assert tokens == {"input": 1090, "output": 15, "requests": 2} and cost == 0.75


def test_the_structured_result_tool_is_not_reported_as_work():
    part = {"type": "tool", "id": "p", "tool": "StructuredOutput", "state": {"status": "completed", "input": {}}}
    assert tool_from_part(part) is None
