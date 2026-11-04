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


def test_guide_covers_every_tab_in_the_nav(daemon, browser):
    page = browser.new_page()
    page.goto(daemon.url + "/")
    nav = page.get_by_role("navigation", name="Main")
    nav.get_by_role("link", name="Guide").click()
    page.get_by_role("heading", name="Guide").wait_for()
    tabs = [t.strip() for t in nav.get_by_role("link").all_text_contents() if t.strip() != "Guide"]
    assert len(tabs) == 10
    for tab in tabs:
        section = page.get_by_test_id(f"help-{'new' if tab == 'New run' else tab.lower()}")
        assert section.get_by_role("heading", name=tab).is_visible(), tab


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


def test_postmortem_card_and_accepting_a_lesson(tmp_path, browser):
    home = tmp_path / "pm-home"
    d = Daemon(home, write_config(home, script="factory.testing:failing_with_lesson",
                                  extra='[postmortem]\nenabled = true\nsweep_interval = "1h"\n')).start()
    try:
        repo = make_python_repo(tmp_path / "pm-repo")
        run_id = d.call("POST", "/api/runs", json={"goal": "add", "repo": str(repo), "sandbox": "none",
                                                   "run_id": "pm-run"})["run_id"]
        assert d.wait_status(run_id)["status"] == "failed"
        page = browser.new_page()
        page.goto(f"{d.url}/runs/?id={run_id}")
        card = page.get_by_test_id("postmortem")
        card.wait_for()
        assert "No post-mortem yet" in card.text_content()
        d.call("POST", "/api/postmortems/sweep")
        card.get_by_text("Implement gave up").wait_for()  # arrives over SSE
        card.get_by_text("Put arithmetic helpers in calc.py").wait_for()

        page.goto(f"{d.url}/lessons/")
        lesson = page.locator("[data-testid^=lesson-]").first
        lesson.get_by_text("Put arithmetic helpers in calc.py").wait_for()
        lesson.get_by_role("button", name="Add to .factory/notes.md").click()
        page.get_by_role("tab", name="accepted").click()
        page.get_by_text("branch factory/notes/").wait_for()
        branches = subprocess.run(["git", "branch", "--list", "factory/notes/*"], cwd=repo, capture_output=True,
                                  text=True).stdout
        assert "factory/notes/" in branches
    finally:
        d.stop()


def test_changes_tab_shows_snapshots_files_and_delivers(daemon, browser, tmp_path):
    repo = make_python_repo(tmp_path / "repo")
    run_id = daemon.call("POST", "/api/runs", json={"goal": "add", "repo": str(repo), "sandbox": "none",
                                                    "run_id": "changes-run"})["run_id"]
    assert daemon.wait_status(run_id, timeout=90)["status"] == "succeeded"
    git = daemon.call("GET", f"/api/runs/{run_id}/git")
    page = browser.new_page()
    page.goto(f"{daemon.url}/runs/?id={run_id}")
    for phase in ("plan", "tests", "build"):
        page.wait_for_selector(f"[data-testid=pipeline] [data-phase={phase}][data-status=passed]")
    page.get_by_test_id("next-step").get_by_text("Your turn to deliver it").wait_for()
    changes = page.get_by_test_id("changes")
    changes.wait_for()
    assert changes.get_by_test_id("workspace-link").text_content() == git["work_dir"]
    row = changes.locator("[data-file='calc.py']")
    href = row.get_by_role("link", name="Open calc.py in editor").get_attribute("href")
    assert href.endswith(f"{git['work_dir'].replace(chr(92), '/')}/calc.py")
    row.click()
    changes.get_by_test_id("diff").get_by_text("def add").first.wait_for()
    changes.get_by_role("button", name="File", exact=True).click()
    changes.get_by_test_id("file-content").get_by_text("def add").wait_for()
    changes.get_by_role("button", name="History").click()
    commits = changes.get_by_test_id("commits").locator("[data-commit]")
    assert commits.count() == len(git["commits"]) and commits.first.get_attribute("data-commit") == git["head"]
    deliver = page.get_by_test_id("deliver")
    with page.expect_download() as dl:
        deliver.get_by_role("button", name="Download patch").click()
    assert dl.value.suggested_filename == f"{run_id}.patch" and "def add" in Path(dl.value.path()).read_text()
    deliver.get_by_role("status").get_by_text(f"Downloaded {run_id}.patch").wait_for()
    deliver.get_by_role("button", name="Merge into repo").click()
    page.get_by_test_id("next-step").get_by_text("Delivered").wait_for()
    page.get_by_test_id("deliver").get_by_role("status").get_by_text(f"Merged factory/{run_id}").wait_for()
    assert (repo / "calc.py").exists()
    page.goto(daemon.url + "/")
    page.get_by_test_id("runs-table").get_by_text("Delivered").wait_for()
    table = page.get_by_test_id("runs-table")
    assert table.get_by_role("button", name="Started").is_visible()
    started = daemon.call("GET", f"/api/runs/{run_id}")["run"]["created_at"]
    assert table.locator(f'time[datetime="{started}"]').inner_text()  # local date and time


