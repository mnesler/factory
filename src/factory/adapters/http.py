"""HTTP clients for the stack's services.

`*.localhost` names are loopback by definition (RFC 6761), and browsers, curl and git resolve them so, but the system
resolver often does not (WSL, minimal containers). Requests to `http://<name>.localhost` therefore connect to
127.0.0.1 and keep their `Host` header, which is what Traefik routes on.
"""

from __future__ import annotations

from typing import Any

import httpx


def is_loopback_name(host: str) -> bool:
    return host == "localhost" or host.endswith(".localhost")


class LoopbackTransport(httpx.HTTPTransport):
    def handle_request(self, request: httpx.Request) -> httpx.Response:
        if request.url.scheme == "http" and is_loopback_name(request.url.host):
            request.url = request.url.copy_with(host="127.0.0.1")  # the Host header was set from the original URL
        return super().handle_request(request)


def client(**kwargs: Any) -> httpx.Client:
    return httpx.Client(transport=LoopbackTransport(), **kwargs)
