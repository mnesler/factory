"use client";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { ExternalLink, Loader2, OctagonX, Send } from "lucide-react";
import { useSearchParams } from "next/navigation";
import { Suspense, useMemo, useState } from "react";
import { RunModels } from "@/components/model-picker";
import { Changes } from "@/components/run/changes";
import { Dag } from "@/components/run/dag";
import { layout } from "@/components/run/graph-layout";
import { PauseCard } from "@/components/run/pause-card";
import { PostmortemCard } from "@/components/run/postmortem-card";
import { NextStep } from "@/components/run/next-step";
import { PHASES, Pipeline, phaseOf } from "@/components/run/pipeline";
import { Timeline } from "@/components/run/timeline";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Textarea } from "@/components/ui/inputs";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { api, type Postmortem, type Run, type RunEvent } from "@/lib/api";
import { useEventStream } from "@/lib/sse";
import { StatusBadge } from "@/lib/status";
import { duration, shortSha, usd } from "@/lib/utils";

function nodeStates(events: RunEvent[]) {
  const states: Record<string, { status: string; visits: number }> = {};
  for (const e of events) {
    if (!e.node_id) continue;
    if (e.kind === "node_started") states[e.node_id] = { status: "running", visits: e.payload.visit ?? (states[e.node_id]?.visits ?? 0) + 1 };
    if (e.kind === "node_outcome") states[e.node_id] = { status: String(e.payload.outcome.status).toLowerCase(), visits: states[e.node_id]?.visits ?? 1 };
  }
  return states;
}

