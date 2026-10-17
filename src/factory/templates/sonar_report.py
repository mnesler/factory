"""Explain a failed SonarQube quality gate in CI output.

The scanner only prints "QUALITY GATE STATUS: FAILED", which tells a reader (human or agent) nothing about what to
fix. Run after a failed scan, this prints the failing conditions and the new-code issues, security hotspots and
uncovered files behind them, then exits 1. Needs SONAR_HOST_URL and a SONAR_TOKEN with Browse on the project.
Standard library only: it runs in the sonar-scanner image.
"""

from __future__ import annotations

import base64
import json
import os
import sys
import urllib.parse
import urllib.request

CONDITIONS = {
    "new_coverage": "coverage on new code (%)",
    "new_violations": "new issues",
    "new_security_hotspots_reviewed": "security hotspots reviewed on new code (%)",
    "new_duplicated_lines_density": "duplicated lines on new code (%)",
    "new_reliability_rating": "reliability rating on new code",
    "new_security_rating": "security rating on new code",
    "new_maintainability_rating": "maintainability rating on new code",
}
COMPARATORS = {"LT": "must be at least", "GT": "must be at most"}


def project_key(path: str = "sonar-project.properties") -> str:
    with open(path) as f:
        for line in f:
            if line.strip().startswith("sonar.projectKey="):
                return line.split("=", 1)[1].strip()
    raise SystemExit("sonar-report: no sonar.projectKey in sonar-project.properties")


def get(path: str, **params: str) -> dict:
    url = os.environ.get("SONAR_HOST_URL", "http://sonarqube:9000").rstrip("/") + path
    req = urllib.request.Request(url + "?" + urllib.parse.urlencode(params))
    auth = base64.b64encode(f"{os.environ.get('SONAR_TOKEN', '')}:".encode()).decode()
    req.add_header("Authorization", f"Basic {auth}")
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.load(resp)


def where(component: str, line: int | None) -> str:
    path = component.split(":", 1)[-1]
    return f"{path}:{line}" if line else path


def main() -> int:
    key = project_key()
    print("\n==== Why the SonarQube quality gate failed ====")
    status = get("/api/qualitygates/project_status", projectKey=key)["projectStatus"]
    failing = [c for c in status.get("conditions", []) if c.get("status") == "ERROR"]
    for c in failing:
        name = CONDITIONS.get(c["metricKey"], c["metricKey"])
        rule = COMPARATORS.get(c["comparator"], c["comparator"])
        print(f"- {name}: {c.get('actualValue')} ({rule} {c['errorThreshold']})")
    metrics = {c["metricKey"] for c in failing}

    if metrics & {"new_violations", "new_reliability_rating", "new_security_rating", "new_maintainability_rating"}:
        issues = get("/api/issues/search", componentKeys=key, resolved="false", inNewCodePeriod="true", ps="100")
        print("\nNew issues (fix each one):")
        for i in issues.get("issues", []):
            print(f"  {where(i['component'], i.get('line'))} [{i['rule']}, {i['severity']}] {i['message']}")

    if "new_security_hotspots_reviewed" in metrics:
        hotspots = get("/api/hotspots/search", projectKey=key, status="TO_REVIEW", inNewCodePeriod="true", ps="100")
        print("\nSecurity hotspots to resolve (change the code so the pattern is gone):")
        for h in hotspots.get("hotspots", []):
            print(f"  {where(h['component'], h.get('line'))} [{h['ruleKey']}] {h['message']}")

    if "new_coverage" in metrics:
        tree = get("/api/measures/component_tree", component=key, metricKeys="new_uncovered_lines,new_lines_to_cover",
                   qualifiers="FIL", strategy="leaves", ps="200")
        print("\nFiles with uncovered new lines (add tests for them):")
        for comp in tree.get("components", []):
            m = {x["metric"]: (x.get("period") or {}).get("value", x.get("value")) for x in comp.get("measures", [])}
            uncovered, total = m.get("new_uncovered_lines"), m.get("new_lines_to_cover")
            if float(uncovered or 0) > 0:
                print(f"  {comp['path']}: {uncovered} of {total} new lines uncovered")
    print("==== end of SonarQube report ====\n")
    return 1


if __name__ == "__main__":
    sys.exit(main())
