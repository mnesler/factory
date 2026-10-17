"use client";
import { ChevronRight } from "lucide-react";
import type { GraphNode } from "@/lib/api";
import { statusStyle, semantic } from "@/lib/status";
import { cn } from "@/lib/utils";

export type NodeStates = Record<string, { status: string; visits: number }>;

/** The stages a run moves through, in order. Each graph node belongs to one. */
export const PHASES = [
  { id: "plan", label: "Plan", blurb: "Read the repo and decide what to build" },
  { id: "tests", label: "Tests", blurb: "Write acceptance tests and lock them" },
  { id: "build", label: "Build", blurb: "Implement until the locked tests pass" },
  { id: "review", label: "Review", blurb: "An independent model reviews the change" },
  { id: "deliver", label: "Deliver", blurb: "Hand the change back to you" },
] as const;
export type PhaseId = (typeof PHASES)[number]["id"];

const BY_NODE: Record<string, PhaseId> = {
  Start: "plan", Plan: "plan", ApprovePlan: "plan",
  AuthorAcceptance: "tests", CheckRed: "tests",
  Implement: "build", Verify: "build",
  Review: "review", Seal: "review",
  PublishPR: "deliver", AwaitCI: "deliver", Merge: "deliver", Exit: "deliver",
};

export function phaseOf(node?: GraphNode | null): PhaseId {
  if (!node) return "build";
  return BY_NODE[node.id] ?? (node.type === "exit" ? "deliver" : node.type === "start" ? "plan" : "build");
}

/** A phase's status: running or paused wins, then any failure, then passed once every node has passed. */
export function phaseStatus(ids: string[], states: NodeStates, extra?: string): string {
  const all = [...ids.map((id) => states[id]?.status ?? "pending"), ...(extra ? [extra] : [])];
  const sem = all.map(semantic);
  if (sem.includes("paused")) return "paused";
  if (sem.includes("running")) return "running";
  if (sem.includes("failed")) return "failed";
  if (all.length && sem.every((s) => s === "passed" || s === "skipped")) return "succeeded";
  if (sem.some((s) => s === "passed")) return "running";
  return "pending";
}

function NodeChip({ id, node, state, selected, onSelect }: {
  id: string; node?: GraphNode; state?: { status: string; visits: number }; selected: boolean; onSelect: (id: string) => void;
}) {
  const st = state?.status ?? "pending";
  const s = statusStyle(st);
  const Icon = s.Icon;
  return (
    <button
      onClick={() => onSelect(id)}
      data-node={id}
      data-status={semantic(st)}
      className={cn("flex items-center gap-1.5 rounded-md border px-2 py-1 text-xs", s.border, s.bg, selected && "ring-2 ring-ring")}
    >
      <Icon className={cn("size-3.5", s.text, s.spin && semantic(st) === "running" && "animate-spin")} aria-hidden />
      <span className="font-medium">{id}</span>
      <span className="sr-only">{st}</span>
      {node?.goal_gate && <span className="text-[10px] uppercase text-muted-foreground">gate</span>}
      {(state?.visits ?? 0) > 1 && <span className="text-muted-foreground">×{state!.visits}</span>}
    </button>
  );
}

/** A step outside the graph, drawn dashed so it reads as "yours to do". */
function StepChip({ label, status, onClick }: { label: string; status: string; onClick?: () => void }) {
  const s = statusStyle(status);
  const Icon = s.Icon;
  return (
    <button
      onClick={onClick}
      data-node={label}
      data-status={semantic(status)}
      className={cn("flex items-center gap-1.5 rounded-md border border-dashed px-2 py-1 text-xs", s.border, s.bg)}
    >
      <Icon className={cn("size-3.5", s.text)} aria-hidden />
      <span className="font-medium">{label}</span>
      <span className="sr-only">{status}</span>
    </button>
  );
}

/**
 * Staged workflow view for linear graphs: the run's nodes grouped into Plan → Tests → Build → Review → Deliver,
 * each stage with its overall status. Nodes stay clickable to open their timeline. `deliverExtra` is the status of
 * a step outside the graph (standalone apply), shown as a pseudo-node in Deliver.
 */
export function Pipeline({
  nodes, order, states, selected, onSelect, deliverExtra,
}: {
  nodes: GraphNode[];
  order: string[];
  states: NodeStates;
  selected: string | null;
  onSelect: (id: string) => void;
  deliverExtra?: { label: string; status: string; onClick?: () => void };
}) {
  const byId = Object.fromEntries(nodes.map((n) => [n.id, n]));
  const groups = PHASES.map((p) => ({ ...p, ids: order.filter((id) => phaseOf(byId[id]) === p.id) }))
    .filter((g) => g.ids.length || (g.id === "deliver" && deliverExtra));
  return (
    <ol className="grid gap-2 sm:grid-cols-2 lg:flex lg:items-stretch" data-testid="pipeline">
      {groups.map((g, i) => {
        const status = phaseStatus(g.ids, states, g.id === "deliver" ? deliverExtra?.status : undefined);
        const s = statusStyle(status);
        const Icon = s.Icon;
        return (
          <li key={g.id} className="flex items-stretch gap-2 lg:flex-1" data-phase={g.id} data-status={semantic(status)}>
            <div className={cn("flex min-w-0 flex-1 flex-col gap-2 rounded-lg border p-2.5", semantic(status) !== "pending" && s.border)}>
              <div className="flex items-center gap-2">
                <span className={cn("flex size-5 shrink-0 items-center justify-center rounded-full border text-[11px] font-semibold", s.border, s.text)}>
                  {i + 1}
                </span>
                <span className="text-sm font-semibold">{g.label}</span>
                <Icon className={cn("ml-auto size-4", s.text, s.spin && semantic(status) === "running" && "animate-spin")} aria-hidden />
                <span className="sr-only">{status}</span>
              </div>
              <p className="text-xs text-muted-foreground">{g.blurb}</p>
              <div className="mt-auto flex flex-wrap gap-1">
                {g.ids.map((id) => (
                  <NodeChip key={id} id={id} node={byId[id]} state={states[id]} selected={selected === id} onSelect={onSelect} />
                ))}
                {g.id === "deliver" && deliverExtra && <StepChip {...deliverExtra} />}
              </div>
            </div>
            {i < groups.length - 1 && <ChevronRight className="hidden size-4 self-center text-muted-foreground lg:block" aria-hidden />}
          </li>
        );
      })}
    </ol>
  );
}
