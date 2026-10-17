"use client";
import { useEffect, useRef, useState } from "react";
import type { RunEvent } from "./api";

// Every kind the daemon emits as an SSE `event:` (the run_events kind).
export const EVENT_KINDS = [
  "runs", "node_started", "node_outcome", "tool_call", "tool_round", "tool_node", "verify", "check_red", "lock", "seal",
  "handoffs", "handoff_delivered", "watchdog_events", "judge_verdicts", "verdict_outcome", "review_verdicts",
  "ci_results", "forge_runs", "pause_answered", "inbox_discarded", "reserved_keys_dropped", "restart_node",
  "plan_rejected", "memory", "postmortems", "message", "applied",
];

/**
 * Subscribes to an SSE endpoint. EventSource reconnects by itself with Last-Event-ID; events are kept by ID,
 * so a replay after reconnecting never produces duplicates, and `onEvent` sees each ID once, in order.
 */
export function useEventStream(path: string | null, onEvent?: (e: RunEvent) => void) {
  const [events, setEvents] = useState<RunEvent[]>([]);
  const [connected, setConnected] = useState(false);
  const seen = useRef(new Set<number>());
  const cb = useRef(onEvent);
  cb.current = onEvent;

  useEffect(() => {
    if (!path) return;
    seen.current = new Set();
    setEvents([]);
    const es = new EventSource(path);
    const handle = (msg: MessageEvent) => {
      if (!msg.data) return;
      const e = JSON.parse(msg.data) as RunEvent;
      if (seen.current.has(e.id)) return;
      seen.current.add(e.id);
      setEvents((prev) => (prev.length && prev[prev.length - 1].id > e.id ? [...prev, e].sort((a, b) => a.id - b.id) : [...prev, e]));
      cb.current?.(e);
    };
    for (const kind of EVENT_KINDS) es.addEventListener(kind, handle as EventListener);
    es.onopen = () => setConnected(true);
    es.onerror = () => setConnected(false);
    return () => es.close();
  }, [path]);

  return { events, connected };
}
