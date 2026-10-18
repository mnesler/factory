#!/usr/bin/env python3
"""Gives the app its credentials for one environment (see the app's .factory/secrets.toml).

The deploy step receives FACTORY_SECRETS_<env> (the names; a trailing ? marks optional) and one
FS__<env>__<NAME> variable per Drone secret. A required name with no value fails the deploy.

    app_env.py ENV compose OUT     write a compose override file with the app's environment
    app_env.py ENV cloudrun FILE   add an env: list to the container in the Cloud Run service spec FILE
"""

import json
import os
import sys


def values(env: str) -> dict[str, str]:
    out, missing = {}, []
    for entry in os.environ.get(f"FACTORY_SECRETS_{env}", "").split():
        name = entry.rstrip("?")
        value = os.environ.get(f"FS__{env}__{name}", "")
        if value:
            out[name] = value
        elif not entry.endswith("?"):
            missing.append(name)
    if missing:
        sys.exit(f"credentials not set for {env}: {', '.join(missing)} (set them on Factory's Credentials page)")
    return out


def compose(env: str, out: str) -> None:
    # Compose interpolates $ in values; $$ is a literal dollar.
    environment = {k: v.replace("$", "$$") for k, v in values(env).items()}
    with open(out, "w") as f:
        json.dump({"services": {"app": {"environment": environment}}}, f)


def cloudrun(env: str, path: str) -> None:
    env_vars = values(env)
    if not env_vars:
        return
    with open(path) as f:
        lines = f.read().splitlines()
    i = next(n for n, line in enumerate(lines) if line.lstrip().startswith("- image:"))
    pad = " " * (lines[i].index("-") + 2)
    block = [f"{pad}env:"] + [f"{pad}  - {{name: {k}, value: {json.dumps(v)}}}" for k, v in env_vars.items()]
    with open(path, "w") as f:
        f.write("\n".join(lines[: i + 1] + block + lines[i + 1 :]) + "\n")


if __name__ == "__main__":
    env, mode, target = sys.argv[1:4]
    {"compose": compose, "cloudrun": cloudrun}[mode](env, target)
