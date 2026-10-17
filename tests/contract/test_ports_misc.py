"""Notifier, ModelFactory and EventBus contracts."""

import asyncio
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

from pydantic_ai.messages import ModelResponse, TextPart

from factory.adapters.eventbus import InProcessEventBus
from factory.adapters.models import OpenRouterModelFactory, ScriptedModelFactory
from factory.adapters.notifiers import CompositeNotifier, RecordingNotifier, WebhookNotifier
from factory.config import ModelsCfg
from factory.ports.notifier import Notification


def n():
    return Notification(kind="escalation", run_id="r", title="t", body="b", signal="loop")


def test_recording_notifier(tmp_path):
    rec = RecordingNotifier(tmp_path / "n.jsonl")
    rec.notify(n())
    assert rec.sent[0].signal == "loop"
    assert json.loads((tmp_path / "n.jsonl").read_text())["run_id"] == "r"


def test_composite_continues_past_failures():
    class Boom:
        def notify(self, _):
            raise RuntimeError("down")

    rec = RecordingNotifier()
    CompositeNotifier([Boom(), rec]).notify(n())
    assert len(rec.sent) == 1


def test_webhook_notifier_posts():
    got = []

    class H(BaseHTTPRequestHandler):
        def do_POST(self):
            got.append(json.loads(self.rfile.read(int(self.headers["content-length"]))))
            self.send_response(204)
            self.end_headers()

        def log_message(self, *a):
            pass

    srv = HTTPServer(("127.0.0.1", 0), H)
    t = threading.Thread(target=srv.handle_request)
    t.start()
    WebhookNotifier(f"http://127.0.0.1:{srv.server_address[1]}/hook").notify(n())
    t.join(5)
    srv.server_close()
    assert got and got[0]["signal"] == "loop"


def test_scripted_model_factory():
    f = ScriptedModelFactory(lambda role, messages, info: ModelResponse(parts=[TextPart(role)]))
    assert f.model_for("tier1") is f.model_for("tier1")
    assert f.model_name("review") == "scripted-review"
    assert f.model_name("review", {"review": "x/y"}) == "x/y"


def test_openrouter_factory_builds_models_without_network(monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "test")
    f = OpenRouterModelFactory(ModelsCfg(codergen="anthropic/claude-opus-5.5"))
    m = f.model_for("codergen")
    assert m.model_name == "anthropic/claude-opus-5.5"
    assert f.override_model("x/y").model_name == "x/y"


def test_event_bus_cross_thread():
    async def main():
        bus = InProcessEventBus()
        sub = bus.subscribe()
        threading.Thread(target=lambda: [bus.publish(i) for i in (1, 2, 3)]).start()
        got = [await sub.get(5) for _ in range(3)]
        sub.close()
        bus.publish(4)
        return got

    assert asyncio.run(main()) == [1, 2, 3]
