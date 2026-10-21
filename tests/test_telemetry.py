"""OpenTelemetry export from a real daemon to an OTLP/HTTP receiver (spec Section 4.1)."""

from __future__ import annotations

import threading
from collections import defaultdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import pytest
from opentelemetry.proto.collector.logs.v1.logs_service_pb2 import ExportLogsServiceRequest
from opentelemetry.proto.collector.metrics.v1.metrics_service_pb2 import ExportMetricsServiceRequest
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest

from factory.config import TelemetryCfg
from factory.telemetry import run_id_for, setup
from factory.testing import make_python_repo
from tests.conftest import free_port
from tests.daemon_harness import Daemon, write_config

REQUESTS = {"/v1/traces": ExportTraceServiceRequest, "/v1/metrics": ExportMetricsServiceRequest,
            "/v1/logs": ExportLogsServiceRequest}


class Receiver:
    """A minimal OTLP/HTTP collector that keeps every decoded export request."""

    def __init__(self) -> None:
        self.got: dict[str, list[Any]] = defaultdict(list)
        got = self.got

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                body = self.rfile.read(int(self.headers["Content-Length"]))
                msg = REQUESTS[self.path]()
                msg.ParseFromString(body)
                got[self.path].append(msg)
                self.send_response(200)
                self.send_header("Content-Type", "application/x-protobuf")
                self.end_headers()

            def log_message(self, *args: Any) -> None:
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", free_port()), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def spans(self) -> list[tuple[str, dict[str, Any], str]]:
        out = []
        for req in self.got["/v1/traces"]:
            for rs in req.resource_spans:
                for ss in rs.scope_spans:
                    for s in ss.spans:
                        attrs = {a.key: getattr(a.value, a.value.WhichOneof("value")) for a in s.attributes}
                        out.append((s.name, attrs, s.trace_id.hex()))
        return out

    def metric_points(self, name: str) -> list[dict[str, Any]]:
        out = []
        for req in self.got["/v1/metrics"]:
            for rm in req.resource_metrics:
                for sm in rm.scope_metrics:
                    for m in sm.metrics:
                        if m.name == name:
                            data = getattr(m, m.WhichOneof("data"))
                            for p in data.data_points:
                                out.append({a.key: a.value.string_value for a in p.attributes})
        return out

    def log_bodies(self) -> list[str]:
        return [r.body.string_value for req in self.got["/v1/logs"] for rl in req.resource_logs
                for sl in rl.scope_logs for r in sl.log_records]


@pytest.mark.parametrize(("wid", "run"), [
    ("r-1", "r-1"), ("r-1/Plan/1", "r-1"), ("r-1/Implement/2:judge:loop", "r-1"), ("r-1@v3", "r-1"),
    ("r-1/postmortem/4", "r-1"), ("incident-a1:triage", None), ("reconcile:o/r:pr", None),
    ("sched-factory-postmortem-sweep-2026", None), ("0b5c2c1e-1111-2222-3333-444455556666", None), (None, None),
])
def test_run_id_for_workflow_ids(wid, run):
    assert run_id_for(wid) == run


def test_disabled_by_default_installs_nothing():
    from opentelemetry import trace

    assert TelemetryCfg().enabled is False
    assert setup(TelemetryCfg()) is False
    assert isinstance(trace.get_tracer_provider(), trace.ProxyTracerProvider)


def test_exported_spans_name_the_model_and_move_scheduled_work_aside():
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    from factory.telemetry import _span_exporter

    mem = InMemorySpanExporter()
    tracer = TracerProvider()
    tracer.add_span_processor(SimpleSpanProcessor(_span_exporter(mem, "factory-background")))
    t = tracer.get_tracer("test")
    t.start_span("chat role:codergen", attributes={"gen_ai.request.model": "role:codergen",
                                                   "gen_ai.response.model": "z-ai/glm-5.2"}).end()
    t.start_span("poll_ci", attributes={"factory.workflow_id": "sched-factory-reconciler-2026"}).end()
    t.start_span("verify", attributes={"factory.workflow_id": "r-1/Verify/1"}).end()
    model, poll, verify = mem.get_finished_spans()
    assert model.attributes["llm.model_name"] == "z-ai/glm-5.2"
    assert model.attributes["gen_ai.request.model"] == "role:codergen"
    assert poll.resource.attributes["openinference.project.name"] == "factory-background"
    assert "openinference.project.name" not in verify.resource.attributes
    assert verify.attributes == {"factory.workflow_id": "r-1/Verify/1"}


@pytest.mark.slow
def test_daemon_exports_traces_metrics_and_logs_over_otlp(tmp_path):
    rx = Receiver()
    home = tmp_path / "home"
    d = Daemon(home, write_config(home, extra=f'[telemetry]\nenabled = true\nendpoint = "{rx.url}"\n'
                                              'metric_interval = "500ms"\n')).start()
    try:
        repo = make_python_repo(tmp_path / "repo")
        run_id = d.call("POST", "/api/runs", json={"goal": "add two numbers", "repo": str(repo), "sandbox": "none",
                                                   "run_id": "otel-run"})["run_id"]
        assert d.wait_status(run_id)["status"] == "succeeded"
        d.wait_for(lambda: rx.metric_points("factory.runs.finished"), 30, "factory.runs.finished")
    finally:
        d.stop()  # flushes batched spans and logs
    rx.server.shutdown()

    in_run = [(name, a, t) for name, a, t in rx.spans() if a.get("factory.run_id") == run_id]
    names = {name for name, _, _ in in_run}
    assert {"run_workflow", "code_phase_workflow", "codergen_workflow", "verify"} <= names, sorted(names)
    assert len({t for _, _, t in in_run}) == 1, "a run's queued workflows should stay on one trace"
    model = [a for _, a, _ in in_run if "gen_ai.operation.name" in a]
    assert model, "no PydanticAI model spans in the run"
    assert any("gen_ai.usage.input_tokens" in a for a in model)
    assert any(a.get("dbos.operation.workflow_id", "").startswith(f"{run_id}/") for _, a, _ in in_run)
    http = {name for name, _, _ in rx.spans() if name.split(" ")[0] in ("GET", "POST") or name.startswith("fastapi.")}
    assert http == {"POST /api/runs"}, "polling must not be traced"
    assert {"status": "succeeded", "mode": "standalone", "graph": "default"} in rx.metric_points("factory.runs.finished")
    assert rx.metric_points("gen_ai.client.token.usage")
    assert any("telemetry: exporting" in b for b in rx.log_bodies())
