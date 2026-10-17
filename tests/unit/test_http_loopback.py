"""`http://*.localhost` reaches 127.0.0.1 with its Host header intact, whatever the system resolver says."""

import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

from factory.adapters.http import client, is_loopback_name


def test_localhost_names_connect_to_loopback_and_keep_host():
    class Echo(BaseHTTPRequestHandler):
        def do_GET(self):
            body = self.headers["Host"].encode()
            self.send_response(200)
            self.send_header("content-length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    srv = HTTPServer(("127.0.0.1", 0), Echo)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        port = srv.server_address[1]
        with client(timeout=5) as c:
            assert c.get(f"http://gitea.factory-test.localhost:{port}/").text == f"gitea.factory-test.localhost:{port}"
    finally:
        srv.shutdown()


def test_only_localhost_names_are_rewritten():
    assert is_loopback_name("localhost") and is_loopback_name("drone.localhost")
    assert not is_loopback_name("localhost.example.com") and not is_loopback_name("example.com")
