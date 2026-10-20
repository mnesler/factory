"""Per-stage models: each codergen node runs on its stage's model (spec Section 10)."""

from __future__ import annotations

import re

import pytest
from pydantic_ai.messages import ModelResponse, TextPart

from factory.engine import service
from factory.testing import make_python_repo
from tests.engine.harness import Engine
from tests.engine.scripts import Script


@pytest.mark.asyncio
async def test_each_codergen_stage_runs_on_its_own_model(tmp_home, tmp_path):
    seen: dict[str, set[str]] = {}
    script = Script()

    def recording(role, messages, info):
        text = "\n".join(str(getattr(m, "instructions", "") or "") for m in messages)
        if (node := re.search(r"^Node: (\S+)", text, re.M)) and (model := re.search(r"^Model: (\S+)", text, re.M)):
            seen.setdefault(node[1], set()).add(model[1])
        return script(role, messages, info)

    repo = make_python_repo(tmp_path / "repo")
    async with Engine(tmp_home, recording) as e:
        rid = await e.start(repo=str(repo), models={"plan": "x/planner", "codergen": "x/coder"})
        assert (await e.wait(rid))["status"] == "succeeded"
        assert seen == {"Plan": {"x/planner"}, "AuthorAcceptance": {"x/coder"}, "Implement": {"x/coder"}}
        detail = await service.get_run(rid)
        by_stage = {m["id"]: m for m in detail["models"]}
        assert by_stage["plan"]["model"] == "x/planner" and by_stage["plan"]["overridden"]
        assert by_stage["implement"]["model"] == "x/coder" and by_stage["implement"]["overridden"]
        assert not by_stage["review"]["overridden"]
        with pytest.raises(service.ServiceError, match="unknown model stage"):
            await e.start(repo=str(repo), models={"planner": "x/y"})


@pytest.mark.asyncio
async def test_a_run_can_pick_a_model_suite(tmp_home, tmp_path):
    repo = make_python_repo(tmp_path / "repo")
    async with Engine(tmp_home, Script()) as e:
        rid = await e.start(repo=str(repo), suite="open-weight", models={"implement": "x/coder"})
        assert (await e.wait(rid))["status"] == "succeeded"
        by_stage = {m["id"]: m["model"] for m in (await service.get_run(rid))["models"]}
        assert by_stage["plan"] == "z-ai/glm-5.2-20260616" and by_stage["implement"] == "x/coder"
        assert by_stage["review"] == "deepseek/deepseek-v4.1-flash-20260910"
        assert {s["id"] for s in service.model_suites()} >= {"claude", "open-weight"}
        with pytest.raises(service.ServiceError, match="unknown model suite"):
            await e.start(repo=str(repo), suite="nope")


@pytest.mark.asyncio
async def test_the_default_suite_is_set_from_the_ui_and_survives_a_restart(tmp_home, tmp_path):
    from factory.config import load_config

    async with Engine(tmp_home, Script()) as e:
        suites = await service.set_default_suite("open-weight")
        assert [s["id"] for s in suites if s["default"]] == ["open-weight"]
        assert e.c.config.models.slug("implement") == "z-ai/glm-5.2-20260616"  # live, no restart
        with pytest.raises(service.ServiceError, match="unknown model suite"):
            await service.set_default_suite("nope")
        assert load_config(e.c.config.home).models.suite == "open-weight"
        await service.set_default_suite("")
        assert load_config(e.c.config.home).models.suite == ""


@pytest.mark.asyncio
async def test_model_responses_are_recorded_and_hosts_can_be_blocked_from_the_ui(tmp_home, tmp_path):
    from factory.config import load_config

    repo = make_python_repo(tmp_path / "repo")
    async with Engine(tmp_home, Script()) as e:
        rid = await e.start(repo=str(repo))
        assert (await e.wait(rid))["status"] == "succeeded"
        rows = (await service.provider_stats())["rows"]
        assert rows and sum(r["requests"] for r in rows) >= 3 and all(r["runs"] == 1 for r in rows)

        stats = await service.set_provider_blocked("Bad", "z-ai/glm-5.2-20260616")
        assert stats["blocked"] == ["z-ai/glm-5.2@CoreWeave", "z-ai/glm-5.2@Bad"]
        await service.set_provider_blocked("Everywhere")
        assert e.c.config.models.routing_for("z-ai/glm-5.2")["ignore"] == ["CoreWeave", "Bad", "Everywhere"]  # live
        assert load_config(e.c.config.home).models.blocked_providers[-1] == "Everywhere"  # survives a restart
        await service.set_provider_blocked("CoreWeave", "z-ai/glm-5.2", blocked=False)
        await service.set_provider_blocked("Everywhere", blocked=False)
        assert (await service.provider_stats())["blocked"] == ["z-ai/glm-5.2@Bad"]
        with pytest.raises(service.ServiceError, match="host name"):
            await service.set_provider_blocked("a@b")


