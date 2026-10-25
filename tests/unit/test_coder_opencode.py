"""OpenCode adapter pieces that need no container: config, schema, and event parsing."""

from __future__ import annotations

from pathlib import Path

from factory.adapters.coder_opencode import (
    GIT_HISTORY,
    extract_json,
    reply_text,
    server_config,
    tool_from_part,
    usage_of,
)
from factory.domain.issue import PlanOutput
from factory.domain.outcome import Outcome
from factory.engine.coder import deny_paths, inline_refs, problems_with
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


def test_the_agents_reply_is_read_as_json_whether_bare_fenced_or_wrapped_in_prose():
    assert extract_json('{"status": "SUCCESS"}') == ({"status": "SUCCESS"}, None)
    assert extract_json('```json\n{"status": "SUCCESS"}\n```') == ({"status": "SUCCESS"}, None)
    assert extract_json('Done. {"status": "FAIL", "notes": "x"} Thanks.')[0] == {"status": "FAIL", "notes": "x"}


def test_a_reply_that_is_not_a_json_object_says_what_is_wrong_with_it():
    assert extract_json("All done!") == (None, "the reply holds no JSON object")
    assert extract_json('["a"]') == (None, "the reply is not a JSON object")
    obj, problem = extract_json('{"status": }')
    assert obj is None and problem.startswith("the reply is not valid JSON")


def test_reply_text_joins_only_the_text_parts():
    reply = {"parts": [{"type": "tool", "text": "x"}, {"type": "text", "text": "{"}, {"type": "text", "text": "}"}]}
    assert reply_text(reply) == "{}"


def test_a_reply_that_is_not_a_valid_outcome_tells_the_agent_which_field():
    assert problems_with(Outcome, {"status": "SUCCESS"}) is None
    assert "status" in problems_with(Outcome, {"status": "DONE"})
    assert "tasks" in problems_with(PlanOutput, {"criteria": [], "build": ""})


def test_prices_follow_the_undated_slug_and_reach_the_agents_model_config():
    from factory.config import CoderCfg

    cfg = CoderCfg()
    sonnet = cfg.price_of("anthropic/claude-sonnet-5.5-20260928")
    assert sonnet == {"input": 2.0, "output": 10.0, "cache_read": 0.2, "cache_write": 2.5}
    assert cfg.price_of("some/unlisted-model-20260101") is None
    assert CoderCfg(prices={"some/unlisted-model": {"input": 1.0, "output": 2.0}}).price_of(
        "some/unlisted-model-20260101") == {"input": 1.0, "output": 2.0}
    model = server_config(request(prices=sonnet))["provider"]["openrouter"]["models"]["m"]
    assert model["cost"] == sonnet
    assert "cost" not in server_config(request())["provider"]["openrouter"]["models"]["m"]
