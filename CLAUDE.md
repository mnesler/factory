# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

Factory: a durable, self-steering software factory (issue -> plan -> locked acceptance tests -> sandboxed implementation -> review -> PR -> CI -> deploy). `software-factory-spec.md` is the authoritative spec (section numbers are referenced from code and README, e.g. config keys in 20.2); `schedules-spec.md` covers schedules. `README.md` covers running it. Python >=3.12, managed with `uv`; the UI in `web/` is Next.js built to static files served by the daemon.

## Commands

```sh
uv sync && uv run playwright install chromium   # setup (browser tests need chromium)
make test-fast                                  # unit, contract and architecture tests (no services/keys)
uv run pytest                                   # everything, incl. engine, crash/restart, upgrade, browser tests
uv run pytest tests/unit/test_x.py::test_name   # single test
make lint                                       # ruff + import-linter (lint-imports) + tsc in web/
make web                                        # build UI into src/factory/static (needs Node 22)
uv run factory serve                            # run daemon in the foreground (UI at 127.0.0.1:8765)
```

Postgres variant: `FACTORY_TEST_POSTGRES_URL=postgresql://... FACTORY_TEST_STORAGE=postgres uv run pytest`. Opt-in markers: `slow`, `container`, `postgres`, `gitea` (`FACTORY_TEST_GITEA_URL`), `realmodel` (`FACTORY_TEST_REAL_MODEL=1` + `OPENROUTER_API_KEY`). Default suite uses scripted PydanticAI `FunctionModel`s and `fake` adapters (`*_fake.py`, `factory.testing`). Test timeout is 300s; ruff line length 120.

## Architecture

Hexagonal layout under `src/factory/`, enforced by import-linter contracts in `pyproject.toml` (and `tests/test_architecture.py`):

- `domain/`: pure logic (graphs, gate, routing, conditions, watchdog, memory, calibration, postmortem, prompts). No I/O.
- `ports/`: interfaces. `engine/`: DBOS workflows/steps (runtime, nodes, tier0 detectors, judges, forge/release/incident services, reconciler). `domain`, `engine`, `ports` must not import sqlalchemy, httpx, docker, fastapi, etc.
- `adapters/`: the only code touching drivers/services (SQL storage + alembic migrations, Gitea forge, Drone CI, container/no-op sandbox, opencode coder, OTel, Sonar, GCP obs, event bus). Each port has a real and a `fake` adapter. **Only `bootstrap.py` may import adapters**; `container.py` is the wiring result.
- `daemon/`: FastAPI app, routes, SSE. `cli.py`: Typer CLI that auto-starts the daemon in the background and talks to it over HTTP. `config.py` reads `$FACTORY_HOME/config.toml` (default `~/.factory`).

Key concepts spanning files:
- Run pipeline: `Plan -> AuthorAcceptance -> CheckRed -> Implement -> Verify` (+ `Review -> Seal -> PublishPR -> AwaitCI -> Merge` for forge issues). Runs are durable DBOS workflows and must resume after `kill -9`; workflow definition changes need versioning (`factory upgrade-runs`).
- Locked gate: acceptance tests and base-version test/pipeline files are locked; Verify overlays them then runs `.factory/verify.toml`; edits to tests trip `gate_tamper`.
- Tiered failure handling: Tier 0 detectors (no model call) -> Tier 1-2 judges -> Tier 3 human. Confirmed memory lets Tier 0 auto-fix repeats.
- Forge mode is enabled purely by `[forge]` config; Gitea is a projection of run state (`forge_projection.py`).
- Storage defaults to SQLite (busy timeout 60s), optional Postgres; schema changes need an alembic migration in `adapters/sql/migrations/versions/`.
- `templates/` holds onboarding/deploy repo templates; `stack/` is the local Gitea/Drone/Sonar docker stack (`factory stack up`).

Credentials come from env vars only (`OPENROUTER_API_KEY`, `FACTORY_GITEA_TOKEN`, `FACTORY_GITEA_WEBHOOK_SECRET`, `FACTORY_DRONE_TOKEN`, `GOOGLE_APPLICATION_CREDENTIALS`) and must never reach the sandbox. The one exception is the opt-in `coder.engine = "opencode"`, which passes `OPENROUTER_API_KEY` into the container (documented in README and spec 3.5). `--sandbox none` is never the default and is refused in forge mode.
