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
};

export type GraphNode = { id: string; type: string; role?: string | null; goal_gate: boolean };
export type GraphEdge = { from: string; to: string; condition?: string | null; label?: string; weight?: number };
export type NodeState = { id: string; status: string; visits: number; type?: string; notes?: string };
export type ForgeRun = { repo: string; issue_number: number; pr_number?: number | null; branch: string; sealed_sha?: string | null };

export type RunDetail = {
  run: Run;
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
