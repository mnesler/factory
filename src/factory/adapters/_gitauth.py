"""Keep forge credentials out of git's command line, remote config and error text (issue #72).

Callers may hand git a URL with `user:token@` in it. `hide_credentials` strips that from the arguments and
supplies it as an `http.extraHeader` through the process environment instead, so it is not in the process list
or written into a mirror's config. `redact` scrubs any URL userinfo from text such as git's error output.
"""

from __future__ import annotations

import base64
import re
from urllib.parse import urlsplit, urlunsplit

_URL = re.compile(r"(https?://)[^/\s@]*@", re.IGNORECASE)


def redact(text: str) -> str:
    return _URL.sub(r"\1***@", text)


def hide_credentials(args: list[str], env: dict[str, str]) -> tuple[list[str], dict[str, str]]:
    clean: list[str] = []
    creds: tuple[str, str] | None = None
    for a in args:
        parts = urlsplit(a) if a.lower().startswith(("http://", "https://")) else None
        if parts and parts.username is not None:
            host = parts.hostname or ""
            netloc = f"{host}:{parts.port}" if parts.port else host
            clean.append(urlunsplit((parts.scheme, netloc, parts.path, parts.query, parts.fragment)))
            creds = (parts.username, parts.password or "")
        else:
            clean.append(a)
    if creds is None:
        return args, env
    header = "Authorization: Basic " + base64.b64encode(f"{creds[0]}:{creds[1]}".encode()).decode()
    return clean, {**env, "GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "http.extraHeader",
                   "GIT_CONFIG_VALUE_0": header}
