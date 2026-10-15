import type { GraphEdge, GraphNode } from "@/lib/api";

/** Layers by longest forward path from start, ignoring back edges (loops). */
export function layout(nodes: GraphNode[], edges: GraphEdge[]) {
  const start = nodes.find((n) => n.type === "start")?.id ?? nodes[0]?.id;
  const order: string[] = [];
  const seen = new Set<string>();
  const forward: GraphEdge[] = [];
  const visit = (id: string, stack: Set<string>) => {
    if (stack.has(id)) return;
    if (seen.has(id)) return;
    seen.add(id);
    stack.add(id);
    for (const e of edges.filter((e) => e.from === id)) {
      if (!stack.has(e.to)) forward.push(e);
      visit(e.to, stack);
    }
    stack.delete(id);
    order.unshift(id);
  };
  if (start) visit(start, new Set());
  const layer: Record<string, number> = {};
  for (const id of order) layer[id] = layer[id] ?? 0;
  for (const id of order) for (const e of forward.filter((f) => f.from === id)) layer[e.to] = Math.max(layer[e.to] ?? 0, layer[id] + 1);
  const exit = nodes.find((n) => n.type === "exit")?.id;
  if (exit) layer[exit] = Math.max(...Object.values(layer)) + (Object.keys(layer).length > 1 ? 0 : 0);
  const byLayer: Record<number, string[]> = {};
  for (const n of nodes) (byLayer[layer[n.id] ?? 0] ??= []).push(n.id);
  const positions: Record<string, { x: number; y: number }> = {};
  for (const [l, ids] of Object.entries(byLayer)) ids.forEach((id, i) => (positions[id] = { x: Number(l) * 210, y: i * 110 - ((ids.length - 1) * 110) / 2 }));
  const linearOrder = [...nodes].sort((a, b) => (layer[a.id] ?? 0) - (layer[b.id] ?? 0)).map((n) => n.id);
  return { positions, linearOrder, back: edges.filter((e) => !forward.includes(e)) };
}
