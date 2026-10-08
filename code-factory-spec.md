# Code Factory Platform Specification

A durable, self-steering, self-learning code factory built on existing mature frameworks rather than a hand-rolled execution engine. This spec reuses the conceptual vocabulary of [Attractor](./attractor-spec.md) (graph-of-nodes orchestration, the `Outcome` contract, goal gates) but replaces its hand-rolled engine, file-based checkpoints, and polling-based human interaction with maintained libraries, and adds the three things Attractor does not specify at all: durable persistence, fast failure detection with re-steering, and a self-learning memory layer.

---

## 1. Overview and Goals

### 1.1 Problem Statement

Long-running agentic coding workflows need to survive crashes and restarts (durability), need to tell a human *quickly* when an agent has gone off the rails so it can be re-steered before it commits further to a bad path (fast failure detection), and should require as little hand-authored pipeline logic as possible — ideally a one-line goal is a sufficient input (autonomy). Attractor's own spec establishes the orchestration model but has no persistence story, no independent failure-detection layer, and no mechanism for the system to learn from its own past failures.

### 1.2 Design Principles

- **Prefer libraries over hand-rolled infrastructure.** Graph traversal, checkpointing, and human-in-the-loop interrupts are solved problems (LangGraph). Durable, crash-safe execution is a solved problem (DBOS + Postgres). Build custom code only where nothing solves the problem yet: tiered failure detection, re-steering, and self-learning memory.
- **An agent cannot reliably catch its own drift.** Every outcome classification and every failure judgment is made by a process outside the acting agent's own context.
- **Completion must be objectively verified.** A stage is not "done" because an LLM says so; `goal_gate`s are tied to actual build/test/lint exit codes.
- **Single external dependency.** Postgres is the only required service. No separate workflow-orchestrator server, no message broker.
- **Local-first.** The system runs entirely on the user's machine as one daemon process; the CLI and webserver are thin clients of it.

### 1.3 Non-Goals

Not a general-purpose workflow engine. Not targeting multi-tenant or distributed deployment. Not attempting to out-build Temporal/DBOS/Restate at durable execution — adopting one instead.

---

## 2. Technology Stack

| Layer | Choice | Role |
|---|---|---|
| Language/runtime | Python 3.12+ | Shared by every backend component below |
| Orchestration | LangGraph | Graph-of-nodes execution, conditional routing, checkpointing, `interrupt()` for human-in-the-loop |
| Durable execution | DBOS (Postgres-backed) | Activity-level crash recovery; annotated steps/workflows resume automatically after a process restart, no separate orchestrator server |
| Decision/judge layer | PydanticAI | Typed, validated classification calls for outcome judging and drift detection; model backend is swappable (frontier LLM, cheap LLM, or a hosted calibrated-confidence model) behind one typed interface |
| Daemon/API | FastAPI | Hosts the DBOS runtime; serves CLI and webserver as HTTP/WebSocket clients; streams the live event feed |
| CLI | Typer | Talks to the daemon over localhost HTTP |
| Persistence | PostgreSQL | DBOS's own workflow/step tables, plus this spec's `memory`, `handoffs`, `watchdog_events`, `judge_verdicts` tables |
| Frontend | Next.js (App Router) + TypeScript + Tailwind CSS + shadcn/ui | Live pipeline UI |
| Graph visualization | xyflow (React Flow) | Live, interactive DAG view — the spiritual successor to Attractor's static Graphviz render |
| Frontend data layer | TanStack Query + a WebSocket client | Query/cache REST data; subscribe to the live event stream for anything push-driven |

---

## 3. Process Model

A single long-lived daemon process (the FastAPI app, with the DBOS runtime mounted inside it) owns all execution. It is started explicitly (`factory serve`) or auto-spawned detached on first CLI invocation, tracked by a PID file.

The CLI and the webserver are **both** clients of this daemon's HTTP/WebSocket API. Neither executes pipeline logic directly. Closing a terminal or a browser tab has no effect on a running job.

Crash recovery is DBOS's responsibility, not custom code: if the daemon process dies and is restarted, DBOS resumes every in-flight workflow from its last completed step by reading Postgres. No hand-rolled heartbeat/lease mechanism is required for this layer — this is the entire answer to the original "mini Temporal" problem, provided by an existing library.

