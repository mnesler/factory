export type Pause = {
  kind: string;
  pause_id: string;
  workflow_id: string;
  node_id?: string;
  signal?: string;
  signature?: string;
  summary?: string;
  actions?: string[];
  verdicts?: { tier: number; action: string; confidence: number | null; steering_message?: string; rationale?: string }[];
};

export type Run = {
  id: string;
  mode: string;
  goal: string;
  graph_name: string;
  status: string;
  models: Record<string, string>;
  repo_path?: string | null;
  lock_sha?: string | null;
  round: number;
  round_cap: number;
  created_at: string;
  finished_at?: string | null;
  workflow_id: string;
  options: Record<string, unknown> & { issue?: { number: number; title: string; repo?: string } };
  current_node?: string | null;
  base_sha?: string | null;
  head_sha?: string | null;
  pause?: Pause | null;
  tokens: { input?: number; output?: number; requests?: number };
  error?: string | null;
  applied?: boolean;
};

export type GraphNode = { id: string; type: string; role?: string | null; goal_gate: boolean };
export type GraphEdge = { from: string; to: string; condition?: string | null; label?: string; weight?: number };
export type NodeState = { id: string; status: string; visits: number; type?: string; notes?: string };
export type ForgeRun = { repo: string; issue_number: number; pr_number?: number | null; branch: string; sealed_sha?: string | null };

export type StageModel = { id: string; label: string; default: string; model: string; overridden: boolean };

export type RunDetail = {
  run: Run;
  models?: StageModel[];
  nodes: NodeState[];
  graph: { name: string; nodes: GraphNode[]; edges: GraphEdge[] } | null;
  forge: ForgeRun | null;
};

export type RunEvent = {
  id: number;
  run_id: string | null;
  node_id: string | null;
  kind: string;
  payload: Record<string, any>;
  created_at: string;
};

export type FileStat = { path: string; status: "A" | "M" | "D"; additions: number | null; deletions: number | null };
export type Commit = { sha: string; parents: string[]; at: string; subject: string; files: FileStat[] };
export type GitView = {
  base: string | null;
  head: string | null;
  lock: string | null;
  work_dir: string | null;
  repo_path: string | null;
  editor_url: string;
  commits: Commit[];
  files: FileStat[];
  truncated: boolean;
};
export type FileAt = { path: string; sha: string; size: number; binary: boolean; text: string | null; truncated: boolean };

export type Postmortem = {
  id: number;
  run_id: string;
  trigger: string;
  incident_id?: number | null;
  status: "skipped" | "pending" | "done" | "error";
  outcome_quality?: string | null;
  root_cause?: string | null;
  first_bad_event?: number | null;
  narrative?: string | null;
  lesson_ids: number[];
  dropped: { kind: string; text: string; reason: string }[];
  model_used?: string | null;
  error?: string | null;
  created_at: string;
  finished_at?: string | null;
};

export type Lesson = {
  id: number;
  kind: "memory" | "project_note" | "factory_change" | "environment";
  scope: string;
  repo?: string | null;
  target?: string | null;
  text: string;
  status: "proposed" | "accepted" | "rejected" | "applied";
  occurrences: number;
  run_ids: string[];
  evidence: number[];
  signature?: string | null;
  action?: string | null;
  result?: Record<string, any> | null;
  created_at: string;
  updated_at?: string | null;
  decided_by?: string | null;
};

export type Overlay = { id: number; target: string; text: string; status: "active" | "disabled"; lesson_id?: number | null; created_at: string };

export type CredentialValue = { secret: string; set: boolean; set_at?: string; set_by?: string; fingerprint?: string };
export type CredentialRef = { app: string; name: string; env?: string; repo?: string };
export type CredentialStatus = {
  app: string;
  deploy_repo: string;
  manifest_path: string;
  manifest_error: string | null;
  in_ci: { app: boolean; deploy: boolean };
  envs: string[];
  env: { name: string; description: string; optional: boolean; values: Record<string, CredentialValue | null> }[];
  orphans: string[];
  pipeline: (CredentialValue & { name: string; repo: "app" | "deploy"; repo_name: string; description: string; optional: boolean })[];
  pipeline_synced: boolean | null;
};

