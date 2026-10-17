# Spike: PydanticAI + DBOS for the `codergen` loop

**Verdict: feasible.** Every mechanism Sections 5, 8.4 and 11 of the spec rely on works with
`pydantic-ai-slim[dbos]` 2.56.0 and `dbos` 3.2.0 on Python 3.12, using DBOS's SQLite system database.
One finding (application versioning) needs a spec change before the daemon ships.

Run: `uv sync`, then the commands in `spike.py`'s docstring. Each scenario writes to `SPIKE_STATE`
(`log.jsonl` is the evidence; `python spike.py steps <wf_id>` prints the recorded DBOS steps).
The model is a scripted `FunctionModel`; no API key is needed. Set `APP_VERSION` to pin DBOS's
`application_version` (finding 1). Crash scenarios run `.venv/bin/python` directly so `kill -9` hits
the interpreter, not `uv`.

## Results

| # | Question | Result |
|---|---|---|
| Q1 | Each model request inside `agent.run()` is its own DBOS step | **Yes.** `DBOSDurability()` attached as a capability; `agent.run()` called inside our own `@DBOS.workflow`. Steps are named `codergen__model.request` |
| Q2 | Each tool call is its own step | **Yes, but only explicitly.** `DBOSDurability` steps model and MCP calls, not function tools. A tool body that awaits an `@DBOS.step` function records one step per call |
| Q3 | DBOS steps can run *between* tool rounds, at workflow level | **Yes.** A custom capability's `before_model_request` hook runs in workflow context (`DBOS.step_status is None`), so `tier0_check` and `drain_handoffs` steps are recorded in order between tool steps and the next model step |
| Q4 | A steering message reaches the very next model request and replays identically | **Yes.** Appending a `UserPromptPart` to `ctx.messages[-1]` in the hook is seen by the next request and persists in history. After a crash the drained handoff is replayed from the step record, so the message is delivered exactly once |
| Q5 | `kill -9` during a tool step: only that step re-executes | **Yes.** Model calls 0–3 each ran once across both processes; only `shell_step` (interrupted) ran twice. The step list equals the uninterrupted run's |
| Q6 | Async judge on an `aux` queue does not block the agent | **Yes.** Enqueued from the hook with a deterministic ID (`<wf>:judge:<round>`); the agent kept running; its handoff was drained one round later. An enqueued judge survives a process restart |
| Q7 | `restart_node` / `abort_run` raised from the hook | **Yes.** Exceptions propagate out of `agent.run()`; the workflow catches them. A second `agent.run()` in the same workflow (restart) works, step IDs continue |
| Q8 | Inbox: one topic, typed and correlated messages, idempotent sends | **Yes.** `send(..., idempotency_key=k)` twice delivers once. A stale answer and a second answer from another channel were discarded, not consumed by the next pause |
| Q9 | Human pause inside the agent node survives `kill -9` | **Yes.** The recovered workflow re-entered the same pause (same `pause_id`); an answer sent with `DBOSClient` resumed it once |

## Findings that change the spec

1. **Application version strands in-flight runs on upgrade.** DBOS's default `application_version`
   is a hash of workflow source. After *any* code change, `DBOS.launch()` recovers nothing: the
   crashed run and its queued judge stayed `PENDING` indefinitely. With a pinned
   `application_version` the same run recovered and completed. A replay whose step sequence no longer
   matches raises `DBOSUnexpectedStepError`; `DBOS.fork_workflow(id, start_step, application_version=...)`
   can move a run to a new version. → Spec Section 5.6.
2. **Any process that calls `DBOS.launch()` on the store recovers its workflows.** A helper that
   launched DBOS only to `send` a message raced the daemon on the same workflow (DBOS logged
   "no longer owned by this execution"). DBOS does not prevent two local executors on SQLite. The
   daemon's singleton lock is load-bearing, and external senders must use the daemon's HTTP API or
   `DBOSClient`, which does not launch. → Spec Section 4.
3. **Tool calls must run sequentially.** `DBOSDurability` defaults to `parallel_ordered_events`;
   the snapshot chain (Section 6.2) needs `parallel_execution_mode="sequential"`.
4. **Queues are registered after launch in DBOS 3.x** (`DBOS.register_queue`, persisted in the
   system database; `Queue(...)` raises). Dispatch latency is about 1 s even with
   `polling_interval_sec=0.1`, so a judge's verdict typically arrives one or two tool rounds after the trip.
5. The spec's name `DBOSDurability` is correct; `DBOSAgent` still exists but is deprecated.

## Not covered

Real OpenRouter calls and 402/5xx handling (`StepConfig` retries), PostgreSQL, streaming, `parallel`
fan-out child workflows, and step overhead at scale (about 6–7 ms per step on SQLite here).
