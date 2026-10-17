import { CheckCircle2, CircleDashed, CirclePause, Loader2, ShieldAlert, XCircle, MinusCircle } from "lucide-react";
import { cn } from "./utils";

export type Semantic = "running" | "passed" | "failed" | "paused" | "escalated" | "pending" | "skipped";

export function semantic(status?: string | null): Semantic {
  switch ((status ?? "").toLowerCase()) {
    case "running":
    case "queued":
    case "awaiting_merge":
      return "running";
    case "succeeded":
    case "success":
    case "partial_success":
      return "passed";
    case "failed":
    case "fail":
    case "retry":
    case "needs_migration":
      return "failed";
    case "paused":
      return "paused";
    case "escalated":
      return "escalated";
    case "skipped":
    case "stopped":
      return "skipped";
    default:
      return "pending";
  }
}

const STYLE: Record<Semantic, { text: string; border: string; bg: string; Icon: typeof CheckCircle2; spin?: boolean }> = {
  running: { text: "text-status-running", border: "border-status-running", bg: "bg-status-running/10", Icon: Loader2, spin: true },
  passed: { text: "text-status-passed", border: "border-status-passed", bg: "bg-status-passed/10", Icon: CheckCircle2 },
  failed: { text: "text-status-failed", border: "border-status-failed", bg: "bg-status-failed/10", Icon: XCircle },
  paused: { text: "text-status-paused", border: "border-status-paused", bg: "bg-status-paused/10", Icon: CirclePause },
  escalated: { text: "text-status-escalated", border: "border-status-escalated", bg: "bg-status-escalated/10", Icon: ShieldAlert },
  pending: { text: "text-status-pending", border: "border-status-pending", bg: "bg-transparent", Icon: CircleDashed },
  skipped: { text: "text-muted-foreground", border: "border-muted-foreground", bg: "bg-muted", Icon: MinusCircle },
};

export function statusStyle(status?: string | null) {
  return STYLE[semantic(status)];
}

/** Status is shown by color, icon and text together, never color alone. */
export function StatusBadge({ status, className }: { status?: string | null; className?: string }) {
  const s = statusStyle(status);
  const Icon = s.Icon;
  return (
    <span
      data-status={semantic(status)}
      className={cn("inline-flex items-center gap-1 rounded-md border px-2 py-0.5 text-xs font-medium", s.text, s.border, s.bg, className)}
    >
      <Icon className={cn("size-3", s.spin && semantic(status) === "running" && status !== "queued" && "animate-spin")} aria-hidden />
      {(status ?? "pending").replace(/_/g, " ")}
    </span>
  );
}
