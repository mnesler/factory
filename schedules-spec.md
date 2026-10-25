# Schedules Specification

Status: draft for review. Proposed as a new Section 25 of `software-factory-spec.md` (with small edits to Sections 5,
18, 19, 20 and 23, listed in 14). Nothing here is built yet.

A **schedule** is a named, durable rule: *when* it fires (a trigger) and *what* it does (a job). The first job starts a
run. The second runs the prompt reviewer (the system-prompt work). Later jobs are maintenance and evaluation. Factory
already runs internal scheduled workflows (reconciler, incident poller, post-mortem sweep, blob sweep; Section 5.1
and `engine/registry.py`). Those are fixed by config and invisible to users. Schedules are user-defined, listed in
the UI and CLI, and carry safety limits because they spend money unattended.

---

## 1. Goals and Non-Goals

**Goals**

1. A user can say "every night at 02:00, run this goal on this repo" and Factory does it, exactly once per tick,
   across daemon restarts.
2. A schedule can never silently burn budget: every schedule has caps, an overlap policy and an auto-pause.
3. Every fire is auditable: a `schedule_fires` row says what the schedule decided (started, skipped and why) and
   links to the run.
4. The trigger and the job are separate, so "on event" triggers and new job kinds add no new infrastructure.
5. Manual control: run now, pause, resume, edit, delete, and a preview of the next fire times.

**Non-goals (v1)**

- No general workflow engine or job chaining ("after A finishes run B"). A job may start one run; sequencing is the
  graph's job.
- No per-schedule user permissions; Factory is single-tenant (Section 21).
- No sub-minute precision. The tick is checked once a second by DBOS, but the minimum cron interval is 1 minute.
- No distributed schedulers; one daemon owns the DB (Section 4).

---

## 2. Concepts

| Term | Meaning |
|---|---|
| **Schedule** | A row in `schedules`: name, trigger, job, limits, state. |
| **Trigger** | What makes a schedule fire. v1: `cron`. Designed for: `event` (Section 12). |
| **Job** | What a fire does. v1: `run`, `review_prompts`. Planned: `eval`, `verify_main`, `sweep`. |
| **Fire** | One evaluation of a schedule at a point in time. Always recorded, even when skipped. |
| **Tick** | The DBOS scheduled-workflow invocation that produces a fire. |
| **Policy** | Overlap, catch-up and failure rules that decide whether a fire starts a job. |

---

## 3. Data Model

Two application tables (Section 18.2 style). Migration `0006_schedules.py`.

### 3.1 `schedules`

| Column | Type | Notes |
|---|---|---|
| `id` | int PK | |
| `name` | text unique | `[a-z0-9][a-z0-9._-]{0,63}`. Also the DBOS schedule name suffix (`factory-user-<name>`). |
| `trigger` | json | `{"kind":"cron","cron":"0 2 * * *","timezone":"Europe/London"}`. See 4. |
| `job` | json | `{"kind":"run","params":{...}}`. See 5. Validated per kind at write time. |
| `policy` | json | Overlap, catch-up, jitter, failure. See 6. |
| `limits` | json | Spend and concurrency caps. See 7. |
| `status` | text | `active`, `paused`, `auto_paused`, `error`. |
| `status_reason` | text | Why it is not `active` (for example `3 consecutive failures`). |
| `next_fire_at` | timestamp null | Informational; recomputed from the trigger. DBOS is the source of truth for firing. |
| `last_fire_id` | int null | FK to `schedule_fires.id`. |
| `consecutive_failures` | int | Reset by a succeeded run. Drives auto-pause. |
| `created_at`, `updated_at` | timestamp | |
| `created_by` | text | `cli`, `ui`, `config`. |
| `source` | text | `user` or `config` (see 11). |
| `version` | int | Bumped on every edit; fires record the version they ran under. |

### 3.2 `schedule_fires`

| Column | Type | Notes |
|---|---|---|
| `id` | int PK | |
| `schedule_id` | int FK | |
| `schedule_version` | int | The schedule's `version` when the fire was evaluated. |
| `scheduled_for` | timestamp | The tick time DBOS passed to the workflow (the intended time, not the wall clock). |
| `evaluated_at` | timestamp | |
| `decision` | text | `started`, `skipped_overlap`, `skipped_budget`, `skipped_paused`, `skipped_catchup`, `skipped_maintenance`, `failed_to_start`, `manual`. |
| `reason` | text | Human-readable, one line. |
| `run_id` | text null | Set when a run was started. |
| `workflow_id` | text | Deterministic, see 8. |
| `outcome` | text null | Filled in later from the run: `succeeded`, `failed`, `stopped`, `paused_for_human`, `unknown`. |
| `cost_usd` | numeric null | Filled in when the run finishes. |
| `tokens` | json null | Same shape as `runs.tokens`. |

