# Factory

A durable, self-steering, self-learning software factory. Work arrives as a Gitea issue (or a one-line goal
from the CLI). Factory plans it, writes acceptance tests and **locks** them, implements against them in a
sandbox, has the change reviewed, and opens a pull request. CI gates run on the PR, merged changes are
deployed through dev, staging and prod, and production incidents come back as new issues.

The specification is [`software-factory-spec.md`](software-factory-spec.md). This README covers running it.

## Quick start (standalone)

```sh
uv sync
make web                                 # build the UI (optional; needs Node 22)
export OPENROUTER_API_KEY=...
cd ~/src/my-repo
uv run --project ~/factory factory run "add a --verbose flag to the CLI" --follow
uv run --project ~/factory factory apply <run_id> --merge
```

The first CLI call starts the daemon (`factory serve`) in the background; the UI is at
http://127.0.0.1:8765. Runs survive crashes and restarts: `kill -9` the daemon at any point and start it
again, and every run resumes where it was.

Tools run in a per-run container by default (`[sandbox] backend = "container"`, Docker or Podman, network
off). `--sandbox none` runs them directly on this machine; it is never the default and is refused in forge
mode.

## How a run works

`Plan -> AuthorAcceptance -> CheckRed -> Implement -> Verify` (standalone), plus
`Review -> Seal -> PublishPR -> AwaitCI -> Merge` for issues. AuthorAcceptance's tests and every test and
pipeline file at the base are locked; Verify overlays them before running `.factory/verify.toml`, so an agent
that edits a test gains nothing and trips `gate_tamper`. CheckRed refuses tests that pass with no
implementation. Tier 0 detectors (loops, error cascades, stagnation, no progress, repeated reviews or CI
failures) trip between tool rounds; Tier 1-2 judges (models outside the acting agent's context) steer,
restart or escalate; Tier 3 is you, through a desktop notification, the UI card, the CLI or a
`/factory resume ...` comment. Verdicts that work become memory, and confirmed memory lets Tier 0 fix a
repeat failure with no model call.

## CLI

| Command | |
|---|---|
| `factory serve` | Run the daemon in the foreground |
| `factory run "<goal>" [--repo P \| --new-repo N \| --greenfield] [--approve-plan] [--model ROLE=SLUG] [--suite claude\|open-weight] [--follow]` | Standalone run |
| `factory run --issue OWNER/REPO#N` | Queue a forge issue |
| `factory status [RUN]`, `factory logs RUN [-f]` | Inspect |
| `factory steer RUN "msg"`, `factory resume RUN --action A [-m MSG]`, `factory stop RUN` | Steer and answer pauses |
| `factory apply RUN --merge \| --patch F \| --new-repo N` | Deliver a standalone run |
| `factory upgrade-runs [--dry-run]` | Migrate runs pending under an older workflow version |
| `factory memory [list\|show\|retire\|confirm]`, `factory calibrate` | Memory and judge calibration |
| `factory postmortem RUN_ID`, `factory lessons [list\|show\|accept\|reject\|edit]`, `factory overlays [list\|add\|disable\|enable]` | Post-mortems of failed and costly runs, the lessons they propose, and install-local prompt overlays |
| `factory onboard OWNER/REPO`, `factory forge sync`, `factory forge copy-repo` | Forge mode |
| `factory releases`, `factory incidents` | Release records and incidents |
| `factory stack up\|down\|status` | The local delivery stack |

## Configuration

`$FACTORY_HOME/config.toml` (default `~/.factory`). Every key and default is in Section 20.2 of the spec.
Credentials come from the environment and never reach the sandbox: `OPENROUTER_API_KEY`,
`FACTORY_GITEA_TOKEN`, `FACTORY_GITEA_WEBHOOK_SECRET`, `FACTORY_DRONE_TOKEN`,
`GOOGLE_APPLICATION_CREDENTIALS`.

**One exception:** with `coder.engine = "opencode"` (off by default) `OPENROUTER_API_KEY` is passed into the run's
container, because the OpenCode server runs there and calls OpenRouter itself. Commands the agent runs inherit it,
so a prompt-injected agent can read it and send it out over the sandbox network. Use a dedicated key with a spend
limit, and leave this engine off for untrusted issues. The default `factory` engine does not have this exposure.

```toml
[storage]
backend = "postgres"                 # default "sqlite" at $FACTORY_HOME/factory.db
url = "postgresql://factory:factory@localhost/factory"

[forge]
backend = "gitea"
url = "http://gitea.localhost"
repos = ["acme/api"]

[ci]
backend = "drone"
url = "http://drone.localhost"
```

### Web UI

A run's page reads as a workflow: Plan → Tests → Build → Review → Deliver, a **Next step** line saying whether
anything is waiting on you, and a **Changes** tab that shows the work as a short git log (one commit per snapshot),
the changed files with diffs and contents, and links that open each file in the run's workspace in your editor.
Standalone runs are applied from the same page (merge, patch download or new repo). Editor links default to VS
Code (WSL-aware); set another with

```toml
[ui]
editor_url = "idea://open?file={path}&line={line}"
```

### Telemetry

Factory can export its own traces, metrics and logs over OpenTelemetry (OTLP/HTTP) to any backend:
Langfuse or Arize Phoenix for agent traces, Grafana, SigNoz, Jaeger, or a hosted service. Each run is one
trace: DBOS workflows and steps, with PydanticAI agent, model and tool spans (prompts, output, token usage)
nested inside, all tagged `factory.run_id`. Spec Section 4.1 lists the metrics.

```toml
[telemetry]
enabled = true
endpoint = "http://localhost:4318"   # the backend's OTLP/HTTP base URL
include_content = true               # false keeps prompts and code out of the backend
```

Put authentication in `OTEL_EXPORTER_OTLP_HEADERS` (for example `Authorization=Basic ...` for Langfuse),
not in `config.toml`. To try it locally without Docker, run `uvx --from arize-phoenix phoenix serve`, then
set `endpoint = "http://localhost:6006"`, `metrics = false` and `logs = false` (Phoenix accepts traces only),
restart the daemon and open http://localhost:6006. Model calls are in the `default` project; the reconciler's
once-a-minute ticks go to `factory-background` (`background_project`). Phoenix prices calls from its own table,
which doesn't know OpenRouter's slugs, so its cost columns stay empty: the Providers page has OpenRouter's cost.

## Forge mode

Forge mode is configuration, not a UI switch: the daemon turns it on when `[forge]` is set, and `/api/health`
then reports `"forge": "gitea"`.

1. **Stack.** Copy `stack/env.example` to `stack/.env` (git-ignored) and `factory stack up`. Drone logs in
   through Gitea, so register Drone as an OAuth2 application in Gitea (redirect
   `http://drone.localhost/login`) and put its client ID and secret in `stack/.env`. The UIs are
   `http://gitea.localhost`, `http://drone.localhost` and `http://sonar.localhost`; containers reach the same
   names through Traefik's network aliases, and the daemon reaches them over loopback.
2. **Bot and secrets.** Create a `factory-bot` user in Gitea with an API token and make it an admin
   collaborator on each repo (onboarding installs webhooks and branch protection). Export, for the daemon only:
   `FACTORY_GITEA_TOKEN` (the bot's token), `FACTORY_GITEA_WEBHOOK_SECRET` (any random string) and
   `FACTORY_DRONE_TOKEN` (from your Drone account page).
3. **Config**, then restart the daemon:

   ```toml
   [daemon]
   public_url = "http://factory.localhost"   # PR links, and where Gitea sends webhooks

   [forge]
   backend = "gitea"
   url = "http://gitea.localhost"
   repos = ["acme/api"]

   [ci]
   backend = "drone"
   url = "http://drone.localhost"
   ```
4. **Drone.** Activate the repo, mark it **Protected** (Drone then runs only pipelines carrying a valid
   signature; anything else waits for a person's approval) and add a `sonar_token` secret (a SonarQube
   analysis token) available to pull requests.
5. `factory onboard acme/api` creates the labels, the webhook and branch protection, and opens a PR adding
   the issue template, `.drone.yml`, `trivy.yaml`, Sonar settings and `.factory/verify.toml`. It refuses a
   repo whose deploy secrets reach `pull_request` builds or that is not Protected in Drone. The pipeline it
   adds is signed through Drone's API, so builds start on their own; whoever edits `.drone.yml` later must
   re-sign it (`drone sign --save OWNER/REPO`) or each build waits for approval. Running onboard again brings
   the onboarding PR up to date. Merge it once its build is green.
6. Write an issue with `## Acceptance criteria` (`- [ ] AC1: ...`) and add `factory/ready`.

Deploy repos (`<app>-deploy`, branches `main`/`staging`/`prod`) start from
`src/factory/templates/deploy/`: deploy, smoke check and one-line promotion PRs are Drone pipelines;
Factory only records what they report.

## Development

```sh
uv sync && uv run playwright install chromium
make test-fast                           # unit, contract and architecture tests
uv run pytest                            # everything: engine, crash/restart, upgrade and browser tests
FACTORY_TEST_POSTGRES_URL=postgresql://... FACTORY_TEST_STORAGE=postgres uv run pytest
make lint
```

To rerun a set of issues from scratch (to compare model suites, say), copy the demo repo instead of resetting it:

```sh
factory forge copy-repo factory-admin/tsp-demo-ow tsp-demo-mixed --ref 69ff6c8 --issues 2-8
```

The copy starts from `--ref` and gets the source's labels, webhook, branch protection, Drone settings (with a
new `sonar_token`) and SonarQube project. The listed issues come over open, without factory labels and with their
numbers. The repo is added to `[forge] repos`; restart the daemon, then add `factory/ready` one issue at a time. It
needs the Gitea and SonarQube admin passwords (`FACTORY_GITEA_ADMIN_PASSWORD`, `FACTORY_SONAR_ADMIN_PASSWORD`, or
`$FACTORY_HOME/stack-logins.txt`) and `FACTORY_DRONE_TOKEN`.

Model-dependent tests use scripted PydanticAI `FunctionModel`s and the forge, CI and observability tests
use the `fake` adapters, so the default suite needs no keys or services. Opt-in suites:
`FACTORY_TEST_GITEA_URL` (Gitea forge contract), a working Docker/Podman (container sandbox), and
`FACTORY_TEST_REAL_MODEL=1` with `OPENROUTER_API_KEY` (real-model smoke test).

Layout: `src/factory/domain` (pure logic), `ports` (interfaces), `adapters` (the only code touching
drivers and services, wired in `bootstrap.py`), `engine` (DBOS workflows and steps), `daemon` (FastAPI),
`cli.py`; `web/` is the Next.js UI, built to static files the daemon serves.
