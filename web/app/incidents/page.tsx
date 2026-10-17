"use client";
import { useQuery } from "@tanstack/react-query";
import type { ColumnDef } from "@tanstack/react-table";
import Link from "next/link";
import { DataTable } from "@/components/data-table";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { api } from "@/lib/api";
import { StatusBadge } from "@/lib/status";
import { runHref, shortSha } from "@/lib/utils";

const columns: ColumnDef<any>[] = [
  { accessorKey: "status", header: "Status", cell: ({ row }) => <StatusBadge status={row.original.status === "open" ? "failed" : "success"} /> },
  { accessorKey: "severity", header: "Severity" },
  { accessorKey: "repo", header: "Repo" },
  { accessorKey: "issue_number", header: "Issue", cell: ({ row }) => row.original.issue_number && `#${row.original.issue_number}` },
  { accessorKey: "occurrences", header: "Occurrences" },
  { id: "suspected", header: "Suspected change", cell: ({ row }) => row.original.suspected?.sha ? `${shortSha(row.original.suspected.sha)} PR #${row.original.suspected.pr ?? "?"}` : "—" },
  { accessorKey: "source_run_id", header: "Source run", cell: ({ row }) => row.original.source_run_id && <Link className="hover:underline" href={runHref(row.original.source_run_id)}>{row.original.source_run_id}</Link> },
  { accessorKey: "fix_run_id", header: "Fix run", cell: ({ row }) => row.original.fix_run_id && <Link className="hover:underline" href={runHref(row.original.fix_run_id)}>{row.original.fix_run_id}</Link> },
];

export default function IncidentsPage() {
  const { data = [] } = useQuery({ queryKey: ["incidents"], queryFn: api.incidents, refetchInterval: 30000 });
  const escaped: Record<string, number> = {};
  for (const i of data) if (i.source_run_id) escaped[i.repo ?? "?"] = (escaped[i.repo ?? "?"] ?? 0) + 1;
  return (
    <div className="space-y-4">
      <h1 className="text-xl font-semibold">Incidents</h1>
      <DataTable columns={columns} data={data} empty="No incidents." />
      <Card>
        <CardHeader><CardTitle className="text-base">Escaped defects per repo</CardTitle></CardHeader>
        <CardContent className="text-sm">
          {Object.keys(escaped).length ? Object.entries(escaped).map(([r, n]) => <div key={r}>{r}: {n}</div>) : <span className="text-muted-foreground">None.</span>}
        </CardContent>
      </Card>
    </div>
  );
}