`UNIQUE (schedule_id, scheduled_for)` makes a repeated tick (crash mid-fire) a no-op: the insert goes through the
idempotent-write helper of Section 18.3 with key `fire:<schedule_id>:<scheduled_for ISO>`.

Runs started by a schedule carry `options.schedule = {"id": N, "name": "...", "fire_id": M}` so the run page can link
back and the post-mortem can see that no human was watching.

---

## 4. Triggers

### 4.1 `cron`

```json
{"kind": "cron", "cron": "0 2 * * *", "timezone": "Europe/London"}
```

- Standard 5-field cron (minute hour day-of-month month day-of-week). Factory converts to DBOS's 6-field form
  (leading seconds field fixed at `0`). Names `@hourly`, `@daily`, `@weekly`, `@monthly` are accepted and
  expanded at validation time.
- `timezone` is an IANA name, default `UTC` (never the host zone). DBOS 3.2 takes it directly as
  `create_schedule(cron_timezone=...)`, so Factory no longer evaluates zones itself. DST behavior (a non-existent
  02:30 on spring-forward, a repeated one on fall-back) is whatever DBOS does; Phase 3 adds a test that pins it and,
  if it is not acceptable, falls back to a UTC minute tick evaluated with `zoneinfo`.
- Minimum interval 1 minute; Factory rejects `* * * * *`-style expressions faster than `[schedules]
  min_interval` (default `5m`) unless the schedule's job kind is in `[schedules] fast_jobs`.
- Day-of-month and day-of-week both set: standard cron OR semantics. The validation preview (4.3) shows the result so
  surprises are visible.
- Validation rejects expressions that never fire (`0 0 31 2 *`).

### 4.2 `event` (designed, not in v1)

```json
{"kind": "event", "on": "run.merged", "filter": {"repo": "mnesler/tsp-demo"}, "debounce": "10m"}
```

Reserved so the table does not change. Candidate events: `run.merged`, `run.failed`, `ci.failed_on_main`,
`incident.opened`, `lessons.proposed_count>=N`. Events arrive from the existing `EventBus` (`run_events`).
`debounce` collapses bursts into one fire. Not built until a use case needs it; a schedule with an unknown trigger
kind is rejected.

### 4.3 Preview

`factory schedules preview "<cron>" [--tz ZONE] [-n 5]` and the same in the UI print the next N fire times in UTC and
in the schedule's zone, and flag DST oddities. Shown on create and edit before saving.

---

## 5. Jobs

A job is a function `async def run_job(schedule, fire) -> JobResult` registered in a table keyed by `kind`. It runs
inside the fire workflow's step, must be idempotent for a given `fire.workflow_id`, and never blocks on the run it
starts (it starts and returns).

### 5.1 `run` (v1)

Starts a standalone or forge run. `params` is the same shape as `POST /api/runs` (`RunRequest`) with these changes:

| Param | Behavior |
|---|---|
| `goal` | Required unless `issue` is set. Supports placeholders: `{date}` (UTC ISO date), `{scheduled_for}`, `{schedule}`, `{fire_id}`. Expanded at fire time. |
| `issue` | Queue a forge issue (`OWNER/REPO#N`). Rarely used on a schedule; allowed. |
| `repo` / `new_repo` | `repo` required for standalone. `new_repo` and `greenfield` are rejected: a schedule must not create a new project every night. |
| `run_id` | Rejected. Generated as `sched-<name>-<yyyymmddTHHMM>` so it sorts and is deterministic per fire (also the idempotency key). |
| `graph`, `suite`, `models`, `sandbox`, `coder` | As in `RunRequest`; validated at write time and again at fire time. |
| `approve_plan` | Default `true` for schedules, unlike manual runs. An unattended run that cannot be approved parks in a pause and is subject to the `max_wait` policy (6.4). |
| `base_branch` | Branch to start from. Default: the repo's default branch at fire time. |
| `sync` | `pull` (default) or `none`: update the repo from its remote before starting, so a nightly run is not on yesterday's code. Failure to sync is a `failed_to_start`. |

