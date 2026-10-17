"use client";
import { useQuery } from "@tanstack/react-query";
import type { ColumnDef } from "@tanstack/react-table";
import { DataTable } from "@/components/data-table";
import { api } from "@/lib/api";

const fmt = (v: number | null) => (v == null ? "—" : v.toFixed(2));
const columns: ColumnDef<any>[] = [
  { accessorKey: "tier", header: "Tier" },
  { accessorKey: "action", header: "Action" },
  { accessorKey: "count", header: "Verdicts" },
  { accessorKey: "labelled", header: "Labelled at threshold" },
  { accessorKey: "precision", header: "Precision", cell: ({ row }) => fmt(row.original.precision) },
  { accessorKey: "threshold", header: "Threshold", cell: ({ row }) => fmt(row.original.threshold) },
  { accessorKey: "suggested_threshold", header: "Threshold for target", cell: ({ row }) => fmt(row.original.suggested_threshold) },
];

export default function CalibrationPage() {
  const { data = [] } = useQuery({ queryKey: ["calibration"], queryFn: api.calibration });
  return (
    <div className="space-y-4">
      <h1 className="text-xl font-semibold">Calibration</h1>
      <p className="text-sm text-muted-foreground">Thresholds change only by editing config; Factory never adjusts them itself.</p>
      <DataTable columns={columns} data={data} empty="No labelled verdicts yet." />
    </div>
  );
}
