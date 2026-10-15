"use client";
import { ChevronRight } from "lucide-react";
import type { GraphNode } from "@/lib/api";
import { statusStyle, semantic } from "@/lib/status";
import { cn } from "@/lib/utils";

/** Staged pipeline view for linear graphs. */
export function Pipeline({
  nodes, order, states, selected, onSelect,
}: {
  nodes: GraphNode[];
  order: string[];
  states: Record<string, { status: string; visits: number }>;
  selected: string | null;
  onSelect: (id: string) => void;
}) {
  const byId = Object.fromEntries(nodes.map((n) => [n.id, n]));
  return (
    <ol className="flex flex-wrap items-center gap-1" data-testid="pipeline">
      {order.map((id, i) => {
        const st = states[id]?.status ?? "pending";
        const s = statusStyle(st);
        const Icon = s.Icon;
        return (
          <li key={id} className="flex items-center gap-1">
            <button
              onClick={() => onSelect(id)}
              data-node={id}
              data-status={semantic(st)}
              className={cn("flex items-center gap-1.5 rounded-md border px-2.5 py-1.5 text-sm", s.border, s.bg, selected === id && "ring-2 ring-ring")}
            >
              <Icon className={cn("size-4", s.text, s.spin && semantic(st) === "running" && "animate-spin")} aria-hidden />
              <span className="font-medium">{id}</span>
              <span className="sr-only">{st}</span>
              {byId[id]?.goal_gate && <span className="text-[10px] uppercase text-muted-foreground">gate</span>}
              {(states[id]?.visits ?? 0) > 1 && <span className="text-xs text-muted-foreground">×{states[id].visits}</span>}
            </button>
            {i < order.length - 1 && <ChevronRight className="size-4 text-muted-foreground" aria-hidden />}
          </li>
        );
      })}
    </ol>
  );
}