function RunView({ id }: { id: string }) {
  const qc = useQueryClient();
  const { data, error } = useQuery({ queryKey: ["run", id], queryFn: () => api.run(id), refetchInterval: 30000 });
  const [live, setLive] = useState<Partial<Run>>({});
  const { events, connected } = useEventStream(`/api/runs/${encodeURIComponent(id)}/events`, (e) => {
    if (e.kind === "runs") {
      setLive((prev) => ({ ...prev, ...(e.payload as Partial<Run>) }));
      if (["succeeded", "failed", "stopped"].includes(String(e.payload.status))) qc.invalidateQueries({ queryKey: ["run", id] });
    }
    if (e.kind === "forge_runs") qc.invalidateQueries({ queryKey: ["run", id] });
  });
  const run: Run | undefined = data ? { ...data.run, ...live } : undefined;
  const baseStates = useMemo(() => nodeStates(events), [events]);
  const states = useMemo(() => {
    const out = { ...baseStates };
    const node = run?.current_node;
    if (run?.pause?.kind === "human" && run.pause.node_id) out[run.pause.node_id] = { status: "paused", visits: out[run.pause.node_id]?.visits ?? 1 };
    if (run?.status === "succeeded") {
      const exit = data?.graph?.nodes.find((n) => n.type === "exit");
      if (exit) out[exit.id] = { status: "success", visits: 1 };
    }
    if (node && ["failed", "stopped"].includes(run?.status ?? "") && out[node]?.status === "running") out[node] = { ...out[node], status: run!.status };
    // A finished run will not visit the nodes it never reached (RepairTests, a skipped ApprovePlan). Left pending, they
    // keep a phase whose other nodes all passed showing as "running".
    if (["succeeded", "failed", "stopped"].includes(run?.status ?? "")) {
      for (const n of data?.graph?.nodes ?? []) if (!out[n.id]) out[n.id] = { status: "skipped", visits: 0 };
    }
    return out;
  }, [baseStates, run?.pause, run?.status, run?.current_node, data?.graph]);
  const [selected, setSelected] = useState<string | null>(null);
  const [tab, setTab] = useState("changes");
  const [steer, setSteer] = useState("");
  const [stopping, setStopping] = useState(false);
  const [stopError, setStopError] = useState("");
  const stop = async () => {
    setStopping(true);
    setStopError("");
    try {
      await api.stop(id);
    } catch (e) {
      setStopping(false);
      setStopError(e instanceof Error ? e.message : "Stop failed");
    }
  };
  const gitVersion = useMemo(() => events.filter((e) => ["tool_call", "node_outcome", "lock", "applied"].includes(e.kind)).length, [events]);
  const git = useQuery({ queryKey: ["git", id, gitVersion], queryFn: () => api.git(id), enabled: !!data, placeholderData: (p) => p });
  const applied = useMemo(() => [...events].reverse().find((e) => e.kind === "applied")?.payload ?? null, [events]);
  const details = useQuery({ queryKey: ["details", id, events.length], queryFn: () => api.details(id), enabled: !!data });
  if (error) return <p className="text-status-failed">{String((error as Error).message)}</p>;
  if (!data || !run) return <p className="text-muted-foreground">Loading…</p>;
  const graph = data.graph;
  const branched = graph?.nodes.some((n) => n.type === "parallel");
  const order = graph ? layout(graph.nodes, graph.edges).linearOrder : [];
  const current = selected ?? run.current_node ?? order[0] ?? null;
  const nodeEvents = events.filter((e) => e.node_id === current);
  const pause = run.pause && run.pause.kind === "human" ? run.pause : null;
  const win = pause ? details.data?.watchdog?.find((w: any) => w.id === (pause as any).watchdog_event_id)?.raw_window : undefined;
  const issue = run.options?.issue;
  const forge = data.forge;
  const done = ["succeeded", "failed", "stopped"].includes(run.status);
  const postmortems = (details.data?.postmortems ?? []) as Postmortem[];
  const phase = PHASES.find((p) => p.id === phaseOf(graph?.nodes.find((n) => n.id === run.current_node)));
  const openNode = (node: string) => { setSelected(node); setTab("activity"); };
  const showChanges = () => { setTab("changes"); document.getElementById("run-tabs")?.scrollIntoView({ behavior: "smooth" }); };
  const deliverExtra = run.mode === "standalone" && !branched
    ? { label: "Apply", status: applied ? "succeeded" : run.status === "succeeded" ? "paused" : "pending", onClick: showChanges }
    : undefined;
  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0 space-y-1">
          <div className="flex items-center gap-2">
            <StatusBadge status={run.status} />
            <span className="font-mono text-xs text-muted-foreground" data-testid="run-id">{run.id}</span>
            <span className={connected ? "text-xs text-status-passed" : "text-xs text-muted-foreground"} data-testid="live">
              {connected ? "● live" : "○ reconnecting"}
            </span>
          </div>
          <h1 className="text-lg font-semibold">{issue ? `#${issue.number} ${issue.title}` : run.goal}</h1>
          <p className="text-sm text-muted-foreground">
            graph {run.graph_name} · round {run.round}/{run.round_cap} · {duration(run.created_at, run.finished_at)} · tokens{" "}
            {(run.tokens?.input ?? 0).toLocaleString()} in / {(run.tokens?.output ?? 0).toLocaleString()} out · cost {usd(run.cost ?? 0)}
            {run.story_cost != null && ` (all attempts at the issue: ${usd(run.story_cost)})`}
            {run.head_sha && ` · head ${shortSha(run.head_sha)}`}
            {forge?.sealed_sha && ` · sealed ${shortSha(forge.sealed_sha)}`}
          </p>
          {data.models && <RunModels models={data.models} />}
          {forge && (
            <p className="flex gap-3 text-sm">
              <a className="inline-flex items-center gap-1 hover:underline" href={`/api/forge/link?repo=${forge.repo}&issue=${forge.issue_number}`}>
                {forge.repo}#{forge.issue_number} <ExternalLink className="size-3" />
              </a>
              {forge.pr_number && (
                <a className="inline-flex items-center gap-1 hover:underline" href={`/api/forge/link?repo=${forge.repo}&pr=${forge.pr_number}`}>
                  PR #{forge.pr_number} <ExternalLink className="size-3" />
                </a>
              )}
            </p>
          )}
          {run.error && <p className="text-sm text-status-failed">{run.error}</p>}
        </div>
        {!done && (
          <div className="flex w-full max-w-md items-start gap-2">
            <Textarea placeholder="Steer the current node…" value={steer} onChange={(e) => setSteer(e.target.value)} className="min-h-9" />
            <Button variant="outline" disabled={!steer} onClick={async () => { await api.steer(id, steer); setSteer(""); }} title="Steer">
              <Send />
            </Button>
            <Button variant="destructive" disabled={stopping} onClick={stop} title="Stop (abort_run): takes effect when the current model call or command returns">
              {stopping ? <Loader2 className="animate-spin" /> : <OctagonX />} {stopping ? "Stopping…" : "Stop"}
            </Button>
            {stopError && <p className="text-sm text-status-failed">{stopError}</p>}
          </div>
        )}
        {done && run.status === "stopped" && <p className="text-sm text-muted-foreground">Stopped.</p>}
      </div>

      {graph && (
        <Card>
          <CardContent className="pt-4">
            {branched ? (
              <Dag nodes={graph.nodes} edges={graph.edges} states={states} selected={current} onSelect={openNode} />
            ) : (
              <Pipeline nodes={graph.nodes} order={order} states={states} selected={current} onSelect={openNode} deliverExtra={deliverExtra} />
            )}
          </CardContent>
        </Card>
      )}

      <NextStep run={run} forge={forge} applied={applied} phase={phase} onShowChanges={showChanges} />

      {pause && <PauseCard key={pause.pause_id} runId={id} pause={pause} window={win} />}

      {done && (run.status !== "succeeded" || postmortems.some((p) => p.status !== "skipped")) && (
        <PostmortemCard runId={id} postmortems={postmortems} />
      )}

      <Tabs value={tab} onValueChange={setTab} id="run-tabs" className="scroll-mt-16">
        <TabsList className="h-auto flex-wrap">
          <TabsTrigger value="changes" data-testid="tab-changes">Changes</TabsTrigger>
          <TabsTrigger value="activity">Activity{current ? `: ${current}` : ""}</TabsTrigger>
          <TabsTrigger value="reviews">Reviews</TabsTrigger>
          <TabsTrigger value="ci">CI</TabsTrigger>
          <TabsTrigger value="supervision">Supervision</TabsTrigger>
          <TabsTrigger value="events">All events</TabsTrigger>
        </TabsList>
        <TabsContent value="changes">
          <Changes runId={id} git={git.data} error={git.error} forge={forge} />
        </TabsContent>
        <TabsContent value="activity">
          <Timeline runId={id} git={git.data} events={nodeEvents} />
        </TabsContent>
        <TabsContent value="reviews">
          <Timeline runId={id} git={git.data} events={events.filter((e) => e.kind === "review_verdicts")} />
        </TabsContent>
        <TabsContent value="ci">
          <Timeline runId={id} git={git.data} events={events.filter((e) => e.kind === "ci_results")} />
        </TabsContent>
        <TabsContent value="supervision">
          <Timeline runId={id} git={git.data} events={events.filter((e) => ["watchdog_events", "judge_verdicts", "handoffs"].includes(e.kind))} />
        </TabsContent>
        <TabsContent value="events">
          <Card>
            <CardHeader>
              <CardTitle className="text-sm">{events.length} events</CardTitle>
            </CardHeader>
            <CardContent className="max-h-96 overflow-auto font-mono text-xs">
              {events.map((e) => (
                <div key={e.id}>
                  {e.id} {e.kind} {e.node_id ?? ""}
                </div>
              ))}
            </CardContent>
          </Card>
        </TabsContent>
      </Tabs>
      <div hidden data-testid="event-ids">{events.map((e) => e.id).join(",")}</div>
    </div>
  );
}

function RunPage() {
  const id = useSearchParams().get("id");
  if (!id) return <p className="text-muted-foreground">No run selected.</p>;
  return <RunView key={id} id={id} />;
}

export default function Page() {
  return (
    <Suspense fallback={<p className="text-muted-foreground">Loading…</p>}>
      <RunPage />
    </Suspense>
  );
}