def test_new_run_picks_a_model_suite(daemon, browser):
    page = browser.new_page()
    page.goto(daemon.url + "/new")
    picker = page.get_by_test_id("model-picker")
    picker.get_by_role("radio", name="open-weight").click()
    picker.get_by_role("button", name="Models per stage").click()
    assert page.locator("#model-implement").get_attribute("placeholder") == "z-ai/glm-5.2-20260616"
    assert page.locator("#model-tier1").get_attribute("placeholder") == "z-ai/glm-5.3-flash-20260826"
    picker.get_by_role("radio", name="claude").click()
    assert page.locator("#model-implement").get_attribute("placeholder") == "anthropic/claude-opus-5.5-20260921"


def test_sidebar_menus_and_default_suite_setting(daemon, browser):
    page = browser.new_page(viewport={"width": 1280, "height": 900})
    page.goto(daemon.url + "/")
    nav = page.get_by_role("navigation", name="Main")
    nav.get_by_role("button", name="Learning").click()  # menus fold away
    assert not nav.get_by_role("link", name="Lessons").is_visible()
    nav.get_by_role("button", name="Learning").click()
    nav.get_by_role("link", name="Settings").click()
    page.get_by_test_id("suite-open-weight").click()
    page.locator("[data-testid=suite-open-weight][aria-checked=true]").wait_for()
    assert [s["id"] for s in daemon.call("GET", "/api/models/suites") if s["default"]] == ["open-weight"]
    page.reload()  # saved on the daemon, not just in the page
    page.locator("[data-testid=suite-open-weight][aria-checked=true]").wait_for()
    page.get_by_test_id("suite-config").click()
    page.locator("[data-testid=suite-config][aria-checked=true]").wait_for()
    assert not any(s["default"] for s in daemon.call("GET", "/api/models/suites"))

    phone = browser.new_page(viewport={"width": 390, "height": 800})
    phone.goto(daemon.url + "/")
    phone_nav = phone.get_by_role("navigation", name="Main")
    assert not phone_nav.get_by_role("link", name="Queue").is_visible()
    phone.get_by_role("button", name="Open menu").click()
    phone_nav.get_by_role("link", name="Queue").click()
    phone.wait_for_url("**/queue/")


def test_providers_page_blocks_and_unblocks_a_host(daemon, browser):
    page = browser.new_page(viewport={"width": 1280, "height": 900})
    page.goto(daemon.url + "/")
    page.get_by_role("navigation", name="Main").get_by_role("link", name="Providers").click()
    blocked = page.get_by_test_id("blocked-list")
    blocked.get_by_text("for z-ai/glm-5.2").wait_for()  # the default
    page.get_by_label("Host to block for every model").fill("SlowHost")
    page.get_by_role("button", name="Block for every model").click()
    blocked.get_by_text("SlowHost").wait_for()
    assert daemon.call("GET", "/api/providers")["blocked"] == ["z-ai/glm-5.2@CoreWeave", "SlowHost"]
    page.get_by_role("button", name="Unblock SlowHost").click()
    blocked.get_by_text("SlowHost").wait_for(state="detached")
    assert daemon.call("GET", "/api/providers")["blocked"] == ["z-ai/glm-5.2@CoreWeave"]


LIMITS = {"z-ai/glm-5.2": {"context": 1048576, "max_output_min": 131072, "max_output": 235929, "hosts": [
    {"provider": "Cloudflare", "context": 262144, "max_output": 235929, "blocked_by": None},
    {"provider": "CoreWeave", "context": 1048576, "max_output": 943718, "blocked_by": "z-ai/glm-5.2@CoreWeave"},
    {"provider": "Novita", "context": 1048576, "max_output": 131072, "blocked_by": None}]}}


def test_token_limits_show_on_providers_and_settings(daemon, browser):
    page = browser.new_page(viewport={"width": 1280, "height": 900})
    # The test daemon's scripted models have no OpenRouter limits; serve some.
    page.route("**/api/models/limits", lambda route: route.fulfill(json=LIMITS))
    page.goto(daemon.url + "/providers")
    card = page.get_by_test_id("model-limits")
    card.get_by_text("1.05M context · 131K–236K output").wait_for()
    card.get_by_text("z-ai/glm-5.2").click()
    assert card.locator("tr", has_text="CoreWeave").evaluate("e => getComputedStyle(e).textDecorationLine") == "line-through"
    page.goto(daemon.url + "/settings")
    page.get_by_test_id("suite-open-weight").get_by_text("1.05M context · 131K–236K output").first.wait_for()


def test_providers_page_pins_and_unpins_a_host(daemon, browser):
    page = browser.new_page(viewport={"width": 1280, "height": 900})
    daemon.call("PUT", "/api/providers/pinned", json={"provider": "Inceptron", "model": "z-ai/glm-5.2-20260616"})
    page.goto(daemon.url + "/providers")
    pinned = page.get_by_test_id("pinned-list")
    pinned.get_by_text("for z-ai/glm-5.2").wait_for()
    page.get_by_text("32,768 tokens").wait_for()  # the output cap
    page.get_by_role("button", name="Unpin z-ai/glm-5.2@Inceptron").click()
    pinned.get_by_text("Nothing pinned").wait_for()
    assert daemon.call("GET", "/api/providers")["pinned"] == []