---

## 4. Orchestration Layer

Attractor's node/edge vocabulary is preserved as the semantic model, implemented as a LangGraph `StateGraph`:

| Attractor concept | LangGraph / DBOS realization |
|---|---|
| `start` / `exit` nodes | Graph entry point / terminal node (no-ops) |
| `codergen` (LLM task) | A DBOS `@step`-wrapped node calling the coding-agent-loop backend (see [coding-agent-loop-spec.md](./coding-agent-loop-spec.md)); each LLM call and tool call inside it is its own DBOS step, giving activity-level checkpointing — not just per-node checkpointing |
| `conditional` | A LangGraph conditional-edge function |
| `parallel` / `parallel.fan_in` | LangGraph's native branch/join |
| `wait.human` | LangGraph's `interrupt()` primitive — pauses the graph and persists its state in Postgres until a human resumes it; replaces Attractor's Interviewer-polling design entirely |
| `tool` | A DBOS `@step` wrapping a shell command or API call |
| `stack.manager_loop` | A supervised subgraph; generalized into the escalation design in Section 7 |
| *(new)* `judge` | A PydanticAI-backed classification step, see Section 7 |

Every node function still returns an `Outcome` (status, `preferred_label`, `suggested_next_ids`, `context_updates`) matching attractor-spec.md Section 5.2, so routing semantics carry over unchanged.

---

## 5. Autonomy Loop Template

The default graph requires no hand-authored pipeline:

```
Start -> Plan -> Implement -> Verify -> gate
gate -> [pass]  Exit
gate -> [fail]  Fix -> Implement   (loop)
```

- **Plan** expands the one-line goal into a task breakdown.
- **Verify** runs the actual build/test/lint commands in a sandbox.
- **gate** is a `goal_gate`: it passes only on an objective signal (exit code 0, tests green), never on an LLM's self-report of completion — frontier models report success far more often than their output is actually both correct and secure, so self-report cannot be the gate.
- The loop continues until `gate` passes or the retry/budget policy (Section 3.5 of attractor-spec.md) is exhausted, at which point it falls through to Tier 3 human escalation (Section 7).

A hand-authored graph remains possible for specialized pipelines; it is simply no longer required for `factory run "write a traveling salesman solver in Go"` to be a complete input.

---

## 6. Persistence

Two categories of state live in the same Postgres database:

**DBOS-managed (automatic):** workflow status, workflow inputs/outputs, per-step outputs. This is the durable event log / checkpoint substrate from Section 3 — no custom schema is needed for it.

**Application-owned (this spec):**

| Table | Key columns | Purpose |
|---|---|---|
| `memory` | `id, signature, context, resolution, source_run_id, source_node_id, confidence, created_at, last_confirmed_at` | Keyed by a failure/decision signature so the planner, judge, or watchdog can ask "has this happened before, and what fixed it" before re-deriving an answer from scratch |
| `handoffs` | `id, run_id, from_node, to_node, kind, payload, status, created_at, delivered_at` | Explicit, durable inter-agent messages (`kind` ∈ `steer`, `telemetry`, `approval`) with delivery state (`pending`/`delivered`/`acted_on`) — replaces Attractor's ephemeral `stack.*` context namespace, which had no delivery guarantees |
| `watchdog_events` | `id, run_id, node_id, signal, severity, raw_window, created_at` | Every Tier-0 trip (`signal` ∈ `loop`, `stagnation`, `error_cascade`, `budget`), feeding `memory` over time |
| `judge_verdicts` | `id, run_id, node_id, watchdog_event_id, verdict, confidence, steering_message, model_used, created_at` | Every Tier-1/Tier-2 decision call, with its outcome, for calibration and as training data for `memory` |

---

## 7. Failure Detection and Re-steering

A tiered escalation pipeline, run on (or around) every DBOS step completion:

