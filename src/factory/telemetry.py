"""OpenTelemetry export (spec Section 4.1).

Traces come from DBOS (workflows and steps) and PydanticAI (agent runs, model requests, tool calls); every span
inside a run carries `factory.run_id`. Metrics are PydanticAI's `gen_ai.*` instruments plus the `factory.*`
counters below. Logs are the daemon's Python logging. Everything goes over OTLP/HTTP to one endpoint, so any
OpenTelemetry backend works. With telemetry disabled the API calls below are no-ops.
"""

from __future__ import annotations

import logging
import re
from typing import Any

from opentelemetry import metrics, trace

from factory.config import TelemetryCfg, parse_duration

log = logging.getLogger("factory.telemetry")

_meter = metrics.get_meter("factory")
RUNS_FINISHED = _meter.create_counter("factory.runs.finished", description="Runs that reached a final status")
RUN_DURATION = _meter.create_histogram("factory.run.duration", unit="s", description="Run wall-clock time")
RUN_TOKENS = _meter.create_histogram("factory.run.tokens", unit="{token}", description="Tokens used by a run")
PAUSES = _meter.create_counter("factory.pauses", description="Runs paused for a human (Tier 3)")
TRIPS = _meter.create_counter("factory.watchdog.trips", description="Tier 0 signals tripped")
POSTMORTEMS = _meter.create_counter("factory.postmortems", description="Post-mortems finished")

# Workflow IDs that do not belong to a run (Section 5.1).
_NOT_A_RUN = re.compile(r"^(incident-|reconcile:|sched-|[0-9a-f]{8}-[0-9a-f]{4}-)")
_providers: dict[str, Any] = {}


def run_id_for(workflow_id: str | None) -> str | None:
    """`<run>`, `<run>/<node>/<n>`, `<run>/<node>/<n>:judge:<sig>`, `<run>@<version>` all map to `<run>`."""
    if not workflow_id or _NOT_A_RUN.match(workflow_id):
        return None
    return re.split(r"[/:@]", workflow_id, maxsplit=1)[0] or None


def _run_id_processor() -> Any:
    from opentelemetry.sdk.trace import SpanProcessor

    class RunIdSpanProcessor(SpanProcessor):
        """Tags every span started inside a DBOS workflow with the run it belongs to."""

        def on_start(self, span: Any, parent_context: Any = None) -> None:
            from dbos import DBOS

            try:
                wid = DBOS.workflow_id
            except Exception:
                wid = None
            if wid:
                span.set_attribute("factory.workflow_id", wid)
                run_id = run_id_for(wid)
                if run_id:
                    span.set_attribute("factory.run_id", run_id)
                    span.set_attribute("session.id", run_id)  # how Langfuse and Phoenix group traces

    return RunIdSpanProcessor()


def setup(cfg: TelemetryCfg, *, span_exporter: Any = None, metric_reader: Any = None,
          log_exporter: Any = None) -> bool:
    """Install the global providers once per process. The exporters are for tests; by default OTLP/HTTP."""
    if not cfg.enabled or _providers:
        return bool(_providers)
    from opentelemetry.sdk.resources import Resource

    from factory import __version__

    resource = Resource.create({"service.name": cfg.service_name, "service.version": __version__})
    base = cfg.endpoint.rstrip("/")
    if cfg.traces:
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import BatchSpanProcessor, SimpleSpanProcessor

        tp = TracerProvider(resource=resource)
        tp.add_span_processor(_run_id_processor())
        if span_exporter is None:
            from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter

            tp.add_span_processor(BatchSpanProcessor(OTLPSpanExporter(endpoint=f"{base}/v1/traces")))
        else:
            tp.add_span_processor(SimpleSpanProcessor(span_exporter))
        trace.set_tracer_provider(tp)
        _providers["traces"] = tp
    if cfg.metrics:
        from opentelemetry.sdk.metrics import MeterProvider

        if metric_reader is None:
            from opentelemetry.exporter.otlp.proto.http.metric_exporter import OTLPMetricExporter
            from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader

            metric_reader = PeriodicExportingMetricReader(
                OTLPMetricExporter(endpoint=f"{base}/v1/metrics"),
                export_interval_millis=parse_duration(cfg.metric_interval) * 1000)
        mp = MeterProvider(resource=resource, metric_readers=[metric_reader])
        metrics.set_meter_provider(mp)
        _providers["metrics"] = mp
    from opentelemetry._logs import set_logger_provider
    from opentelemetry.sdk._logs import LoggerProvider

    lp = LoggerProvider(resource=resource)
    set_logger_provider(lp)  # also when logs are off: DBOS warns when it finds no provider
    if cfg.logs:
        from opentelemetry.instrumentation.logging.handler import LoggingHandler
        from opentelemetry.sdk._logs.export import BatchLogRecordProcessor, SimpleLogRecordProcessor

        if log_exporter is None:
            from opentelemetry.exporter.otlp.proto.http._log_exporter import OTLPLogExporter

            lp.add_log_record_processor(BatchLogRecordProcessor(OTLPLogExporter(endpoint=f"{base}/v1/logs")))
        else:
            lp.add_log_record_processor(SimpleLogRecordProcessor(log_exporter))
        handler = LoggingHandler(level=logging.INFO, logger_provider=lp)
        handler.addFilter(lambda r: not r.name.startswith("dbos"))  # DBOS attaches its own OTLP handler
        logging.getLogger().addHandler(handler)
        _providers["logs"] = lp

    from pydantic_ai import Agent
    from pydantic_ai.models.instrumented import InstrumentationSettings

    Agent.instrument_all(InstrumentationSettings(
        tracer_provider=_providers.get("traces"), meter_provider=_providers.get("metrics"),
        include_content=cfg.include_content, include_binary_content=False))
    log.info("telemetry: exporting %s to %s", ", ".join(_providers), base if span_exporter is None else "test")
    return True


def flush() -> None:
    for p in _providers.values():
        try:
            p.force_flush()
        except Exception as exc:
            log.warning("telemetry flush failed: %s", exc)


def shutdown() -> None:
    for p in _providers.values():
        try:
            p.shutdown()
        except Exception as exc:
            log.warning("telemetry shutdown failed: %s", exc)
