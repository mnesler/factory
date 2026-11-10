"""Desktop toast text must reach PowerShell as data, never as script (issue #65)."""

import os
import shutil
import subprocess
import sys

import pytest

from factory.adapters import notifiers
from factory.ports.notifier import Notification

EVIL = "x’)) | Out-Null; Write-Output INJECTED; $null = ($x.CreateTextNode(‘y"


def test_script_has_no_interpolated_text():
    assert "INJECTED" not in notifiers._TOAST_PS and "$env:FACTORY_TOAST_BODY" in notifiers._TOAST_PS


def test_windows_passes_text_through_environment(monkeypatch):
    calls = []
    monkeypatch.setattr(notifiers.platform, "system", lambda: "Windows")
    monkeypatch.setattr(notifiers, "is_wsl", lambda: False)
    monkeypatch.setattr(notifiers.subprocess, "Popen", lambda args, **kw: calls.append((args, kw)))
    notifiers.DesktopNotifier().notify(Notification(kind="x", run_id="r", title="T", body=EVIL))
    args, kw = calls[0]
    assert EVIL not in " ".join(args) and kw["env"]["FACTORY_TOAST_BODY"] == EVIL


@pytest.mark.skipif(sys.platform != "win32" or not shutil.which("powershell"), reason="needs Windows PowerShell")
def test_powershell_round_trips_curly_quotes_as_data():
    # The toast script's text-node call, on a plain XmlDocument instead of the Windows.UI toast classes.
    cmd = ("$x = New-Object System.Xml.XmlDocument; $e = $x.CreateElement('t'); "
           "$e.AppendChild($x.CreateTextNode($env:FACTORY_TOAST_BODY)) > $null; "
           "[Console]::OutputEncoding = [Text.Encoding]::UTF8; Write-Output $e.InnerText")
    out = subprocess.run(["powershell", "-NoProfile", "-Command", cmd], capture_output=True, encoding="utf-8",
                         env={**os.environ, **notifiers._toast_env("t", EVIL)})
    assert out.stdout.strip() == EVIL, out.stderr
