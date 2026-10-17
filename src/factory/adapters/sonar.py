"""Quality-gate details from SonarQube.

The scanner's log only says `QUALITY GATE STATUS: FAILED`, which Implement cannot act on. This looks up the analysis
of the built sha (in its pull request's analyses, with the community branch plugin) and reports the failing
conditions. Issues and hotspots describe the latest analysis only, so they are added when that analysis is the
build's own.
"""

from __future__ import annotations

import os
from typing import Any

import httpx

from factory.adapters import http

COMPARATORS = {"LT": "below", "GT": "above"}


class SonarQube:
    def __init__(self, url: str, token: str | None = None, transport: httpx.BaseTransport | None = None):
        token = token or os.environ.get("FACTORY_SONAR_TOKEN", "")
        kwargs: dict[str, Any] = {"base_url": f"{url.rstrip('/')}/api", "timeout": 30,
                                  "auth": (token, "") if token else None}
        self.http = httpx.Client(transport=transport, **kwargs) if transport else http.client(**kwargs)

    def _get(self, path: str, **params: Any) -> dict[str, Any]:
        r = self.http.get(path, params=params)
        r.raise_for_status()
        return r.json()

    def gate_report(self, project_key: str, sha: str, pull_request: str | None = None) -> str:
        """Failing gate conditions for the analysis of `sha`; empty when there is none or SonarQube is unreachable."""
        scope = {"pullRequest": pull_request} if pull_request else {}
        try:
            analyses = self._get("/project_analyses/search", project=project_key, ps=100, **scope).get("analyses", [])
            mine = next((a for a in analyses if a.get("revision") == sha), None)
            if mine is None:
                return ""
            status = self._get("/qualitygates/project_status", analysisId=mine["key"])["projectStatus"]
            lines = [f"SonarQube quality gate for {sha[:12]}: {status['status']}"]
            for cond in status.get("conditions", []):
                if cond["status"] == "ERROR":
                    limit = f"{COMPARATORS.get(cond['comparator'], cond['comparator'])} {cond['errorThreshold']}"
                    lines.append(f"- {cond['metricKey']} = {cond.get('actualValue')} (fails when {limit})")
            if analyses[0]["key"] == mine["key"]:
                lines += self._new_code_findings(project_key, scope)
            return "\n".join(lines)
        except (httpx.HTTPError, KeyError, ValueError):
            return ""

    def _new_code_findings(self, project_key: str, scope: dict[str, str]) -> list[str]:
        issues = self._get("/issues/search", componentKeys=project_key, inNewCodePeriod="true", resolved="false",
                           ps=20, **scope).get("issues", [])
        hotspots = self._get("/hotspots/search", projectKey=project_key, inNewCodePeriod="true", status="TO_REVIEW",
                             ps=20, **scope).get("hotspots", [])
        out = [f"Issue {where(i)} [{i['rule']}]: {i['message']}" for i in issues]
        out += [f"Security hotspot to fix or mark safe {where(h)} [{h['ruleKey']}]: {h['message']}" for h in hotspots]
        return out


def where(finding: dict[str, Any]) -> str:
    path = finding["component"].split(":", 1)[-1]
    return f"{path}:{finding['line']}" if finding.get("line") else path
