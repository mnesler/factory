"""Phase 4: the web UI against a real daemon in headless Chromium (spec Section 23.4)."""

from __future__ import annotations

import subprocess
from pathlib import Path

import httpx
import pytest

from factory.testing import make_python_repo
from tests.daemon_harness import Daemon, write_config

STATIC = Path(__file__).resolve().parents[2] / "src" / "factory" / "static"
pytestmark = [pytest.mark.slow, pytest.mark.skipif(not (STATIC / "index.html").exists(), reason="web UI not built (make web)")]
playwright = pytest.importorskip("playwright.sync_api")


@pytest.fixture
def daemon(tmp_path):
    home = tmp_path / "home"
    d = Daemon(home, write_config(home, extra="[rounds]\ndefault = 1\n")).start()
    yield d
    d.stop()


@pytest.fixture
def browser():
    with playwright.sync_playwright() as p:
        b = p.chromium.launch()
        yield b
        b.close()


def server_ids(d: Daemon, run_id: str) -> list[int]:
    return [e["id"] for e in d.call("GET", f"/api/runs/{run_id}/events.json", params={"limit": 100000})]


def page_ids(page) -> list[int]:
    text = page.get_by_test_id("event-ids").text_content() or ""
    return [int(x) for x in text.split(",") if x]


def wait_ids_match(d, page, run_id, timeout=30):
    import time

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        ids = page_ids(page)
        if ids == server_ids(d, run_id):
            return ids
        page.wait_for_timeout(250)
    raise AssertionError(f"page {page_ids(page)[-5:]} != server {server_ids(d, run_id)[-5:]}")


def test_ui_is_served_by_the_daemon_without_node(daemon, browser):
    r = httpx.get(daemon.url + "/")
    assert r.status_code == 200 and "Factory" in r.text
    asset = next(STATIC.glob("_next/static/chunks/*.js")).name
    assert httpx.get(f"{daemon.url}/_next/static/chunks/{asset}").status_code == 200
    page = browser.new_page()
    page.goto(daemon.url + "/")
    page.get_by_test_id("runs-table").wait_for()
    procs = subprocess.run(["ps", "-o", "comm=", "--ppid", str(daemon.proc.pid)], capture_output=True, text=True).stdout
    assert "node" not in procs.split()


def test_reopen_and_daemon_restart_resume_without_gaps_or_duplicates(daemon, browser, tmp_path):
    repo = make_python_repo(tmp_path / "repo")
    daemon.stop()
    daemon.env["FACTORY_TEST_SHELL_SLEEP"] = "8"  # keep the run busy in Implement
    daemon.start()
    run_id = daemon.call("POST", "/api/runs", json={"goal": "add", "repo": str(repo), "sandbox": "none",
                                                    "approve_plan": True, "run_id": "ui-run"})["run_id"]
    pause = daemon.wait_pause(run_id, "plan_approval")
    page = browser.new_page()
    page.goto(f"{daemon.url}/runs/?id={run_id}")
    page.get_by_test_id("pause-card").wait_for()
    wait_ids_match(daemon, page, run_id)
    # Restart the daemon while the page is open: EventSource reconnects with Last-Event-ID.
    daemon.kill9()
    daemon.start()
    daemon.call("POST", f"/api/runs/{run_id}/resume", json={"action": "approve", "pause_id": pause["pause_id"]})
    marker = daemon.home / "runs" / run_id / "work" / "started.marker"
    daemon.wait_for(marker.exists, 60, "Implement's slow shell step")
    ids = wait_ids_match(daemon, page, run_id, timeout=60)
    assert len(ids) == len(set(ids)) and ids == sorted(ids)
    # Close and reopen mid-run: the full history, then live updates until the run ends.
    page.close()
    assert daemon.run(run_id)["status"] == "running"
    page2 = browser.new_page()
    page2.goto(f"{daemon.url}/runs/?id={run_id}")
    wait_ids_match(daemon, page2, run_id)
    assert daemon.wait_status(run_id, timeout=90)["status"] == "succeeded"
    ids = wait_ids_match(daemon, page2, run_id)
    assert len(ids) == len(set(ids))


def test_pause_card_offers_exactly_the_cli_actions(daemon, browser, tmp_path):
    repo = make_python_repo(tmp_path / "repo")
    script_repo = repo
    run_id = daemon.call("POST", "/api/runs", json={"goal": "add", "repo": str(script_repo), "sandbox": "none",
                                                    "approve_plan": True, "run_id": "card-run"})["run_id"]
    pause = daemon.wait_pause(run_id, "plan_approval")
    page = browser.new_page()
    page.goto(f"{daemon.url}/runs/?id={run_id}")
    card = page.get_by_test_id("pause-card")
    card.wait_for()
    buttons = [b.get_attribute("data-action") for b in card.locator("button[data-action]").all()]
    assert buttons == pause["actions"] == ["approve", "steer", "abort_run"]
    card.locator("button[data-action=approve]").click()
    run = daemon.wait_for(lambda: (r := daemon.run(run_id))["pause"] is None or
                          (r["pause"] or {}).get("pause_id") != pause["pause_id"], 30, "card resume")
    assert run


def test_parallel_fanout_renders_live_in_xyflow(daemon, browser, tmp_path):
    repo = make_python_repo(tmp_path / "repo")
    run_id = daemon.call("POST", "/api/runs", json={"goal": "survey", "repo": str(repo), "sandbox": "none",
                                                    "graph": "parallel-example", "run_id": "par-run"})["run_id"]
    page = browser.new_page()
    page.goto(f"{daemon.url}/runs/?id={run_id}")
    dag = page.get_by_test_id("dag")
    dag.wait_for()
    for branch in ("ListFiles", "CountLines"):
        node = dag.locator(f"[data-node={branch}]")
        node.wait_for(state="attached")
        page.wait_for_function(
            f"() => document.querySelector('[data-testid=dag] [data-node={branch}]')?.dataset.status === 'passed'",
            timeout=60000)
    daemon.call("POST", f"/api/runs/{run_id}/stop", json={})
    daemon.wait_status(run_id)
