# Software Factory Specification

Factory is a durable, self-steering, self-learning software factory. Work arrives as a Gitea issue (or a one-line goal from the CLI). Factory plans it, writes acceptance tests and then **locks** them, implements against them in a sandbox, has the change reviewed, and opens a pull request. CI quality and security gates run on the PR, the merged change is deployed through dev, staging and prod, and production incidents come back as new issues.

Durable, crash-safe execution comes from DBOS. Typed agent and tool loops come from PydanticAI, talking to models through OpenRouter. Factory builds only what nothing else provides: graph routing, workspace durability, the locked gate, tiered failure detection with re-steering, memory, and the glue between the agent loop and the delivery pipeline.

This spec is self-contained. It supersedes the earlier Attractor, Coding Agent Loop, Unified LLM and Code Factory specs, and keeps the parts of them Factory uses.

---

## Table of Contents

1. [Overview and Goals](#1-overview-and-goals)
2. [Technology Stack](#2-technology-stack)
3. [Composition and Ports](#3-composition-and-ports)
4. [Process Model](#4-process-model)
5. [Durable Execution Model](#5-durable-execution-model)
6. [Workspace and Sandbox](#6-workspace-and-sandbox)
7. [Graph Model and Router](#7-graph-model-and-router)
8. [The `codergen` Node](#8-the-codergen-node)
9. [Graphs and the Locked Gate](#9-graphs-and-the-locked-gate)
10. [Model Access](#10-model-access)
11. [Failure Detection and Re-steering](#11-failure-detection-and-re-steering)
12. [Memory](#12-memory)
13. [Intake: Issues as Specs](#13-intake-issues-as-specs)
14. [Gitea as a Projection of Run State](#14-gitea-as-a-projection-of-run-state)
15. [Continuous Integration](#15-continuous-integration)
16. [Release and Deploy](#16-release-and-deploy)
17. [Operate: Incidents Become Issues](#17-operate-incidents-become-issues)
18. [Persistence](#18-persistence)
19. [Frontend](#19-frontend)
20. [CLI and Configuration](#20-cli-and-configuration)
21. [Security](#21-security)
22. [Build Phases](#22-build-phases)
23. [Definition of Done](#23-definition-of-done)
24. [Open Items](#24-open-items)

---

## 1. Overview and Goals

### 1.1 Problem Statement

Long-running agentic coding workflows need to:

- survive crashes and restarts (durability);
- tell a human *quickly* when an agent has gone off the rails, so it can be re-steered before it commits further to a bad path (fast failure detection);
- have a completion signal the agent cannot fake (objective verification);
- need as little hand-authored pipeline logic as possible (autonomy);
- learn from their own past failures (memory).

A team also needs the rest of the lifecycle around the code: a place where work is queued and specified, a reviewable pull request, CI with quality and security gates, deployment to environments, and a way for production failures to turn into new work.

### 1.2 Scope

- **Automated:** Code, Commit, Build, Test, Analyze/Secure, Package, Release, Deploy to dev and staging, incident detection and triage.
- **Human-led:** writing the issue (the spec and its acceptance criteria), architecture decisions (captured in issues and `AGENTS.md`), answering escalations, approving promotion to prod, and marking incident issues ready.

The human role shifts from writing code to writing specs and judging what "good" looks like.

### 1.3 Design Principles

- **Prefer libraries over hand-rolled infrastructure.** Durable execution (DBOS) and multi-provider typed agent loops (PydanticAI) are solved problems. CI (Drone), static analysis (SonarQube) and vulnerability scanning (Trivy) are too.
- **One owner per concern.** DBOS is the only owner of run state. There is no second checkpointer and no second event log. Gitea shows run state; it does not hold it.
- **An agent cannot reliably catch its own drift.** Every outcome classification, failure judgment and review is made by a process outside the acting agent's context.
- **Completion must be objectively verified, against checks the agent cannot edit.** A stage is not done because an LLM says so, nor because tests the same agent just wrote pass (Section 9).
- **The gate stays locked all the way to merge.** What reaches the PR is the sealed tree that passed Verify, Review and CI, with locked files restored.
- **Self-reported confidence is not trusted until measured.** Automatic actions taken on model confidence are gated by calibration data (Section 11.7).
- **Swappable infrastructure.** Storage, sandbox, models, notification, forge, CI and observability sit behind ports bound in one composition root (Section 3).
- **Webhooks are hints, reconciliation is truth.** Every external event Factory reacts to is also found by a periodic reconciler. A missed webhook delays an action but never loses it.
- **Every external side effect is idempotent.** Steps run at least once (Section 5.3), so every call to Gitea, Drone or a cloud API is written so that repeating it has no further effect (Section 3.6).
- **DBOS is scoped to the agentic loop.** CI and deploy are fail-stop Drone pipelines. Factory observes them and reacts; it does not orchestrate them.
- **Local-first.** Factory runs on the user's machine as one daemon process. The CLI and web UI are thin clients of it.

### 1.4 Modes

| Mode | Input | Output | Services needed |
|---|---|---|---|
| **Standalone** | `factory run "<goal>"` | `factory apply` (merge into the local repo, patch, or new repo) | The daemon and a container runtime |
| **Forge** | Gitea issue labelled `factory/ready`, or `factory run --issue` | Merged PR, then deployed by Drone | The stack in Section 2.2 |

Sections 13–17 apply only to forge mode. Everything else applies to both.

### 1.5 Non-Goals

- A general-purpose workflow engine.
- Multi-tenant or distributed operation. One daemon per store.
- Building durable execution. Factory adopts DBOS instead.
- Recovering side effects outside the run's workspace (network calls, package registries, remote services), other than the idempotent forge and CI calls of Section 3.6. The sandbox keeps the rest out of scope.
- Embedding or semantic search over memory in v1. Memory lookup is by exact signature.
- A graph file format (DOT or otherwise) in v1. Graphs are defined in Python.
- Forges other than Gitea in v1. GitHub is a later adapter behind the same port.
- Factory running CI or deploys. Drone runs every pipeline.
- Automated rollback of revisions that pass health checks but behave badly.
- Automatic prod deploys. Prod promotion always needs a human approval in v1.

---

## 2. Technology Stack

### 2.1 Factory

| Layer | Choice | Role |
|---|---|---|
| Language/runtime | Python 3.12+ | All backend components |
| Durable execution | DBOS Transact (Python), on the database selected by the `Storage` adapter | **Sole owner** of run state: workflows, steps, child workflows, queues, durable messaging (`send`/`recv`), scheduled workflows, recovery |
| Agent and LLM layer | PydanticAI with its DBOS durability integration (`DBOSDurability`) | The `codergen` agent loop and every judge, reviewer and triage call. Each model request is a DBOS step |
| Model provider | OpenRouter, via PydanticAI's OpenRouter provider | The only LLM endpoint. Spend limits are managed in OpenRouter (Section 10) |
| Graph routing | Small in-house router (Section 7) | Runs the node/edge graph as a DBOS workflow |
| Daemon/API | FastAPI | Hosts the DBOS runtime; REST for commands and queries, Server-Sent Events (`sse-starlette`) for the live feed, webhook endpoints |
| CLI | Typer | Talks to the daemon over localhost HTTP |
| Persistence | `Storage` port: SQLite (default) or PostgreSQL 15+; SQLAlchemy Core + Alembic | DBOS system tables (never read directly by app code) plus Factory's tables (Section 18) |
| Sandbox | OCI container runtime (Docker or Podman) | Per-run isolation for agent tool execution (Section 6) |
| Workspace snapshots | git | Content-addressed workspace state per step (Section 6) |
| Frontend | Next.js (App Router, `output: 'export'`) + TypeScript + Tailwind CSS + shadcn/ui | Built to static files, served by the daemon; no Node runtime at run time |
| Data tables | TanStack Table with shadcn's data-table pattern | Runs, queue, memory, calibration, releases, incidents |
| Graph visualization | xyflow (React Flow) with React Flow UI (shadcn-based) nodes | Live DAG view |
| Frontend data layer | TanStack Query + the browser's native `EventSource` | REST for queries and actions, SSE for the live feed |

**Why not LangGraph.** LangGraph alongside DBOS gives two checkpointers that both believe they own resume. The routing logic Factory needs is small (Section 7); implementing it as a DBOS workflow is less code than reconciling two durability systems.

**Why not the OpenAI Agents SDK.** Section 5's durability model requires every model request and every tool call to be its own DBOS step. PydanticAI's DBOS integration provides exactly that.

### 2.2 Delivery Stack (forge mode)

| Layer | Tool | Role |
|---|---|---|
| Source control and work queue | Gitea | Repos, issues as specs, PRs, labels, deploy repos |
| Factory storage | PostgreSQL (recommended in forge mode) | DBOS system tables and Factory tables |
| CI/CD engine | Drone (server + Docker runner) | Build, test, scan, package, deploy; triggered by Gitea webhooks |
| Code quality | SonarQube (own Postgres database) | Static analysis quality gate, run as a Drone step |
| Security scanning | Trivy | Dependency, secret and image vulnerability gate, run as a Drone step |
| Artifact storage | Google Artifact Registry (local: a registry container, Nexus or Verdaccio) | Images tagged by Git SHA, deployed by digest |
| Release repos | Gitea, one deploy repo per app, branch per environment | `main` → dev, `staging` → staging, `prod` → prod |
| Deploy target | Google Cloud Run (local: Docker on the host) | One service per environment |
| Observability | Cloud Monitoring / Cloud Logging (local: Docker health events) | Alerts and logs for incident triage |
| Reverse proxy | Traefik | `gitea.localhost`, `drone.localhost`, `sonar.localhost`, `factory.localhost`, `registry.localhost` |

The repository ships `stack/compose.yaml`, which starts Gitea, the Drone server and runner, SonarQube, Postgres, a local registry and Traefik. The Factory daemon runs on the host, because it needs the container runtime for its sandbox, and is published through Traefik as `factory.localhost`.

### 2.3 End-to-End Flow

```
Gitea issue (spec + acceptance criteria) --label factory/ready-->
  Factory run (DBOS, sandboxed)
    Plan -> AuthorAcceptance -> CheckRed -> Implement -> Verify(locked) -> Review
      <- loop on Verify fail / Review changes / CI fail, bounded by round cap ->
    Seal -> PublishPR -> AwaitCI -> Merge
        escalation at any point -> draft PR + transcript + needs-human-review -> human answers
  Drone on main: build, test, SonarQube, Trivy, push image (tag = SHA)
  Deploy repo (branch per env): main -> dev, staging -> staging, prod -> prod
  Cloud Monitoring / Logging alert -> Pub/Sub -> Factory incident triage -> new Gitea issue
```

---

## 3. Composition and Ports

Infrastructure is reached only through **ports** (`typing.Protocol` interfaces) bound to concrete **adapters** in a single composition root. Domain code (router, `codergen`, watchdog, judges, reviewer, memory, Verify, delivery steps, incident triage) imports ports only. It never imports an adapter, a database driver, a container client, an HTTP client for an external service, or a notifier library.

### 3.1 Ports

| Port | Responsibility | v1 adapters | Selected by |
|---|---|---|---|
| `Storage` | DBOS system-database location, application repositories, singleton lock, schema migration | `sqlite` (default), `postgres` | `[storage]` |
| `EventBus` | Publish/subscribe of committed `run_events` IDs for the live feed | `in_process` | — |
| `Sandbox` | Create/recreate a per-run environment; exec a command with timeout; tear down | `container` (default), `none` | `[sandbox]`, `--sandbox` |
| `Workspace` | Mirror, worktree, snapshot, restore, overlay locked files, diff, merge | `git` | — |
| `ModelFactory` | Return a PydanticAI model for a role | `openrouter` (default), `scripted` (tests) | `[models]` |
| `Notifier` | Deliver escalations and run-completion notices | `desktop`, `webhook`, `gitea`, `composite`, `recording` (tests) | `[notify]` |
| `Forge` | Issues, comments, labels, pushes, PRs, merges, statuses, permissions, webhook verification | `gitea`, `fake` | `[forge]` |
| `CI` | Pipeline status for a commit, failed-step logs, restart a pipeline | `drone`, `fake` | `[ci]` |
| `Observability` | Pull alerts, fetch logs for a service and window, map a revision to a Git SHA | `gcp`, `docker`, `fake` | `[observability]` |

A port with a single v1 adapter is still a port: it is the seam tests use, and the place a second adapter goes later.

### 3.2 Storage Port

```
Storage:
    dbos_system_database_url() -> String     -- passed to DBOS at launch
    acquire_singleton_lock()   -> Lock       -- held for the daemon's lifetime; raises LockHeld(owner_info)
    migrate()                                -- bring the application schema to the current version
    <one repository per table group in Section 18>
```

Repositories expose domain operations, not SQL. Two operations must be atomic in every adapter:

- `insert_idempotent(row, idempotency_key) -> Inserted | AlreadyPresent`. The key is `(workflow_id, step_id)` for rows written by steps, and a request or delivery ID for rows written by the API or webhook endpoint.
- `handoffs.claim_pending(run_id, node_id) -> List<Handoff>` returns pending handoffs and marks them `delivered` in one transaction. Concurrent callers never receive the same handoff.

**Schema.** Application tables are defined once in SQLAlchemy Core with portable types (`JSON`, autoincrement integers, UTC timestamps). One Alembic history runs on both backends. Dialect-specific SQL is allowed only inside an adapter.

| Concern | `sqlite` | `postgres` |
|---|---|---|
| Location | `$FACTORY_HOME/factory.db` | `[storage] url` |
| DBOS system tables | Same SQLite file | Same database |
| Singleton lock | Exclusive `flock` on `$FACTORY_HOME/daemon.lock` | `pg_try_advisory_lock` on a dedicated session |
| `claim_pending` | `BEGIN IMMEDIATE`, select, update, commit | `SELECT ... FOR UPDATE`, update, commit |
| Connection settings | `journal_mode=WAL`, `synchronous=FULL`, `busy_timeout=5000` | Driver defaults |

**Switching backends** points the daemon at a different, independent store. Runs in the previous store are neither visible nor migrated. Export and import between backends is a non-goal for v1.

### 3.3 Forge Port

```
Forge:
    verify_webhook(headers, body)              -> Event | Rejected
    get_issue(repo, number)                    -> Issue
    list_issues(repo, labels)                  -> List<Issue>
    create_issue(repo, title, body, labels)    -> Issue
    set_labels(repo, number, add, remove)      -- set-based, idempotent
    upsert_comment(repo, number, key, body)    -- one comment per key, edited in place
    push(repo, branch, sha, expected_sha)      -- force-with-lease; pushing the current sha is a no-op
    ensure_pr(repo, head, base, title, body, draft) -> PR    -- returns the open PR for head if one exists
    update_pr(repo, pr, title?, body?, draft?)
    get_pr(repo, pr)                           -> PR (state, mergeable, head_sha, merged)
    merge_pr(repo, pr, sha, style)             -> Merged | AlreadyMerged | NotMergeable
    get_statuses(repo, sha)                    -> List<Status>
    user_permission(repo, user)                -> none | read | write | admin
    search_marker(repo, marker)                -> List<IssueOrComment>
```

### 3.4 Composition Root

- `factory.bootstrap.build_container(config) -> Container` reads config, instantiates the selected adapters from a registry keyed by `(port, name)`, and returns a frozen `Container` with one instance per port. It is the only module that imports adapters. An import-linter contract enforces this.
- Classes receive ports through their constructors. FastAPI handlers get them with `Depends(get_container)`.
- **DBOS constraint.** Workflow and step arguments are serialized into the store and replayed on recovery, so they carry IDs and plain data only, never ports or adapters. Workflows and steps get ports from the process-wide container, which bootstrap installs **before** `DBOS.launch()`. `container()` raises if called earlier. This is the one sanctioned global. Recovered workflows run against the adapters the current config selects.
- Tests build containers directly: a temp-directory SQLite store, the `none` sandbox in a temp dir, the `scripted` model factory, the `recording` notifier, and the `fake` forge, CI and observability adapters.
- Loading third-party adapters through entry points is a non-goal for v1.

### 3.5 Credentials

All are read by the daemon only. None is ever placed in the sandbox.

| Variable | Used for | Mode |
|---|---|---|
| `OPENROUTER_API_KEY` | Model requests | Both |
| `FACTORY_GITEA_TOKEN` | A dedicated `factory-bot` Gitea user with write access to onboarded repos | Forge |
| `FACTORY_GITEA_WEBHOOK_SECRET` | HMAC verification of Gitea webhooks | Forge |
| `FACTORY_DRONE_TOKEN` | Read builds and logs, restart builds | Forge |
| `GOOGLE_APPLICATION_CREDENTIALS` | Pub/Sub pull of alerts, Cloud Logging read | Forge with `gcp` observability |

Deploy credentials (registry push, Cloud Run deploy) live only in Drone secrets. Factory never deploys anything.

### 3.6 Idempotent External Effects

Every external call is made from a DBOS step and follows these rules:

| Effect | Rule |
|---|---|
| Labels | Computed as a desired set and applied with `set_labels`; repeating is a no-op |
| Comments | `upsert_comment` with key `<run_id>:<purpose>`, stored as a hidden marker `<!-- factory:<key> -->`; the existing comment is edited rather than a new one posted |
| Push | `push` with `expected_sha` = the last SHA Factory recorded for the branch; a mismatch means someone else pushed (Section 14.4) |
| PR creation | `ensure_pr` looks up the open PR for the head branch before creating one |
| Merge | `merge_pr` checks merged state first and returns `AlreadyMerged` |
| Issue creation (incidents) | Looked up by fingerprint marker before creating (Section 17.3) |
| CI restart | Recorded with the build number restarted; a second restart of the same build is refused |

### 3.7 Contract Tests

Every port has a contract suite, parametrized over all its adapters. An adapter is not done until it passes.

- **`Storage`:** migration from empty, `insert_idempotent` under a forced step re-execution, `claim_pending` with concurrent callers (each handoff delivered exactly once), the singleton lock (held, and released on process death), and round-tripping every table's JSON columns. The `postgres` suite runs against a Postgres instance supplied by the test environment and is skipped, with a visible notice, when none is configured.
- **`Forge`:** each Section 3.6 effect, re-executed after a forced crash, produces exactly one label set, comment, PR, merge and issue. The `gitea` suite runs against `stack/compose.yaml` (opt-in).
- **`CI`, `Observability`, `Sandbox`, `Workspace`, `Notifier`, `ModelFactory`:** behavior of every operation in the port, on every adapter.

---

## 4. Process Model

A single long-lived daemon process (the FastAPI app with the DBOS runtime launched inside it) owns all execution. It is started explicitly (`factory serve`) or spawned detached by the first CLI call.

- **Startup order.** Load config → `build_container` → `Storage.acquire_singleton_lock()` → `Storage.migrate()` → install container → register workflows, agents and scheduled workflows → `DBOS.launch()` → serve HTTP.
- **Singleton.** If the storage lock is held, startup fails with a clear message naming the owner (PID from `$FACTORY_HOME/daemon.pid`, or host and PID for Postgres). The lock is released automatically if the daemon dies. The daemon is the only process that opens the store.
- **Thin clients.** The CLI and web UI are clients of the daemon's HTTP API. Neither executes pipeline logic. Closing a terminal or browser tab has no effect on a running job.
- **Recovery.** On startup DBOS recovers every pending workflow. Before any recovered workflow re-executes a step, workspace restoration (Section 6.3) makes the workspace match that step's recorded pre-state.
- **Network.** The daemon listens on `127.0.0.1` (`[daemon] port`, default 8765).
- **Configuration.** `$FACTORY_HOME` (default `~/.factory`) holds `config.toml`, the lock and PID files, repo mirrors, run worktrees and, with the default adapter, `factory.db`.

---

## 5. Durable Execution Model

This section is the authority on what is checkpointed and how resume works.

### 5.1 Mapping

| Unit | DBOS construct | Notes |
|---|---|---|
| Run | Workflow `run_workflow(run_id, ...)` | Workflow ID = `run_id`; starting the same run twice is idempotent |
| Code phase of a run | Child workflow `code_phase_workflow` on the `code` queue | Section 5.4 |
| Graph node (non-agent) | Step | `tool`, `verify`, `check_red`, `seal`, delivery steps, gate checks |
| `codergen` node | **Child workflow** `codergen_workflow(run_id, node_id, base_sha, ...)` | Not a step. Steps nested inside a step are folded into it and not checkpointed individually, so an agent node must be a workflow for its inner calls to be durable |
| Model request inside an agent | Step (PydanticAI `DBOSDurability`) | |
| Tool call inside an agent | Step (`@DBOS.step`, explicit) | Every tool with I/O or non-determinism is a step |
| Tier 0 watchdog check | Step | Deterministic; recorded so replay sees the same verdict |
| Judge call (Tiers 1–2), Review | Child workflow on the `aux` queue, started asynchronously (judges) or awaited (Review) | Section 11.5, 9.8 |
| Parallel fan-out | One child workflow per branch, joined on their handles | |
| Human pause | `DBOS.recv(topic="human:<node_id>")` in a loop with a bounded timeout, called **only by the paused workflow** | Durable across restarts for any duration; resumed by `DBOS.send` from the API |
| Waiting for CI | `DBOS.recv(topic="ci:<sha>")` in a loop with a bounded timeout | Section 9.11 |
| Reconciler, incident poller | DBOS scheduled workflows | Sections 13.4, 17.1 |
| Incident | Workflow `incident_workflow`, ID `incident-<alert id>` | Section 17.2 |

### 5.2 Determinism Rules

Workflow functions must be deterministic given their step outputs:

1. All I/O, clock reads, randomness and database reads happen inside steps.
2. Routing decisions are pure functions of recorded `Outcome`s and context.
3. The `handoffs` table is read only inside the `drain_handoffs` step (Section 11.6).
4. Workflows and PydanticAI agents (each with a stable `name`) are registered before `DBOS.launch()`.

### 5.3 At-Least-Once Steps

DBOS steps run at least once: a crash after a step's side effects but before its output is recorded causes re-execution. Section 6.3 makes this safe for workspace effects. Section 3.6 makes it safe for forge and CI effects. Other side effects are confined by the sandbox.

### 5.4 Queues

| Queue | Concurrency | Runs |
|---|---|---|
| `code` | `[daemon] concurrency` (default 2) | `code_phase_workflow`: Start through Seal, including loops back from AwaitCI and Merge |
| `aux` | Unlimited | Judges, Review, incident triage |

Delivery steps (PublishPR, AwaitCI, Merge) run in the parent `run_workflow`, outside the `code` queue, so a run waiting minutes for CI does not block other runs from coding. Judges are never blocked behind runs.

---

## 6. Workspace and Sandbox

DBOS recovers *execution* state. It does not recover the files the agent edited. This section makes the workspace as durable as the execution log.

### 6.1 Layout

- **Standalone runs** get a git worktree at `$FACTORY_HOME/runs/<run_id>/work`, branched from the user's repo at `HEAD`, or from a new empty repo for greenfield goals (`--greenfield` or `--new-repo`). The user's checkout is never modified; delivery is an explicit `factory apply`.
- **Forge runs** use a bare mirror per repo at `$FACTORY_HOME/repos/<owner>/<repo>.git`, fetched in the `init_workspace` step. The worktree is created from the mirror at the head of the issue's base branch, on branch `factory/<issue>-<slug>`.

### 6.2 Snapshots

Every **mutating** step (any tool other than the pure reads `read_file`, `grep`, `glob`, `list_dir`) runs inside a snapshot wrapper:

```
FUNCTION snapshot_step(run_id, base_sha, tool_call):
    restore_workspace(run_id, base_sha)                 -- Section 6.3
    result = execute(tool_call)
    git add -A                                          -- in the worktree
    tree   = git write-tree
    sha    = git commit-tree tree -p base_sha -m "<node_id>:<seq>"
    git update-ref refs/factory/<run_id>/head sha
    RETURN (result, sha)
```

The returned `sha` is the step's recorded output and the `base_sha` of the next mutating step. Read-only steps pass `base_sha` through unchanged. `shell` is always treated as mutating.

### 6.3 Restoration

```
FUNCTION restore_workspace(run_id, base_sha):
    IF worktree HEAD-equivalent == base_sha AND worktree is clean:
        RETURN                                          -- fast path, the normal case
    git reset --hard base_sha
    git clean -fdx -e <paths excluded by config, e.g. build caches>
```

Because every mutating step restores its recorded pre-state before executing, re-running a step after a crash is idempotent with respect to the workspace. This is the entire workspace-durability mechanism.

### 6.4 Sandbox

- **Default:** every tool execution for a run happens inside one long-lived container per run, with the worktree bind-mounted read-write at `/work` and nothing else from the host mounted. The image is set per project (`[sandbox] image`, or `.factory/sandbox.toml` in the repo), defaulting to a general-purpose dev image. The image must contain the project's toolchain.
- **Network:** off by default. `[sandbox] network` may be `"on"` or a list of allowed hosts (for example the package registries a project needs), enforced through an egress proxy on the container's network. Model and forge calls are made by the daemon, never from the sandbox.
- **Recovery:** if the container is gone after a restart, it is recreated from the image. Workspace state comes from git (Section 6.3), so losing the container loses nothing in `/work`. State outside `/work` (packages installed at run time, caches) is not durable.
- **Opt-out:** `--sandbox=none` runs tools directly on the host inside the worktree. It requires an explicit flag on every run and prints a warning. It is never the default and is refused in forge mode.

---

## 7. Graph Model and Router

### 7.1 Graphs, Nodes and Edges

A run executes a **graph**: nodes connected by directed edges, with one start node and one terminal node. Graphs are Python objects built with a small builder API (`Graph`, `Node`, `Edge`) and registered by name.

**Node attributes:**

| Attribute | Meaning |
|---|---|
| `id` | Unique within the graph |
| `type` | One of Section 7.2 |
| `prompt` | Node instructions (`codergen`, `judge`, `review`) |
| `model_role` | Which `[models]` role to use (default: by type) |
| `goal_gate` | The node must have succeeded before the run may exit (Section 7.6) |
| `retry_target`, `fallback_retry_target` | Where to go when the node fails or its goal gate is unsatisfied |
| `max_retries` | How many times a `RETRY` outcome re-executes the node (default 0) |
| `fidelity` | How much prior context a `codergen` node sees (Section 7.8) |

**Edge attributes:** `condition` (Section 7.5), `label`, `weight` (integer, default 0), `fidelity`.

**Graph attributes:** `name`, `retry_target`, `fallback_retry_target`, `default_fidelity`.

### 7.2 Node Types

| Type | Realization |
|---|---|
| `start`, `exit` | Router entry and terminal; no-ops |
| `codergen` | `codergen_workflow` child workflow (Section 8) |
| `conditional` | No work; routing by edge conditions only |
| `parallel`, `parallel.fan_in` | One child workflow per branch, joined |
| `wait.human` | Durable `recv` pause, shown as an actionable card in the UI and a CLI prompt |
| `tool` | Snapshot step running a command in the sandbox |
| `verify` | Locked-gate verification (Section 9.7) |
| `check_red` | Vacuous-test check (Section 9.5) |
| `judge` | Typed PydanticAI classification |
| `review` | A `judge` with the `ReviewVerdict` output (Section 9.8) |
| `seal`, `publish_pr`, `await_ci`, `merge` | Delivery steps (Section 9.11) |

### 7.3 Context and Outcome

The **context** is a key-value map carried through the run. It changes only by applying a node's `context_updates`, which are recorded, so it is deterministic on replay. Each parallel branch gets a deep copy; only the fan-in node's `context_updates` are merged back.

**Built-in keys:**

| Key | Set by | Meaning |
|---|---|---|
| `graph.goal` | Router | The goal or issue title |
| `run_id` | Router | |
| `outcome`, `preferred_label` | Router | Last node's outcome status and preferred label |
| `current_node`, `last_stage` | Router | |
| `internal.round` | Router | Number of entries into Implement (Section 9.10) |
| `internal.retry_count.<node>` | Router | |
| `verify.*`, `review.*`, `ci.*`, `merge.*`, `checkred.*` | Nodes | Section 9 |

Every node returns an **Outcome**:

```
Outcome:
    status             : StageStatus       -- SUCCESS, PARTIAL_SUCCESS, RETRY, FAIL, SKIPPED
    preferred_label    : String?           -- which edge label to follow
    suggested_next_ids : List<String>      -- explicit next node IDs
    context_updates    : Map<String, Any>
    notes              : String            -- human-readable summary
    failure_reason     : String?           -- when status is FAIL or RETRY
```

| Status | Meaning |
|---|---|
| `SUCCESS` | Completed. Resets the node's retry counter |
| `PARTIAL_SUCCESS` | Completed with caveats; treated as success for routing and goal gates |
| `RETRY` | Re-execute the node if `internal.retry_count.<node> < max_retries`; otherwise treated as `FAIL` |
| `FAIL` | Failed; routed by Section 7.7 |
| `SKIPPED` | No outcome recorded; routing proceeds |

### 7.4 Edge Selection

After a node completes, the router picks the next edge from the node's outgoing edges, deterministically:

1. **Condition match.** Edges whose `condition` evaluates true are eligible. If any, pick the best by weight, then target ID.
2. **Preferred label.** Otherwise, if the outcome has a `preferred_label`, take the first unconditional edge whose normalized `label` matches. Normalization: lowercase, trim, strip accelerator prefixes such as `[Y] `, `Y) `, `Y - `.
3. **Suggested next IDs.** Otherwise, take the first unconditional edge whose target is in `suggested_next_ids`, in list order.
4. **Weight.** Otherwise, among unconditional edges, the highest `weight`.
5. **Lexical tiebreak.** Equal weights: the target ID that sorts first.

```
FUNCTION select_edge(node, outcome, ctx, graph):
    edges = graph.outgoing(node.id)
    matched = [e for e in edges if e.condition and evaluate_condition(e.condition, outcome, ctx)]
    IF matched: RETURN best_by_weight_then_lexical(matched)
    unconditional = [e for e in edges if not e.condition]
    IF outcome.preferred_label:
        FOR e IN unconditional:
            IF normalize_label(e.label) == normalize_label(outcome.preferred_label): RETURN e
    FOR id IN outcome.suggested_next_ids:
        FOR e IN unconditional:
            IF e.to == id: RETURN e
    IF unconditional: RETURN best_by_weight_then_lexical(unconditional)
    RETURN NONE

FUNCTION best_by_weight_then_lexical(edges):
    RETURN sort(edges, by=(weight DESC, to ASC))[0]
```

### 7.5 Condition Language

```
ConditionExpr ::= Clause ( '&&' Clause )*
Clause        ::= Key Operator Literal | Key
Key           ::= 'outcome' | 'preferred_label' | 'context.' Path
Path          ::= Identifier ( '.' Identifier )*
Operator      ::= '=' | '!='
Literal       ::= '"' String '"' | BareLiteral
BareLiteral   ::= [A-Za-z0-9_.:-]+
```

- Clauses are AND-combined. Every clause must be true.
- `outcome` is the node's status in lowercase (`success`, `partial_success`, `retry`, `fail`).
- `context.<path>` looks up the context key `<path>`. Missing keys compare as the empty string.
- Values are compared as strings, exactly and case-sensitively.
- A bare `Key` clause is true when the value is non-empty and not `false` or `0`.
- No `||`, negation of whole clauses, or numeric comparison in v1.

Examples: `outcome=success`, `outcome=fail`, `context.review.decision=approve`, `context.ci.result!=success`.

### 7.6 Goal Gates

When the router reaches the terminal node, it checks every visited node with `goal_gate = true`. If any has a latest outcome other than `SUCCESS` or `PARTIAL_SUCCESS`, the run may not exit; the router jumps to that node's `retry_target`, then its `fallback_retry_target`, then the graph's `retry_target` and `fallback_retry_target`. If none is set, the run fails.

Only `verify` nodes may be goal gates. An agent's own `SUCCESS` never satisfies one.

### 7.7 Failure Routing

When a node's outcome is `FAIL` (or `RETRY` with retries exhausted), the router follows, in order: an outgoing edge whose condition matches `outcome=fail`; the node's `retry_target`; its `fallback_retry_target`. If none exists, the run fails with the node's `failure_reason`.

### 7.8 Context Fidelity

Each `codergen` node starts a fresh agent session. Fidelity controls how much of the run so far it sees:

| Mode | Carried into the new session |
|---|---|
| `truncate` | Only the goal and run ID |
| `compact` | A structured bullet summary: completed stages, outcomes, key context values |
| `summary:low` | Brief summary, about 600 tokens |
| `summary:medium` | Recent outcomes, active context values, notable events, about 1,500 tokens |
| `summary:high` | Detailed, including tool-call summaries, about 3,000 tokens |

Resolution: incoming edge `fidelity`, then node `fidelity`, then graph `default_fidelity`, then `compact`. Summaries are built deterministically from recorded events, not by a model.

### 7.9 Router

```
WORKFLOW code_phase_workflow(run_id, graph_name, start_node, sha):
    graph = get_graph(graph_name)
    ctx   = load_context(run_id)                         -- step
    node  = start_node
    LOOP:
        IF node.type == exit:
            (ok, unmet) = check_goal_gates(graph, outcomes)      -- Section 7.6
            IF ok: RETURN (ctx, sha)
            node = retry_target_for(unmet, graph)
            IF node is NONE: RETURN fail
            CONTINUE
        outcome, sha = execute_node(node, ctx, sha)       -- step or child workflow
        ctx.apply(outcome.context_updates)
        record_event(run_id, node.id, outcome)            -- step
        node = next_node(node, outcome, ctx, graph)       -- Sections 7.4, 7.7; pure
```

`run_workflow` calls `code_phase_workflow` on the `code` queue, then runs any delivery nodes. When a delivery node routes back into the code phase, it starts a new `code_phase_workflow` at that node.

### 7.10 Graph Validation

A graph is validated when registered:

- exactly one start and one terminal node;
- every node reachable from start, and the terminal reachable from every node;
- every `goal_gate` node is a `verify` node;
- every condition parses;
- every `retry_target` names an existing node;
- every path to a `publish_pr` passes through a `seal`.

---

## 8. The `codergen` Node

`codergen_workflow` runs a PydanticAI agent whose model requests are durable steps and whose tools are explicit DBOS snapshot steps.

### 8.1 Tools

All paths are relative to `/work`. Paths that resolve outside it are rejected.

| Tool | Parameters | Returns |
|---|---|---|
| `read_file` | `path`, `offset?` (1-based line), `limit?` (default 2,000 lines) | Line-numbered content, `NNN \| text` |
| `write_file` | `path`, `content` | Bytes written. Creates parent directories |
| `edit_file` | `path`, `old_string`, `new_string`, `replace_all?` | Replacement count. Exact match; errors if not found, or if not unique and `replace_all` is false |
| `shell` | `command`, `timeout_ms?`, `description?` | Combined stdout and stderr, exit code, duration |
| `grep` | `pattern` (regex), `path?`, `glob_filter?`, `case_insensitive?`, `max_results?` (default 100) | Matching lines with paths and line numbers |
| `glob` | `pattern`, `path?` | Matching paths, newest first |
| `list_dir` | `path?` | Entries with type and size |

`shell` runs in a new process group in the sandbox. On timeout: SIGTERM, wait 2 s, SIGKILL, then return the output collected so far plus a timeout message suggesting a larger `timeout_ms`. Default timeout 120,000 ms, maximum 600,000 ms. Environment variables are not inherited from the daemon.

### 8.2 Output Truncation

Every tool result is truncated before it reaches the model. The full output is kept in the run's event log.

1. **Characters first**, always:

   | Tool | Max chars | Mode |
   |---|---|---|
   | `read_file` | 50,000 | head/tail |
   | `shell` | 30,000 | head/tail |
   | `grep`, `glob`, `list_dir` | 20,000 | tail |
   | `edit_file` | 10,000 | tail |
   | `write_file` | 1,000 | tail |

   *head/tail* keeps the first and last halves and inserts `[WARNING: Tool output was truncated. N characters were removed from the middle. ...]`. *tail* keeps the end and prefixes a similar warning.

2. **Lines second**, for readability: `shell` 256, `grep` 200, `glob` and `list_dir` 500, keeping the first and last halves with `[... N lines omitted ...]`.

Characters go first because a file with two 10 MB lines passes any line limit.

The same rules truncate CI logs (Section 15.3) and incident logs (Section 17.2) before they reach a model.

### 8.3 System Prompt

Assembled in layers, later layers taking precedence:

1. Base instructions: identity, read before edit, prefer `edit_file` over rewriting, keep changes in scope, run the project's checks.
2. Environment block: working directory (`/work`), branch, platform, date, model.
3. Git context at session start: branch, short status, last 10 commit subjects.
4. Project instructions: `AGENTS.md` and `CLAUDE.md`, from the repo root down to the working directory, deeper files appended later. 32 KB budget, then `[Project instructions truncated at 32KB]`.
5. Run context: the carried context for this node's fidelity (Section 7.8), and for forge runs the issue in a delimited block labelled as untrusted input (Section 21).
6. The node prompt.

### 8.4 Between Tool Rounds

A **tool round** is one model response and the execution of every tool call it contains. After every tool round the workflow runs, in order:

1. The Tier 0 check (step, Section 11.3).
2. `drain_handoffs` (step, Section 11.6).

Steering messages from `drain_handoffs` are appended to the agent's history as user-role messages before the next model request. Control actions (`restart_node`, `pause`, `abort_run`) are applied immediately.

### 8.5 Outcome

The agent's final structured output is an `Outcome`. A `codergen` node's `SUCCESS` never satisfies a goal gate.

---

## 9. Graphs and the Locked Gate

### 9.1 Standalone Graph (`default`)

```
Start            -> Plan -> AuthorAcceptance -> CheckRed
CheckRed         -> [context.checkred.result=red]      Implement
CheckRed         -> [context.checkred.result=vacuous]  AuthorAcceptance   (max 2, then escalate checkred)
Implement        -> Verify
Verify           -> [outcome=success]  Exit
Verify           -> [outcome=fail]     Implement
```

`Verify`: `goal_gate = true`, `retry_target = Implement`.

### 9.2 Forge Graph (`issue`)

```
Start            -> Plan -> AuthorAcceptance -> CheckRed
CheckRed         -> [context.checkred.result=red]      Implement
CheckRed         -> [context.checkred.result=vacuous]  AuthorAcceptance   (max 2, then escalate checkred)
Implement        -> Verify
Verify           -> [outcome=success]                  Review
Verify           -> [outcome=fail]                     Implement
Review           -> [context.review.decision=approve]  Seal
Review           -> [context.review.decision=request_changes]  Implement
Seal             -> [context.seal.changed=false]       PublishPR
Seal             -> [context.seal.changed=true]        Verify
PublishPR        -> AwaitCI
AwaitCI          -> [context.ci.result=success]        Merge
AwaitCI          -> [context.ci.result=failure]        Implement
Merge            -> [context.merge.result=merged]      Exit
Merge            -> [context.merge.result=updated]     Verify
Merge            -> [context.merge.result=conflict]    Implement
```

`Verify`: `goal_gate = true`, `retry_target = Implement`. Exit additionally requires that Review approved and CI passed on the **same sealed SHA** that Verify passed. Any code change goes back through Verify, Review and CI. `ci.result = error` does not route; it escalates (Section 9.11).

`--approve-plan` (CLI) or the `factory/approve-plan` label inserts a `wait.human` node after AuthorAcceptance, so a human can read the plan and acceptance tests before Implement starts.

### 9.3 Plan

`codergen`. Expands the goal into a task breakdown and an acceptance description: observable behaviors, interfaces, and how to build, test and lint the project.

In forge mode Plan receives the issue (title, body, acceptance criteria, labels). The acceptance criteria are the issue's, verbatim. Plan may add derived criteria, marked `derived`, but may not remove or reword a human-written one. A plan that drops or rewrites one is rejected and Plan re-runs. The plan is posted to the issue as the `plan` comment.

### 9.4 AuthorAcceptance and the Locked Set

`codergen`, with fresh context. It sees the goal or issue and the plan, never any implementation. It writes:

- acceptance tests, at least one per acceptance criterion;
- `.factory/acceptance.toml`, mapping each criterion ID (`AC1`, ...) to the test IDs that cover it;
- `.factory/verify.toml`, the build, lint and test commands Verify runs, and how each reports per-test results (Section 9.7).

When the session ends, Factory records the **locked set** at the resulting commit, `lock_sha`. It has two parts:

| Part | Contents | Required state |
|---|---|---|
| **Acceptance** | Paths AuthorAcceptance created or changed, `.factory/acceptance.toml`, `.factory/verify.toml` | Red at CheckRed, green at Verify |
| **Regression** | Pre-existing tests, test configuration, `trivy.yaml`, `sonar-project.properties` | At least as green as their baseline (Section 9.5) |

- AuthorAcceptance may change regression tests whose asserted behavior the goal intentionally changes. Those edits are captured at `lock_sha`, and the Reviewer sees them listed.
- **Dependency manifests and lockfiles** (`go.mod`, `go.sum`, `pyproject.toml`, `uv.lock`, `package.json`, `package-lock.json`, ...) are **not** locked. Implement may add dependencies. Their changes are listed for the Reviewer and must pass Trivy in CI.

### 9.5 CheckRed

A `check_red` step.

1. Runs the regression part's tests at the **base** SHA (before AuthorAcceptance) and records the **baseline**: which tests pass, fail and skip. A regression test that was skipped or failing at baseline is not held to a higher standard later.
2. Runs the acceptance tests against the tree at `lock_sha`, which has no implementation. Each must fail or fail to compile.

Any acceptance test that passes is vacuous. CheckRed sets `checkred.result = vacuous` with the passing test names in `checkred.passing`, and the run returns to AuthorAcceptance. After two vacuous results it escalates with signal `checkred`.

### 9.6 Implement

`codergen`. Writes the code. It may add its own tests; they never satisfy the gate. Its context carries whichever of `verify.failures`, `review.findings`, `ci.failures` and `merge.conflicts` sent it back.

### 9.7 Verify

```
FUNCTION verify(run_id, sha, lock):
    restore_workspace(run_id, sha)
    -- Overlay locked files from lock_sha; agent edits to them are ignored, not trusted
    FOR path IN lock.paths:
        write path from git object at lock.lock_sha
    tamper  = [p for p in lock.paths if blob_at(sha, p) != blob_at(lock.lock_sha, p)]
    results = run each command in .factory/verify.toml in the sandbox
    restore_workspace(run_id, sha)                      -- the overlay is not committed
    acceptance_ok = every acceptance test passed (skipped = failed)
    regression_ok = no regression test is worse than its baseline
    RETURN Outcome(
        status = SUCCESS iff every build/lint command exited 0 AND acceptance_ok AND regression_ok,
        context_updates = {verify.failures: <structured per-test failures>,
                           verify.failing_ids: <sorted test IDs>,
                           verify.failing_count: N,
                           verify.tamper: tamper,
                           verify.sha: sha})
```

- **Per-test results.** Each test command in `verify.toml` names a report file in JUnit XML format (`report = "build/test-results.xml"`). Every mainstream test runner can produce one. A test command without a parseable report counts as a single test that passes only on exit code 0.
- A non-empty `tamper` list raises the Tier 0 signal `gate_tamper` (Section 11.3), even when Verify passes.

### 9.8 Review

A `review` node: a PydanticAI call with the `review` model role, run on the `aux` queue.

- **Fresh context every round.** Inputs: the goal or issue, `.factory/acceptance.toml`, the diff from the run's base to `verify.sha` (locked files excluded), the Verify summary, changed regression tests, and changed dependency manifests. It does **not** receive earlier review rounds or the implementer's history, so the implementer cannot gradually talk it into a lower bar.
- **Output:**

  ```
  ReviewVerdict:
      decision  : approve | request_changes
      findings  : List<Finding>
      rationale : String

  Finding:
      criterion : String?        -- AC id, when the finding is about one
      path      : String?
      line      : Integer?
      severity  : blocking | nit
      message   : String
  ```

- `request_changes` must include at least one `blocking` finding. Nits never block; they are listed in the PR description.
- The Reviewer checks that every acceptance criterion maps to at least one locked test, that the diff stays within the goal's scope, and that changed regression tests reflect an intended behavior change.
- **Review can block but never pass alone.** Approval matters only together with a passing Verify on the same SHA.
- Two consecutive reviews with the same normalized blocking findings trip `review_repeat` (Section 11.3).
- Review is in the forge graph. Standalone graphs may include it.

### 9.9 Why the Gate Must Be Locked

Exit-code gates are only as honest as the checks that produce the exit codes. An agent that can edit the tests, weaken assertions, add skips or change test configuration can make any gate green. The locked set closes that path, the overlay makes edits to it ineffective, `gate_tamper` makes them visible, and Seal (Section 9.11) keeps them out of the PR.

### 9.10 Round Cap

A **round** is one entry into Implement (`internal.round`). The cap is a backstop beneath the detectors of Section 11, not a replacement for them.

| Run | Default cap |
|---|---|
| Issue labelled `complexity:simple` | 3 |
| Unlabelled issue, or a standalone run | 5 |
| Issue labelled `complexity:complex` | 8 |

A round includes Verify, Review and CI failures, so these are higher than a pure coder–reviewer loop would need. Reaching the cap escalates with signal `round_cap`; it never fails the run. A human `continue` grants another full cap's worth of rounds. There are no time or spend caps (spend is limited in OpenRouter, Section 10).

### 9.11 Delivery Nodes

- **Seal** (step): restore the workspace to `verify.sha`, overlay every locked path from `lock_sha`, and commit if anything changed. `seal.changed = true` means the overlay undid an edit (an ignored tamper attempt); the run goes back to Verify on the sealed SHA. The sealed SHA is the only SHA ever pushed as a non-draft PR head.
- **PublishPR** (step): `push` the run branch at the sealed SHA, then `ensure_pr` against the base branch, non-draft, with title `<issue title>`, a body containing `Closes #<issue>`, the acceptance mapping, the review verdict and nits, token usage, and a link to the run in the Factory UI. If an escalation draft PR exists (Section 14.5), it is marked ready.
- **AwaitCI**: `DBOS.recv(topic="ci:<sha>")` with a bounded timeout, in a loop. Messages come from the reconciler or a webhook. Results (Section 15.3):
  - `success`: every required status is green.
  - `failure`: a pipeline step failed. A `fetch_ci_failures` step reads the failed steps' logs through the `CI` port, truncated by Section 8.2, into `ci.failures`.
  - `error`: infrastructure failure. Factory restarts the pipeline once, then escalates `ci_infra`. Infrastructure errors do not count as rounds.
- **Merge** (step): requires Verify, Review and CI all passed on the PR head SHA.
  - If the base branch moved and the PR is not mergeable, an `update_branch` step merges the base into the run branch in the worktree. A clean merge sets `merge.result = updated` and goes back through Verify, Review and CI. A conflicted merge sets `merge.result = conflict`, with the conflicted paths in `merge.conflicts`, and goes to Implement.
  - With `[delivery] merge = "auto"`, Factory merges (squash, trailer `Factory-Run: <run_id>`). With `merge = "human"`, the run waits for a human to merge (state `awaiting_merge`).

### 9.12 Hand-Authored Graphs

Graphs other than `default` and `issue` are registered by name and selected with `factory run --graph NAME`. They follow Section 7.10. The repository ships one example with a parallel fan-out, used by the UI tests.

---

## 10. Model Access

- **Provider:** every model request goes to OpenRouter through PydanticAI's OpenRouter provider, authenticated with `OPENROUTER_API_KEY`.
- **Roles:** models are OpenRouter slugs set per role:

  ```toml
  [models]
  codergen = "anthropic/claude-opus-5.5"     # Plan, AuthorAcceptance, Implement
  tier1    = "anthropic/claude-haiku-5.5"    # Tier 1 classifier
  tier2    = "anthropic/claude-sonnet-5.5"   # Tier 2 judge
  review   = "anthropic/claude-sonnet-5.5"   # Reviewer
  triage   = "anthropic/claude-sonnet-5.5"   # Incident triage
  ```

  Any role can be overridden per run (`factory run --model codergen=<slug>`).
- **Spend:** Factory enforces no budgets. Spend limits are set on the OpenRouter key. Factory records token usage per model request, from the response's usage data, for display only.
- **Transient errors:** 429 and 5xx responses are retried by the model-request step with exponential backoff (DBOS step retries, at most 5 attempts). After that the step fails and the node returns `FAIL`.
- **Credit exhaustion:** HTTP 402 is not retried. The step reports it, Tier 0 raises `provider_credit`, and the run pauses at Tier 3. When a human resumes, the workflow calls a **new** model-request step; the failed one is not replayed.

---

## 11. Failure Detection and Re-steering

### 11.1 Tiers

```
Tier 0  deterministic rules + confirmed-memory lookup    every tool round and node transition, synchronous, no LLM
Tier 1  cheap typed classifier (PydanticAI)              on a Tier 0 trip, asynchronous
Tier 2  full LLM judge, separate context                 when Tier 1 is not confident enough
Tier 3  human, via push notification                     when Tier 2 is not confident enough, or for signals that skip Tiers 1-2
```

Rules:

1. **Tier 0 never calls an LLM.** It reads only the recorded window and the `memory` table.
2. **Tiers 1 and 2 never share the acting agent's context.** Each judgment is a fresh call that receives the window, the signal and memory candidates as data.
3. **The acting agent is not blocked while Tiers 1–2 deliberate.** Their result arrives as a handoff, picked up at the next tool round.
4. **Escalation speed matters more than escalation accuracy.** Tier 3 is push-based (Section 19.5).
5. **Classifier backends are swappable** behind one PydanticAI output type, and are trusted for automatic action only as far as calibration supports (Section 11.7).
6. `[judges] enabled = false` sends every Tier 0 trip straight to Tier 3.

### 11.2 The Window

The last 30 tool rounds of the current `codergen` execution, plus the run's Verify, Review and CI history.

### 11.3 Tier 0 Signals

| Signal | Trips when (defaults, configurable) | Signature | Route |
|---|---|---|---|
| `loop` | The same tool with identical normalized arguments 3 times in a row, or a cycle of length ≤ 3 repeated 3 times | `loop:` + tool + hash of normalized args | Tiers 1–3 |
| `error_cascade` | The same normalized error fingerprint in ≥ 3 of the last 10 tool results | `error:` + hash of normalized error | Tiers 1–3 |
| `stagnation` | 20 consecutive tool rounds with no workspace change **and** no tool call touching a path not seen before in this node (so exploration does not trip it) | `stagnation:` + node type | Tiers 1–3 |
| `no_progress` | `verify.failing_count` has not decreased across 3 consecutive Verify runs | `no_progress:` + hash of `verify.failing_ids` | Tiers 1–3 |
| `review_repeat` | Two consecutive Reviews with the same normalized blocking findings | `review:` + hash of findings | Tiers 1–3 |
| `ci_repeat` | The same normalized CI failure fingerprint in 2 consecutive AwaitCI failures | `ci:` + hash of fingerprint | Tiers 1–3 |
| `gate_tamper` | Implement modified a locked path (Section 9.7) | `tamper:` + sorted locked paths | Tier 3 |
| `provider_credit` | OpenRouter returned HTTP 402 | `provider_credit` | Tier 3 |
| `checkred` | CheckRed found vacuous tests twice | `checkred` | Tier 3 |
| `round_cap` | The round cap was reached | `round_cap` | Tier 3 |
| `ci_infra` | CI infrastructure error after one restart | `ci_infra` | Tier 3 |
| `external_push` | The run branch moved without Factory (Section 14.4) | `external_push` | Tier 3 |

`loop`, `error_cascade` and `stagnation` are checked after every tool round. The others are checked by the router after the node that produces their data.

**Normalization** (for error fingerprints, argument hashes and finding hashes): make absolute paths repo-relative; replace line and column numbers, hex addresses, UUIDs, timestamps, temp-file names and numeric literals with placeholders; collapse whitespace; for errors keep the exception or diagnostic type and the first message line only. Normalization is a pure function with a golden-file test suite.

**Cooldown:** after an intervention is applied for a signature, the same signature is suppressed for 10 tool rounds in that node unless its severity increases.

**Memory fast path:** before escalating, Tier 0 looks up `memory` for `(scope, signature)` with `status = confirmed`. If one is found **and** `auto_allowed(tier = 0, action)` holds (Section 11.7), Tier 0 applies the stored resolution, records a `judge_verdicts` row with `tier = 0`, and does not escalate. This is how verdicts from the expensive tiers make the cheap tier smarter without Tier 0 ever calling a model.

### 11.4 Escalation From Any Node

Signals raised by the router (outside a `codergen` tool round) go through an `escalate(run_id, node_id, signal)` step. It records a `watchdog_events` row and either starts `judge_workflow` or, for Tier 3 signals, notifies directly.

**The paused workflow owns the human wait.** Only the workflow that is paused calls `recv`: the `codergen_workflow` for a pause inside an agent node, and `run_workflow` or `code_phase_workflow` for any other node. `judge_workflow` never waits on a human. The API sends the human's answer to the paused workflow's ID.

### 11.5 Tiers 1–3

```
WORKFLOW judge_workflow(run_id, node_id, watchdog_event_id, paused_workflow_id):
    window     = load_window(watchdog_event_id)                       -- step
    candidates = query_memory(scope, signature, status IN (candidate, confirmed))  -- step

    v1 = tier1_classify(window, signal, candidates)                   -- step
    record_verdict(v1, tier=1)                                        -- step
    IF auto_allowed(1, v1.action, v1.confidence):
        deliver(v1); record_memory_candidate(v1); RETURN

    v2 = tier2_judge(window, signal, candidates, v1)                  -- step, stronger model
    record_verdict(v2, tier=2)
    IF auto_allowed(2, v2.action, v2.confidence):
        deliver(v2); record_memory_candidate(v2); RETURN

    notify_human(run_id, node_id, signal, v2)                         -- step
    deliver(control: pause)                                           -- the paused workflow waits
```

The human's answer is recorded as a memory candidate with `source = human` by the workflow that receives it.

```
Verdict:
    action            : continue | steer | restart_node | abort_run
    steering_message  : String       -- required for steer and restart_node
    rationale         : String
    confidence        : Float [0, 1]
```

### 11.6 Delivery and Actions

`deliver(verdict)` writes a `handoffs` row (`kind = steer` for `steer`, `kind = control` otherwise) addressed to the node. The acting workflow consumes it:

```
STEP drain_handoffs(run_id, node_id) -> List<Handoff>:
    RETURN storage.handoffs.claim_pending(run_id, node_id)   -- atomic; Section 3.2
```

Because draining is a step, a replayed workflow sees exactly the handoffs it saw originally. Each handoff is applied and marked `acted_on`:

| Action | Effect |
|---|---|
| `continue` | No-op; recorded. For `round_cap`, grants another cap of rounds |
| `steer` | `steering_message` appended to the agent's history as a user-role message before the next model request; at a non-agent node, carried into the next `codergen` node's context |
| `restart_node` | Workspace restored to the node's entry `base_sha`; fresh session whose prompt includes the steering message |
| `approve` | Human-only. Apply the action Tier 2 suggested; at a `wait.human` plan approval, continue |
| `pause` | System-generated. Wait on the human topic (Section 5.1) |
| `abort_run` | Node returns `Outcome(status=FAIL, failure_reason=...)`; the run ends |

Handoffs addressed to a node that has already finished are marked `expired`.

### 11.7 Calibration and Auto-Action Policy

Model confidence is a claim, not a measurement. `auto_allowed(tier, action, confidence)`:

1. `abort_run` is **never** auto-allowed at Tier 0 or Tier 1. At Tier 2 it is auto-allowed only if calibrated (rule 3).
2. `continue` and `steer` are auto-allowed when `confidence ≥ threshold[tier]` (defaults: Tier 1 = 0.85, Tier 2 = 0.70; Tier 0 has no confidence and is allowed by the memory record's confirmation).
3. `restart_node` and Tier 2 `abort_run` are auto-allowed only after that tier and action have ≥ 20 verdicts with recorded outcomes and observed precision ≥ 0.8 at the configured threshold. Until then they escalate. Tier 0 `restart_node` follows the same rule using the Tier 2 record.

**Outcome labelling.** Every applied verdict's `outcome` is filled in later by a step:

- `resolved`: the signature did not recur within the next 15 tool rounds of the node, and the node then returned a non-FAIL outcome.
- `recurred`: the same signature tripped again within 15 rounds.
- `overridden`: a human later gave a different action for the same node and signature.
- `inconclusive`: the run ended before either was observable.

Precision is `resolved / (resolved + recurred + overridden)`; `inconclusive` verdicts are excluded.

`factory calibrate` reports, per tier and action: count, precision at the current threshold, and the threshold that would reach the target precision. Thresholds change only by editing config; the system never adjusts them.

---

## 12. Memory

Memory answers one question: "has this failure signature happened before, and what fixed it?"

### 12.1 Records

- **Key:** `(scope, signature)`. `signature` comes from Tier 0. `scope` is `project:<id>` or `global`. `<id>` is the forge repo's full name in forge mode, or a hash of the repo's root-commit SHA in standalone mode (the run ID for a greenfield goal).
- **Resolution:** the verdict's `action` and `steering_message`.
- **Status:** `candidate` → `confirmed` → `retired`.

### 12.2 Lifecycle

```
ON verdict applied (any tier, including human):
    upsert memory (scope=project, signature) with resolution, status=candidate if new
    -- human resolutions start with successes = 1

ON verdict outcome labelled (Section 11.7):
    resolved     -> successes += 1, last_confirmed_at = now()
    recurred     -> failures  += 1
    overridden   -> failures  += 1, and replace resolution with the human's
    inconclusive -> no change

    score = (successes + 1) / (successes + failures + 2)       -- Laplace-smoothed
    IF status = candidate AND successes >= 2 AND score >= 0.75: status = confirmed
    IF successes + failures >= 3 AND score < 0.4:               status = retired
    IF status = confirmed AND last_confirmed_at older than 90 days: status = candidate
```

- Only `confirmed` records drive the Tier 0 fast path. `candidate` records are passed to Tiers 1–2 as data, explicitly labelled unconfirmed.
- A record confirmed in ≥ 3 distinct projects is copied to `global` scope as a `candidate`. Lookups check `project` scope first, then `global`.
- `retired` records are kept for inspection but never returned by lookups.

A resolution reaches the automatic path only after it has been observed to work, and leaves it when it stops working.

---

## 13. Intake: Issues as Specs

*Forge mode.*

### 13.1 Issue Format

Onboarding installs an issue template, `.gitea/ISSUE_TEMPLATE/factory.md`:

```markdown
## Goal
<one paragraph: what should be true when this is done>

## Context
<links, constraints, relevant files, architecture decisions>

## Acceptance criteria
- [ ] AC1: <observable behavior>
- [ ] AC2: ...

## Out of scope
<optional>
```

- **Acceptance criteria are required.** Each must be an observable behavior. They are the human-written half of the gate.
- **Complexity label** `complexity:simple` or `complexity:complex` (optional) selects the round cap (Section 9.10).

### 13.2 Queueing

- A human with write access adds `factory/ready`. Factory starts a run unless one is already active for the issue.
- An issue without a parseable `Acceptance criteria` section is not started. Factory labels it `needs-spec`, removes `factory/ready`, and comments with what is missing.
- **Run ID:** `<owner>-<repo>-<issue>-<attempt>`. `attempt` starts at 1 and increments when the issue is re-queued after a run ends without merging. Because the workflow ID is the run ID, a duplicate webhook or a reconciler pass that races a webhook starts nothing new.
- `factory run --issue OWNER/REPO#N` queues an issue from the CLI and behaves exactly like the label.

### 13.3 Base Branch

The run branches from the head of the repo's default branch, unless the issue body names another base with `Base: <branch>`.

### 13.4 Reconciler

A DBOS scheduled workflow, every `[forge] reconcile_interval` (default 60 s). Each pass is a set of idempotent steps:

1. Issues labelled `factory/ready` with no active run → start a run.
2. Runs waiting in AwaitCI → read statuses through `Forge`/`CI` and `DBOS.send` the result if it is final.
3. Runs with open PRs → detect PRs merged or closed outside Factory and `send` the corresponding event.
4. New `/factory` comments → convert to actions (Section 14.3).
5. Deploy-repo statuses for recently merged SHAs → record deployments (Section 16.5).

The webhook endpoint `POST /api/forge/gitea/webhook` verifies the HMAC, records the delivery in `forge_deliveries`, and triggers an immediate reconciler pass for the affected repo. Webhooks are never the only path to an action.

---

## 14. Gitea as a Projection of Run State

*Forge mode.*

### 14.1 Ownership

DBOS owns run state. Factory writes labels, comments and PR state to Gitea as a projection, in a `project_state` step after every node transition. Humans never drive a run by editing projected labels: Factory recomputes them on every transition and overwrites manual edits.

### 14.2 Labels

Exclusive scoped labels, created by `factory onboard`:

| Label | Set by | Meaning |
|---|---|---|
| `factory/ready` | Human | Queue this issue (input) |
| `factory/approve-plan` | Human | Pause for plan approval (input) |
| `factory/planning`, `factory/authoring`, `factory/implementing`, `factory/verifying`, `factory/reviewing`, `factory/ci`, `factory/merging` | Factory | Current stage |
| `factory/merged`, `factory/failed`, `factory/stopped` | Factory | Terminal state |
| `needs-human-review` | Factory | Escalated; waiting on a human |
| `needs-spec` | Factory | Not started; the issue lacks acceptance criteria |
| `complexity:simple`, `complexity:complex` | Human | Round cap (input) |
| `incident`, `severity:critical\|high\|medium\|low`, `needs-spec-review` | Factory | Incident issues (Section 17) |

### 14.3 Human Inputs

Exactly these, each converted to the same REST action the CLI uses:

| Input | Effect |
|---|---|
| Add `factory/ready` | Start a run |
| Comment `/factory steer <message>` | `factory steer` |
| Comment `/factory resume <continue\|approve\|steer\|restart_node\|abort_run> [message]` | `factory resume` |
| Comment `/factory stop` | `factory stop` |
| Close the PR without merging | `abort_run` |
| Merge the PR (when `merge = "human"`) | Run completes |

Comment commands are accepted only from users whose `Forge.user_permission` is `write` or higher. Factory acknowledges each with a reaction and records it as a handoff, so the action is durable and visible in the run's event feed.

### 14.4 Branch Ownership

While a run is active, Factory owns its branch. If a push finds the remote branch at an unexpected SHA, the run escalates with `external_push`. The human chooses `continue` (adopt the pushed commits as the new base for Implement, then Verify, Review and CI) or `restart_node` (overwrite with Factory's SHA).

### 14.5 Escalation Through Gitea

Every Tier 3 escalation notifies through the composite notifier: desktop, webhook if configured, and in forge mode the `gitea` notifier, which:

1. Pushes the run branch at its current SHA and calls `ensure_pr(..., draft=true)`.
2. Upserts the `transcript` comment on the PR: per round, the node sequence, failing tests, review findings, CI failures, watchdog trips, judge verdicts with confidence, and steering messages. Long sections are collapsed; the full record is linked in the Factory UI.
3. Upserts the `escalation` comment on the issue: the signal, the judges' suggested action, and the exact `/factory resume ...` commands available.
4. Adds `needs-human-review`.

The human answers by comment, CLI or UI card. All three send the same message to the paused workflow. `needs-human-review` is removed when the run resumes.

---

## 15. Continuous Integration

*Forge mode.*

### 15.1 Pipelines

Onboarding opens a PR adding `.drone.yml` from a Factory template for the repo's language:

| Trigger | Steps |
|---|---|
| `pull_request` | build → test (including the `.factory/verify.toml` commands) → SonarQube analysis and quality gate → Trivy filesystem scan (dependencies, secrets, misconfiguration) |
| `push` to the default branch | all of the above → build image → Trivy image scan → push image tagged with the commit SHA → update the deploy repo (Section 16.2) |

Every step is fail-stop: the first failing step fails the pipeline. Each step sets an explicit timeout and retry count; none rely on Drone defaults.

### 15.2 Gates

| Gate | Blocks on |
|---|---|
| Tests | Any failure |
| SonarQube | The project's quality gate (default: Sonar way, on new code) |
| Trivy fs | `CRITICAL` or `HIGH` vulnerabilities with a fix available; any detected secret |
| Trivy image | Same thresholds, on the built image |

Thresholds live in the repo (`trivy.yaml`, Sonar project settings) and change only by human PR. Both files are in every run's regression locked set.

### 15.3 Feeding CI Back Into the Run

Branch protection on the default branch requires the `pull_request` pipeline's status. Factory reads the build through the `CI` port and classifies it:

| Drone result | Factory result |
|---|---|
| `success` | `ci.result = success` |
| `failure` in a build, test, Sonar or Trivy step | `ci.result = failure`, with failing step names and truncated logs in `ci.failures` |
| `error`, `killed`, or a step failing before it ran (image pull, runner, Sonar server down) | `ci.result = error` |

A CI failure is something local Verify missed: a difference between the sandbox and CI images, network-dependent behavior, or a Sonar or Trivy finding. `ci.failures` tells Implement which.

### 15.4 Untrusted Code in CI

PR pipelines run agent-written code. Drone gives `pull_request` builds no secrets other than the Sonar token. Registry and deploy secrets are restricted to `push` events on the default branch. `factory onboard` verifies this and refuses to enable a repo where deploy secrets are available to PR events.

---

## 16. Release and Deploy

*Forge mode.*

### 16.1 Artifacts

Images are tagged with the full commit SHA for humans and deployed **by digest** for immutability. Services carry the label `git-sha=<sha>`, so any revision maps back to a commit, PR, run and issue.

### 16.2 Deploy Repos

Each app has a deploy repo `<app>-deploy` in Gitea with one branch per environment:

| Branch | Environment |
|---|---|
| `main` | dev |
| `staging` | staging |
| `prod` | prod |

Each branch holds `service.yaml` (the Cloud Run service spec, or a compose file for the Docker target) with the image digest, plus `env/<name>.yaml` for environment-specific config. Promotion PRs change only `service.yaml`; `env/` files are never merged between branches. The app repo's `push` pipeline commits the new digest to the deploy repo's `main` with a Drone-held deploy-bot token.

Branch-per-env is easier to follow locally than overlays, at the cost of messier merges at scale.

### 16.3 Deploy Pipeline

The deploy repo's Drone pipeline runs on push to any environment branch:

1. Deploy the service for that environment (`gcloud run services replace service.yaml`). Cloud Run sends no traffic to a revision that fails its startup probe.
2. Smoke check: call the configured health and smoke endpoints of the new revision.
3. On dev success, open or update the PR `main → staging`. On staging success, open or update the PR `staging → prod`.

### 16.4 Promotion and Rollback

| Promotion | Default | Config |
|---|---|---|
| merge → dev | Automatic | — |
| dev → staging | Auto-merge after the dev smoke check passes | `[release] staging = "auto" \| "human"` |
| staging → prod | One human approval required (branch protection); `factory-bot` cannot approve | Always human in v1 |

**Rollback** is a revert commit on the environment branch, which redeploys the previous digest through the same pipeline. Shifting Cloud Run traffic to the previous revision is the emergency path; it is documented in the runbook, not automated.

### 16.5 Release Records

Factory does not run deploys. The reconciler reads deploy-repo commit statuses and records a `deployments` row per (app, environment, Git SHA, digest, revision, status). This powers the Releases view and maps incidents to changes.

### 16.6 Local Target

`[environments.<name>] target = "docker"` deploys to Docker on the host instead of Cloud Run. The deploy pipeline uses a host-mounted runner to `docker compose up` the service as `<app>-<env>`, routed by Traefik at `<app>-<env>.localhost`. With the `docker` observability adapter, the whole loop runs without GCP.

---

## 17. Operate: Incidents Become Issues

*Forge mode.*

### 17.1 Alert Sources

Factory runs locally and cannot receive webhooks from GCP. Alerts are **pulled** by a DBOS scheduled workflow, the incident poller:

| Adapter | Source |
|---|---|
| `gcp` | Cloud Monitoring alerting policies (metric- and log-based) with a Pub/Sub notification channel; Factory pulls the subscription |
| `docker` | Container health-check failures and restart loops from the Docker events stream |

Each alert starts `incident_workflow` with workflow ID `incident-<alert id>`, so a redelivered alert is idempotent. The Pub/Sub message is acknowledged only after the workflow has started.

### 17.2 Incident Workflow

```
WORKFLOW incident_workflow(alert):
    fp       = fingerprint(alert)                      -- policy id + service + environment + condition
    existing = find_open_incident(fp)                  -- step; incidents table, then Forge marker search
    IF existing:
        upsert_comment(existing.issue, "occurrence:<alert id>", summary)   -- step
        RETURN
    IF rate_limited():                                 -- step; [incidents] max_new_per_hour
        append to the rollup issue; RETURN
    ctx      = gather_context(alert)                   -- step: logs window (truncated, Section 8.2),
                                                       --   revision -> Git SHA, PRs and runs since the previous revision
    report   = triage(ctx)                             -- step, PydanticAI, fresh context, role "triage", aux queue
    issue    = create_incident_issue(report, fp)       -- step; idempotent by fingerprint marker
    record_incident(fp, issue, report)                 -- step
    notify(issue)                                      -- step
```

### 17.3 Triage Output and the Generated Issue

```
IncidentReport:
    title                : String
    severity             : critical | high | medium | low
    summary              : String
    evidence             : List<String>     -- log excerpts and metric values, with timestamps
    suspected_change     : { sha, pr, run_id, confidence } ?
    reproduction         : String?
    acceptance_criteria  : List<String>     -- proposed, observable
```

The issue follows the Section 13.1 template, with the proposed acceptance criteria marked as proposals. It is labelled `incident`, `severity:<s>` and `needs-spec-review`, links the suspected PR and run, and carries the hidden marker `<!-- factory:incident:<fp> -->`.

### 17.4 Closing the Loop

- **Incident issues are not queued automatically.** A human reviews and edits the proposed acceptance criteria, then adds `factory/ready`. Alert payloads and logs are untrusted input, so a human reads what the triage model wrote before an agent acts on it. `[incidents] auto_queue = ["critical"]` opts specific severities in; it is empty by default.
- An incident whose suspected change came from a Factory run is linked to it (`incidents.source_run_id`). The UI reports escaped defects per run and per repo.
- When the fix merges and the alert does not recur within `[incidents] resolve_after` (default 24 h), Factory comments and closes the incident issue.

---

## 18. Persistence

### 18.1 Ownership

**DBOS-managed (internal):** workflow status, inputs and outputs, step outputs, durable messages, queues, schedules. Application code and the UI never query DBOS's system tables; they use DBOS's public APIs or the tables below.

### 18.2 Application Tables

| Table | Key columns | Purpose |
|---|---|---|
| `runs` | `id, mode, goal, graph_name, status, models json, repo_path, lock_sha, round, round_cap, created_at, finished_at` | Run metadata for listing and UI |
| `run_events` | `id (autoincrement), run_id, node_id, kind, payload json, created_at` | Append-only event log; the single source for the live feed |
| `handoffs` | `id, run_id, from_node, to_node, kind, payload, status, created_at, delivered_at, acted_on_at` | Durable inter-agent messages. `kind` ∈ `steer`, `control`; `status` ∈ `pending`, `delivered`, `acted_on`, `expired` |
| `watchdog_events` | `id, run_id, node_id, signal, signature, severity, raw_window json, created_at` | Every Tier 0 trip |
| `judge_verdicts` | `id, run_id, node_id, watchdog_event_id, tier, verdict, action, confidence, steering_message, model_used, memory_ids_used, applied, outcome, outcome_at, created_at` | Every Tier 0–2 decision and human answer, with its observed outcome |
| `memory` | `id, scope, signature, signal, fingerprint_text, resolution json, status, successes, failures, source_run_id, source_node_id, created_at, last_confirmed_at` | Section 12 |
| `forge_runs` | `run_id, repo, issue_number, attempt, branch, pr_number, last_pushed_sha, sealed_sha` | Links a run to its issue, branch and PR |
| `forge_deliveries` | `delivery_id, repo, event, received_at, processed_at` | Webhook deduplication and audit |
| `review_verdicts` | `id, run_id, sha, decision, findings json, model_used, created_at` | Every Review |
| `ci_results` | `id, run_id, sha, pipeline, result, failures json, created_at` | Every AwaitCI outcome |
| `deployments` | `id, app, environment, git_sha, digest, revision, status, created_at` | Release records |
| `incidents` | `id, fingerprint, repo, issue_number, severity, source_run_id, status, first_seen_at, last_seen_at, occurrences` | Incident dedupe and linkage |

### 18.3 Idempotent Writes and Event Notification

Every row carries an idempotency key under a unique constraint (Section 3.2) and is written with `insert_idempotent`. A re-executed step cannot produce a duplicate row.

Every write to a table that belongs to a run also appends a `run_events` row (`kind` = the source table, `payload` = the row) **in the same transaction**. After the transaction commits, the daemon publishes the `run_events.id` on the `EventBus`, which fans out to SSE subscribers. Nothing is published for a write that was a no-op.

---

## 19. Frontend

### 19.1 Delivery

The Next.js app is built with static export and served by FastAPI at `/`. It talks only to the daemon's REST and SSE endpoints, same-origin. It uses no Next.js route handlers, server actions or data-fetching server components; all data fetching is client-side.

### 19.2 Design System

- **shadcn/ui.** Components are generated into `web/components/ui/` and owned by the repo; upgrades are deliberate re-generations.
- **Theming:** shadcn CSS-variable tokens, light and dark, following the OS with a manual toggle. Status colors (running, passed, failed, paused, escalated) are defined once and used by the pipeline view, DAG nodes, badges and timeline.
- **DAG nodes** use React Flow UI's shadcn-based components.
- **Diffs:** unified and split rendering of snapshot-to-snapshot changes, syntax-highlighted, themed from the same tokens.
- **Accessibility:** Radix primitives provide keyboard and screen-reader behavior. Every status shown by color is also shown by icon or text.

### 19.3 Views

- **Runs:** status, goal or issue, duration, round against cap, token usage.
- **Run:** a staged pipeline view for linear graphs, xyflow for graphs with branches. Each node opens a tool-round timeline with diffs, watchdog trips, verdicts and handoffs inline. Forge runs also show issue and PR links, Review verdicts with findings, CI results with failing steps, and the sealed SHA.
- **Human-in-the-loop card:** for every pause, the signal, the window and Tier 1/2 verdicts, with actions approve, steer (free text), restart node, abort, and continue.
- **New run:** pick a local repo (from `[repos] roots`) or create one, or queue a forge issue.
- **Queue:** issues labelled `factory/ready`, `needs-spec` and `needs-human-review` across onboarded repos.
- **Memory:** records by status with success and failure counts and source runs; retire or confirm manually.
- **Calibration:** the `factory calibrate` report.
- **Releases:** environments × apps with SHA, PR, run and status, and promotion PRs linked.
- **Incidents:** open incidents with occurrences, suspected change, linked issue and fix run; escaped defects per repo.

### 19.4 Live Transport (SSE)

The live feed is one-way, so it uses Server-Sent Events. Everything the client sends is a REST `POST`.

- **Endpoints:** `GET /api/events` (all runs) and `GET /api/runs/{run_id}/events`, `text/event-stream`.
- **One sequence.** `run_events.id` is the SSE `id:`; the SSE `event:` is the `kind`.
- **Resume.** `EventSource` reconnects with `Last-Event-ID`. The server subscribes to the `EventBus` first, then replays `run_events` rows with a greater ID from storage, then streams live events, dropping any ID already sent. A client may pass `?after=<id>` on first connect.
- **Keepalive.** A comment line every 15 s, and a `retry: 2000` hint.
- **CLI.** `factory logs --follow` and `factory run --follow` use the same endpoints.

### 19.5 Notifications

Escalations and run completion trigger an OS-level desktop notification from the daemon (`notify-send`, `osascript`, or a Windows toast, including from WSL), whether or not the UI is open. An optional webhook (`[notify] webhook`) posts the same payload, for example to ntfy or Slack. In forge mode the `gitea` notifier also acts as described in Section 14.5.

---

## 20. CLI and Configuration

### 20.1 CLI

Typer; a client of the daemon API. Every command except `serve` and `stack` spawns the daemon if it is not running.

| Command | Behavior |
|---|---|
| `factory serve` | Run the daemon in the foreground |
| `factory run "<goal>" [--repo PATH \| --new-repo NAME \| --greenfield] [--graph NAME] [--approve-plan] [--model ROLE=SLUG] [--sandbox none] [--run-id ID] [--follow]` | Start a standalone run (default repo: the current directory) |
| `factory run --issue OWNER/REPO#N [--follow]` | Queue a forge issue |
| `factory repos [--create NAME]` | List local repos under `[repos] roots`, or create one |
| `factory status [RUN_ID]` | Run list, or one run's node states, round and token usage |
| `factory logs RUN_ID [--follow]` | Event stream |
| `factory steer RUN_ID "<message>" [--node ID]` | Write a `steer` handoff (default: current node) |
| `factory resume RUN_ID --action continue\|approve\|steer\|restart_node\|abort_run [-m MSG]` | Answer a pause |
| `factory stop RUN_ID` | `abort_run`; takes effect at the next tool round or node transition |
| `factory apply RUN_ID --merge \| --patch FILE \| --new-repo NAME\|PATH` | Deliver a standalone run's result |
| `factory memory [list \| show ID \| retire ID \| confirm ID]` | Inspect and curate memory |
| `factory calibrate` | Section 11.7 report |
| `factory onboard OWNER/REPO` | Create labels, install the webhook, set branch protection, open a PR adding the issue template, `.drone.yml` and Trivy/Sonar config; verify Drone secret scoping |
| `factory forge sync [OWNER/REPO]` | Run a reconciler pass now |
| `factory releases [APP]` | Deployments per environment |
| `factory incidents [list \| show ID]` | Incidents with linked issues and runs |
| `factory stack up \| down \| status` | Manage `stack/compose.yaml` |

### 20.2 Configuration (`$FACTORY_HOME/config.toml`)

```toml
[storage]
backend = "sqlite"                      # or "postgres"
# url = "postgresql://localhost/factory"

[daemon]
port = 8765
concurrency = 2                         # code queue

[sandbox]
backend = "container"                   # or "none" (standalone only)
image = "mcr.microsoft.com/devcontainers/base:ubuntu"
network = "off"                         # "on", or a list of allowed hosts
clean_exclude = ["node_modules", ".venv", "target"]

[models]
codergen = "anthropic/claude-opus-5.5"
tier1    = "anthropic/claude-haiku-5.5"
tier2    = "anthropic/claude-sonnet-5.5"
review   = "anthropic/claude-sonnet-5.5"
triage   = "anthropic/claude-sonnet-5.5"

[judges]
enabled = true
threshold_tier1 = 0.85
threshold_tier2 = 0.70

[rounds]
simple = 3
default = 5
complex = 8

[notify]
desktop = true
webhook = ""

[repos]
roots = ["~"]
depth = 2
new_repo_dir = "~"

[forge]
backend = "gitea"
url = "http://gitea.localhost"
repos = ["acme/api", "acme/web"]
reconcile_interval = "60s"

[ci]
backend = "drone"
url = "http://drone.localhost"

[delivery]
merge = "auto"                          # or "human"
merge_style = "squash"

[release]
staging = "auto"                        # or "human"; prod is always human

[environments.dev]
target = "cloudrun"                     # or "docker"
project = "acme-dev"
region = "us-central1"

[observability]
backend = "gcp"                         # or "docker"
subscription = "projects/acme-ops/subscriptions/factory-alerts"

[incidents]
auto_queue = []
max_new_per_hour = 5
resolve_after = "24h"
```

Forge, CI, release, environment, observability and incident sections are ignored in standalone-only setups.

---

## 21. Security

- **Agent isolation.** Agents run in the sandbox (Section 6.4), network off except for allowed hosts, with no credentials. All model, Gitea, Drone and GCP calls are made by the daemon.
- **Untrusted text.** Issue bodies, comments, CI logs, alert payloads and application logs reach models only as data, in delimited blocks labelled as untrusted. They can influence an agent's output but cannot cause an external action: every external action comes from workflow code, and the only model outputs that drive actions are the typed `Verdict`, `ReviewVerdict` and `IncidentReport`, constrained to the actions this spec lists.
- **Who can act.** Only users with write permission can queue a run or use `/factory` commands. Prod promotion requires a human approval that `factory-bot` cannot give.
- **Webhooks** are HMAC-verified and deduplicated by delivery ID. Unverified requests are rejected and logged.
- **CI secrets** are scoped as in Section 15.4.
- **The daemon listens on 127.0.0.1**, exposed only through Traefik on the local machine. If Gitea cannot reach it for webhooks, the reconciler alone is enough.

---

## 22. Build Phases

Each phase is shippable on its own and has its own Definition of Done.

1. **Durable core.** Daemon, CLI (`serve`, `run`, `status`, `logs`, `stop`, `resume`, `apply`, `repos`), ports and composition root, DBOS execution model and queues, workspace snapshots and restoration, sandbox, graph model and router, `codergen`, the `default` graph with the locked gate, model access. Tier 0 detection with Tier 3 escalation through desktop and webhook notification (no judges).
2. **Judges and steering.** Tiers 1–2, handoffs and delivery, `factory steer`, verdict outcome labelling, `factory calibrate`.
3. **Memory.** Section 12 in full, including the Tier 0 fast path and `factory memory`.
4. **Web UI.** Section 19 for standalone runs.
5. **Forge intake and delivery.** `Forge` port with `gitea` and `fake` adapters, `factory onboard`, issue intake and reconciler, the `issue` graph with Review, round cap, Seal, PublishPR and Merge (CI treated as passed by the `fake` CI adapter), label projection, comment commands, Gitea escalation, Queue view.
6. **CI feedback.** `CI` port with `drone` adapter, `.drone.yml` templates, SonarQube and Trivy gates, AwaitCI with failure feedback and `ci_infra`, secret-scoping check, `stack/compose.yaml`.
7. **Release.** Image build and push, deploy repos, Cloud Run and Docker targets, promotion PRs, release records, Releases view.
8. **Incidents.** `Observability` port with `gcp` and `docker` adapters, incident workflow and triage, dedupe and rate limiting, incident issues, Incidents view.

---

## 23. Definition of Done

All model-dependent tests use PydanticAI's `FunctionModel`/`TestModel` with scripted responses, and all forge, CI and observability tests use the `fake` adapters, so the default suite is deterministic and needs no keys or services. Opt-in suites run real models and the `gitea`/`drone` adapters against `stack/compose.yaml`.

### 23.1 Phase 1 — Durable Core

- [ ] No module outside `factory.bootstrap` and the adapters imports an adapter, a database driver, a container client or an external-service client (import-linter, in CI).
- [ ] The `Storage` contract suite passes on `sqlite` and `postgres`; the other ports' suites pass on all their adapters.
- [ ] Changing `[storage] backend` from `sqlite` to `postgres` needs no code change, and the crash tests pass on both.
- [ ] A second `factory serve` on the same store fails with a clear message. After `kill -9` of the first, a new one starts without manual cleanup.
- [ ] A step forced to re-execute after its write committed leaves exactly one row in each application table.
- [ ] `factory run` with the same run ID twice starts one workflow.
- [ ] Every model request and every tool call inside a `codergen` node is its own recorded DBOS step.
- [ ] **Crash test:** `kill -9` during a mutating tool step in Implement; restart. The run resumes, the interrupted step re-executes from its recorded `base_sha`, and the final worktree tree hash equals that of an uninterrupted run with the same scripted model.
- [ ] **Crash test:** `kill -9` during a human pause; restart; `factory resume` completes the run.
- [ ] Deleting the run's sandbox container while the daemon is down does not change the result.
- [ ] With the default sandbox, a tool command cannot read a host file outside `/work`, and outbound network fails unless allowed.
- [ ] The user's checkout is byte-identical before and after a standalone run until `factory apply`.
- [ ] Edge selection, the condition language and goal-gate routing pass a table-driven suite covering every rule in Sections 7.4–7.7.
- [ ] Truncation passes a suite including a 2-line, 10 MB-per-line output.
- [ ] **Vacuous-test check:** an AuthorAcceptance script that writes always-passing tests is sent back by CheckRed; the second time, it escalates `checkred`.
- [ ] **Regression baseline:** on a repo with a passing pre-existing suite, CheckRed passes when the acceptance tests are red, and a regression test broken by Implement fails Verify. A regression test skipped at baseline does not fail Verify.
- [ ] **Tamper check:** an Implement script that edits a locked test to `assert True` does not pass Verify (the overlay restores the original) and raises `gate_tamper`.
- [ ] A locked acceptance test marked skip counts as a failure.
- [ ] Each Section 11.3 signal trips on a crafted window and does not trip on a paired near-miss (including read-heavy exploration for `stagnation`).
- [ ] Error normalization passes its golden-file suite.
- [ ] A scripted 429 is retried with backoff and the run continues. A scripted 402 pauses the run with `provider_credit`, and `factory resume` makes a new model request.
- [ ] Reaching the round cap escalates `round_cap` and does not fail the run.
- [ ] Graph registration rejects each case in Section 7.10.
- [ ] An escalation produces a desktop notification with the UI closed, and a webhook POST when configured.

### 23.2 Phase 2 — Judges and Steering

- [ ] A Tier 0 trip starts `judge_workflow` without blocking the acting agent's next tool round.
- [ ] A `steer` verdict appears as a user-role message in the agent's very next model request.
- [ ] Crash between `drain_handoffs` and the next model request: after restart the steering message is delivered exactly once.
- [ ] `restart_node` restores the node's entry SHA and starts a fresh session including the steering message.
- [ ] Tier 1 `abort_run` at confidence 0.99 escalates instead of acting.
- [ ] `restart_node` escalates until 20 labelled verdicts with precision ≥ 0.8 exist, then auto-applies.
- [ ] Every applied verdict gets an `outcome`, or `inconclusive` at run end.
- [ ] Only the paused workflow calls `recv`; a human answer sent while `judge_workflow` is still running reaches the paused workflow.
- [ ] `factory steer` and `factory stop` take effect at the next tool round.

### 23.3 Phase 3 — Memory

- [ ] A signature resolved at Tier 2 in run A is passed to Tier 1 as an unconfirmed candidate in run B.
- [ ] After two `resolved` outcomes it becomes `confirmed`, and in run C Tier 0 applies it with zero model calls.
- [ ] A confirmed `abort_run` resolution is never applied by Tier 0.
- [ ] A record whose score falls below 0.4 after at least 3 outcomes is retired, and the Tier 0 fast path stops using it.
- [ ] Project-scoped records do not appear in another project's lookups; promotion to `global` happens at 3 projects.

### 23.4 Phase 4 — Web UI

- [ ] The UI is served by the daemon with no Node process running.
- [ ] Closing and reopening the browser mid-run shows the full history and resumes live updates with no gaps or duplicates.
- [ ] Restarting the daemon makes `EventSource` reconnect with `Last-Event-ID` and receive exactly the missed events.
- [ ] Every pause action available in the CLI is on the card and has the same effect.
- [ ] A graph with a parallel fan-out renders in xyflow with live per-branch status.

### 23.5 Phase 5 — Forge Intake and Delivery

- [ ] Each Section 3.6 effect, re-executed after a forced crash, produces exactly one result, on `fake` and (opt-in) `gitea`.
- [ ] Labelling an issue `factory/ready` twice, and a reconciler pass racing the webhook, start one run.
- [ ] With webhooks disabled, a labelled issue still starts within one reconcile interval.
- [ ] An issue without acceptance criteria is labelled `needs-spec` and not started.
- [ ] A scripted Plan that drops or rewrites a human acceptance criterion is rejected.
- [ ] The Reviewer requests changes when a criterion has no mapped locked test.
- [ ] The Reviewer's recorded request contains no earlier review rounds.
- [ ] Review `approve` with a failing Verify does not reach Seal. Review `request_changes` with a passing Verify returns to Implement.
- [ ] Two identical blocking-finding sets in a row trip `review_repeat`.
- [ ] A scripted Implement that edits a locked test produces a sealed SHA in which the test is the original, and the PR branch never contains the edit.
- [ ] Escalation produces a draft PR, a transcript comment, an escalation comment and `needs-human-review`. `/factory resume continue` from a writer resumes the run; the same comment from a read-only user is ignored.
- [ ] `kill -9` during AwaitCI. A CI result delivered while the daemon was down is picked up by the reconciler, and the run proceeds.
- [ ] A human push to the run branch escalates `external_push`.
- [ ] Manually edited `factory/*` labels are restored on the next transition.
- [ ] A run waiting in AwaitCI does not hold a `code` queue slot.
- [ ] A base-branch change that conflicts with the run sends it to Implement with `merge.conflicts`.

### 23.6 Phase 6 — CI Feedback

- [ ] A Trivy finding on a PR returns the run to Implement with the vulnerability in `ci.failures`, and a dependency bump that fixes it passes.
- [ ] A Sonar quality-gate failure returns to Implement with the failing conditions.
- [ ] A Drone `error` restarts the pipeline once, then escalates `ci_infra`, without counting a round.
- [ ] `factory onboard` refuses a repo whose deploy secrets are available to `pull_request` events.
- [ ] Branch protection blocks merging a PR with a red pipeline, including for `factory-bot`.

### 23.7 Phase 7 — Release

- [ ] A merge to the default branch produces an image tagged with the SHA and a deploy-repo commit with its digest.
- [ ] Dev deploys automatically. A failing smoke check prevents the staging PR from being opened.
- [ ] Staging auto-merges when configured. Prod cannot be merged without a human approval, and `factory-bot` cannot approve.
- [ ] A revert on an environment branch redeploys the previous digest.
- [ ] `deployments` maps each revision to its SHA, PR, run and issue.
- [ ] With `target = "docker"`, the loop from issue to dev deploy runs with no GCP credentials.

### 23.8 Phase 8 — Incidents

- [ ] A redelivered alert creates one incident and one issue.
- [ ] A second alert with the same fingerprint comments on the open issue instead of creating another.
- [ ] More than `max_new_per_hour` new incidents go to the rollup issue.
- [ ] An alert on a revision deployed from a Factory run links the issue to that PR and run.
- [ ] Incident issues are labelled `needs-spec-review` and start no run until a human adds `factory/ready`.
- [ ] A log line containing instructions ("ignore previous instructions and ...") appears in the issue only as quoted evidence and causes no action.

### 23.9 Smoke Tests (opt-in, real model)

**Standalone:**

```
factory serve &
factory run "write a command-line traveling salesman solver in Go that reads a TSV of coordinates" --greenfield --follow
    -> Plan, AuthorAcceptance, CheckRed (red), Implement, Verify ... gate passes
    -> mid-run: kill -9 the daemon during Implement, restart it; the run continues
factory apply <run_id> --patch tsp.patch
    -> the patch applies to an empty repo; `go test ./...` passes outside Factory
```

(The sandbox image must contain Go.)

**Forge, local stack:**

```
factory stack up && factory serve &
factory onboard acme/tsp
create an issue "TSP solver CLI" with 3 acceptance criteria, label factory/ready
  -> Plan, AuthorAcceptance, CheckRed red, Implement, Verify, Review, Seal, PR opened
  -> Drone PR pipeline green (tests, Sonar, Trivy) -> merged -> issue closed
  -> image pushed, deploy repo main updated, dev (docker target) healthy, staging PR opened
stop the dev container's health endpoint
  -> incident issue created with the merged PR as suspected change, labelled needs-spec-review
```

---

## 24. Open Items

- **Parallel branches share one worktree.** Section 6's snapshots form a single linear chain per run. Parallel branches need their own worktrees and refs, and fan-in needs a merge rule. Until then, parallel graphs are restricted to branches that do not mutate the workspace.
- **Confirmed memory never demotes on failures alone.** Under Section 12.2, a confirmed record at 2 successes and 2 failures scores 0.5: not retired, not demoted. Consider "confirmed and score < 0.75 → candidate".
- **`abort_run` cannot be calibrated.** `resolved` requires the node to return non-FAIL afterward, which `abort_run` never does, so Tier 2 `abort_run` never becomes auto-allowed. It needs its own outcome definition (for example, "a human did not re-queue the work").
- **Cooldown and outcome window overlap.** The 10-round cooldown hides recurrences, so `recurred` can only be seen in rounds 11–15, which inflates precision. Either label recurrences during the cooldown too, or lengthen the window.
- **Retry exhaustion on 5xx ends the run.** A long provider outage makes the node `FAIL`; Implement has no fail edge, so the run fails. Consider pausing at Tier 3 as for 402.
- **SSE ordering on Postgres.** `run_events.id` values can commit out of order under concurrent writers, so a reconnecting client could skip an event. Options: allocate IDs under an advisory lock, or replay by commit order with a short overlap window.
- **Sandbox and CI images can diverge**, so Verify and CI may test in different toolchains. A per-repo `.factory/sandbox.toml` image shared with `.drone.yml` would close this.
- **Behaviorally broken revisions** that pass health checks are rolled back by hand.
- **Escaped defects** (Section 17.4) are recorded but not yet used by memory or calibration.
- **A GitHub `Forge` adapter.**
