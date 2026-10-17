"""The `gcp` Observability adapter: Cloud Monitoring alerts pulled from Pub/Sub, Cloud Logging, Cloud Run
revisions (spec Section 17.1). Needs the `gcp` extra and GOOGLE_APPLICATION_CREDENTIALS."""

from __future__ import annotations

import json
from typing import Any

from factory.ports.observability import Alert


class GcpObservability:
    name = "gcp"

    def __init__(self, subscription: str, environments: dict[str, Any]):
        self.subscription = subscription
        self.environments = environments
        self._subscriber: Any = None

    def _sub(self) -> Any:
        if self._subscriber is None:
            from google.cloud import pubsub_v1

            self._subscriber = pubsub_v1.SubscriberClient()
        return self._subscriber

    def pull_alerts(self, max_messages: int = 20) -> list[Alert]:
        resp = self._sub().pull(request={"subscription": self.subscription, "max_messages": max_messages},
                                timeout=30)
        alerts = []
        for rm in resp.received_messages:
            data = json.loads(rm.message.data.decode() or "{}")
            inc = data.get("incident", data)
            labels = (inc.get("resource") or {}).get("labels") or {}
            meta = (inc.get("metadata") or {}).get("user_labels") or {}
            service = labels.get("service_name", inc.get("resource_name", "unknown"))
            env = meta.get("environment") or labels.get("environment") or self._env_for(labels.get("project_id"))
            alerts.append(Alert(
                id=str(inc.get("incident_id", rm.message.message_id)), policy=str(inc.get("policy_name", "")),
                service=service.rsplit("-", 1)[0] if service.endswith(f"-{env}") else service, environment=env,
                condition=str(inc.get("condition_name", "")), started_at=str(inc.get("started_at", "")),
                summary=str(inc.get("summary", "")), revision=labels.get("revision_name"), payload=data,
                ack_id=rm.ack_id))
        return alerts

    def _env_for(self, project: str | None) -> str:
        for name, env in self.environments.items():
            if getattr(env, "project", None) == project:
                return name
        return "prod"

    def ack(self, alert: Alert) -> None:
        if alert.ack_id:
            self._sub().acknowledge(request={"subscription": self.subscription, "ack_ids": [alert.ack_id]})

    def logs(self, service: str, environment: str, start: str, end: str) -> str:
        from google.cloud import logging as gcl

        env = self.environments.get(environment)
        client = gcl.Client(project=getattr(env, "project", None))
        flt = (f'resource.type="cloud_run_revision" AND resource.labels.service_name="{service}-{environment}" '
               f'AND timestamp>="{start}" AND timestamp<="{end}"')
        lines = [f"{e.timestamp.isoformat()} {e.severity or ''} {e.payload}"
                 for e in client.list_entries(filter_=flt, order_by=gcl.ASCENDING, max_results=2000)]
        return "\n".join(lines)

    def revision_sha(self, service: str, environment: str, revision: str | None) -> str | None:
        if not revision:
            return None
        from google.cloud import run_v2

        env = self.environments.get(environment)
        name = (f"projects/{getattr(env, 'project', '')}/locations/{getattr(env, 'region', '')}/services/"
                f"{service}-{environment}/revisions/{revision}")
        rev = run_v2.RevisionsClient().get_revision(name=name)
        return dict(rev.labels).get("git-sha")
