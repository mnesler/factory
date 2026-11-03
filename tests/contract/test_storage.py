"""Storage contract suite, parametrized over every adapter (spec Section 3.7)."""

import subprocess
import sys
import threading
import time
from datetime import UTC, datetime

import pytest

from factory.bootstrap import build
from factory.config import load_config
from factory.ports.storage import LockHeld
from tests.conftest import storage_backends, storage_overrides

NOW = datetime(2026, 10, 1, 12, 0, tzinfo=UTC)


@pytest.fixture(params=storage_backends())
def storage(request, tmp_home):
    cfg = load_config(tmp_home, storage_overrides(request.param))
    s = build("storage", cfg.storage.backend, cfg)
    s.migrate()
    yield s
    s.close()


def run_row(run_id="r1", **kw):
    return {"id": run_id, "mode": "standalone", "goal": "g", "graph_name": "default", "status": "queued",
            "models": {"codergen": "x"}, "created_at": NOW, "workflow_id": run_id,
            "options": {"nested": {"a": [1, 2, {"b": None}]}}, "tokens": {}, **kw}


def test_migrate_from_empty_is_idempotent(storage):
    storage.migrate()
    storage.migrate()
    assert storage.runs.list() == []


def test_insert_idempotent_under_reexecution(storage):
    first = storage.runs.create(run_row(), "wf:1")
    again = storage.runs.create(run_row(), "wf:1")
    assert first.inserted and not again.inserted and again.id == "r1"
    for _ in range(3):  # a step re-executed after its write committed
        storage.handoffs.insert({"run_id": "r1", "kind": "steer", "payload": {"m": 1}}, "wf:2")
        storage.watchdog.insert({"run_id": "r1", "signal": "loop", "signature": "s", "raw_window": {}}, "wf:3")
        storage.events.append("r1", "n", "custom", {"x": 1}, "wf:4")
    assert len(storage.handoffs.list("r1")) == 1
    assert len(storage.watchdog.list("r1")) == 1
    kinds = [e["kind"] for e in storage.events.list("r1")]
    assert kinds.count("handoffs") == 1 and kinds.count("custom") == 1 and kinds.count("runs") == 1


def test_claim_pending_concurrent_callers(storage):
    storage.runs.create(run_row(), "r")
    for i in range(40):
        storage.handoffs.insert({"run_id": "r1", "kind": "steer", "payload": {"i": i}}, f"h{i}")
    got: list[int] = []
    lock = threading.Lock()
    barrier = threading.Barrier(8)

    def worker():
        barrier.wait()
        for _ in range(5):
            rows = storage.handoffs.claim_pending("r1")
            with lock:
                got.extend(r["id"] for r in rows)

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(got) == sorted(set(got)) and len(got) == 40
    assert storage.handoffs.claim_pending("r1") == []


def test_handoff_lifecycle(storage):
    storage.runs.create(run_row(), "r")
    a = storage.handoffs.insert({"run_id": "r1", "kind": "steer", "payload": {}}, "a").id
    storage.handoffs.insert({"run_id": "r1", "kind": "control", "payload": {}}, "b")
    storage.handoffs.claim_pending("r1")
    storage.handoffs.mark_acted([a], "k")
    storage.handoffs.insert({"run_id": "r1", "kind": "steer", "payload": {}}, "c")
    assert storage.handoffs.expire_pending("r1", "k") == 1
    statuses = sorted(h["status"] for h in storage.handoffs.list("r1"))
    assert statuses == ["acted_on", "delivered", "expired"]


def test_json_columns_round_trip(storage):
    storage.runs.create(run_row(), "r")
    assert storage.runs.get("r1")["options"] == {"nested": {"a": [1, 2, {"b": None}]}}
    storage.runs.update("r1", {"pause": {"k": ["x", 1.5, True]}, "tokens": {"input": 3}})
    row = storage.runs.get("r1")
    assert row["pause"] == {"k": ["x", 1.5, True]} and row["created_at"] == NOW
    storage.watchdog.insert({"run_id": "r1", "signal": "s", "signature": "x", "raw_window": {"rounds": [{"a": 1}]}}, "w")
    wid = storage.watchdog.list("r1")[0]["id"]
    v = storage.verdicts.insert({"run_id": "r1", "tier": 1, "verdict": {"action": "steer"}, "action": "steer",
                                 "confidence": 0.9, "memory_ids_used": [1, 2], "watchdog_event_id": wid}, "v").id
    storage.verdicts.set_observe(v, {"kind": "rounds", "start": 3})
    got = storage.verdicts.get(v)
    assert got["memory_ids_used"] == [1, 2] and got["observe"] == {"kind": "rounds", "start": 3}
    m = storage.memory.insert({"scope": "project:a", "signature": "sig", "signal": "loop",
                               "resolution": {"action": "steer", "steering_message": "m"}, "status": "candidate"}, "m").id
    assert storage.memory.get(m)["resolution"]["steering_message"] == "m"
    assert not storage.memory.insert({"scope": "project:a", "signature": "sig", "signal": "loop",
                                      "resolution": {}, "status": "candidate"}, "m2").inserted
    storage.reviews.insert({"run_id": "r1", "sha": "s", "decision": "approve", "findings": [{"m": 1}]}, "rv")
    storage.ci_results.insert({"run_id": "r1", "sha": "s", "result": "failure", "failures": [{"step": "t"}]}, "ci")
    storage.deployments.insert({"app": "a", "environment": "dev", "git_sha": "s", "status": "ok"}, "d")
    storage.incidents.insert({"fingerprint": "fp", "status": "open", "first_seen_at": NOW, "last_seen_at": NOW,
                              "alert": {"x": [1]}, "report": {"title": "t"}}, "i")
    assert storage.reviews.list(run_id="r1")[0]["findings"] == [{"m": 1}]
    assert storage.ci_results.list(run_id="r1")[0]["failures"] == [{"step": "t"}]
    assert storage.incidents.find_open("fp")["alert"] == {"x": [1]}
    storage.forge_runs.upsert("r1", {"repo": "a/b", "issue_number": 1, "attempt": 1, "branch": "f"}, "fr")
    storage.forge_runs.upsert("r1", {"pr_number": 7}, "fr2")
    assert storage.forge_runs.get("r1")["pr_number"] == 7 and storage.forge_runs.max_attempt("a/b", 1) == 1
    assert storage.deliveries.record("d1", "a/b", "issues") and not storage.deliveries.record("d1", "a/b", "issues")
    storage.cursors.set("a/b", 5)
    storage.cursors.set("a/b", 9)
    assert storage.cursors.get("a/b") == 9