The job calls the same `service.start_run` as the API so there is one code path. It adds the `options.schedule`
marker, and the run's `created_by` is `schedule:<name>`.

**What happens to the result.** A scheduled run delivers like any other run of its graph. In forge mode that is a PR.
In standalone mode there is no human at `factory apply`, so a standalone schedule must choose a delivery:

| `delivery` | Behavior |
|---|---|
| `leave` (default) | Leave the result on branch `factory/<run_id>`. Nothing touches the user's checkout. |
| `branch` | Push `factory/<run_id>` to the repo's `origin`. |
| `pr` | Open a PR through the `Forge` port (forge repos only). |

`apply --merge` is never automatic: a schedule cannot change a user's working branch.

### 5.2 `review_prompts` (v1, for the system-prompt work)

Runs the overlay/lesson reviewer from the system-prompt design. Starts a `review_prompts_workflow` on the `aux`
queue. Output is a **proposal row** (a merged overlay set and a diff of the effective prompts), never applied
automatically. Notifies through the existing notifier ("prompt review ready: N lessons dropped, M merged"). Params:
`targets` (list; default all), `max_lessons` (default 100), `model` (stage name; default `postmortem`).

### 5.3 Planned jobs (not v1; they show the registry is general)

| Kind | What |
|---|---|
| `eval` | Run a fixed benchmark set of goals against the current prompts and model suite and record pass rate, rounds, cost and duration per goal (section 12). The scheduled regression test for prompt changes. |
| `verify_main` | Re-run a repo's verify commands on its default branch in a sandbox and open an incident on failure. |
| `sweep` | Stale worktrees, branches, orphan runs, blobs. |
| `report` | Cost and failure rates per provider and model over a window; notifies. |

Adding a job kind means: a params schema (Pydantic), a `run_job` function, a registry entry, a UI form schema. No
migration.

---

## 6. Policy

```json
{
  "overlap": "skip",
  "catch_up": "none",
  "jitter": "0s",
  "max_wait": "6h",
  "auto_pause_after_failures": 3
}
```

### 6.1 `overlap`

What to do when the previous fire's run (same schedule) is still open (status not in finished states):

| Value | Behavior |
|---|---|
| `skip` (default) | Record `skipped_overlap`; do nothing. |
| `queue` | Start anyway; the existing `code` queue limits concurrency. At most one queued fire is held; a second is `skipped_overlap`. |
| `replace` | Stop the previous run (`abort_run` via the normal path), then start. Refused for runs that already published a PR. |

"Open" includes runs paused for a human. A schedule whose last run is waiting for plan approval therefore skips until
a person answers; the fire record says so, and the UI shows the schedule with a "waiting for you" badge.

### 6.2 `catch_up`

The daemon can be down across ticks. DBOS 3.2 has `automatic_backfill` on `create_schedule` and
`DBOS.backfill_schedule(name, start, end)`, which enqueue missed ticks under deterministic workflow IDs, so a tick is
never run twice. Mapping: `none` = `automatic_backfill=False`; `once` and `all` = `automatic_backfill=True` with the
tick workflow dropping all but the newest (`once`) or all but `max_catch_up` (`all`) as `skipped_catchup`.

| Value | Behavior |
|---|---|
| `none` (default) | Missed ticks are recorded `skipped_catchup` and not run. |
| `once` | If any ticks were missed, run one fire for the most recent missed tick. |
| `all` | Run every missed tick, bounded by `max_catch_up` (default 3). Rare; mostly for idempotent jobs. |

A tick is "missed" if `evaluated_at - scheduled_for > catch_up_window` (default `2m`).

### 6.3 `jitter`

Adds a deterministic random delay in `[0, jitter]` derived from `hash(schedule.name, scheduled_for)` before the job
starts, so many schedules at `0 2 * * *` don't all hit the provider at once. The wait is a DBOS `sleep` (durable).

### 6.4 `max_wait`

How long a scheduled run may sit paused for a human before Factory acts. After `max_wait`, the run is stopped with a
reason `schedule max_wait exceeded` and the fire's `outcome` becomes `paused_for_human`. Prevents an ignored approval
from blocking every future fire forever (with `overlap: skip` that is a silent outage).

### 6.5 `auto_pause_after_failures`

After N consecutive fires whose runs ended `failed` or `stopped`, or fires `failed_to_start`, the schedule becomes
`auto_paused` with a reason and a notification. A succeeded run resets the counter. `0` disables auto-pause (allowed,
discouraged; the UI warns). `skipped_*` decisions never count.

