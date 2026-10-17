"""Step-sequence contract (spec Section 5.6): a scripted run's step names per workflow are pinned to N."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from dbos import DBOS

from factory.engine import runtime
from factory.testing import make_python_repo
from tests.engine.harness import Engine
from tests.engine.scripts import Script

GOLDEN = Path(__file__).parent.parent / "golden" / "step_sequences.json"


async def record_sequences(e: Engine, run_id: str) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    wfs = await DBOS.list_workflows_async(workflow_id_prefix=run_id, load_input=False, load_output=False)
    for w in sorted(wfs, key=lambda w: w.workflow_id):
        key = w.workflow_id.replace(run_id, "<run>", 1)
        out[key] = [s["function_name"] for s in await DBOS.list_workflow_steps_async(w.workflow_id)]
    return out


def compare(version: str, recorded: dict[str, list[str]]) -> str | None:
    golden = json.loads(GOLDEN.read_text()) if GOLDEN.exists() else {}
    if version not in golden:
        golden[version] = recorded
        GOLDEN.write_text(json.dumps(golden, indent=1, sort_keys=True) + "\n")
        return None
    if golden[version] != recorded:
        changed = sorted(k for k in set(golden[version]) | set(recorded) if golden[version].get(k) != recorded.get(k))
        return (f"workflow step sequences changed under {version} ({', '.join(changed)}): bump WORKFLOW_COMPAT_N "
                "in factory/engine/runtime.py and record the new sequence")
    return None


@pytest.mark.asyncio
async def test_step_sequence_is_pinned_to_the_workflow_version(tmp_home, tmp_path):
    repo = make_python_repo(tmp_path / "repo")
    async with Engine(tmp_home, Script()) as e:
        rid = await e.start(repo=str(repo), run_id="seq")
        assert (await e.wait(rid))["status"] == "succeeded"
        recorded = await record_sequences(e, rid)
    assert "<run>/Implement/1" in recorded and "<run>/code/1" in recorded
    problem = compare(runtime.APP_VERSION, recorded)
    assert problem is None, problem


def test_compare_detects_a_change_without_a_bump(tmp_path, monkeypatch):
    golden = json.loads(GOLDEN.read_text()) if GOLDEN.exists() else {}
    if runtime.APP_VERSION not in golden:
        pytest.skip("golden not recorded yet")
    changed = json.loads(json.dumps(golden[runtime.APP_VERSION]))
    first = sorted(changed)[0]
    changed[first] = changed[first] + ["extra_audit_step"]
    assert "bump WORKFLOW_COMPAT_N" in compare(runtime.APP_VERSION, changed)
