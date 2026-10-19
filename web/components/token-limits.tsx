import type { ModelLimits } from "@/lib/api";
import { tokens } from "@/lib/utils";

/** Strip an OpenRouter date pin, as the limits are keyed: "z-ai/glm-5.2-20260616" → "z-ai/glm-5.2". */
export const baseSlug = (slug: string) => slug.replace(/-\d{8}$/, "");

/** "1.05M context · 131K–236K output" for a model, over the hosts not blocked. */
export function LimitsLine({ limits }: { limits?: ModelLimits }) {
  if (!limits) return <span className="text-muted-foreground">limits unknown</span>;
  const { context, max_output_min: lo, max_output: hi } = limits;
  const out = lo != null && hi != null && lo !== hi ? `${tokens(lo)}–${tokens(hi)}` : tokens(hi);
  const title = limits.hosts.map((h) => `${h.provider}: ${tokens(h.context)} context, ${tokens(h.max_output)} output${h.blocked_by ? " (blocked)" : h.pinned ? " (pinned)" : ""}`).join("\n");
  return <span className="text-muted-foreground" title={title} data-testid="token-limits">{tokens(context)} context · {out} output</span>;
}