---

## 7. Limits (Budget and Concurrency)

```json
{
  "max_cost_per_run_usd": 5.00,
  "max_cost_per_day_usd": 10.00,
  "max_cost_per_month_usd": 100.00,
  "max_open_runs": 1,
  "max_rounds": 3,
  "max_tokens_per_run": 3000000
}
```

- All optional per schedule; global defaults in `[schedules.limits]`. A schedule with none of its own inherits the
  global values. A global `max_cost_per_day_usd` also covers the sum of all schedules.
- **Pre-fire check.** Before starting, the job sums `schedule_fires.cost_usd` for the window (plus the estimated cost
  of runs still open, from live token counts). If a cap is reached, the decision is `skipped_budget` and the schedule
  is not paused (the window rolls forward).
- **In-run enforcement.** `max_cost_per_run_usd`, `max_rounds` and `max_tokens_per_run` are applied to the run as
  options: the run is stopped with a pause-for-human when it crosses the cost or token cap (reusing the existing
  `costly` post-mortem trigger signals, Section 12.3), and the round cap overrides `[rounds] default`. Enforcement is
  checked at tool-round boundaries, so overshoot of one round is possible; the fire's `cost_usd` records the real
  number.
- Cost source: the run's recorded token usage priced by the existing price table in `config.py`; an unknown model
  counts as `unpriced` and, when a cap is set, is treated as failing the pre-fire check (fail closed).
- **Provider health.** If the target provider has a recent `provider_credit` (HTTP 402) signal, the job records
  `skipped_budget` with reason `provider out of credit` instead of starting a run that will fail immediately.

---

## 8. Execution Model

Schedules sit on DBOS scheduled workflows (Section 5.1) so they inherit durability and exactly-once-per-tick.

**One generic workflow, not one per schedule.** DBOS schedule registration requires a workflow function. Factory
registers a single `user_schedule_tick(scheduled_at, context)` workflow and creates **one DBOS schedule per
user schedule**, named `factory-user-<name>`, all pointing at that function, with `context={"schedule_id": N,
"version": V}` (confirmed in DBOS 3.2: `create_schedule(..., context=, cron_timezone=, automatic_backfill=,
queue_name=)`). `queue_name` puts ticks on the `aux` queue so a slow job never blocks the scheduler.

Tick flow (all steps idempotent, workflow ID `schedule/<name>/<scheduled_for ISO>`):

1. `load_schedule` step: read the row. If missing or `version` differs from the DBOS context, return (a stale DBOS
   schedule left over from an edit; reconciliation in 8.1 deletes it).
2. For non-UTC timezones: check the zone match (4.1); if not a match, return without a fire row (a minute tick that
   is not this schedule's minute produces no record, to keep `schedule_fires` meaningful).
3. `begin_fire`: insert `schedule_fires` with decision pending via the idempotent key. A conflict means this tick was
   already evaluated; return the existing row's result.
4. Evaluate in order: status (`paused` → `skipped_paused`), maintenance window (11.2), catch-up (6.2), overlap
   (6.1), budget (7). First failing check records its decision and stops.
5. `jitter` sleep (durable).
6. `run_job` step (5). Success: decision `started`, `run_id` set. Exception: `failed_to_start` with the error text,
   increment `consecutive_failures`, maybe auto-pause (6.5).
7. Publish an `EventBus` event `schedule.fired` so the UI updates live.

**Closing the loop (outcome and cost).** A fire's `outcome`, `cost_usd` and `tokens` are filled in by the existing
run-finished path (the same place that triggers the post-mortem sweep), which looks up `options.schedule` and updates
the fire and the schedule's `consecutive_failures` and `last_fire_id`. A scheduled sweep (every minute, in the
existing reconciler tick) repairs any fire whose run finished while the daemon was down.

### 8.1 Reconciling DBOS with the table

On daemon start, and after every write to `schedules`, `reconcile_schedules()` makes DBOS match the table, the same
pattern as `register_schedules` in `engine/registry.py`:

- For each `active` schedule: ensure a DBOS schedule `factory-user-<name>` exists with the right cron and context;
  replace it if either differs.
- For each `paused`, `auto_paused` or `error` schedule: call `DBOS.pause_schedule` (or delete it if the cron changed).
  A paused schedule fires nothing, so no `skipped_paused` rows pile up. Manual runs still work.
- `DBOS.apply_schedules([...])` can apply the whole desired set in one call; prefer it over per-schedule
  create/delete if it is atomic (check in the spike).
