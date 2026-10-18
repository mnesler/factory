import httpx

from factory.adapters.ci_drone import DroneCI
from factory.adapters.sonar import SonarQube

KEY = "acme_api"
FAILING = {"projectStatus": {"status": "ERROR", "conditions": [
    {"status": "OK", "metricKey": "new_coverage", "comparator": "LT", "errorThreshold": "80", "actualValue": "97.9"},
    {"status": "ERROR", "metricKey": "new_violations", "comparator": "GT", "errorThreshold": "0", "actualValue": "1"},
]}}


def sonar(analyses, issues=(), hotspots=(), seen=None):
    def handle(req: httpx.Request) -> httpx.Response:
        p = req.url.path
        if seen is not None:
            seen.append((p.rsplit("/api", 1)[-1], req.url.params.get("pullRequest")))
        if p.endswith("/project_analyses/search"):
            return httpx.Response(200, json={"analyses": analyses})
        if p.endswith("/qualitygates/project_status"):
            assert req.url.params["analysisId"] == "a-mine"
            return httpx.Response(200, json=FAILING)
        if p.endswith("/issues/search"):
            return httpx.Response(200, json={"issues": list(issues)})
        if p.endswith("/hotspots/search"):
            return httpx.Response(200, json={"hotspots": list(hotspots)})
        return httpx.Response(404)

    return SonarQube("http://sonar.test", token="t", transport=httpx.MockTransport(handle))


ISSUE = {"component": f"{KEY}:backend/app.py", "line": 12, "rule": "python:S1481", "message": "Remove unused x"}
HOTSPOT = {"component": f"{KEY}:Dockerfile", "line": 3, "ruleKey": "docker:S6471", "message": "Runs as root"}


def test_report_lists_failing_conditions_and_new_code_findings():
    s = sonar([{"key": "a-mine", "revision": "abc123"}], [ISSUE], [HOTSPOT])
    report = s.gate_report(KEY, "abc123")
    assert "new_violations = 1 (fails when above 0)" in report
    assert "new_coverage" not in report
    assert "backend/app.py:12 [python:S1481]: Remove unused x" in report
    assert "Dockerfile:3 [docker:S6471]" in report


def test_findings_are_left_out_when_a_later_analysis_replaced_them():
    s = sonar([{"key": "a-later", "revision": "def456"}, {"key": "a-mine", "revision": "abc123"}], [ISSUE])
    report = s.gate_report(KEY, "abc123")
    assert "new_violations = 1" in report and "app.py" not in report


def test_no_analysis_or_unreachable_sonar_gives_no_report():
    assert sonar([{"key": "a-other", "revision": "zzz"}]).gate_report(KEY, "abc123") == ""
    down = SonarQube("http://sonar.test", transport=httpx.MockTransport(lambda r: httpx.Response(503)))
    assert down.gate_report(KEY, "abc123") == ""


def test_drone_puts_the_gate_report_before_a_failed_sonar_log():
    seen = []
    build = {"number": 7, "after": "abc123", "event": "pull_request", "ref": "refs/pull/17/head",
             "stages": [{"number": 1, "steps": [{"number": 2, "name": "sonar-scan", "status": "failure"}]}]}

    def handle(req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("/builds/7"):
            return httpx.Response(200, json=build)
        return httpx.Response(200, json=[{"out": "QUALITY GATE STATUS: FAILED - View details\n"}])

    drone = DroneCI("http://drone.test", token="t", sonar=sonar([{"key": "a-mine", "revision": "abc123"}], seen=seen))
    drone.http = httpx.Client(base_url="http://drone.test/api", transport=httpx.MockTransport(handle))
    [(step, log)] = drone.failed_step_logs("acme/api", 7)
    assert step == "sonar-scan"
    assert log.startswith("SonarQube quality gate for abc123: ERROR\n- new_violations = 1")
    assert log.endswith("QUALITY GATE STATUS: FAILED - View details\n")
    assert ("/project_analyses/search", "17") in seen and ("/issues/search", "17") in seen
