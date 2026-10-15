"use client";
import { Background, Controls, Handle, Position, ReactFlow, type Edge, type Node, type NodeProps } from "@xyflow/react";
import { useMemo } from "react";
import type { GraphEdge, GraphNode } from "@/lib/api";
import { semantic, statusStyle } from "@/lib/status";
import { cn } from "@/lib/utils";
import { BaseNode } from "../ui/base-node";
import { layout } from "./graph-layout";

type Data = { label: string; type: string; status: string; visits: number; selected: boolean };

function StatusNode({ data }: NodeProps<Node<Data>>) {
  const s = statusStyle(data.status);
  const Icon = s.Icon;
  return (
    <BaseNode className={cn("w-44", s.border)} selected={data.selected} data-node={data.label} data-status={semantic(data.status)}>
      <Handle type="target" position={Position.Left} />
      <div className="flex items-center gap-1.5">
        <Icon className={cn("size-4", s.text, semantic(data.status) === "running" && "animate-spin")} aria-hidden />
        <span className="truncate text-sm font-medium">{data.label}</span>
      </div>
      <div className="mt-0.5 flex justify-between text-[11px] text-muted-foreground">
        <span>{data.type}</span>
        <span>
          {data.status}
          {data.visits > 1 ? ` ×${data.visits}` : ""}
        </span>
      </div>
      <Handle type="source" position={Position.Right} />
    </BaseNode>
  );
}

const nodeTypes = { status: StatusNode };

/** Live DAG for graphs with branches (xyflow). */
export function Dag({
  nodes, edges, states, selected, onSelect,
}: {
  nodes: GraphNode[];
  edges: GraphEdge[];
  states: Record<string, { status: string; visits: number }>;
  selected: string | null;
  onSelect: (id: string) => void;
}) {
  const { positions } = useMemo(() => layout(nodes, edges), [nodes, edges]);
  const rfNodes: Node<Data>[] = nodes.map((n) => ({
    id: n.id, type: "status", position: positions[n.id] ?? { x: 0, y: 0 },
    data: { label: n.id, type: n.type, status: states[n.id]?.status ?? "pending", visits: states[n.id]?.visits ?? 0, selected: n.id === selected },
  }));
  const rfEdges: Edge[] = edges.map((e, i) => ({
    id: `${e.from}-${e.to}-${i}`, source: e.from, target: e.to, label: e.condition ?? e.label ?? undefined,
    animated: semantic(states[e.from]?.status) === "running", style: { strokeWidth: 1.5 },
  }));
  return (
    <div className="h-[420px] rounded-md border" data-testid="dag">
      <ReactFlow nodes={rfNodes} edges={rfEdges} nodeTypes={nodeTypes} fitView onNodeClick={(_, n) => onSelect(n.id)} proOptions={{ hideAttribution: true }}>
        <Background />
        <Controls showInteractive={false} />
      </ReactFlow>
    </div>
  );
}