def test_events_after_and_publisher(storage):
    published = []
    storage.set_publisher(published.append)
    storage.runs.create(run_row(), "r")
    storage.events.append("r1", None, "x", {}, "e1")
    storage.events.append("r1", None, "x", {}, "e1")  # no-op write publishes nothing
    ids = [e["id"] for e in storage.events.list("r1")]
    assert published == ids and storage.events.list("r1", after=ids[0])[0]["id"] == ids[1]


def test_singleton_lock_held_and_released_on_process_death(storage, tmp_home):
    lock = storage.acquire_singleton_lock()
    with pytest.raises(LockHeld):
        storage.acquire_singleton_lock()
    lock.release()
    backend = "postgres" if storage.dialect_name != "sqlite" else "sqlite"
    url = getattr(storage, "_url", "")
    code = (
        "import os, sys, time\n"
        "from factory.bootstrap import build\nfrom factory.config import load_config\nfrom pathlib import Path\n"
        f"cfg = load_config(Path({str(tmp_home)!r}), {{'storage': {{'backend': {backend!r}, 'url': {url!r} or None}}}})\n"
        "s = build('storage', cfg.storage.backend, cfg)\nl = s.acquire_singleton_lock()\n"
        "print('locked', os.getpid(), flush=True)\ntime.sleep(60)\n"
    )
    proc = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, text=True)
    try:
        tag, child_pid = proc.stdout.readline().split()  # a venv launcher can make proc.pid differ
        assert tag == "locked"
        with pytest.raises(LockHeld) as info:
            storage.acquire_singleton_lock()
        assert child_pid in str(info.value) or "factory-daemon" in str(info.value)
        proc.kill()
        proc.wait()
        deadline = time.monotonic() + 10
        while True:
            try:
                storage.acquire_singleton_lock().release()
                break
            except LockHeld:
                if time.monotonic() > deadline:
                    raise
                time.sleep(0.2)
    finally:
        if proc.poll() is None:
            proc.kill()


def test_blobs(storage):
    digest = storage.blobs.put(b"hello")
    assert storage.blobs.get(digest) == b"hello" and storage.blobs.put(b"hello") == digest
    assert storage.blobs.get("../etc/passwd") is None
    storage.blobs.put(b"orphan")
    assert storage.blobs.sweep({digest}) == 1 and storage.blobs.get(digest) == b"hello"


def test_postmortems_lessons_and_overlays(storage):
    storage.runs.create(run_row(), "wf:run")
    first = storage.postmortems.insert({"run_id": "r1", "trigger": "failed", "status": "pending"}, "pm:r1:end")
    again = storage.postmortems.insert({"run_id": "r1", "trigger": "failed", "status": "pending"}, "pm:r1:end")
    assert first.inserted and not again.inserted and again.id == first.id
    assert storage.postmortems.find("pm:r1:end")["id"] == first.id
    storage.postmortems.update(first.id, {"status": "done", "lesson_ids": [1, 2], "finished_at": NOW}, "pm:done")
    assert [p["status"] for p in storage.postmortems.list(status="done")] == ["done"]
    assert [e["kind"] for e in storage.events.list("r1")].count("postmortems") == 2  # insert and update

    row = {"kind": "project_note", "scope": "project:x", "repo": "/r", "text": "t", "key": "k", "status": "proposed",
           "occurrences": 1, "run_ids": ["r1"], "evidence": [3]}
    lesson = storage.lessons.insert(row, "lesson:1")
    assert storage.lessons.find_by_key("k")["id"] == lesson.id
    assert storage.lessons.add_occurrence(lesson.id, "r2", [7]) is True
    assert storage.lessons.add_occurrence(lesson.id, "r2", [7]) is False  # idempotent per run
    got = storage.lessons.get(lesson.id)
    assert got["occurrences"] == 2 and got["run_ids"] == ["r1", "r2"] and got["evidence"] == [3, 7]
    storage.lessons.update(lesson.id, {"status": "rejected"})
    assert storage.lessons.find_by_key("k")["status"] == "rejected"
    assert storage.lessons.list(status="proposed") == []

    ov = storage.overlays.insert({"target": "implement", "text": "x", "status": "active"}, "ov:1")
    storage.overlays.update(ov.id, {"status": "disabled", "disabled_at": NOW})
    assert storage.overlays.list("active") == [] and storage.overlays.get(ov.id)["status"] == "disabled"