```
FUNCTION on_step_complete(run_id, node_id, step_window):
    -- Tier 0: deterministic, near-zero cost, runs on every step
    signal = check_rules(step_window)
        -- loop: identical tool call N times in a row
        -- stagnation: no file/diff change across N steps
        -- error_cascade: same error repeating
        -- budget: token/time burn rate exceeds threshold
    IF signal is NONE:
        RETURN CONTINUE

    record_watchdog_event(run_id, node_id, signal)

    -- Tier 1: cheap typed classifier, only on a Tier 0 trip
    verdict = pydantic_ai_classify(window=step_window, signal=signal, prior_memory=query_memory(signal))
    record_judge_verdict(run_id, node_id, verdict, tier=1)
    IF verdict.confidence >= AUTO_THRESHOLD:
        apply(verdict.action)              -- continue / retry / abort
        record_memory(signal, verdict)
        RETURN

    -- Tier 2: full LLM judge, separate context from the acting agent
    verdict = llm_judge(window=step_window, signal=signal, prior_memory=query_memory(signal))
    record_judge_verdict(run_id, node_id, verdict, tier=2)
    IF verdict.confidence >= JUDGE_THRESHOLD:
        write_handoff(kind="steer", payload=verdict.steering_message, to_node=node_id)
        record_memory(signal, verdict)
        RETURN

    -- Tier 3: human escalation, fastest available channel
    notify_human(run_id, node_id, signal, verdict)   -- push/desktop notification, not a dashboard poll
    pause_for_human(run_id, node_id)                  -- LangGraph interrupt()
```

Rules:

1. **Tier 0 never calls an LLM.** It is pattern-matching against the DBOS/Postgres event log and must stay cheap enough to run on every step.
2. **Tier 1 and Tier 2 must not share the acting agent's context.** A fresh classification/judgment call every time — an agent grading its own trajectory cannot be trusted to catch its own drift.
3. **Every tier's resolution is written to `memory`.** The intent is that failure signatures classified once by the expensive Tier 2 judge get caught by Tier 0/Tier 1 on recurrence — the expensive tier bootstraps the cheap ones, not the reverse.
4. **Escalation speed matters more than escalation accuracy.** A steering message loses effectiveness the further the agent has already committed to a wrong path; Tier 3 notification must be push-based, not something the user has to be watching a dashboard to see.
5. **The Tier 1 classifier backend is swappable.** PydanticAI defines the typed interface; the model behind it can be a small local model, a frontier model used sparingly, or a hosted calibrated-confidence decision service — evaluated independently before being trusted in the critical path.

---

## 8. Frontend

- **Base:** Next.js (App Router) + TypeScript + Tailwind CSS + shadcn/ui.
- **Live pipeline view:** a staged-pipeline view (status indicators, duration badges, animated progress) for the common linear case; xyflow (React Flow) for full DAG rendering when a run has conditional branches or parallel fan-out — an interactive, live version of Attractor's original static Graphviz render.
- **Real-time transport:** one WebSocket endpoint on the FastAPI daemon streaming rows from DBOS's step/workflow tables and from `watchdog_events`/`judge_verdicts` as they're written. The same log that backs durability also drives the UI — no second event system to keep in sync.
- **Human-in-the-loop UI:** renders a LangGraph `interrupt()` pause as an actionable card (approve / reject / edit), posting the resume value back to the daemon.
- **Non-push data:** run history, the memory browser, and the handoff inbox are fetched via TanStack Query against FastAPI REST endpoints.
- **Notifications:** Tier 2/3 escalations trigger an OS-level push/desktop notification independent of whether the web UI is open, per Section 7 rule 4.

---

## 9. CLI

Typer-based; a client of the same daemon API the webserver uses. Minimum command surface: `run`, `status`, `resume`, `stop`, `logs`, `memory` (query/inspect accumulated memory records).

---

## 10. Relationship to Attractor

This spec keeps Attractor's conceptual model — node/edge graph, the `Outcome` contract, goal gates, context fidelity — as the shared vocabulary, but is not an implementation of attractor-spec.md. It replaces:

- Attractor's hand-rolled execution engine → LangGraph
- Attractor's file-based `checkpoint.json` → DBOS + Postgres (with activity-level, not just node-level, granularity)
- Attractor's Interviewer polling → LangGraph `interrupt()`

And it adds, wholesale, what Attractor does not specify at all: a persistence layer (Section 6), independent tiered failure detection with human re-steering (Section 7), and a self-learning memory loop (Sections 6–7) that lets the system get better at catching its own failures over time instead of re-discovering them on every run.
