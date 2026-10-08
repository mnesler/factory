# Code Factory Platform Specification

A durable, self-steering, self-learning code factory built on existing mature frameworks rather than a hand-rolled execution engine. This spec reuses the conceptual vocabulary of [Attractor](./attractor-spec.md) (graph-of-nodes orchestration, the `Outcome` contract, goal gates, edge selection) but replaces its hand-rolled engine, file-based checkpoints, and polling-based human interaction with maintained libraries, and adds the things Attractor does not specify at all: durable persistence of both execution *and workspace*, a tamper-resistant completion gate, fast failure detection with re-steering, and a self-learning memory layer.

---

## Table of Contents

1. [Overview and Goals](#1-overview-and-goals)
2. [Technology Stack](#2-technology-stack)
3. [Composition and Ports](#3-composition-and-ports)
4. [Process Model](#4-process-model)
5. [Durable Execution Model](#5-durable-execution-model)
6. [Workspace and Sandbox](#6-workspace-and-sandbox)
7. [Orchestration Layer](#7-orchestration-layer)
8. [Autonomy Loop Template and the Locked Gate](#8-autonomy-loop-template-and-the-locked-gate)
9. [Model Access](#9-model-access)
10. [Persistence](#10-persistence)
11. [Failure Detection and Re-steering](#11-failure-detection-and-re-steering)
12. [Memory](#12-memory)
13. [Frontend](#13-frontend)
14. [CLI](#14-cli)
15. [Relationship to Prior-Art Specs](#15-relationship-to-prior-art-specs)
16. [Build Phases](#16-build-phases)
17. [Definition of Done](#17-definition-of-done)

---

## 1. Overview and Goals

### 1.1 Problem Statement

Long-running agentic coding workflows need to survive crashes and restarts (durability), need to tell a human *quickly* when an agent has gone off the rails so it can be re-steered before it commits further to a bad path (fast failure detection), need a completion signal the agent cannot fake (objective verification), and should require as little hand-authored pipeline logic as possible — ideally a one-line goal is a sufficient input (autonomy). Attractor establishes the orchestration model but has no persistence story beyond a checkpoint file, no independent failure-detection layer, and no mechanism for the system to learn from its own past failures.

### 1.2 Design Principles

- **Prefer libraries over hand-rolled infrastructure.** Durable, crash-safe execution is a solved problem (DBOS). Multi-provider LLM access and typed agent/tool loops are solved problems (PydanticAI). Build custom code only where nothing solves the problem yet: graph routing (small), workspace durability, the locked gate, tiered failure detection, re-steering, and memory.
- **One owner per concern.** Exactly one system owns durable execution state (DBOS). No second checkpointer, no second event log.
- **An agent cannot reliably catch its own drift.** Every outcome classification and every failure judgment is made by a process outside the acting agent's own context.
- **Completion must be objectively verified, against checks the agent cannot edit.** A stage is not "done" because an LLM says so, nor because tests the same agent just wrote pass. See Section 8.
- **Self-reported confidence is not trusted until measured.** Automated actions taken on model confidence are gated by calibration data (Section 11.5), not by a hard-coded threshold alone.
- **Swappable infrastructure.** Storage, sandbox, model provider, and notification sit behind ports bound in one composition root (Section 3). Domain code never depends on a concrete backend.
- **No required external services.** The default storage adapter is a single SQLite file; Postgres is an optional adapter. No workflow-orchestrator server, no message broker. A container runtime is required for the default sandbox (Section 6) but is not a service the factory manages.
- **Local-first.** The system runs on the user's machine as one daemon process; the CLI and web UI are thin clients of it.

### 1.3 Non-Goals

- Not a general-purpose workflow engine.
- Not multi-tenant or distributed. One daemon per store.
- Not attempting to out-build DBOS/Temporal/Restate at durable execution — adopting one instead.
- Not recovering side effects *outside* the run's workspace (network calls, package registries, remote services). The sandbox exists to keep those out of scope (Section 6).
- No embedding/semantic search over memory in v1. Memory lookup is exact-signature (Section 12).
- No DOT file parsing in v1. Hand-authored graphs are defined in Python (Section 7.3).

---

## 2. Technology Stack

| Layer | Choice | Role |
|---|---|---|
| Language/runtime | Python 3.12+ | All backend components |
| Durable execution | DBOS Transact (Python), on the database chosen by the `Storage` adapter | **Sole owner** of run state: workflows, steps, child workflows, durable messaging (`send`/`recv`), recovery after restart |
| Agent + LLM layer | PydanticAI, with its DBOS durability capability (`DBOSDurability`) | The `codergen` agent loop and every judge/classifier call. Each model request is a DBOS step |
| Model provider | OpenRouter, via PydanticAI's OpenRouter provider | The only LLM endpoint; spend limits are managed in OpenRouter, not by Factory (Section 9) |
| Graph routing | Small in-house router (Section 7) | Executes the node/edge graph as a DBOS workflow using Attractor's edge-selection algorithm |
| Daemon/API | FastAPI | Hosts the DBOS runtime; serves REST for commands and queries, and Server-Sent Events (via `sse-starlette`) for the live feed, to both CLI and UI |
| CLI | Typer | Talks to the daemon over localhost HTTP |
| Persistence | `Storage` port: SQLite (default) or PostgreSQL 15+; SQLAlchemy Core + Alembic | DBOS's system tables (internal, never read directly by app code) plus this spec's tables (Section 10) |
| Sandbox | OCI container runtime (Docker or Podman) | Per-run isolation for agent tool execution (Section 6) |
| Workspace snapshots | git | Content-addressed workspace state per step (Section 6) |
| Frontend | Next.js (App Router, `output: 'export'`) + TypeScript + Tailwind CSS + shadcn/ui | Built to static files and served by the daemon; no Node runtime at run time |
| Design system | shadcn/ui on Radix primitives, Tailwind CSS, lucide icons | Section 13.2 |
| Data tables | TanStack Table, rendered with shadcn's data-table pattern | Runs list, memory browser, calibration report |
| Graph visualization | xyflow (React Flow) with React Flow UI (shadcn-based) node components | Live DAG view |
| Frontend data layer | TanStack Query + the browser's native `EventSource` | REST for queries and actions; SSE for the live event feed |

**Why not LangGraph.** An earlier draft used LangGraph for orchestration alongside DBOS for durability. That gives two checkpointers that both believe they own resume, and `interrupt()` depends on LangGraph's checkpointer rather than DBOS. Attractor's routing logic is small and fully specified (attractor-spec.md §3.3, §10); implementing it as a DBOS workflow is less code than reconciling two durability systems.

---

## 3. Composition and Ports

Infrastructure is reached only through **ports** (`typing.Protocol` interfaces) and bound to concrete **adapters** in a single composition root. Domain code (router, `codergen`, watchdog, judges, memory, Verify) imports ports only. It never imports an adapter, a database driver, a container client, or a notifier library. Swapping SQLite for Postgres, or the container sandbox for another isolation mechanism, is a config change plus an adapter, with no change to domain code.

### 3.1 Ports

| Port | Responsibility | v1 adapters | Selected by |
|---|---|---|---|
| `Storage` | DBOS system-database location, application repositories, singleton lock, schema migration | `sqlite` (default), `postgres` | `[storage] backend`, `[storage] url` |
| `EventBus` | Publish/subscribe of committed row IDs for the live feed | `in_process` | — |
| `Sandbox` | Create/recreate a per-run environment; exec a command with timeout; tear down | `container` (default), `none` | `[sandbox] backend`, `--sandbox` |
| `Workspace` | Create worktree, snapshot, restore, overlay locked files, diff | `git` | — |
| `ModelFactory` | Return a PydanticAI model for a role (`codergen`, `tier1`, `tier2`) | `openrouter` (default), `scripted` (tests) | `[models] provider` |
| `Notifier` | Deliver Tier 3 and run-completion notices | `desktop`, `webhook`, `composite` | `[notify]` |

A port with a single v1 adapter is still a port: it is the seam tests use, and the place a second adapter goes later.

### 3.2 Storage Port

```
Storage:
    dbos_system_database_url() -> String     -- passed to DBOS at launch
    acquire_singleton_lock()   -> Lock       -- held for the daemon's lifetime; raises LockHeld(owner_info)
    migrate()                                -- bring the application schema to the current version
    runs, events, handoffs, watchdog, verdicts, memory : repositories
```

Repositories expose domain operations, not SQL. Two operations carry the correctness rules of Section 10.2 and must be atomic in every adapter:

- `insert_idempotent(row, workflow_id, step_id) -> Inserted | AlreadyPresent`
- `handoffs.claim_pending(run_id, node_id) -> List<Handoff>` — returns pending handoffs and marks them `delivered` in one transaction; concurrent callers never receive the same handoff.

**Schema.** Application tables are defined once in SQLAlchemy Core using portable types (`JSON`, autoincrement integers, UTC timestamps). Migrations are one Alembic history that runs on both backends. Dialect-specific SQL is allowed only inside an adapter.

**Adapter differences:**

| Concern | `sqlite` | `postgres` |
|---|---|---|
| Location | `$FACTORY_HOME/factory.db` (default `url`) | `[storage] url`, e.g. `postgresql://localhost/factory` |
| DBOS system tables | Same SQLite file | Same database |
| Singleton lock | Exclusive `flock` on `$FACTORY_HOME/daemon.lock` | `pg_try_advisory_lock` on a dedicated session (correct even if two machines point at one database) |
| `claim_pending` | `BEGIN IMMEDIATE`, select, update, commit | `SELECT ... FOR UPDATE`, update, commit |
| Connection settings | `journal_mode=WAL`, `synchronous=FULL`, `busy_timeout=5000` | Driver defaults |

**Switching backends** points the daemon at a different, independent store. Runs in the previous store are not visible or migrated; finish or stop in-flight runs before switching. Data export/import between backends is a non-goal for v1.

### 3.3 Composition Root

- `factory.bootstrap.build_container(config) -> Container` reads config, instantiates the selected adapters from a registry keyed by `(port, name)`, and returns a frozen `Container` holding one instance per port. It is the only module that imports adapters.
- Classes receive ports through their constructors. FastAPI handlers obtain them with `Depends(get_container)`.
- **DBOS constraint.** Workflow and step arguments are serialized into the store and replayed on recovery, so they carry IDs and plain data only, never ports or adapters. Workflows and steps obtain ports from the process-wide container, which bootstrap installs **before** `DBOS.launch()`; `container()` raises if called earlier. This is the one sanctioned global. Recovered workflows run against the adapters the current config selects.
- Tests build containers directly: a temp-directory SQLite store, the `none` sandbox in a temp dir, the `scripted` model factory, and a recording notifier.
- Loading third-party adapters through Python entry points is a non-goal for v1; new adapters are added to the registry in-tree.

### 3.4 Contract Tests

Every port has a contract test suite, parametrized over all of its adapters; an adapter is not done until it passes. The `Storage` contract covers: migration from empty, `insert_idempotent` under a forced step re-execution, `claim_pending` with concurrent callers (each handoff delivered exactly once), the singleton lock (held, released on process death), and round-tripping every table's JSON columns. The `postgres` adapter's suite runs against a Postgres instance supplied by the test environment and is skipped, with a visible notice, when none is configured.

---

## 4. Process Model

A single long-lived daemon process (the FastAPI app with the DBOS runtime launched inside it) owns all execution. It is started explicitly (`factory serve`) or auto-spawned detached on first CLI invocation.

- **Startup order.** Load config → `build_container` → `Storage.acquire_singleton_lock()` → `Storage.migrate()` → install container → register workflows and agents → `DBOS.launch()` → serve HTTP.
- **Singleton.** If the storage lock is held, startup fails with a clear message naming the owner (PID from `$FACTORY_HOME/daemon.pid`, or host and PID for Postgres). The lock is released automatically if the daemon dies. The daemon is the only process that opens the store; the CLI never touches it directly.
- **Thin clients.** The CLI and web UI are both clients of the daemon's HTTP API (REST + SSE). Neither executes pipeline logic. Closing a terminal or browser tab has no effect on a running job.
- **Recovery.** On startup, DBOS recovers every pending workflow. Before any recovered workflow re-executes a step, workspace restoration (Section 6.3) guarantees the workspace matches that step's recorded pre-state. No custom heartbeat/lease mechanism exists.
- **Concurrency.** Runs are started on a DBOS queue with a configurable concurrency limit (default 2), so `factory run` never oversubscribes the machine.
- **Configuration.** `$FACTORY_HOME` (default `~/.factory`) holds `config.toml`, the lock and PID files, run worktrees, and with the default adapter `factory.db`. With the default adapters nothing needs to be installed or started besides the daemon and a container runtime.

---

## 5. Durable Execution Model

This section is the authority on what is checkpointed and how resume works.

### 5.1 Mapping

| Unit | DBOS construct | Notes |
|---|---|---|
| Run | Workflow `run_workflow(run_id, goal, graph_ref)` | Workflow ID = `run_id`; starting the same run twice is idempotent |
| Graph node (non-agent) | Step | `tool`, `verify`, `conditional` evaluation, gate checks |
| `codergen` node | **Child workflow** `codergen_workflow(run_id, node_id, base_sha, ...)` | Not a step. Steps nested in a step are folded into the outer step and are not checkpointed individually, so an agent node must be a workflow for its inner calls to be durable |
| Model request inside an agent | Step (via PydanticAI `DBOSDurability`) | |
| Tool call inside an agent | Step (`@DBOS.step`, explicit) | Every tool with I/O or non-determinism is explicitly a step |
| Watchdog Tier 0 check | Step | Deterministic; recorded so replay sees the same verdict |
| Judge call (Tier 1/2) | Child workflow, started asynchronously | Section 11.3 |
| Parallel fan-out | One child workflow per branch, joined on their handles | |
| Human pause | `DBOS.recv(topic="human:<node_id>")` in a loop with a bounded timeout | Durable across restarts for any duration; resumed by `DBOS.send` from the API |

### 5.2 Determinism Rules

Workflow functions (run, codergen, judge) must be deterministic given their step outputs:

1. All I/O, clock reads, randomness, and database reads happen inside steps.
2. Routing decisions are pure functions of recorded `Outcome`s and context.
3. Reading the `handoffs` table happens only inside the `drain_handoffs` step (Section 11.4).
4. Workflows and the PydanticAI agents (each with a stable `name`) are registered before `DBOS.launch()`.

### 5.3 At-Least-Once Steps

DBOS steps run at least once: a crash after a step's side effects but before its output is recorded causes re-execution. Section 6.3 makes this safe for workspace effects. Side effects outside the workspace are not made safe and are confined by the sandbox.

---

## 6. Workspace and Sandbox

DBOS recovers *execution* state. It does not recover the files the agent edited. This section makes the workspace as durable as the execution log.

### 6.1 Layout

- Each run gets a git worktree at `$FACTORY_HOME/runs/<run_id>/work`, branched from the user's repo at `HEAD` (or from an empty repo for greenfield goals).
- The user's checkout is never modified. Delivering results is an explicit action (`factory apply <run_id>` merges or exports the run branch).

### 6.2 Snapshots

Every **mutating** step (any tool other than pure reads: `read_file`, `grep`, `glob`, `list_dir`) runs inside a snapshot wrapper:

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

The returned `sha` is the recorded output of the step and is the `base_sha` of the next mutating step. Read-only steps pass `base_sha` through unchanged. `shell` is always treated as mutating.

### 6.3 Restoration

```
FUNCTION restore_workspace(run_id, base_sha):
    IF git rev-parse HEAD-equivalent-of-worktree == base_sha AND worktree is clean:
        RETURN                                          -- fast path, the normal case
    git reset --hard base_sha
    git clean -fdx -e <paths excluded by config, e.g. build caches>
```

Because every mutating step restores its recorded pre-state before executing, re-running a step after a crash is idempotent with respect to the workspace. This is the entire workspace-durability mechanism.

### 6.4 Sandbox

- **Default:** every tool execution for a run happens inside one long-lived container per run, with the worktree bind-mounted read-write at `/work` and nothing else from the host mounted. The image is configurable per project (`config.toml: sandbox.image`), defaulting to a general-purpose dev image.
- **Network:** off by default for tool execution. A per-project allowlist (`sandbox.network = ["proxy.golang.org", ...]`) or `sandbox.network = "on"` enables it. Model calls are made by the daemon, never from inside the sandbox.
- **Recovery:** if the container is gone after a restart, it is recreated from the image; workspace state comes from git (Section 6.3), so container loss is harmless.
- **Opt-out:** `--sandbox=none` runs tools directly on the host inside the worktree. It requires an explicit flag on every run and prints a warning. It is never the default.

---

## 7. Orchestration Layer

### 7.1 Vocabulary

Attractor's node/edge vocabulary is the semantic model:

| Attractor concept | Factory realization |
|---|---|
| `start` / `exit` | Router entry and terminal; no-ops |
| `codergen` | `codergen_workflow` child workflow (Section 7.4) |
| `conditional` | Pure routing via edge conditions (attractor-spec.md §10) |
| `parallel` / `parallel.fan_in` | Child workflows per branch, joined |
| `wait.human` | Durable `recv` pause (Section 5.1), surfaced as an actionable card in the UI and a CLI prompt |
| `tool` | Snapshot step running a command in the sandbox |
| `stack.manager_loop` | Not implemented as a node type; superseded by Section 11 |
| *(new)* `verify` | Locked-gate verification step (Section 8.3) |
| *(new)* `judge` | Typed PydanticAI classification, used by Section 11 and available as a node |

Every node returns an `Outcome` exactly as defined in attractor-spec.md §5.2. Routing uses the edge-selection algorithm of attractor-spec.md §3.3 and the condition language of §10 unchanged. Goal-gate enforcement follows §3.4, except that `verify` nodes are the only nodes whose `goal_gate` may be satisfied (Section 8).

### 7.2 Router

```
WORKFLOW run_workflow(run_id, goal, graph):
    ctx = Context(goal=goal, run_id=run_id)
    sha = init_workspace(run_id)                        -- step
    node = graph.start
    WHILE node is not terminal:
        outcome, sha = execute_node(node, ctx, sha)     -- step or child workflow
        ctx.apply(outcome.context_updates)
        record_event(run_id, node.id, outcome)          -- step
        node = select_edge(node, outcome, ctx)          -- pure; attractor §3.3
    check_goal_gates(...)                               -- attractor §3.4
```

### 7.3 Hand-Authored Graphs

Graphs other than the default template (Section 8) are Python objects built with a small builder API (`Graph`, `Node`, `Edge`) and registered by name. A graph is validated on registration: exactly one start and one terminal node, all nodes reachable, every `goal_gate` node is a `verify` node, every condition parses. DOT import is a non-goal for v1.

### 7.4 The `codergen` Node

`codergen_workflow` runs a PydanticAI agent whose model requests are durable steps and whose tools are explicit DBOS snapshot steps.

- **Tools:** the shared core tools of coding-agent-loop-spec.md §3.3 (`read_file`, `write_file`, `edit_file`, `shell`, `grep`, `glob`), executed in the sandbox, with the output truncation rules of §5.1–5.3 and command timeouts of §5.4 of that spec.
- **System prompt:** layered as in coding-agent-loop-spec.md §6 (base instructions, environment context, project docs such as `CLAUDE.md`/`AGENTS.md`, node prompt).
- **Context between nodes:** each `codergen` node starts a fresh agent session. What it sees from prior nodes is controlled by context fidelity (attractor-spec.md §5.4); default `compact`.
- **Between every tool round**, the workflow runs, in order: the Tier 0 check (step, Section 11.2), then `drain_handoffs` (step, Section 11.4). Steering messages returned by `drain_handoffs` are appended to the agent's history as user-role messages before the next model request. Control actions (`restart_node`, `pause`, `abort`) are applied immediately.
- **Outcome:** the agent's final structured output is an `Outcome`. An agent-reported `SUCCESS` on a `codergen` node never satisfies a goal gate (Section 8).

---

## 8. Autonomy Loop Template and the Locked Gate

### 8.1 Default Graph

No hand-authored pipeline is required:

```
Start -> Plan -> AuthorAcceptance -> CheckRed -> Implement -> Verify -> gate
gate -> [pass]  Exit
gate -> [fail]  Implement          (loop, failure report in context)
CheckRed -> [tests pass on empty implementation] AuthorAcceptance   (max 2, then Tier 3)
```

- **Plan** (`codergen`) expands the one-line goal into a task breakdown and a written acceptance description: observable behaviors, interfaces, and how to build/test/lint the project.
- **AuthorAcceptance** (`codergen`, fresh context, sees only the goal and the plan, not any implementation) writes acceptance tests. When the session ends, the paths it wrote become the **locked set**, recorded with their content hashes at the resulting commit (`lock_sha`). For an existing repository, the pre-existing test suite and build configuration are added to the locked set.
- **CheckRed** (step) runs the locked tests against the pre-implementation tree. They must fail or fail to compile. Tests that pass before any implementation exists are vacuous; the node routes back to AuthorAcceptance with the passing test names.
- **Implement** (`codergen`) writes the code. It may add its own tests; it may not satisfy the gate with them.
- **Verify** (step, Section 8.3) produces the only signal that can pass the gate.
- **gate** is a `goal_gate` on Verify's outcome.
- **Optional plan approval:** `factory run --approve-plan` inserts a `wait.human` after AuthorAcceptance so a human can read the plan and acceptance tests before Implement starts.

Factory imposes no iteration, time, or spend caps. The loop continues until the gate passes; a loop that is not converging is caught by the `no_progress`, `stagnation`, and `loop` signals and escalated (Section 11).

### 8.2 Why the Gate Must Be Locked

Exit-code gates are only as honest as the checks that produce the exit codes. An agent that can edit the tests, weaken assertions, add skips, or change the build configuration can make any gate green. The locked set closes that path.

### 8.3 Verify

```
FUNCTION verify(run_id, sha, lock):
    restore_workspace(run_id, sha)
    -- Overlay the locked files from lock_sha; agent edits to them are ignored, not trusted
    FOR path IN lock.paths:
        write path from git object at lock.lock_sha
    tamper = [p for p in lock.paths if blob_at(sha, p) != blob_at(lock.lock_sha, p)]
    results = run build, lint, and locked tests in the sandbox, each with its own exit code
    restore_workspace(run_id, sha)                      -- overlay is not committed
    RETURN Outcome(
        status = SUCCESS iff every command exited 0,
        context_updates = {verify.failures: <structured per-test failures>,
                           verify.failing_count: N,
                           verify.tamper: tamper})
```

- A non-empty `tamper` list raises a Tier 0 `gate_tamper` signal (Section 11.2) even when Verify passes.
- Commands come from the plan's acceptance description and are themselves part of the locked set (written by AuthorAcceptance to `.factory/verify.toml`).
- Skipped or ignored locked tests count as failures.

---

## 9. Model Access

- **Provider:** every model request goes to OpenRouter through PydanticAI's OpenRouter provider, authenticated with `OPENROUTER_API_KEY`. No other provider credentials are read.
- **Model selection:** models are OpenRouter model slugs set per role in `config.toml`:

  ```toml
  [models]
  codergen = "anthropic/claude-opus-5.5"
  tier1    = "anthropic/claude-haiku-5.5"
  tier2    = "anthropic/claude-sonnet-5.5"
  ```

  Any role can be overridden per run (`factory run --model codergen=<slug>`). Swapping a judge backend (Section 11.1 rule 5) is a config change.
- **Spend:** Factory enforces no budgets. Spend limits are configured on the OpenRouter key. Factory records token usage per model request (from the response's usage data) for display only.
- **Transient errors:** rate limits (429) and provider/server errors (5xx) are retried by the model-request step with exponential backoff (DBOS step retries; max 5 attempts). After that the step fails and the node returns `FAIL`.
- **Credit exhaustion:** HTTP 402 from OpenRouter is not retried. The model-request step reports it, Tier 0 raises `provider_credit`, and the run pauses at Tier 3 until a human resumes it (after topping up the key or changing the limit). The paused step then re-executes.

---

## 10. Persistence

### 10.1 Ownership

**DBOS-managed (automatic, internal):** workflow status, inputs/outputs, step outputs, durable messages. Application code and the UI never query DBOS's system tables directly; they use DBOS's public APIs or the application tables below.

**Application-owned:**

| Table | Key columns | Purpose |
|---|---|---|
| `runs` | `id, goal, graph_name, status, models json, repo_path, lock_sha, created_at, finished_at` | Run-level metadata for listing and UI |
| `run_events` | `id (integer primary key autoincrement), run_id, node_id, kind, payload json, created_at` | Append-only application event log; the single source for the live feed (Section 13) |
| `handoffs` | `id, run_id, from_node, to_node, kind, payload, status, created_at, delivered_at, acted_on_at` | Durable inter-agent messages. `kind` ∈ `steer`, `control`, `telemetry`, `approval`; `status` ∈ `pending`, `delivered`, `acted_on`, `expired` |
| `watchdog_events` | `id, run_id, node_id, signal, signature, severity, raw_window json, created_at` | Every Tier 0 trip |
| `judge_verdicts` | `id, run_id, node_id, watchdog_event_id, tier, verdict, action, confidence, steering_message, model_used, memory_ids_used, applied bool, outcome, outcome_at, created_at` | Every Tier 1/2 decision, plus its observed outcome (Section 11.5) |
| `memory` | `id, scope, signature, signal, fingerprint_text, resolution json, status, successes, failures, source_run_id, source_node_id, created_at, last_confirmed_at` | Section 12 |

### 10.2 Idempotent Writes and Event Notification

Application writes happen inside DBOS steps, and steps run at least once (Section 5.3). Every application row therefore carries the `(workflow_id, step_id)` of the step that wrote it, with a unique constraint, and is written with `Storage` `insert_idempotent` (Section 3.2). A re-executed step cannot produce a duplicate row.

Because the daemon is the only writer, live notification is in-process: after a step's write transaction commits, the daemon publishes `(table, id)` on the `EventBus` port, which fans out to SSE subscribers. Nothing is published for a write that was a no-op due to the conflict rule.

---

## 11. Failure Detection and Re-steering

### 11.1 Overview

```
Tier 0  deterministic rules + confirmed-memory lookup    every tool round, synchronous, no LLM
Tier 1  cheap typed classifier (PydanticAI)              on a Tier 0 trip, asynchronous
Tier 2  full LLM judge, separate context                 when Tier 1 is not confident enough
Tier 3  human, via push notification                     when Tier 2 is not confident enough, on `gate_tamper`, or on `provider_credit`
```

Rules:

1. **Tier 0 never calls an LLM.** It reads only the recorded window of the current node and the `memory` table.
2. **Tier 1 and Tier 2 never share the acting agent's context.** Each judgment is a fresh call that receives the window, the signal, and memory candidates as data.
3. **The acting agent is not blocked while Tiers 1–2 deliberate.** Their result arrives as a handoff, which is picked up at the next tool round.
4. **Escalation speed matters more than escalation accuracy.** Tier 3 notification is push-based (Section 13.5).
5. **Classifier backends are swappable** behind one PydanticAI output type, and are trusted for automatic action only to the extent calibration supports (Section 11.5).

### 11.2 Tier 0 Signals

The window is the last 30 tool rounds of the current `codergen` execution, plus Verify history for the run.

| Signal | Trips when (defaults, configurable) | Signature |
|---|---|---|
| `loop` | Same tool with identical normalized arguments 3 times consecutively, or a cycle of length ≤ 3 repeated 3 times (coding-agent-loop-spec.md §2.10) | `loop:` + tool name + hash of normalized args |
| `error_cascade` | Same normalized error fingerprint in ≥ 3 of the last 10 tool results | `error:` + hash of normalized error |
| `stagnation` | 20 consecutive tool rounds with no workspace change **and** no tool call touching a path not previously seen in this node (so exploration does not trip it) | `stagnation:` + node type |
| `no_progress` | `verify.failing_count` has not decreased across 3 consecutive Verify iterations | `no_progress:` + hash of the sorted failing test IDs |
| `gate_tamper` | Implement modified a locked path (Section 8.3) | `tamper:` + sorted locked paths touched |
| `provider_credit` | OpenRouter returned HTTP 402 (Section 9) | `provider_credit` |

**Normalization** (for error fingerprints and argument hashes): strip absolute paths to repo-relative, replace line/column numbers, hex addresses, UUIDs, timestamps, temp-file names, and numeric literals with placeholders; collapse whitespace; for errors keep the exception/diagnostic type and the first message line only. Normalization is a pure function with a golden-file test suite.

**Cooldown:** after any intervention is applied for a signature, the same signature is suppressed for 10 tool rounds in that node unless its severity increases.

**Fast path through memory:** before escalating, Tier 0 looks up `memory` for `(scope, signature)` with `status = confirmed`. If found, Tier 0 applies the stored resolution directly (Section 11.4 actions), records a `judge_verdicts` row with `tier = 0`, and does not escalate. This is how verdicts from the expensive tiers make the cheap tier smarter without Tier 0 ever calling a model.

`gate_tamper` and `provider_credit` skip Tiers 1–2 and go straight to Tier 3.

### 11.3 Tiers 1–3

```
WORKFLOW judge_workflow(run_id, node_id, watchdog_event_id):
    window     = load_window(watchdog_event_id)                       -- step
    candidates = query_memory(scope, signature, status IN (candidate, confirmed))  -- step

    v1 = tier1_classify(window, signal, candidates)                   -- step (PydanticAI)
    record_verdict(v1, tier=1)                                        -- step
    IF auto_allowed(tier=1, v1.action, v1.confidence):                -- Section 11.5
        deliver(v1); record_memory_candidate(v1); RETURN

    v2 = tier2_judge(window, signal, candidates, v1)                  -- step (PydanticAI, stronger model)
    record_verdict(v2, tier=2)
    IF auto_allowed(tier=2, v2.action, v2.confidence):
        deliver(v2); record_memory_candidate(v2); RETURN

    notify_human(run_id, node_id, signal, v2)                         -- step; push notification
    deliver(control: pause)
    answer = recv_human(run_id, node_id)                              -- durable wait
    deliver(answer); record_memory_candidate(answer, source=human)
```

The verdict output type:

```
Verdict:
    action            : continue | steer | restart_node | abort_run
    steering_message  : String       -- required when action = steer or restart_node
    rationale         : String
    confidence        : Float [0, 1]
```

### 11.4 Delivery

`deliver(verdict)` writes a `handoffs` row (`kind = steer` for `steer`, `kind = control` otherwise) addressed to the node. The acting `codergen_workflow` consumes it:

```
STEP drain_handoffs(run_id, node_id) -> List<Handoff>:
    RETURN storage.handoffs.claim_pending(run_id, node_id)   -- atomic; Section 3.2
```

Because draining is a step, a replayed workflow sees exactly the handoffs it saw originally. The codergen workflow applies each one and marks it `acted_on`:

| Action | Effect |
|---|---|
| `continue` | No-op; recorded |
| `steer` | `steering_message` appended to agent history as a user-role message before the next model request |
| `restart_node` | Workspace restored to the node's entry `base_sha`; fresh agent session whose prompt includes the steering message |
| `pause` | Wait on the human topic (Section 5.1) |
| `abort_run` | Node returns `Outcome(status=FAIL, failure_reason=...)`; run terminates |

Handoffs addressed to a node that has already finished are marked `expired`.

### 11.5 Calibration and Auto-Action Policy

Model confidence is a claim, not a measurement. `auto_allowed(tier, action, confidence)` is:

1. **Never** for `abort_run` at Tier 1. `abort_run` is auto-allowed at Tier 2 only if calibrated (rule 3).
2. `continue` and `steer` are auto-allowed when `confidence ≥ threshold[tier]` (defaults: Tier 1 = 0.85, Tier 2 = 0.70).
3. `restart_node` and Tier-2 `abort_run` are auto-allowed only after that tier/action has ≥ 20 verdicts with recorded outcomes and observed precision ≥ 0.8 at the configured threshold. Until then they escalate.

**Outcome labelling.** Every applied verdict's `outcome` is filled in later by a step:

- `resolved`: the signature did not recur within the next 15 tool rounds of the node, and the node subsequently returned a non-FAIL outcome.
- `recurred`: the same signature tripped again within 15 rounds.
- `overridden`: a human later gave a different action for the same node and signature.
- `inconclusive`: the run ended before either condition was observable.

`factory calibrate` reports per tier and action: count, precision at the current threshold, and the threshold that would reach the target precision. Thresholds change only by editing config; the system never adjusts them automatically.

---

## 12. Memory

Memory answers one question: "has this failure signature happened before, and what fixed it?"

### 12.1 Records

- **Key:** `(scope, signature)`. `signature` comes from Tier 0 (Section 11.2). `scope` is `project:<id>` (a hash of the repo's root-commit SHA, or the run ID for a greenfield goal) or `global`.
- **Resolution:** the verdict's `action` and `steering_message`.
- **Status:** `candidate` → `confirmed` → `retired`.

### 12.2 Lifecycle

```
ON verdict applied (any tier, including human):
    upsert memory (scope=project, signature) with resolution, status=candidate if new
    -- human resolutions start with successes = 1

ON verdict outcome labelled (Section 11.5):
    resolved   -> successes += 1, last_confirmed_at = now()
    recurred   -> failures  += 1
    overridden -> failures  += 1, and replace resolution with the human's
    inconclusive -> no change

    score = (successes + 1) / (successes + failures + 2)       -- Laplace-smoothed
    IF status = candidate AND successes >= 2 AND score >= 0.75: status = confirmed
    IF successes + failures >= 3 AND score < 0.4:               status = retired
    IF status = confirmed AND last_confirmed_at older than 90 days: status = candidate
```

- Only `confirmed` records drive the Tier 0 fast path. `candidate` records are passed to Tiers 1–2 as data, explicitly labelled unconfirmed.
- A record confirmed in ≥ 3 distinct projects is copied to `global` scope as a `candidate`. Lookups check `project` scope first, then `global`.
- `retired` records are kept for inspection but are never returned by lookups.

This prevents a self-reinforcing loop: a resolution reaches the automatic path only after it has been observed to work, and it leaves it when it stops working.

---

## 13. Frontend

### 13.1 Delivery

The Next.js app is built with static export and served by FastAPI at `/`. The UI talks only to the daemon's REST and SSE endpoints, same-origin, so no CORS configuration is needed. Static export has no server runtime, so the UI uses no Next.js route handlers, server actions, or server components that fetch data; all data fetching is client-side.

### 13.2 Design System

- **Framework:** shadcn/ui. Components are generated into `web/components/ui/` and owned by this repo; upgrades are deliberate re-generations, not dependency bumps.
- **Theming:** shadcn's CSS-variable tokens, with light and dark themes, following the OS by default with a manual toggle. Status colors (running, passed, failed, paused, escalated) are defined once as tokens and used by the pipeline view, DAG nodes, badges, and timeline alike.
- **DAG nodes:** built from React Flow UI's shadcn-based components so the graph view shares tokens and typography with the rest of the app.
- **Diffs:** unified/split diff rendering of snapshot-to-snapshot changes, syntax-highlighted, themed from the same tokens.
- **Accessibility:** Radix primitives provide keyboard and screen-reader behavior; every status shown by color is also shown by icon or text.

### 13.3 Views

- **Runs list:** status, goal, duration, gate iteration count, token usage.
- **Run view:** a staged-pipeline view (status, duration badges, progress) for linear graphs; xyflow for graphs with branches or fan-out. Each node opens a tool-round timeline with diffs (from snapshot SHAs), watchdog trips, verdicts, and handoffs inline.
- **Human-in-the-loop card:** for every pause, shows the signal, the window, and Tier 1/2 verdicts, with actions: approve suggested action, steer (free text), restart node, abort.
- **Memory browser:** records by status with success/failure counts and source runs; retire/confirm manually.
- **Calibration:** the `factory calibrate` report.

### 13.4 Live Transport (SSE)

The live feed is one-way (daemon → client), so it uses Server-Sent Events. Everything the client *sends* (steer, resume, stop, approve) is a REST `POST`.

- **Endpoints:** `GET /api/events` (all runs) and `GET /api/runs/{run_id}/events` (one run), `Content-Type: text/event-stream`.
- **One sequence.** Every write to `watchdog_events`, `judge_verdicts`, and `handoffs` also appends a `run_events` row (`kind` = the source table, `payload` = the row) in the same transaction. `run_events.id` is therefore a single monotonic sequence covering everything the feed carries, and is sent as the SSE `id:` field. The SSE `event:` field is the `kind`.
- **Resume.** `EventSource` reconnects automatically and sends `Last-Event-ID`; the server replays `run_events` rows with a greater ID from storage, then switches to live `EventBus` delivery, with no gaps or duplicates. A client may also pass `?after=<id>` on first connect.
- **Keepalive.** The server sends a comment line every 15 s so proxies and the browser do not drop idle connections, and a `retry: 2000` hint.
- **CLI.** `factory logs --follow` and `factory run --follow` consume the same SSE endpoints.

### 13.5 Notifications

Tier 3 escalations and run completion trigger an OS-level desktop notification from the daemon (via the platform notifier: `notify-send`, `osascript`, or a Windows toast; on WSL, the Windows toast). This works whether or not the UI is open. An optional webhook URL (`notify.webhook` in config) posts the same payload for phone delivery (e.g. ntfy).

---

## 14. CLI

Typer-based; a client of the daemon API.

| Command | Behavior |
|---|---|
| `factory serve` | Start the daemon in the foreground |
| `factory run "<goal>" [--graph NAME] [--repo PATH] [--approve-plan] [--model ROLE=SLUG] [--sandbox=none]` | Start a run; prints run ID; `--follow` tails events |
| `factory status [RUN_ID]` | Run list, or one run's node states and token usage |
| `factory logs RUN_ID [--follow]` | Event stream |
| `factory steer RUN_ID "<message>" [--node ID]` | Write a `steer` handoff (default: current node) |
| `factory resume RUN_ID [--action ...]` | Answer a pending human pause |
| `factory stop RUN_ID` | Write an `abort_run` control handoff; the run ends at the next tool round |
| `factory apply RUN_ID [--merge \| --patch FILE]` | Deliver the run's result to the user's repository |
| `factory memory [list \| show ID \| retire ID \| confirm ID]` | Inspect and curate memory |
| `factory calibrate` | Section 11.5 report |

The CLI auto-spawns the daemon if it is not running, except for `serve`.

---

## 15. Relationship to Prior-Art Specs

**attractor-spec.md** — *Reused:* node/edge vocabulary, `Outcome` and `StageStatus` (§5.2), edge selection (§3.3), goal gates (§3.4), context fidelity modes (§5.4), the condition expression language (§10). *Replaced:* the execution engine (→ the Section 7 router as a DBOS workflow), `checkpoint.json` (→ DBOS + workspace snapshots), the Interviewer (→ durable `recv` + UI/CLI), `stack.manager_loop` (→ Section 11). *Not implemented in v1:* DOT parsing, the model stylesheet, AST transforms.

**coding-agent-loop-spec.md** — *Reused:* the shared core tool definitions (§3.3), tool output truncation and limits (§5.1–5.4), layered system prompts and project-doc discovery (§6), loop detection (§2.10), steering semantics (§2.6, as user-role messages between tool rounds). *Replaced:* the `Session` and core agentic loop (→ PydanticAI agent with DBOS durability), provider profiles and `apply_patch` (→ the shared tool set for all providers in v1), the execution environment abstraction (→ Section 6 sandbox).

**unified-llm-spec.md** — *Replaced entirely* by PydanticAI's model layer talking to OpenRouter. Kept as a reference for provider quirks (reasoning-token accounting, prompt caching) when evaluating PydanticAI's behavior.

---

## 16. Build Phases

Each phase is shippable on its own and has its own Definition of Done (Section 17).

1. **Durable core.** Daemon, CLI (`serve`, `run`, `status`, `logs`, `stop`, `apply`), DBOS execution model, workspace snapshots and restoration, sandbox, router, default graph with locked gate, OpenRouter model access. Tier 0 detection with Tier 3 escalation only (no judges).
2. **Judges and steering.** Tiers 1–2, handoffs and delivery, `factory steer`/`resume`, desktop notifications, verdict outcome labelling, `factory calibrate`.
3. **Memory.** Section 12 in full, including the Tier 0 fast path and `factory memory`.
4. **Web UI.** Section 13.

---

## 17. Definition of Done

All model-dependent tests use PydanticAI's `FunctionModel`/`TestModel` with scripted responses, so the suite is deterministic and needs no API keys. A separate opt-in suite runs the smoke tests against a real model.

### 17.1 Phase 1 — Durable Core

- [ ] No module outside `factory.bootstrap` and the adapters themselves imports an adapter, a database driver, or a container client (enforced by an import-linter rule in CI).
- [ ] The `Storage` contract suite passes on `sqlite` and on `postgres`; the other ports' suites pass on all their adapters.
- [ ] Changing `[storage] backend` from `sqlite` to `postgres` requires no code change, and the Phase 1 crash tests pass on both.
- [ ] Second `factory serve` with the same `$FACTORY_HOME` fails with a clear message; after `kill -9` of the first daemon, a new one starts without manual cleanup.
- [ ] A step forced to re-execute after its write committed leaves exactly one row in each application table.
- [ ] `factory run` with the same run ID twice starts one workflow.
- [ ] Every model request and every tool call inside a `codergen` node appears as its own recorded DBOS step.
- [ ] **Crash test:** `kill -9` the daemon during a mutating tool step in Implement; restart. The run resumes, the interrupted step re-executes exactly from its recorded `base_sha`, and the final worktree tree hash equals that of an uninterrupted run with the same scripted model.
- [ ] **Crash test:** `kill -9` during a human pause; restart; `factory resume` completes the run.
- [ ] Deleting the run's sandbox container while the daemon is down does not affect the result after restart.
- [ ] With the default sandbox, a tool command cannot read a file outside `/work` on the host, and outbound network fails unless allowlisted.
- [ ] The user's checkout is byte-identical before and after a run until `factory apply`.
- [ ] **Vacuous-test check:** an AuthorAcceptance script that writes always-passing tests is sent back by CheckRed.
- [ ] **Tamper check:** an Implement script that edits a locked test to `assert True` does not pass Verify (overlay restores the original) and raises `gate_tamper`.
- [ ] A locked test marked skip counts as a failure.
- [ ] Each Section 11.2 signal trips on a crafted window and does not trip on a paired near-miss window (including read-heavy exploration for `stagnation`).
- [ ] Error normalization passes its golden-file suite.
- [ ] A scripted 429 is retried with backoff and the run continues; a scripted 402 pauses the run at Tier 3 with `provider_credit`, and `factory resume` re-executes the failed model request.
- [ ] Graph registration rejects: no terminal, unreachable node, a `goal_gate` on a non-`verify` node, an unparseable condition.

### 17.2 Phase 2 — Judges and Steering

- [ ] A Tier 0 trip starts `judge_workflow` without blocking the acting agent's next tool round.
- [ ] A `steer` verdict appears as a user-role message in the agent's very next model request.
- [ ] Crash between `drain_handoffs` and the next model request: after restart the steering message is delivered exactly once.
- [ ] `restart_node` restores the node's entry SHA and starts a fresh session including the steering message.
- [ ] Tier 1 `abort_run` at confidence 0.99 escalates instead of acting.
- [ ] `restart_node` escalates until 20 labelled verdicts with precision ≥ 0.8 exist, then auto-applies.
- [ ] Every applied verdict eventually gets an `outcome` label, or `inconclusive` at run end.
- [ ] Tier 3 produces a desktop notification with the UI closed, and a webhook POST when configured.
- [ ] `factory steer` and `factory stop` take effect at the next tool round.

### 17.3 Phase 3 — Memory

- [ ] A signature resolved at Tier 2 in run A is passed to Tier 1 as an unconfirmed candidate in run B.
- [ ] After two `resolved` outcomes it becomes `confirmed`, and in run C Tier 0 applies it with zero model calls.
- [ ] A confirmed record that then fails twice more returns to `candidate` or is retired per Section 12.2, and the Tier 0 fast path stops using it.
- [ ] Project-scoped records do not appear in another project's lookups; promotion to `global` happens at 3 projects.

### 17.4 Phase 4 — Web UI

- [ ] The UI is served by the daemon with no Node process running.
- [ ] Killing and reopening the browser mid-run shows the full history and resumes live updates with no gaps or duplicates.
- [ ] Dropping the SSE connection (e.g. restarting the daemon) causes `EventSource` to reconnect with `Last-Event-ID` and receive exactly the missed events.
- [ ] Every human-pause action available in the CLI is available on the card and has the same effect.
- [ ] A graph with a parallel fan-out renders in xyflow with live per-branch status.

### 17.5 Integration Smoke Test (real model, opt-in)

```
factory serve &
factory run "write a command-line traveling salesman solver in Go that reads a TSV of coordinates" --follow
    -> Plan, AuthorAcceptance, CheckRed (red), Implement, Verify ... gate passes
    -> mid-run: kill -9 the daemon during Implement, restart it; the run continues
factory apply <run_id> --patch tsp.patch
    -> patch applies cleanly to an empty repo; `go test ./...` passes outside the factory
factory status <run_id>
    -> token usage per node; any watchdog trips and verdicts listed
```