- Delete any `factory-user-*` DBOS schedule with no matching row.

Reconciliation is idempotent and safe to run concurrently with a tick (a tick checks the version).

### 8.2 Run now

`factory schedules run NAME` / UI button: `DBOS.trigger_schedule(name)` runs the same tick flow with `decision` `manual`, `scheduled_for` = now, and
the overlap and budget checks applied unless `--force` (which still honors `max_cost_per_run_usd`). Workflow ID
includes a random suffix so it never collides with a cron tick.

### 8.3 Failure modes

| Failure | Behavior |
|---|---|
| Daemon down during a tick | Per `catch_up` (6.2). |
| Daemon crashes mid-fire | The DBOS workflow resumes; idempotent keys make steps no-ops; at most one run is started (run ID is derived from the schedule and tick, and `start_run` returns `created: false` for an existing ID). |
| DB migration or app-version change | Schedules persist in the DB; reconciliation recreates the DBOS entries. |
| Clock jump | DBOS decides the tick; Factory only uses `scheduled_for` it was handed. A backward jump may replay a tick; the unique key dedupes it. |
| Job params become invalid (graph removed, repo gone) | `failed_to_start`, counts toward auto-pause, reason shown. The schedule status becomes `error` only for a permanent config problem (unknown job kind, bad cron), never for a run failure. |

---

## 9. API

All under `/api`, in `daemon/routes.py` style (thin handlers, logic in `engine/schedules.py`).

| Method / path | Behavior |
|---|---|
| `GET /schedules` | List, with `next_fire_at`, last fire summary, 30-day cost. |
| `POST /schedules` | Create. Body is a schedule minus server fields. 422 with field errors on invalid input. |
| `GET /schedules/{name}` | One schedule plus its last 50 fires. |
| `PATCH /schedules/{name}` | Edit trigger, job, policy, limits. Bumps `version`; reconciles. |
| `POST /schedules/{name}/pause` / `resume` / `run` | State changes and run-now (8.2). `resume` clears `consecutive_failures`. |
| `DELETE /schedules/{name}` | Delete. Runs it started keep their `options.schedule` marker; fires are kept (soft delete: `status = deleted`, hidden from lists, purged after 90 days). |
| `GET /schedules/{name}/fires` | Paged fire history. |
| `POST /schedules/preview` | `{trigger, n}` → next fire times (4.3). |
| `POST /schedules/validate` | `{toml}` or `{record}` → parsed record plus errors (with line numbers) and warnings; no write. |

Errors use the existing `ServiceError` shape. Writes are idempotent by `name` (a create of an existing name is 409).

---

## 10. CLI and UI

### 10.1 CLI (add to Section 20.1)

| Command | Behavior |
|---|---|
| `factory schedules [list]` | Table: name, cron, job, status, next fire, last result, 30-day cost. |
| `factory schedules show NAME` | Full config and the last fires. |
| `factory schedules add NAME --cron "0 2 * * *" [--tz ZONE] --job run --goal "..." --repo PATH [--max-cost-day 10] [--overlap skip\|queue\|replace] [--delivery leave\|branch\|pr]` | Create. Prints the next 5 fire times and the limits in force, asks for confirmation unless `--yes`. |
| `factory schedules add NAME --from FILE.toml` | Create from a file (the full schema, 12). |
| `factory schedules edit NAME [options]` | Edit; same flags. |
| `factory schedules pause\|resume NAME` | |
| `factory schedules run NAME [--force] [--follow]` | Run now. |
| `factory schedules rm NAME` | Delete. |
| `factory schedules preview "<cron>" [--tz ZONE] [-n 5]` | 4.3. |
| `factory schedules fires NAME [-n 20]` | History. |

### 10.2 Web UI (add to Section 19.3)

A **Schedules** page (nav item between Queue and Releases):

- Table: name, human-readable cron ("every day at 02:00 Europe/London"), job, status badge (active / paused /
  auto-paused / waiting for you / error), next fire (relative and absolute), last result, 30-day cost vs cap.
- Row actions: run now, pause/resume, edit, delete.
- Detail drawer: config, fire history (decision, reason, link to run, cost), a spend sparkline over 30 days.
- Create/edit is a **full page** (`/schedules/new`, `/schedules/NAME/edit`), not a modal. **No mobile layout in v1**;
  desktop widths only.
