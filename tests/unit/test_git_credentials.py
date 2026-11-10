"""Forge tokens stay out of git's argv, mirror config and error messages (issue #72)."""

import base64
import http.server
import threading

import pytest

from factory.adapters import _gitauth
from factory.adapters.workspace_git import GitError, GitWorkspace, run_git

URL = "https://factory-bot:s3cret-token@gitea.example/org/repo.git"


def test_hide_credentials_moves_userinfo_to_env_header():
    args, env = _gitauth.hide_credentials(["clone", URL, "dest"], {})
    assert args == ["clone", "https://gitea.example/org/repo.git", "dest"]
    assert "s3cret-token" not in " ".join(args)
    assert env["GIT_CONFIG_KEY_0"] == "http.extraHeader" and env["GIT_CONFIG_VALUE_0"].startswith("Authorization: Basic ")


def test_hide_credentials_keeps_port_and_ignores_plain_args():
    args, _ = _gitauth.hide_credentials(["fetch", "http://u:p@host:3000/a.git"], {})
    assert args[1] == "http://host:3000/a.git"
    same, env = _gitauth.hide_credentials(["status", "file:///x"], {"A": "1"})
    assert same == ["status", "file:///x"] and env == {"A": "1"}


def test_error_message_redacts_token(tmp_path):
    with pytest.raises(GitError) as e:
        run_git(["clone", "-q", "https://factory-bot:s3cret-token@127.0.0.1:1/org/repo.git", str(tmp_path / "x")])
    assert "s3cret-token" not in str(e.value)


def test_token_is_sent_as_header_and_not_stored(tmp_path):
    got = []

    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            got.append((self.path, self.headers.get("Authorization")))
            self.send_response(404)
            self.end_headers()

        def log_message(self, *a):
            pass

    srv = http.server.HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    ws = GitWorkspace(tmp_path / "home")
    url = f"http://factory-bot:s3cret-token@127.0.0.1:{srv.server_port}/org/repo.git"
    try:
        with pytest.raises(GitError) as e:
            ws._fetch_mirror(url, "k")
    finally:
        srv.shutdown()
    want = "Basic " + base64.b64encode(b"factory-bot:s3cret-token").decode()
    assert got and all(a == want for _, a in got if a), got
    assert "s3cret-token" not in str(e.value)
    for f in (tmp_path / "home").rglob("*"):
        if f.is_file():
            assert b"s3cret-token" not in f.read_bytes(), f
