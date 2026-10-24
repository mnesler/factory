"use client";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import type { ColumnDef } from "@tanstack/react-table";
import { ArrowRight, CirclePause, PackageCheck } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { DataTable } from "@/components/data-table";
import { PHASES, phaseOf } from "@/components/run/pipeline";
import { api, type Run } from "@/lib/api";
import { useEventStream } from "@/lib/sse";
import { StatusBadge } from "@/lib/status";
import { dateTime, duration, runHref, usd } from "@/lib/utils";

function title(r: Run) {
  const issue = r.options?.issue;
  return `${issue ? `#${issue.number} ` : ""}${r.goal.slice(0, 90)}`;
}

/** Where the run is in Plan → Tests → Build → Review → Deliver. */
function stage(r: Run) {
  if (r.status === "succeeded") return r.mode === "standalone" && !r.applied ? "Deliver · ready to apply" : "Delivered";
  if (r.status === "queued") return "Queued";
  if (!r.current_node) return "";
  const p = PHASES.find((x) => x.id === phaseOf({ id: r.current_node!, type: "", goal_gate: false }));
  return `${p?.label} · ${r.current_node}`;
}

const columns: ColumnDef<Run>[] = [
  { accessorKey: "status", header: "Status", cell: ({ row }) => <StatusBadge status={row.original.pause?.kind === "human" ? "paused" : row.original.waiting_for_worker ? "queued" : row.original.status} /> },
  {
    accessorKey: "goal", header: "Goal or issue",
    cell: ({ row }) => (
      <Link href={runHref(row.original.id)} className="hover:underline" onClick={(e) => e.stopPropagation()}>
        {title(row.original)}
      </Link>
    ),
  },
  { id: "stage", header: "Stage", accessorFn: stage },
  {
    accessorKey: "created_at", header: "Started",
    cell: ({ row }) => <time dateTime={row.original.created_at} title={new Date(row.original.created_at).toLocaleString()} className="whitespace-nowrap">{dateTime(row.original.created_at)}</time>,
  },
  { accessorKey: "id", header: "Run", cell: ({ row }) => <span className="font-mono text-xs">{row.original.id}</span> },
  { id: "duration", header: "Duration", cell: ({ row }) => duration(row.original.created_at, row.original.finished_at) },
  { id: "round", header: "Round", accessorFn: (r) => r.round, cell: ({ row }) => `${row.original.round}/${row.original.round_cap}` },
  {
    id: "tokens", header: "Tokens", accessorFn: (r) => (r.tokens?.input ?? 0) + (r.tokens?.output ?? 0),
    cell: ({ row }) => `${(row.original.tokens?.input ?? 0).toLocaleString()} / ${(row.original.tokens?.output ?? 0).toLocaleString()}`,
  },
  {
    id: "cost", header: "Cost", accessorFn: (r) => r.cost ?? 0,
    cell: ({ row }) => <span title={row.original.story_cost != null ? `All attempts at this issue: ${usd(row.original.story_cost)}` : undefined}>{usd(row.original.cost ?? 0)}</span>,
  },
];

/** Runs waiting on the user: a pause to answer, or a finished standalone change to deliver. */
function NeedsYou({ runs }: { runs: Run[] }) {
  const waiting = runs.filter((r) => r.pause?.kind === "human" || (r.status === "succeeded" && r.mode === "standalone" && !r.applied));
  if (!waiting.length) return null;
  return (
    <section className="space-y-2" data-testid="needs-you" aria-label="Needs you">
      <h2 className="text-sm font-semibold">Needs you ({waiting.length})</h2>
      <ul className="grid gap-2 md:grid-cols-2 xl:grid-cols-3">
        {waiting.map((r) => {
          const paused = r.pause?.kind === "human";
          return (
            <li key={r.id}>
              <Link href={runHref(r.id)} className="flex items-start gap-3 rounded-lg border border-status-paused bg-status-paused/10 p-3 hover:bg-status-paused/20">
                {paused ? <CirclePause className="mt-0.5 size-4 shrink-0 text-status-paused" aria-hidden /> : <PackageCheck className="mt-0.5 size-4 shrink-0 text-status-passed" aria-hidden />}
                <span className="min-w-0 flex-1">
                  <span className="block truncate text-sm font-medium">{title(r)}</span>
                  <span className="block text-xs text-muted-foreground">
                    {paused ? `Decision needed at ${r.pause?.node_id ?? r.current_node}: ${r.pause?.signal ?? ""}` : "Tests pass: review the changes and apply them"}
                  </span>
                </span>
                <ArrowRight className="mt-0.5 size-4 shrink-0 text-muted-foreground" aria-hidden />
              </Link>
            </li>
          );
        })}
      </ul>
    </section>
  );
}

export default function RunsPage() {
  const qc = useQueryClient();
  const router = useRouter();
  const { data = [] } = useQuery({ queryKey: ["runs"], queryFn: api.runs, refetchInterval: 15000 });
  useEventStream("/api/events?after=-1", (e) => {
    if (e.kind === "runs" || e.kind === "applied") qc.invalidateQueries({ queryKey: ["runs"] });
  });
  return (
    <div className="space-y-4">
      <div className="flex items-center justify-between">
        <h1 className="text-xl font-semibold">Runs</h1>
        <Link href="/new/" className="text-sm text-muted-foreground hover:underline">Start a run →</Link>
      </div>
      <NeedsYou runs={data} />
      <DataTable columns={columns} data={data} onRowClick={(r) => router.push(runHref(r.id))} empty="No runs yet. Start one from New run." testId="runs-table" />
    </div>
  );
}