- Create/edit form with a cron field that shows the next 5 fire times live, a preset menu (hourly, nightly,
  weekly, weekdays), and a limits section that shows inherited global defaults. Saving a schedule with no cost cap
  shows a warning.
- **TOML view.** The create/edit page has a **Form | TOML** toggle over one record. TOML is the Section 12 format and
  round-trips with the form: switching tabs re-renders from the parsed value, so nothing is lost except comments
  (the page says so). Details in 10.3.
- The run page shows a "started by schedule NAME" chip linking back.
- Auto-paused schedules appear in the existing notification surface (Section 19.5) with the reason.

### 10.3 Edit Page (Form | TOML)

Route `/schedules/NAME/edit` (and `/schedules/new`). Desktop only.

```
 Schedules  >  nightly-deps  >  Edit                       [ Form | TOML ]
 -------------------------------------------------------------------------
 TOML                                   | Preview
  1  name = "nightly-deps"              |  Next fires (Europe/London)
  2  description = "Bump deps ..."      |   Mon 26 Oct 02:00  (01:00 UTC)
  3                                     |   Tue 27 Oct 02:00  (02:00 UTC)
  4  [trigger]                          |   Wed 28 Oct 02:00  (02:00 UTC)
  5  kind = "cron"                      |   ...
  6  cron = "0 2 * * *"                 |  Runs "every day at 02:00"
  7  timezone = "Europe/London"         |
  8                                     |  Limits in force
  9  [job]                              |   per run   $3.00   (own)
 10  kind = "run"                       |   per day   $5.00   (own)
 11  [job.params]                       |   per month $250    (global)
 12  goal = "Update deps ({date})"      |
 13  repo = "~/projects/tsp-demo"       |  Problems (1)
 14  ...                                |   line 12: goal placeholder
                                        |   {dat} is unknown; did you
                                        |   mean {date}?
 -------------------------------------------------------------------------
 [ Save ]  [ Cancel ]   [ Save and run now ]        Unsaved changes
```

- **Editor:** a plain code editor (Monaco or CodeMirror, TOML mode) with line numbers; left pane is the file, right
  pane is the live preview. The preview is the same one the form shows: next fire times, readable cron, effective
  limits.
- **Validation as you type** (debounced, server-side through `POST /schedules/validate`, which is `preview` plus the
  full schema check): TOML syntax errors, unknown keys, bad cron, never-firing cron, too-fast cron, unknown job
  kind or graph, `new_repo`/`greenfield`/`run_id` in a scheduled run, unknown placeholders. Errors list as
  "line N: message" and highlight the line. Save is disabled while there are errors.
- **Warnings (do not block):** no cost cap of its own, `auto_pause_after_failures = 0`, `overlap = "replace"`.
- **Save** sends the parsed record to `PATCH /schedules/NAME` (or `POST` for new) with the `version` it was loaded
  from. If the schedule changed since (another tab, the CLI), the page shows a conflict and a diff instead of
  overwriting.
- **Form tab** edits the same parsed record; fields map one to one to the TOML keys.
- **Config-defined schedules** open read-only in the TOML view with a banner "defined in config.toml; edit the file".
- **Also available:** Copy as TOML on the detail drawer, and Download `.toml`, so a schedule made in the UI can be
  moved into `config.toml`.
- **Not in v1:** diff-against-saved view, schedule file import by drag and drop, comment preservation.

---

## 11. Configuration

### 11.1 `config.toml` additions (Section 20.2)

```toml
[schedules]
enabled = true
min_interval = "5m"              # minimum cron interval
fast_jobs = []                   # job kinds allowed faster than min_interval
catch_up_window = "2m"
max_schedules = 50
max_catch_up = 3
fire_retention = "180d"          # fires older than this are purged
default_timezone = "UTC"

[schedules.limits]               # global defaults, inherited by schedules
max_cost_per_run_usd = 5.0
max_cost_per_day_usd = 25.0      # also caps the sum across all schedules
max_cost_per_month_usd = 250.0
max_open_runs = 3                # across all schedules
```

`[schedules] enabled = false` registers nothing and the API answers 409 for writes (reads still work), so the
feature can be switched off without a migration.

### 11.2 Maintenance windows

Global `[schedules.blackout]` list of `{cron, duration}` windows (for example while the stack is being upgraded) in
which every fire is recorded `skipped_maintenance`. A `factory schedules pause --all` / `resume --all` pair is the
manual equivalent.

### 11.3 Config-defined schedules