@pytest.mark.asyncio
async def test_token_limits_skip_blocked_hosts_and_reach_the_providers_table(tmp_home, tmp_path, monkeypatch):
    hosts = {"CoreWeave": {"context": 1048576, "max_output": 943718}, "Novita": {"context": 1048576, "max_output": 131072},
             "Cloudflare": {"context": 262144, "max_output": 235929}}

    async with Engine(tmp_home, Script()) as e:
        async def limits(slug):
            return hosts if slug == "z-ai/glm-5.2" else None

        monkeypatch.setattr(e.c.models, "limits", limits)
        got = await service.model_limits(["z-ai/glm-5.2-20260616", "other/model"])
        assert list(got) == ["z-ai/glm-5.2"]  # unknown models are left out
        glm = got["z-ai/glm-5.2"]
        # CoreWeave is blocked for GLM 5.2 by default, so its 943,718-token cap does not count.
        assert (glm["context"], glm["max_output_min"], glm["max_output"]) == (1048576, 131072, 235929)
        assert [h["provider"] for h in glm["hosts"]] == ["Cloudflare", "CoreWeave", "Novita"]
        assert next(h for h in glm["hosts"] if h["provider"] == "CoreWeave")["blocked_by"] == "z-ai/glm-5.2@CoreWeave"
        assert "z-ai/glm-5.2" in service.configured_models()

        e.c.storage.model_requests.insert({"role": "plan", "model": "z-ai/glm-5.2-20260616", "provider": "Novita",
                                           "finish_reason": "stop", "input_tokens": 1, "output_tokens": 10},
                                          "gen-novita")
        row = next(r for r in (await service.provider_stats())["rows"] if r["provider"] == "Novita")
        assert (row["context"], row["max_output"]) == (1048576, 131072)


def _runaway() -> ModelResponse:
    return ModelResponse(parts=[TextPart("again " * 50)], finish_reason="length")


@pytest.mark.asyncio
async def test_a_cut_off_response_is_dropped_and_the_request_repeated(tmp_home, tmp_path):
    from factory.testing import plan_response

    seen = []

    def plan(step, messages, info):
        seen.append((len(messages), (info.model_settings or {}).get("max_tokens")))
        return _runaway() if len(seen) == 1 else plan_response(info)

    repo = make_python_repo(tmp_path / "repo")
    async with Engine(tmp_home, Script(Plan=plan)) as e:
        rid = await e.start(repo=str(repo))
        assert (await e.wait(rid))["status"] == "succeeded"
        assert seen[0] == seen[1] == (seen[0][0], 32768)  # same conversation, cut-off response not kept, capped
        rows = (await service.provider_stats())["rows"]
        assert sum(r["truncated"] for r in rows) == 1


@pytest.mark.asyncio
async def test_three_cut_off_responses_pause_the_stage(tmp_home, tmp_path):
    caps = []

    def plan(step, messages, info):
        caps.append((info.model_settings or {}).get("max_tokens"))
        return _runaway()

    repo = make_python_repo(tmp_path / "repo")
    async with Engine(tmp_home, Script(Plan=plan)) as e:
        e.c.config.models.max_output_by_model["scripted-codergen"] = 1000
        rid = await e.start(repo=str(repo))
        pause = await e.wait_pause(rid, "model_output")
        assert "cut off at the output limit (1,000, 1,000, the host's cap" in pause["summary"]
        assert caps[:3] == [1000, 1000, None]
        await service.resume(rid, "abort_run", "", pause["pause_id"])
        run = await e.wait(rid)
        assert run["status"] == "stopped"


@pytest.mark.asyncio
async def test_hosts_can_be_pinned_and_old_runaways_count_as_cut_off(tmp_home, tmp_path):
    from factory.config import load_config

    async with Engine(tmp_home, Script()) as e:
        insert = e.c.storage.model_requests.insert
        base = {"role": "codergen", "model": "z-ai/glm-5.2-20260616", "input_tokens": 1}
        # Before caps: Wafer called a 131K runaway a tool call. After: a response at its 32K cap.
        insert({**base, "provider": "Wafer", "finish_reason": "tool_call", "output_tokens": 131072}, "a")
        insert({**base, "provider": "Wafer", "finish_reason": "tool_call", "output_tokens": 19692}, "b")
        insert({**base, "provider": "Inceptron", "finish_reason": "tool_call", "output_tokens": 32768,
                "max_output": 32768}, "c")
        insert({**base, "provider": "Inceptron", "finish_reason": "stop", "output_tokens": 900, "max_output": 32768}, "d")

        stats = await service.set_provider_pinned("Inceptron", "z-ai/glm-5.2-20260616")
        rows = {r["provider"]: r for r in stats["rows"]}
        assert (rows["Wafer"]["truncated"], rows["Inceptron"]["truncated"]) == (1, 1)
        assert rows["Inceptron"]["pinned"] and rows["Wafer"]["unpinned"] and not rows["Wafer"]["pinned"]
        assert stats["pinned"] == ["z-ai/glm-5.2@Inceptron"] and stats["max_output"] == 32768
        assert e.c.config.models.routing_for("z-ai/glm-5.2")["only"] == ["Inceptron"]  # live
        assert load_config(e.c.config.home).models.pinned_providers == ["z-ai/glm-5.2@Inceptron"]  # saved
        await service.set_provider_pinned("Inceptron", "z-ai/glm-5.2", pinned=False)
        assert "only" not in e.c.config.models.routing_for("z-ai/glm-5.2")
        with pytest.raises(service.ServiceError, match="for one model"):
            await service.set_provider_pinned("Inceptron", "")
