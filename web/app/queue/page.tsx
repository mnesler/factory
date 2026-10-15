"use client";
import { useQuery } from "@tanstack/react-query";
import type { ColumnDef } from "@tanstack/react-table";
import { DataTable } from "@/components/data-table";
import { Badge } from "@/components/ui/badge";
import { api } from "@/lib/api";

type Row = { repo: string; number: number; title: string; labels: string[]; url?: string; run_id?: string | null };

const columns: ColumnDef<Row>[] = [
  { accessorKey: "repo", header: "Repo" },
  { accessorKey: "number", header: "#", cell: ({ row }) => <a className="hover:underline" href={row.original.url}>#{row.original.number}</a> },
  { accessorKey: "title", header: "Title" },
  { id: "labels", header: "Labels", cell: ({ row }) => <div className="flex flex-wrap gap-1">{row.original.labels.map((l) => <Badge key={l} variant="outline">{l}</Badge>)}</div> },
  { accessorKey: "run_id", header: "Run" },
];

export default function QueuePage() {
  const { data = [], error } = useQuery({ queryKey: ["queue"], queryFn: api.queue, refetchInterval: 15000 });
  return (
    <div className="space-y-4">
      <h1 className="text-xl font-semibold">Queue</h1>
      <p className="text-sm text-muted-foreground">Issues labelled factory/ready, needs-spec and needs-human-review across onboarded repos.</p>
      {error ? <p className="text-sm text-muted-foreground">Forge mode is not configured.</p> : <DataTable columns={columns} data={data} />}
    </div>
  );
}