A `[[schedules.defined]]` table in `config.toml` creates schedules with `source = "config"`; they are read-only in
the UI and CLI (edit the file), reconciled on start. This lets the live daemon's schedules be version controlled.
User-created schedules (`source = "user"`) live only in the DB. Names must not collide.

---

## 12. Schedule File Format

Used by `schedules add --from` and `[[schedules.defined]]`:

```toml
name = "nightly-deps"
description = "Bump dependencies and open a branch"

[trigger]
kind = "cron"
cron = "0 2 * * *"
timezone = "Europe/London"

[job]
kind = "run"
[job.params]
goal = "Update dependencies to their latest compatible versions and fix any resulting failures ({date})"
repo = "~/projects/tsp-demo"
suite = "mixed"
graph = "default"
delivery = "branch"
sync = "pull"

[policy]
overlap = "skip"
catch_up = "none"
jitter = "5m"
max_wait = "6h"
auto_pause_after_failures = 3

[limits]
max_cost_per_run_usd = 3.0
max_cost_per_day_usd = 5.0
max_rounds = 3
```

---

## 13. Open Questions and Things to Verify Before Building

1. **DBOS schedule API (mostly answered).** DBOS 3.2.0 (the version in `uv.lock`) exposes `context`,
   `cron_timezone`, `automatic_backfill`, `queue_name`, `pause_schedule`, `trigger_schedule`, `backfill_schedule`
   and `apply_schedules`. Still to confirm in a small spike (`spikes/schedules`): that several schedules can share
   one workflow function; the cron format DBOS accepts (5- or 6-field; the docs I found disagree, so test it);
   whether `scheduled_at` is the intended time; whether `apply_schedules` is atomic; DST behavior with
   `cron_timezone`; and `queue_name` with a priority.
2. **Cost attribution.** Confirm where per-run cost is available at run end (`runs.tokens` plus the price table in
   `config.py`) and that OpenCode-engine runs report comparable numbers.
3. **Standalone delivery.** `branch` and `pr` need a push path for standalone repos; today only forge runs publish.
   If that is large, v1 ships `leave` only for standalone and `pr` for forge repos.
4. **Approval for unattended runs.** Decide the default of `approve_plan = true` for schedules. It is safer, but a
   nightly job then needs a person every morning. An alternative is `approve_plan = false` with strict
   `max_cost_per_run_usd` and `delivery = leave`.
