# Agentic Software Factory — Architecture Summary

Local-dev-friendly, open-source software factory that automates the SDLC end to end: from a spec (GitHub/Gitea issue) through agentic code generation, review, CI/CD, deployment, and production feedback — in a closed loop.

## Scope

- **Automated**: Commit → Build → Test → Analyze/Secure → Package → Release → Deploy → Operate, *plus* the Code step itself (agentic)
- **Human-led**: Plan (writing specs), Design (architecture decisions baked into specs/AGENTS.md), and reviewing escalated work
- Human role shifts from writing code to designing the factory and judging what "good" looks like

## Stack

| Layer | Tool | Role |
|---|---|---|
| Source control | Gitea | Git server, issues as spec/queue |
| Durable orchestration | DBOS Transact (Postgres-backed) | Checkpoints the agentic loop so a crash resumes instead of restarting |
| Model access | OpenRouter | Single API for multiple LLMs, per-task model selection |
| Agent framework | OpenAI Agents SDK | Coder ↔ Reviewer handoffs and loop control |
| CI engine | Drone | Build, test, scan pipeline, triggered by Gitea webhooks |
| Code quality | SonarQube (+ Postgres) | Static analysis gate |
| Security scanning | Trivy | Container/dependency vulnerability gate |
| Artifact storage | Artifact Registry (or Nexus/Verdaccio locally) | Images tagged by Git SHA |
| Release repo | Gitea (deploy repo), branch-per-env | `main` → dev, `staging` → staging, `prod` → prod |
| Deploy target | Google Cloud Run | Serverless container deploy, one service per environment |
| Observability | Cloud Monitoring / Cloud Logging | Watches running services |
| Reverse proxy | Traefik | Clean local URLs for every tool |

## The Coder ↔ Reviewer Loop

Researched against open-source patterns (Looper, pr-loop, Finn-loop, code-review-agent) before finalizing. Design:

1. **Coder agent** generates a diff from the spec (+ prior feedback, if any round > 1)
2. **Reviewer agent** runs in a **fresh context each round** (not a continued thread) and evaluates against the original spec/acceptance criteria — prevents the Coder from gradually talking the Reviewer into relaxing its bar
3. **Approval = Reviewer pass AND tests pass** — not reviewer judgment alone
4. **Round cap**, configurable per issue label (e.g. `complexity:simple` = 2 rounds, `complexity:complex` = 4 rounds)
5. **Early escalation triggers**, independent of the round cap:
   - Same reviewer feedback repeated twice (stuck loop detection)
   - Ambiguous/unsafe state
6. **State is label-driven on the Gitea issue/PR** (not just internal), so the loop is inspectable and interruptible at any point — mirrors the `looper:spec-reviewing` / `loop-approved` / `needs-human-review` pattern
7. **On escalation**: PR opens in draft state with the full round-by-round transcript attached, issue labeled `needs-human-review`, DBOS workflow pauses on an external signal (human decision) rather than proceeding

```
read_issue()
  → agentic_review_loop(max_rounds from issue label)
      → approved (reviewer pass + tests pass) → continue
      → escalated (round cap OR stuck-loop detected) → draft PR + transcript → wait_for_human_signal()
  → open_pr()
  → Drone / SonarQube / Trivy gate
  → merge
```

## Full Loop (end to end)

```
Gitea issue (spec)
  → Coder ↔ Reviewer loop (DBOS-orchestrated, round cap)
      → Approved ─┐
      → Escalated → human review ─┘
  → Open PR
  → CI/CD pipeline (Drone, Sonar, Trivy, Registry)
  → Deploy (fan out: Dev / Staging / Prod on Cloud Run)
  → Monitor (Cloud Monitoring/Logging)
  → Incident Responder → new Gitea issue (closes the loop)
```

## Key design decisions made

- **Branch-per-env** for the deploy repo (simpler to reason about locally than Kustomize overlays; trade-off is messier merges at scale)
- **Cloud Run over GKE/ArgoCD** — no cluster to manage, deploy is just build → push → `gcloud run deploy`; built-in revision rollback replaces most of what ArgoCD's reconciliation was giving us
- **DBOS scoped to the agentic orchestration loop**, not the CI pipeline — Drone's fail-stop model is fine for CI; the agent loop is where crash-survivability actually matters (long-running, spans multiple external systems)
- **Failure handling**: CI failures halt the pipeline immediately (fail-stop, contained at the earliest point); Cloud Run won't cut traffic to an unhealthy revision; timeouts and retries configured explicitly per step, not left to defaults

## Open items / "harden later"

- Notifications (Slack/webhook on failure) — not wired up yet
- Automated rollback on *behaviorally* broken (but health-check-passing) revisions — currently manual
- Single-writer enforcement if the agent roster grows beyond Coder/Reviewer
