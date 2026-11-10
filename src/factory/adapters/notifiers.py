"""Notifier adapters: desktop, webhook, gitea, composite, recording (spec Sections 14.5, 19.5)."""

from __future__ import annotations

import json
import logging
import os
import platform
import shutil
import subprocess
import threading
from collections.abc import Callable
from dataclasses import asdict
from pathlib import Path
from typing import Any

import httpx

from factory.ports.notifier import Notification

log = logging.getLogger("factory.notify")


def is_wsl() -> bool:
    try:
        return "microsoft" in Path("/proc/version").read_text().lower()
    except OSError:
        return False


class DesktopNotifier:
    def notify(self, n: Notification) -> None:
        title, body = n.title[:200], n.body[:500]
        try:
            system = platform.system()
            if system == "Darwin" and shutil.which("osascript"):
                script = f'display notification {json.dumps(body)} with title {json.dumps(title)}'
                subprocess.Popen(["osascript", "-e", script])
            elif is_wsl() and shutil.which("powershell.exe"):
                # WSLENV forwards the text into Windows as data; it is never part of the script.
                env = {**_toast_env(title, body), "WSLENV": "FACTORY_TOAST_TITLE:FACTORY_TOAST_BODY"}
                subprocess.Popen(["powershell.exe", "-NoProfile", "-Command", _TOAST_PS],
                                 env={**os.environ, **env}, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            elif system == "Windows":
                subprocess.Popen(["powershell", "-NoProfile", "-Command", _TOAST_PS],
                                 env={**os.environ, **_toast_env(title, body)})
            elif shutil.which("notify-send"):
                subprocess.Popen(["notify-send", "--app-name=Factory", title, body])
            else:
                log.warning("no desktop notification mechanism available: %s", title)
        except OSError as exc:
            log.warning("desktop notification failed: %s", exc)


def _toast_env(title: str, body: str) -> dict[str, str]:
    return {"FACTORY_TOAST_TITLE": title, "FACTORY_TOAST_BODY": body}


# The title and body arrive through the environment and are only ever read as data: interpolating them into
# the script lets a quote character (PowerShell also treats the curly quotes as quotes) end the string.
_TOAST_PS = (
    "[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime]"
    " > $null; $t = [Windows.UI.Notifications.ToastTemplateType]::ToastText02; "
    "$x = [Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent($t); "
    "$x.GetElementsByTagName('text')[0].AppendChild($x.CreateTextNode($env:FACTORY_TOAST_TITLE)) > $null; "
    "$x.GetElementsByTagName('text')[1].AppendChild($x.CreateTextNode($env:FACTORY_TOAST_BODY)) > $null; "
    "$n = [Windows.UI.Notifications.ToastNotification]::new($x); "
    "[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('Factory').Show($n)"
)


class WebhookNotifier:
    def __init__(self, url: str):
        self.url = url

    def notify(self, n: Notification) -> None:
        try:
            httpx.post(self.url, json=asdict(n), timeout=10).raise_for_status()
        except httpx.HTTPError as exc:
            log.warning("webhook notification to %s failed: %s", self.url, exc)


class RecordingNotifier:
    """Records notifications in memory and in $FACTORY_HOME/notifications.jsonl (tests)."""

    def __init__(self, path: Path | None = None):
        self.path = path
        self.sent: list[Notification] = []
        self._lock = threading.Lock()

    def notify(self, n: Notification) -> None:
        with self._lock:
            self.sent.append(n)
            if self.path:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                with self.path.open("a") as f:
                    f.write(json.dumps(asdict(n)) + "\n")


class CompositeNotifier:
    def __init__(self, notifiers: list[Any]):
        self.notifiers = notifiers

    def notify(self, n: Notification) -> None:
        for notifier in self.notifiers:
            try:
                notifier.notify(n)
            except Exception as exc:
                log.warning("notifier %s failed: %s", type(notifier).__name__, exc)


class GiteaNotifier:
    """Forge-mode escalation: draft PR, transcript and escalation comments, `needs-human-review` (14.5).

    The heavy lifting lives in the engine (`factory.engine.forge_projection.escalate_to_forge`); this
    adapter just forwards forge-run escalations to it.
    """

    def __init__(self, handler: Callable[[Notification], None]):
        self.handler = handler

    def notify(self, n: Notification) -> None:
        if n.kind == "escalation" and n.extra.get("forge"):
            self.handler(n)