5. **Shared-checkout hazard.** Two schedules (or a schedule and a person) on the same repo checkout. Runs use their
   own worktrees from a mirror (Section 6), so this should be safe; confirm `sync = pull` never touches a dirty
   working tree (it must use the mirror, not the user's checkout).
6. **Does a daemon restart during a deploy** (live daemon runs `main` from `~/factory-live`) lose ticks? Covered by
   `catch_up`, but the default `none` means a restart at exactly 02:00 skips that night's run. Consider defaulting
   `catch_up = once` for `run` jobs with `jitter = 0`.

---

## 14. Changes to the Main Spec When This Merges

- Section 5.1: add the user-schedule tick workflow to the mapping table.
- Section 18.2: add `schedules` and `schedule_fires`.
- Section 19.3: add the Schedules view; 19.5: add auto-pause notifications.
- Section 20.1 and 20.2: the CLI table (10.1) and the config block (11.1).
- Section 21: scheduled runs run with the same sandbox and secrets scoping as manual runs; add that a schedule's
  `goal` is trusted configuration, not external input, but anything a run reads is still `<untrusted>`.
- Section 22: new phase "Schedules" after Phase 10; Section 23: new Definition of Done (below).
- Section 24: remove nothing; add the open questions in 13 as items until resolved.

---

## 15. Build Phases

1. **Spike** (13.1): the remaining DBOS questions. Output: a README of results; a small spike now, since most of
   the API is confirmed.
2. **Core**: migration, storage repos, `engine/schedules.py` (validate, reconcile, tick, fire records), the `run`
   job, API, CLI. Cron only, UTC only. Limits and policy enforced.
3. **Time zones (DBOS `cron_timezone`), previews, run now (`trigger_schedule`), catch-up (`automatic_backfill`).**
4. **UI** page and run-page chip.
5. **`review_prompts` job** (depends on the prompt reviewer).
6. **`eval` job** (depends on a benchmark set format; its own spec).
7. **Event triggers** when a use case needs them.

Each phase is a separate branch and PR.

---

## 16. Definition of Done (Phase 2 onward)

**Triggers and firing**
- [ ] A `0 2 * * *` schedule fires once per day at 02:00 UTC, verified against a fake clock.
- [ ] Killing the daemon between `begin_fire` and `run_job`, then restarting, results in exactly one run for that
      tick.
- [ ] Two ticks with the same `scheduled_for` produce one fire row and one run.
- [ ] A paused schedule has no DBOS schedule and fires nothing; resume restores it.
- [ ] Editing a schedule's cron replaces the DBOS schedule; a late tick from the old version is ignored.
- [ ] Invalid cron, a never-firing cron, a too-fast cron and an unknown job kind are each rejected with a clear
      message.
- [ ] (Phase 3) A `Europe/London` schedule at 01:30 fires correctly across both DST transitions.

**Policy**
- [ ] `overlap: skip` records `skipped_overlap` while the previous run is open, including while it is paused for a
      human.
- [ ] `overlap: replace` stops the previous run and refuses when a PR is already published.
- [ ] `catch_up: none|once|all` behave as specified after a simulated 3-tick outage.
- [ ] After `auto_pause_after_failures` consecutive failures the schedule is `auto_paused`, a notification is sent,
      and `resume` clears the counter.
- [ ] `max_wait` stops a run left paused and records `paused_for_human`.

**Limits**
- [ ] A fire that would exceed the daily cap records `skipped_budget` and starts nothing.
- [ ] A run that exceeds `max_cost_per_run_usd` is stopped at the next tool-round boundary.
- [ ] A run uses `max_rounds` from the schedule instead of the global default.
- [ ] An unpriced model with a cap set fails closed.
- [ ] A provider with a recent 402 yields `skipped_budget` rather than a failing run.

**Jobs**
- [ ] The `run` job produces a run whose goal has placeholders expanded, `options.schedule` set, `created_by` of
      `schedule:<name>`, and a deterministic run ID.
- [ ] `new_repo`, `greenfield` and a caller-supplied `run_id` are rejected for scheduled runs.
- [ ] `delivery: leave` never changes the user's checkout.
- [ ] A scheduled run's outcome and cost appear on its fire row, including when the run finished during a daemon
      outage.

**Surface**
- [ ] `factory schedules add/list/show/edit/pause/resume/run/rm/preview/fires` work against a running daemon.
- [ ] The API returns 422 with field errors, 409 on duplicate names and when `[schedules] enabled = false`.
- [ ] Config-defined schedules are reconciled on start and read-only in the UI and CLI.
- [ ] (Phase 4) The Schedules page lists status, next fire, last result and cost; the cron field previews fire
      times; the run page links back to its schedule.

---

## 17. Risks

| Risk | Mitigation |
|---|---|
| A bad schedule burns money overnight | Mandatory-visible caps, global daily cap, auto-pause, fail-closed on unpriced models, `max_wait`. |
| An ignored approval silently disables a schedule (`overlap: skip`) | `max_wait` plus a "waiting for you" badge and notification. |
| Scheduled runs pile up on the `code` queue and starve interactive runs | Global `max_open_runs`; scheduled runs can be given a lower queue priority (verify DBOS queue priority support). |
| Many schedules at the same minute hit one provider | `jitter`, global `max_open_runs`. |
| DBOS schedule semantics differ from assumptions | Spike first (13.1); single-tick fallback. |
| Unattended runs are an attack surface (prompt-injection through repo content) | Same sandbox and `<untrusted>` rules as manual runs; `delivery` never merges automatically; no schedule can change another schedule. |
| Lessons from scheduled runs flood the lesson queue | Post-mortem sweep treats schedule-started runs normally but tags lessons with `options.schedule` so the prompt reviewer can weigh them. |

---

## 18. Dependencies

| Library | Use | Notes |
|---|---|---|
| DBOS 3.2 (already pinned) | Schedules, ticks, backfill, time zone, queues | Replaces custom zone and catch-up code. |
| `cronsim` | Validate cron and compute next fire times for previews and the never-fires check | Small, correctness-focused, built for Healthchecks. License and release activity unverified: check before adding. `croniter` (MIT) is the fallback. |
| `zoneinfo` + `tzdata` (stdlib; `tzdata` already in `uv.lock`) | Zone names and validation | |
| `cron-descriptor` (Python) / `cronstrue` (web) | Human-readable cron text | Optional polish. |

Borrowed vocabulary (no code): Temporal Schedules overlap policies and Kubernetes CronJob `concurrencyPolicy` and
`startingDeadlineSeconds`.
