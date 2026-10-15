"use client";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import type { ColumnDef } from "@tanstack/react-table";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { DataTable } from "@/components/data-table";
import { api, type Run } from "@/lib/api";
import { useEventStream } from "@/lib/sse";
import { StatusBadge } from "@/lib/status";
import { duration, runHref } from "@/lib/utils";

const columns: ColumnDef<Run>[] = [
  { accessorKey: "status", header: "Status", cell: ({ row }) => <StatusBadge status={row.original.status} /> },
  {
    accessorKey: "goal", header: "Goal or issue",
    cell: ({ row }) => {
      const issue = row.original.options?.issue;
      return (
        <Link href={runHref(row.original.id)} className="hover:underline" onClick={(e) => e.stopPropagation()}>
          {issue ? `#${issue.number} ` : ""}
          {row.original.goal.slice(0, 90)}
        </Link>
      );
    },
  },
  { accessorKey: "id", header: "Run", cell: ({ row }) => <span className="font-mono text-xs">{row.original.id}</span> },
  { accessorKey: "current_node", header: "Node" },
  { id: "duration", header: "Duration", cell: ({ row }) => duration(row.original.created_at, row.original.finished_at) },
  { id: "round", header: "Round", accessorFn: (r) => r.round, cell: ({ row }) => `${row.original.round}/${row.original.round_cap}` },
  {
    id: "tokens", header: "Tokens", accessorFn: (r) => (r.tokens?.input ?? 0) + (r.tokens?.output ?? 0),
    cell: ({ row }) => `${(row.original.tokens?.input ?? 0).toLocaleString()} / ${(row.original.tokens?.output ?? 0).toLocaleString()}`,
  },
];

export default function RunsPage() {
  const qc = useQueryClient();
  const router = useRouter();
  const { data = [] } = useQuery({ queryKey: ["runs"], queryFn: api.runs, refetchInterval: 15000 });
  useEventStream("/api/events?after=-1", (e) => {
    if (e.kind === "runs") qc.invalidateQueries({ queryKey: ["runs"] });
  });
  return (
    <div className="space-y-4">
      <h1 className="text-xl font-semibold">Runs</h1>
      <DataTable columns={columns} data={data} onRowClick={(r) => router.push(runHref(r.id))} empty="No runs yet. Start one from New run." testId="runs-table" />
    </div>
  );
}