async function request<T>(method: string, path: string, body?: unknown): Promise<T> {
  const res = await fetch(path, {
    method,
    headers: body === undefined ? undefined : { "content-type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (!res.ok) {
    let detail = res.statusText;
    try {
      detail = (await res.json()).detail ?? detail;
    } catch {}
    throw new Error(String(detail));
  }
  return res.json() as Promise<T>;
}

const rid = (id: string) => encodeURIComponent(id);

export const api = {
  runs: () => request<Run[]>("GET", "/api/runs"),
  run: (id: string) => request<RunDetail>("GET", `/api/runs/${rid(id)}`),
  details: (id: string) => request<Record<string, any[]>>("GET", `/api/runs/${rid(id)}/details`),
  diff: (id: string, a: string, b: string) => request<{ diff: string }>("GET", `/api/runs/${rid(id)}/diff?a=${a}&b=${b}`),
  models: () => request<StageModel[]>("GET", "/api/models"),
  git: (id: string) => request<GitView>("GET", `/api/runs/${rid(id)}/git`),
  file: (id: string, sha: string, path: string) =>
    request<FileAt>("GET", `/api/runs/${rid(id)}/file?sha=${sha}&path=${encodeURIComponent(path)}`),
  /** Fetch the run's base..head patch and save it; throws with the server's reason so callers can show it. */
  downloadPatch: async (id: string) => {
    const res = await fetch(`/api/runs/${rid(id)}/patch`);
    if (!res.ok) throw new Error(`patch download failed (${res.status}): ${(await res.json().catch(() => ({}))).detail ?? res.statusText}`);
    const url = URL.createObjectURL(await res.blob());
    const a = Object.assign(document.createElement("a"), { href: url, download: `${id}.patch` });
    document.body.appendChild(a);
    a.click();
    a.remove();
    URL.revokeObjectURL(url);
  },
  apply: (id: string, body: { merge?: boolean; new_repo?: string }) => request<Record<string, any>>("POST", `/api/runs/${rid(id)}/apply`, body),
  start: (body: Record<string, unknown>) => request<{ run_id: string; notice?: string; warning?: string }>("POST", "/api/runs", body),
  steer: (id: string, message: string) => request("POST", `/api/runs/${rid(id)}/steer`, { message }),
  resume: (id: string, action: string, message: string, pause_id?: string) =>
    request<{ pause_id: string }>("POST", `/api/runs/${rid(id)}/resume`, { action, message, pause_id }),
  stop: (id: string) => request("POST", `/api/runs/${rid(id)}/stop`, {}),
  repos: () => request<{ path: string; name: string }[]>("GET", "/api/repos"),
  createRepo: (name: string) => request<{ path: string }>("POST", "/api/repos", { name }),
  memory: () => request<any[]>("GET", "/api/memory"),
  memoryAction: (id: number, action: "retire" | "confirm") => request("POST", `/api/memory/${id}/${action}`),
  calibration: () => request<any[]>("GET", "/api/calibration"),
  queue: () => request<any[]>("GET", "/api/forge/queue"),
  releases: () => request<any[]>("GET", "/api/releases"),
  incidents: () => request<any[]>("GET", "/api/incidents"),
  postmortem: (id: number) => request<Postmortem>("GET", `/api/postmortems/${id}`),
  runPostmortem: (runId: string) => request<{ postmortem_id: number }>("POST", `/api/runs/${rid(runId)}/postmortem`),
  lessons: () => request<Lesson[]>("GET", "/api/lessons"),
  lesson: (id: number) => request<Lesson>("GET", `/api/lessons/${id}`),
  acceptLesson: (id: number, merge = false) => request<Lesson>("POST", `/api/lessons/${id}/accept`, { merge }),
  rejectLesson: (id: number) => request<Lesson>("POST", `/api/lessons/${id}/reject`),
  editLesson: (id: number, text: string) => request<Lesson>("POST", `/api/lessons/${id}/edit`, { text }),
  overlays: () => request<Overlay[]>("GET", "/api/overlays"),
  addOverlay: (target: string, text: string) => request<Overlay>("POST", "/api/overlays", { target, text }),
  overlayAction: (id: number, action: "disable" | "enable") => request<Overlay>("POST", `/api/overlays/${id}/${action}`),
  credentialApps: () => request<{ apps: string[] }>("GET", "/api/credentials"),
  credentials: (app: string) => request<CredentialStatus>("GET", `/api/credentials/status?app=${encodeURIComponent(app)}`),
  setCredential: (ref: CredentialRef, value: string) => request<{ fingerprint: string }>("POST", "/api/credentials", { ...ref, value }),
  deleteCredential: (ref: CredentialRef) => request("POST", "/api/credentials/delete", ref),
  syncCredentials: (app: string) => request<{ changed: boolean; pr?: number }>("POST", "/api/credentials/sync", { app }),
  health: () => request<{ forge: string | null }>("GET", "/api/health"),
  blob: async (hash: string) => (await fetch(`/api/blobs/${hash}`)).text(),
};

export const ACTION_LABELS: Record<string, string> = {
  continue: "Continue: resume as is",
  approve: "Approve: apply the judges' suggestion",
  steer: "Steer: resume with your message",
  restart_node: "Restart node: discard this node's work and start fresh",
  abort_run: "Abort: stop the run",
};

export const LESSON_KINDS: Record<Lesson["kind"], { label: string; accept: string }> = {
  memory: { label: "Memory", accept: "" },
  project_note: { label: "Project note", accept: "Add to .factory/notes.md" },
  factory_change: { label: "Factory prompt", accept: "Activate as prompt overlay" },
  environment: { label: "Environment", accept: "Acknowledge" },
};

export const OVERLAY_TARGETS = ["base", "plan", "author_acceptance", "implement", "review"] as const;
