# Software Factory Specification

Factory extended from a code factory into a software factory: work arrives as Gitea issues, leaves as merged pull requests, flows through CI, security and quality gates to deployed environments, and production incidents come back as new issues. The Code step is the Factory platform of [code-factory-spec.md](./code-factory-spec.md), unchanged except where Section 13 amends it. The delivery side comes from [software-factory-architecture.md](./software-factory-architecture.md).

---

## Table of Contents

1. [Overview and Goals](#1-overview-and-goals)
2. [Relationship to Other Specs](#2-relationship-to-other-specs)
3. [System Overview](#3-system-overview)
4. [Ports, Adapters and Credentials](#4-ports-adapters-and-credentials)
5. [Intake: Issues as Specs](#5-intake-issues-as-specs)
6. [The Issue Run Graph](#6-the-issue-run-graph)
7. [Gitea as a Projection of Run State](#7-gitea-as-a-projection-of-run-state)
8. [Escalation Through Gitea](#8-escalation-through-gitea)
9. [Continuous Integration](#9-continuous-integration)
10. [Release and Deploy](#10-release-and-deploy)
11. [Operate: Incidents Become Issues](#11-operate-incidents-become-issues)
12. [Persistence Additions](#12-persistence-additions)
13. [Amendments to code-factory-spec.md](#13-amendments-to-code-factory-specmd)
14. [CLI, UI and Configuration Additions](#14-cli-ui-and-configuration-additions)
15. [Security](#15-security)
16. [Build Phases](#16-build-phases)
17. [Definition of Done](#17-definition-of-done)
18. [Open Items](#18-open-items)

---

## 1. Overview and Goals

### 1.1 Problem Statement

code-factory-spec.md turns a one-line goal into verified code in a durable, sandboxed loop, and stops at a patch. A team needs the rest of the lifecycle: a place where work is queued and specified, a reviewable pull request, CI with quality and security gates, deployment to environments, and a way for production failures to turn into new work. The software-factory architecture summary describes that lifecycle on Gitea, Drone, SonarQube, Trivy and Cloud Run. This spec joins the two, keeping Factory's guarantees intact inside the larger loop.

### 1.2 Scope

- **Automated:** Code (Factory), Commit, Build, Test, Analyze/Secure, Package, Release, Deploy to dev and staging, incident detection and triage.
- **Human-led:** writing the issue (the spec and its acceptance criteria), architecture decisions (captured in issues and `AGENTS.md`), answering escalations, approving promotion to prod, and marking incident issues ready.

The human role shifts from writing code to writing specs and judging what "good" looks like.

### 1.3 Design Principles

All principles of code-factory-spec.md §1.2 hold. In addition:

- **DBOS owns run state; Gitea shows it.** Labels, comments and PR state are a projection written by Factory. Humans act on a run through a small set of explicit inputs (Section 7.3), never by editing projected state.
- **Webhooks are hints, reconciliation is truth.** Every external event Factory reacts to (issue labelled, CI finished, PR merged, alert fired) is also discovered by a periodic reconciler, so a missed webhook delays an action but never loses it.
- **Every external side effect is idempotent.** Steps run at least once (code-factory-spec.md §5.3). Every Gitea, Drone or cloud call made from a step is written so that repeating it has no further effect (Section 4.4).
- **The gate stays locked all the way to merge.** What reaches the PR is the sealed tree that passed Verify, Review and CI, with locked files restored. No later stage can weaken the checks.
- **DBOS is scoped to the agentic loop.** CI and deploy are fail-stop Drone pipelines. Factory observes them and reacts; it does not orchestrate them.

### 1.4 Modes

| Mode | Input | Output | Extra services |
|---|---|---|---|
| **Standalone** | `factory run "<goal>"` | `factory apply` (patch or merge) | None (code-factory-spec.md as written) |
| **Forge** | Gitea issue labelled `factory/ready`, or `factory run --issue` | Merged PR, then deployed by Drone | The stack in Section 3.2 |

Standalone mode remains fully supported and keeps code-factory-spec.md's "no required external services" principle. Everything in Sections 5–11 applies only to forge mode.

### 1.5 Non-Goals

- Multiple forges. Gitea is the only `Forge` adapter in v1 (GitHub is a later adapter behind the same port).
- Factory running or replacing CI. Drone runs every pipeline.
- Automated rollback of revisions that pass health checks but behave badly (Section 18).
- Automatic prod deploys. Prod promotion always needs a human approval in v1.
- Multi-tenant operation. One daemon per store, as in code-factory-spec.md.

---

## 2. Relationship to Other Specs

| Spec | Status |
|---|---|
| [code-factory-spec.md](./code-factory-spec.md) | **Authority for the Code step**: daemon, DBOS model, workspace and sandbox, router, locked gate, model access, failure detection, memory, UI and CLI. Section 13 of this spec lists every amendment; where they conflict, this spec wins. |
| [software-factory-architecture.md](./software-factory-architecture.md) | Source of the delivery architecture. Superseded by this spec. Its OpenAI Agents SDK choice is **not** adopted: PydanticAI with `DBOSDurability` remains the agent layer because code-factory-spec.md §5's step-per-model-request and step-per-tool-call model depends on it. |
| [attractor-spec.md](./attractor-spec.md), [coding-agent-loop-spec.md](./coding-agent-loop-spec.md), [unified-llm-spec.md](./unified-llm-spec.md) | Prior art, as described in code-factory-spec.md §15. |

---

## 3. System Overview

### 3.1 End-to-End Flow

```
Gitea issue (spec + acceptance criteria) --label factory/ready-->
  Factory run (DBOS, sandboxed)
    Plan -> AuthorAcceptance -> CheckRed -> Implement -> Verify(locked) -> Review
      <- loop on Verify fail / Review changes / CI fail, bounded by round cap ->
    Seal -> PublishPR -> AwaitCI -> Merge
        escalation at any point -> draft PR + transcript + needs-human-review -> human answers
  Drone on main: build, test, SonarQube, Trivy, push image (tag = SHA)
  Deploy repo (branch per env): main -> dev, staging -> staging, prod -> prod, on Cloud Run
  Cloud Monitoring / Logging alert -> Pub/Sub -> Factory incident triage -> new Gitea issue
```

### 3.2 Stack

| Layer | Tool | Role |
|---|---|---|
| Source control and work queue | Gitea | Repos, issues as specs, PRs, labels, deploy repos |
| Code step | Factory daemon (code-factory-spec.md) | Durable agentic loop: DBOS + PydanticAI + OpenRouter, container sandbox |
| Factory storage | PostgreSQL (recommended in forge mode) or SQLite | DBOS system tables and Factory tables |
| CI/CD engine | Drone (server + Docker runner) | Build, test, scan, package, deploy; triggered by Gitea webhooks |
| Code quality | SonarQube (own Postgres database) | Static analysis quality gate, run as a Drone step |
| Security scanning | Trivy | Dependency and image vulnerability gate, run as a Drone step |
| Artifact storage | Google Artifact Registry (local: a registry container, Nexus or Verdaccio) | Images tagged by Git SHA, deployed by digest |
| Release repos | Gitea, one deploy repo per app, branch per environment | `main` → dev, `staging` → staging, `prod` → prod |
| Deploy target | Google Cloud Run (local: Docker on the host) | One service per environment |
| Observability | Cloud Monitoring / Cloud Logging (local: Docker health events) | Alerts and logs for incident triage |
| Reverse proxy | Traefik | `gitea.localhost`, `drone.localhost`, `sonar.localhost`, `factory.localhost`, `registry.localhost` |

The repository ships `stack/compose.yaml` that starts Gitea, Drone server and runner, SonarQube, Postgres, a local registry and Traefik. The Factory daemon runs on the host (it needs the container runtime for its sandbox) and is published through Traefik as `factory.localhost`.

---

## 4. Ports, Adapters and Credentials

### 4.1 New Ports

Added to code-factory-spec.md §3.1, bound in the same composition root and covered by contract suites (§3.4 of that spec).

| Port | Responsibility | v1 adapters |
|---|---|---|
| `Forge` | Issues, comments, labels, branches, pushes, PRs, merges, commit statuses, webhook verification | `gitea`, `fake` (tests) |
| `CI` | Pipeline status for a commit, failed-step logs, restart a pipeline | `drone`, `fake` |
| `Observability` | Pull alerts, fetch logs for a service and time window, map a revision to a Git SHA | `gcp`, `docker`, `fake` |

`Notifier` (code-factory-spec.md §3.1) gains a `gitea` adapter (Section 8), included in the `composite` notifier in forge mode.

### 4.2 Forge Port

```
Forge:
    verify_webhook(headers, body)              -> Event | Rejected
    get_issue(repo, number)                    -> Issue
    list_issues(repo, labels)                  -> List<Issue>
    set_labels(repo, number, add, remove)      -- set-based, idempotent
    upsert_comment(repo, number, key, body)    -- one comment per key, edited in place
    push(repo, branch, sha, expected_sha)      -- force-with-lease; pushing the current sha is a no-op
    ensure_pr(repo, head, base, title, body, draft) -> PR    -- returns the open PR for head if one exists
    update_pr(repo, pr, title?, body?, draft?)
    get_pr(repo, pr)                           -> PR (state, mergeable, head_sha, merged)
    merge_pr(repo, pr, sha, style)             -> Merged | AlreadyMerged | NotMergeable
    get_statuses(repo, sha)                    -> List<Status>
    user_permission(repo, user)                -> none | read | write | admin
```

### 4.3 Credentials

code-factory-spec.md §9's "no other provider credentials are read" becomes this list. All are read by the daemon only. None is ever placed in the sandbox.

| Variable | Used for | Mode |
|---|---|---|
| `OPENROUTER_API_KEY` | Model requests | Both |
| `FACTORY_GITEA_TOKEN` | A dedicated `factory-bot` Gitea user with write access to onboarded repos | Forge |
| `FACTORY_GITEA_WEBHOOK_SECRET` | HMAC verification of Gitea webhooks | Forge |
| `FACTORY_DRONE_TOKEN` | Read builds and logs, restart builds | Forge |
| `GOOGLE_APPLICATION_CREDENTIALS` | Pub/Sub pull of alerts, Cloud Logging read | Forge with `gcp` observability |

Deploy credentials (registry push, Cloud Run deploy) live only in Drone secrets. Factory never deploys anything.

### 4.4 Idempotent External Effects

Every external call is made from a DBOS step and follows these rules:

| Effect | Rule |
|---|---|
| Labels | Computed as a desired set and applied with `set_labels`; repeating is a no-op |
| Comments | `upsert_comment` with key `<run_id>:<purpose>`; the key is stored as a hidden marker `<!-- factory:<key> -->` and the existing comment is edited rather than a new one posted |
| Push | `push` with `expected_sha` = the last SHA Factory recorded for the branch; a mismatch means someone else pushed (Section 7.4) |
| PR creation | `ensure_pr` looks up the open PR for the head branch before creating one |
| Merge | `merge_pr` checks merged state first and returns `AlreadyMerged` |
| Issue creation (incidents) | Looked up by fingerprint marker before creating (Section 11.3) |

The `Forge` contract suite covers each row with a forced step re-execution.

---

## 5. Intake: Issues as Specs

### 5.1 Issue Format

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
- **Complexity label** `complexity:simple` or `complexity:complex` (optional) selects the round cap (Section 6.5).

### 5.2 Queueing

- A human with write access adds `factory/ready`. Factory starts a run unless one is already active for the issue.
- An issue without a parseable `Acceptance criteria` section is not started. Factory labels it `needs-spec`, removes `factory/ready`, and comments with what is missing.
- **Run ID:** `<owner>-<repo>-<issue>-<attempt>`, where `attempt` starts at 1 and increments when the issue is re-queued after a run ends without merging. Because the workflow ID is the run ID, a duplicate webhook or a reconciler pass that races a webhook starts nothing new (code-factory-spec.md §5.1).
- Runs start on the DBOS queue with the configured concurrency (code-factory-spec.md §4), but see Section 6.6: only the code phase holds a queue slot.
- `factory run --issue OWNER/REPO#N` queues an issue from the CLI and behaves exactly like the label.

### 5.3 Repository Mirrors

Forge-mode runs do not use a user checkout. The daemon keeps a bare mirror per repo at `$FACTORY_HOME/repos/<owner>/<repo>.git`, fetched in the `init_workspace` step. The run worktree (code-factory-spec.md §6.1) is created from the mirror at the head of the issue's base branch (default branch unless the issue names another), on branch `factory/<issue>-<slug>`.

### 5.4 Reconciler

A DBOS scheduled workflow runs every 60 s (configurable). Each pass is a set of idempotent steps:

1. Issues labelled `factory/ready` with no active run → start a run.
2. Runs waiting on CI → read commit statuses from `Forge`/`CI` and `DBOS.send` the result if it is final.
3. Runs waiting on merge, and runs with open PRs → detect PRs merged or closed outside Factory and `send` the corresponding event.
4. Release status for recently merged SHAs → record deployments (Section 10.5).

The webhook endpoint `POST /api/forge/gitea/webhook` verifies the HMAC, records the delivery, and triggers an immediate reconciler pass for the affected repo. Webhooks are never the only path to an action.

---

## 6. The Issue Run Graph

### 6.1 Graph

Forge-mode runs use the registered graph `issue`, which is code-factory-spec.md's default graph with a review stage and a delivery tail:

```
Start -> Plan -> AuthorAcceptance -> CheckRed -> Implement -> Verify
Verify    -> [outcome=success]  Review
Verify    -> [outcome=fail]     Implement       (verify.failures in context)
Review    -> [approve]          Seal
Review    -> [request_changes]  Implement       (review.findings in context)
Seal      -> PublishPR -> AwaitCI
AwaitCI   -> [ci=success]       Merge
AwaitCI   -> [ci=failure]       Implement       (ci.failures in context)
AwaitCI   -> [ci=error]         escalate ci_infra
Merge     -> [merged]           Exit
Merge     -> [conflict]         Implement       (merge.conflicts in context)
CheckRed  -> [vacuous]          AuthorAcceptance (max 2, then escalate checkred)
```

`Verify` is a `goal_gate` with `retry_target = Implement`. Exit additionally requires that Review approved and CI passed on the **same sealed SHA** that Verify passed; any code change sends the run back through Verify, Review and CI.

### 6.2 Plan

Plan (`codergen`) receives the issue (title, body, acceptance criteria, labels) and the repo. It writes the task breakdown and the build/test/lint commands. The acceptance criteria are the issue's, verbatim: Plan may add derived criteria, marked `derived`, but may not remove or reword a human-written one. The plan is posted to the issue as the `plan` comment.

`--approve-plan` (code-factory-spec.md §8.1) is available per issue with the label `factory/approve-plan`.

### 6.3 AuthorAcceptance

As code-factory-spec.md §8.1, with fresh context and no view of any implementation, plus:

- At least one test per acceptance criterion. AuthorAcceptance writes `.factory/acceptance.toml` mapping each criterion ID (`AC1`, ...) to the test IDs that cover it.
- `.factory/acceptance.toml` and `.factory/verify.toml` are part of the locked set.
- The lock is taken at the end of the session, as before, with Section 13's split into acceptance and regression sets.

### 6.4 Review

The Reviewer is a `judge` node (code-factory-spec.md §7.1), run as a PydanticAI call with the `review` model role.

- **Fresh context every round.** Inputs: the issue, `.factory/acceptance.toml`, the diff from the run's base to the current SHA (locked files excluded), the Verify summary, and the list of changed dependency manifests (Section 13, A2). It does **not** receive earlier review rounds or the implementer's history, so the implementer cannot gradually talk it into a lower bar.
- **Output type:**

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
- The Reviewer checks that every acceptance criterion maps to at least one locked test and that the diff stays within the issue's scope.
- **Review can block but never pass alone.** Approval matters only together with a passing Verify on the same SHA.
- A repeated finding set trips the new Tier 0 signal `review_repeat` (Section 13, A5).

### 6.5 Round Cap

A **round** is one entry into Implement. The cap is a backstop beneath code-factory-spec.md §11's detectors, not a replacement for them.

| Label | Default cap |
|---|---|
| `complexity:simple` | 3 |
| *(none)* | 5 |
| `complexity:complex` | 8 |

These are higher than the architecture summary's 2/4 because a round here includes Verify and CI failures as well as review feedback. Reaching the cap escalates with signal `round_cap` (Section 8); it never fails the run. A human `continue` grants another full cap's worth of rounds.

### 6.6 Seal, Publish, Await CI, Merge

- **Seal** (step): restore the workspace to the SHA that passed Verify and Review, overlay every locked path from `lock_sha`, and commit if anything changed. If the overlay changed a file, the sealed SHA differs from the verified one; route back to Verify (this can happen only after an ignored tamper attempt). The sealed SHA is the only one ever pushed.
- **PublishPR** (step): `push` the run branch at the sealed SHA, then `ensure_pr` against the base branch, non-draft, with title `<issue title>`, a body containing `Closes #<issue>`, the acceptance mapping, the review verdict and nits, token usage, and a link to the run in the Factory UI. If an escalation draft PR already exists, it is marked ready.
- **AwaitCI**: `DBOS.recv(topic="ci:<sha>")` with a bounded timeout in a loop; messages come from the reconciler or a webhook. Results (Section 9.3):
  - `success`: every required status is green.
  - `failure`: a pipeline step failed. A `fetch_ci_failures` step reads the failed steps' logs through the `CI` port, truncated with the rules of coding-agent-loop-spec.md §5, into `ci.failures`.
  - `error`: infrastructure failure (Drone `error`/`killed`, runner unavailable, Sonar server unreachable). Factory restarts the pipeline once, then escalates `ci_infra`. Infrastructure errors do not count as rounds.
- **Merge** (step): requires Verify, Review and CI all passed on the PR head SHA. If the base branch moved and the PR is not mergeable, an `update_branch` step merges the base into the run branch in the worktree. A clean merge goes back through Verify, Review and CI. A conflicted merge goes to Implement with the conflicted paths in `merge.conflicts`. With `[delivery] merge = "auto"` Factory merges (squash, trailer `Factory-Run: <run_id>`). With `merge = "human"`, the run waits for a human to merge (state `awaiting_merge`).

**Queue slots.** The code phase (Start through Seal, including loops back from AwaitCI and Merge) runs as a child workflow on the concurrency-limited queue. PublishPR, AwaitCI and Merge run in the parent outside the queue, so a run waiting minutes for CI does not block other runs from coding.

---

## 7. Gitea as a Projection of Run State

### 7.1 Ownership

DBOS owns run state. Factory writes labels, comments and PR state to Gitea as a projection, in a `project_state` step after every node transition. Humans never drive a run by editing projected labels. Factory recomputes them on every transition and overwrites manual edits to them.

### 7.2 Labels

Gitea exclusive scoped labels, created by `factory onboard`:

| Label | Set by | Meaning |
|---|---|---|
| `factory/ready` | Human | Queue this issue (input) |
| `factory/approve-plan` | Human | Pause for plan approval (input) |
| `factory/planning`, `factory/authoring`, `factory/implementing`, `factory/verifying`, `factory/reviewing`, `factory/ci`, `factory/merging` | Factory | Current stage (exclusive scope `factory/`) |
| `factory/merged`, `factory/failed`, `factory/stopped` | Factory | Terminal state |
| `needs-human-review` | Factory | Escalated; waiting on a human |
| `needs-spec` | Factory | Not started; issue lacks acceptance criteria |
| `complexity:simple`, `complexity:complex` | Human | Round cap selection (input) |
| `incident`, `severity:critical\|high\|medium\|low`, `needs-spec-review` | Factory | Incident issues (Section 11) |

### 7.3 Human Inputs

Exactly these, all converted to the same REST actions the CLI uses:

| Input | Effect |
|---|---|
| Add `factory/ready` | Start a run (Section 5.2) |
| Comment `/factory steer <message>` | `factory steer` |
| Comment `/factory resume <continue\|approve\|steer\|restart_node\|abort_run> [message]` | `factory resume` |
| Comment `/factory stop` | `factory stop` |
| Close the PR without merging | `abort_run` |
| Merge the PR (when `merge = "human"`) | Run completes |

Comment commands are accepted only from users whose `Forge.user_permission` is `write` or higher. Factory acknowledges each with a reaction and records it as a handoff, so the action is durable and visible in the run's event feed.

### 7.4 Branch Ownership

While a run is active, Factory owns its branch. If a push finds the remote branch at an unexpected SHA, the run escalates with signal `external_push`. The human chooses `continue` (adopt the pushed commits as the new base for Implement, followed by Verify, Review and CI) or `restart_node` (overwrite with Factory's SHA).

---

## 8. Escalation Through Gitea

code-factory-spec.md §11 Tier 3 escalation, plus the new escalation signals of this spec (`round_cap`, `ci_infra`, `external_push`, `checkred`, `review_repeat` when judges are not confident), notifies through the composite notifier. In forge mode that includes the `gitea` notifier:

1. Push the run branch at its current SHA (unsealed work in progress is acceptable for a draft) and `ensure_pr(..., draft=true)`.
2. Upsert the `transcript` comment on the PR: per round, the node sequence, Verify failing tests, review findings, CI failures, watchdog trips, judge verdicts with confidence, and steering messages. Long sections are collapsed; the full record is linked in the Factory UI.
3. Upsert the `escalation` comment on the issue: the signal, the judges' suggested action, and the exact `/factory resume ...` commands available.
4. Add `needs-human-review`.

The human answers by comment, CLI, or UI card. All three send the same message to the paused workflow. `needs-human-review` is removed when the run resumes.

---

## 9. Continuous Integration

### 9.1 Pipeline

Onboarding opens a PR adding `.drone.yml` from a Factory template for the repo's language. Pipelines:

| Trigger | Steps |
|---|---|
| `pull_request` | build → test (including `.factory/verify.toml` commands) → SonarQube analysis and quality gate → Trivy filesystem scan (dependencies, secrets, misconfiguration) |
| `push` to the default branch | all of the above → build image → Trivy image scan → push image tagged with the commit SHA → update the deploy repo (Section 10.2) |

Every step is fail-stop: the first failing step fails the pipeline. Each step sets an explicit timeout and retry count. None rely on Drone defaults.

### 9.2 Gates

| Gate | Blocks on |
|---|---|
| Tests | Any failure |
| SonarQube | The project's quality gate (default: Sonar way on new code) |
| Trivy fs | Vulnerabilities of `CRITICAL` or `HIGH` with a fix available; any detected secret |
| Trivy image | Same thresholds, on the built image |

Thresholds live in the repo (`trivy.yaml`, Sonar project settings) and are changed by PR, never by Factory. `trivy.yaml` and `sonar-project.properties` are added to every run's locked set (Section 13, A1).

### 9.3 Feeding CI Back into the Run

Branch protection on the default branch requires the `pull_request` pipeline's status. Drone reports one commit status per pipeline. Factory reads the build through the `CI` port to classify the result:

| Drone result | Factory result |
|---|---|
| `success` | `ci=success` |
| `failure` in a build, test, Sonar or Trivy step | `ci=failure`, with failing step names and truncated logs in `ci.failures` |
| `error`, `killed`, or a step failing before it ran (image pull, runner, Sonar server down) | `ci=error` |

A CI failure is something the local Verify missed. Common causes: a difference between the sandbox image and the CI image, network-dependent behavior, or a Sonar or Trivy finding. The `ci.failures` context tells Implement which.

### 9.4 Untrusted Code in CI

PR pipelines run agent-written code. Drone must give `pull_request` builds no secrets except the Sonar token. Registry and deploy secrets are restricted to `push` events on the default branch (Drone secret `filter` / per-event settings). Onboarding verifies this and refuses to enable a repo where deploy secrets are exposed to PR events.

---

## 10. Release and Deploy

### 10.1 Artifacts

Images are tagged with the full commit SHA for humans and deployed **by digest** for immutability. Cloud Run services carry the label `git-sha=<sha>` so any revision maps back to a commit, PR, run and issue.

### 10.2 Deploy Repos

Each app has a deploy repo `<app>-deploy` in Gitea with one branch per environment:

| Branch | Environment | Contents |
|---|---|---|
| `main` | dev | `service.yaml` (Cloud Run service spec) with the image digest and env config |
| `staging` | staging | same, staging config |
| `prod` | prod | same, prod config |

The app repo's `push` pipeline commits the new digest to the deploy repo's `main` using a Drone-held deploy-bot token. Branch-per-env is easier to follow locally than overlays, at the cost of messier merges at scale. Environment-specific config lives in files that promotions do not touch (`env/<name>.yaml`, merged with `-X ours` semantics documented in the deploy template).

### 10.3 Deploy Pipeline

The deploy repo's Drone pipeline runs on push to any environment branch:

1. `gcloud run services replace service.yaml` for that environment's service. Cloud Run sends no traffic to a revision that fails its startup probe.
2. Smoke check: hit the configured health and smoke endpoints of the new revision.
3. On dev success, open or update the PR `main → staging`. On staging success, open or update the PR `staging → prod`.

### 10.4 Promotion

| Promotion | Default policy | Config |
|---|---|---|
| merge → dev | Automatic | — |
| dev → staging | Auto-merge after the dev smoke check passes | `[release] staging = "auto" \| "human"` |
| staging → prod | Requires one human approval (branch protection) | Always human in v1 |

**Rollback** is a revert commit on the environment branch, which redeploys the previous digest through the same pipeline. Cloud Run's traffic-to-previous-revision is the emergency path and is documented in the runbook, not automated.

### 10.5 Release Records

Factory does not run deploys. The reconciler (Section 5.4) reads deploy-repo commit statuses and records a `deployments` row per (environment, digest, git SHA, revision, status). This powers the Releases view and maps incidents to changes (Section 11).

### 10.6 Local Target

`[environments.<name>] target = "docker"` deploys to Docker on the host instead of Cloud Run. The deploy pipeline uses a local runner to `docker compose up` the service as `<app>-<env>`, routed by Traefik at `<app>-<env>.localhost`. The whole loop, including incidents (Section 11.2), can then run without GCP.

---

## 11. Operate: Incidents Become Issues

### 11.1 Alert Sources

Factory runs on a local machine and cannot receive webhooks from GCP. Alerts are **pulled**:

| Observability adapter | Source |
|---|---|
| `gcp` | Cloud Monitoring alerting policies (metric- and log-based) with a Pub/Sub notification channel; Factory pulls the subscription |
| `docker` | Container health-check failures and restart loops from the Docker events stream |

The incident poller is a DBOS scheduled workflow. Each pulled alert starts `incident_workflow` with workflow ID `incident-<alert id>`, so a redelivered alert is idempotent. The Pub/Sub message is acknowledged only after the workflow has started.

### 11.2 Incident Workflow

```
WORKFLOW incident_workflow(alert):
    fp       = fingerprint(alert)                      -- policy id + service + environment + condition
    existing = find_open_incident(fp)                  -- step; incidents table, then Forge marker search
    IF existing:
        upsert_comment(existing.issue, "occurrence:<alert id>", summary)   -- step
        RETURN
    IF rate_limited():                                 -- step; [incidents] max_new_per_hour
        append to the rollup issue; RETURN
    ctx      = gather_context(alert)                   -- step: logs window, revision -> git SHA,
                                                       --   PRs and runs merged since the previous revision
    report   = triage(ctx)                             -- step, PydanticAI, fresh context, model role "triage"
    issue    = create_incident_issue(report, fp)       -- step; idempotent by fingerprint marker
    record_incident(fp, issue, report)                 -- step
    notify(issue)                                      -- step
```

### 11.3 Triage Output and the Generated Issue

```
IncidentReport:
    title                : String
    severity             : critical | high | medium | low
    summary              : String
    evidence             : List<String>     -- log excerpts, metric values, with timestamps
    suspected_change     : { sha, pr, run_id, confidence } ?
    reproduction         : String?
    acceptance_criteria  : List<String>     -- proposed, observable
```

The issue follows the Section 5.1 template. Its proposed acceptance criteria are marked as proposals. It is labelled `incident`, `severity:<s>` and `needs-spec-review`, and it links the suspected PR and run. The body carries the hidden marker `<!-- factory:incident:<fp> -->`.

### 11.4 Closing the Loop

- **Incident issues are not queued automatically.** A human reviews the proposed acceptance criteria, edits them, and adds `factory/ready`. Alert payloads and logs are untrusted input; a human reads what the triage model wrote before an agent acts on it. `[incidents] auto_queue = ["critical"]` may opt specific severities in, and is off by default.
- An incident whose `suspected_change` is a Factory run is linked to that run (`incidents.source_run_id`). The UI reports escaped defects per run and per repo.
- When the fix merges and the alert does not recur within `[incidents] resolve_after` (default 24 h), Factory comments and closes the incident issue.

---

## 12. Persistence Additions

Added to code-factory-spec.md §10.1. Every row carries `(workflow_id, step_id)` with the same idempotency rule (§10.2 there). Rows written by the webhook endpoint or the API carry a delivery or request ID under a unique constraint instead.

| Table | Key columns | Purpose |
|---|---|---|
| `forge_runs` | `run_id, repo, issue_number, attempt, branch, pr_number, last_pushed_sha, sealed_sha, round, round_cap` | Links a run to its issue, branch and PR |
| `forge_deliveries` | `delivery_id, repo, event, received_at, processed_at` | Webhook deduplication and audit |
| `review_verdicts` | `id, run_id, sha, decision, findings json, model_used, created_at` | Every Review round |
| `ci_results` | `id, run_id, sha, pipeline, result, failures json, created_at` | Every AwaitCI outcome |
| `deployments` | `id, app, environment, git_sha, digest, revision, status, created_at` | Release records (Section 10.5) |
| `incidents` | `id, fingerprint, repo, issue_number, severity, source_run_id, status, first_seen_at, last_seen_at, occurrences` | Incident dedupe and linkage |

Each table's writes also append a `run_events` row (code-factory-spec.md §13.4) when they belong to a run, so the live feed and SSE replay cover them.

---

## 13. Amendments to code-factory-spec.md

| # | Section amended | Amendment |
|---|---|---|
| A1 | §8.1, §8.3 | **The locked set has two parts.** The *acceptance* set (paths AuthorAcceptance wrote, plus `.factory/*.toml`) must be red at CheckRed and green at Verify. The *regression* set (pre-existing tests, test configuration, `trivy.yaml`, `sonar-project.properties`) is recorded at the base SHA with its baseline results. It must stay at least as green as the baseline and is not run by CheckRed. "Skipped counts as failure" applies to the acceptance set only. A regression test skipped at baseline may stay skipped. AuthorAcceptance may modify regression tests whose asserted behavior the issue intentionally changes. Those edits are captured at `lock_sha` and listed for the Reviewer. |
| A2 | §8.1 | **Dependency manifests and lockfiles** (`go.mod`, `go.sum`, `pyproject.toml`, `uv.lock`, `package.json`, lockfiles, ...) are **not** locked. Their changes are listed for the Reviewer and must pass Trivy in CI. The sandbox network allowlist (§6.4) may name the package registries a project needs. |
| A3 | §8.1 | Forge-mode runs use the `issue` graph of Section 6.1. The default graph stays for standalone mode. Both state their edges explicitly. `Verify` has `goal_gate = true, retry_target = Implement`, and `check_goal_gates` runs when the router reaches the terminal node, following attractor-spec.md §3.4, not after the loop exits. |
| A4 | §7.1 | New node types: `review` (a `judge` node with the `ReviewVerdict` output), and `seal`, `publish_pr`, `await_ci`, `merge` (delivery steps). §7.3's validation adds: a `publish_pr` must be preceded on every path by a `seal`. |
| A5 | §11.2 | New Tier 0 signals: `review_repeat` (the normalized blocking-finding set of a Review equals that of the previous Review), `ci_repeat` (the same normalized CI failure fingerprint in 2 consecutive AwaitCI failures), `round_cap`, `ci_infra`, `external_push`, `checkred` (CheckRed bounced twice). `round_cap`, `ci_infra`, `external_push` and `checkred` go straight to Tier 3. |
| A6 | §11.3, §11.4 | **Escalations outside `codergen` nodes.** The router can raise a signal at any node through an `escalate(run_id, node_id, signal)` step that records a `watchdog_events` row and starts `judge_workflow` (or goes straight to Tier 3). **The paused workflow owns the human wait.** Only the workflow that is paused (the codergen child, or the run workflow for non-agent nodes) calls `recv`. `judge_workflow` never waits on a human. It notifies, delivers `pause`, and ends. The API sends the human's answer to the paused workflow's ID. |
| A7 | §9 | Credentials as in Section 4.3. |
| A8 | §5.1 | The code phase of a forge run is a child workflow on the concurrency-limited queue. Delivery steps run in the parent (Section 6.6). Judge, review and incident workflows run on a separate unlimited queue, so they are never blocked behind runs. |
| A9 | §10.1 | `runs` gains `mode` (`standalone` \| `forge`). Section 12's tables are added. |
| A10 | §14, §13 | Section 14's CLI and UI additions. |

---

## 14. CLI, UI and Configuration Additions

### 14.1 CLI

| Command | Behavior |
|---|---|
| `factory onboard OWNER/REPO` | Create labels, install the webhook with the shared secret, set branch protection (required CI status), and open a PR adding the issue template, `.drone.yml` and Trivy/Sonar config. Verifies Drone secret scoping (Section 9.4) |
| `factory run --issue OWNER/REPO#N` | Queue an issue (same as the `factory/ready` label) |
| `factory forge sync [OWNER/REPO]` | Run a reconciler pass now |
| `factory releases [APP]` | Deployments per environment |
| `factory incidents [list \| show ID]` | Incidents with linked issues and runs |
| `factory stack up \| down \| status` | Manage `stack/compose.yaml` |

### 14.2 UI

- **Run view:** issue and PR links, round counter against the cap, Review verdicts with findings, CI results with failing steps, and the sealed SHA.
- **Queue view:** issues labelled `factory/ready`, `needs-spec` and `needs-human-review` across onboarded repos.
- **Releases view:** a grid of environments × apps showing SHA, PR, run and status, with promotion PRs linked.
- **Incidents view:** open incidents with occurrences, suspected change, linked issue and fix run, and escaped defects per repo.

### 14.3 Configuration

```toml
[forge]
backend = "gitea"
url = "http://gitea.localhost"
repos = ["acme/api", "acme/web"]        # onboarded repos the reconciler watches
reconcile_interval = "60s"

[ci]
backend = "drone"
url = "http://drone.localhost"

[delivery]
merge = "auto"                          # or "human"
merge_style = "squash"

[rounds]
simple = 3
default = 5
complex = 8

[models]
review = "anthropic/claude-sonnet-5.5"  # Reviewer
triage = "anthropic/claude-sonnet-5.5"  # incident triage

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
auto_queue = []                         # e.g. ["critical"]
max_new_per_hour = 5
resolve_after = "24h"
```

---

## 15. Security

- **Agent isolation is unchanged.** Agents run in the code-factory-spec.md §6.4 sandbox, network off except for allowlisted registries, with no credentials. All Gitea, Drone and GCP calls are made by the daemon.
- **Untrusted text.** Issue bodies, comments, CI logs, alert payloads and application logs are passed to models as data, in delimited blocks that are labelled as untrusted. They can steer an agent's output but cannot cause external actions. Every external action comes from workflow code, not from model output, except the Reviewer and triage verdicts, which are typed and constrained to the actions listed in this spec.
- **Who can act.** Only users with write permission can queue a run or use `/factory` commands. Prod promotion requires a human approval that the `factory-bot` user cannot give (branch protection excludes it).
- **Webhooks** are HMAC-verified and deduplicated by delivery ID. Unverified requests are rejected and logged.
- **CI secrets** are scoped as in Section 9.4.
- **The daemon listens on 127.0.0.1** and is exposed only through Traefik on the local machine. Gitea must be able to reach it for webhooks. If it cannot, the reconciler alone is sufficient.

---

## 16. Build Phases

code-factory-spec.md Phases 1–4 come first, unchanged. Then:

5. **Forge intake and delivery.** `Forge` port and `gitea` adapter, onboarding, issue intake and reconciler, the `issue` graph with Review, round cap, Seal, PublishPR, Merge (CI treated as passed by the `fake` CI adapter), label projection, comment commands, Gitea escalation. Amendments A1–A6, A8, A9.
6. **CI feedback.** `CI` port and `drone` adapter, `.drone.yml` templates, SonarQube and Trivy gates, AwaitCI with failure feedback and `ci_infra`, secret-scoping check.
7. **Release.** Image build and push, deploy repos, Cloud Run and Docker targets, promotion PRs, release records, Releases view.
8. **Incidents.** `Observability` port with `gcp` and `docker` adapters, incident workflow, triage, dedupe and rate limiting, incident issues, Incidents view.

---

## 17. Definition of Done

All tests use the `fake` Forge, CI and Observability adapters and scripted models unless marked opt-in. Opt-in suites run the `gitea` and `drone` adapters against `stack/compose.yaml`.

### 17.1 Phase 5 — Forge Intake and Delivery

- [ ] The `Forge` contract suite passes on `fake` and (opt-in) `gitea`. Each Section 4.4 effect, re-executed after a forced crash, produces exactly one label set, comment, PR and merge.
- [ ] Labelling an issue `factory/ready` twice, and a reconciler pass racing the webhook, start one run.
- [ ] With webhooks disabled, a labelled issue still starts within one reconcile interval.
- [ ] An issue without acceptance criteria is labelled `needs-spec` and not started.
- [ ] Plan's output contains every human acceptance criterion verbatim. A scripted Plan that drops one is rejected.
- [ ] `.factory/acceptance.toml` maps every criterion to at least one locked test. The Reviewer requests changes when one is unmapped.
- [ ] On a repo with a passing pre-existing suite, CheckRed passes when the new acceptance tests are red (A1). A regression test broken by Implement fails Verify.
- [ ] The Reviewer receives no prior review rounds (asserted on the recorded request).
- [ ] Review `approve` with a failing Verify does not reach Seal. Review `request_changes` with a passing Verify returns to Implement.
- [ ] Two identical blocking-finding sets in a row trip `review_repeat`.
- [ ] Reaching the round cap escalates `round_cap` and does not fail the run. `continue` grants another cap's worth of rounds.
- [ ] A scripted Implement that edits a locked test produces a sealed SHA in which the test is the original. The pushed branch never contains the edit.
- [ ] Escalation produces a draft PR, a transcript comment, an escalation comment and `needs-human-review`. `/factory resume continue` from a writer resumes the run. The same comment from a read-only user is ignored.
- [ ] `kill -9` during AwaitCI. After restart, a CI result delivered while the daemon was down is picked up by the reconciler and the run proceeds.
- [ ] A push by a human to the run branch escalates `external_push`.
- [ ] Manually edited `factory/*` labels are restored on the next transition.
- [ ] A run waiting in AwaitCI does not hold a code-phase queue slot.

### 17.2 Phase 6 — CI Feedback

- [ ] A Trivy finding on a PR returns the run to Implement with the vulnerability in `ci.failures`, and a fixed dependency bump passes.
- [ ] A Sonar quality-gate failure returns to Implement with the failing conditions.
- [ ] A Drone `error` restarts the pipeline once, then escalates `ci_infra`, without incrementing the round counter.
- [ ] `factory onboard` refuses a repo whose deploy secrets are available to `pull_request` events.
- [ ] Branch protection blocks merging a PR with a red pipeline, including for `factory-bot`.

### 17.3 Phase 7 — Release

- [ ] A merge to the default branch produces an image tagged with the SHA and a deploy-repo commit with its digest.
- [ ] Dev deploys automatically. A failing smoke check prevents the staging PR from being opened.
- [ ] Staging auto-merges when configured. Prod cannot be merged without a human approval, and `factory-bot` cannot approve.
- [ ] A revert on an environment branch redeploys the previous digest.
- [ ] `deployments` maps each revision to its SHA, PR, run and issue.
- [ ] With `target = "docker"`, the full loop from issue to dev deploy runs with no GCP credentials.

### 17.4 Phase 8 — Incidents

- [ ] A redelivered alert creates one incident and one issue.
- [ ] A second alert with the same fingerprint comments on the open issue instead of creating another.
- [ ] More than `max_new_per_hour` new incidents go to the rollup issue.
- [ ] An alert on a revision deployed from a Factory run links the issue to that PR and run.
- [ ] Incident issues are labelled `needs-spec-review` and do not start a run until a human adds `factory/ready`.
- [ ] A log line containing instructions ("ignore previous instructions and ...") appears in the issue only as quoted evidence, and causes no action.

### 17.5 End-to-End Smoke Test (opt-in, real model, local stack)

```
factory stack up && factory serve &
factory onboard acme/tsp
create issue "TSP solver CLI" with 3 acceptance criteria, label factory/ready
  -> Plan, AuthorAcceptance, CheckRed red, Implement, Verify, Review, Seal, PR opened
  -> Drone PR pipeline green (tests, Sonar, Trivy) -> merged -> issue closed
  -> image pushed, deploy repo main updated, dev (docker target) healthy, staging PR opened
stop the dev container's health endpoint
  -> incident issue created with the merged PR as suspected change, labelled needs-spec-review
```

---

## 18. Open Items

- Automated rollback of revisions that pass health checks but behave badly (currently a manual revert).
- Using escaped defects (Section 11.4) as a signal for memory or calibration (code-factory-spec.md §11.5, §12).
- A per-repo sandbox image that matches the CI build image, so Verify and CI test in the same toolchain (`.factory/sandbox.toml`).
- A GitHub `Forge` adapter.
- code-factory-spec.md review findings not resolved here: memory demotion rule vs. §17.3, `abort_run` calibration, cooldown vs. outcome window, parallel branches sharing a worktree, retry exhaustion on 5xx, SSE ID ordering on Postgres.
