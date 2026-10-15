"use client";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import type { ColumnDef } from "@tanstack/react-table";
import Link from "next/link";
import { DataTable } from "@/components/data-table";
import { Button } from "@/components/ui/button";
import { api } from "@/lib/api";
import { StatusBadge } from "@/lib/status";
import { runHref } from "@/lib/utils";

export default function MemoryPage() {
  const qc = useQueryClient();
  const { data = [] } = useQuery({ queryKey: ["memory"], queryFn: api.memory });
  const act = async (id: number, action: "retire" | "confirm") => {
    await api.memoryAction(id, action);
    qc.invalidateQueries({ queryKey: ["memory"] });
  };
  const columns: ColumnDef<any>[] = [
    { accessorKey: "id", header: "#" },
    { accessorKey: "status", header: "Status", cell: ({ row }) => <StatusBadge status={row.original.status === "confirmed" ? "success" : row.original.status === "retired" ? "skipped" : "pending"} className="capitalize" /> },
    { id: "statusText", accessorKey: "status", header: "State" },
    { accessorKey: "scope", header: "Scope" },
    { accessorKey: "signature", header: "Signature", cell: ({ row }) => <span className="font-mono text-xs">{row.original.signature}</span> },
    { id: "resolution", header: "Resolution", cell: ({ row }) => `${row.original.resolution?.action}: ${row.original.resolution?.steering_message ?? ""}`.slice(0, 80) },
    { id: "counts", header: "+ / −", cell: ({ row }) => `${row.original.successes} / ${row.original.failures}` },
    { accessorKey: "source_run_id", header: "Source run", cell: ({ row }) => row.original.source_run_id && <Link className="hover:underline" href={runHref(row.original.source_run_id)}>{row.original.source_run_id}</Link> },
    {
      id: "actions", header: "",
      cell: ({ row }) => (
        <div className="flex gap-1">
          {row.original.status !== "confirmed" && <Button size="sm" variant="outline" onClick={() => act(row.original.id, "confirm")}>Confirm</Button>}
          {row.original.status !== "retired" && <Button size="sm" variant="ghost" onClick={() => act(row.original.id, "retire")}>Retire</Button>}
        </div>
      ),
    },
  ];
  return (
    <div className="space-y-4">
      <h1 className="text-xl font-semibold">Memory</h1>
      <DataTable columns={columns} data={data} empty="No memory records yet." />
    </div>
  );
}
