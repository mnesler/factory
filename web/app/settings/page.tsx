"use client";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Check, Cpu } from "lucide-react";
import { useState } from "react";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { LimitsLine, baseSlug } from "@/components/token-limits";
import { api, type ModelLimits, type ModelSuite } from "@/lib/api";
import { cn } from "@/lib/utils";

const ROLES: [string, string][] = [
  ["codergen", "Plan / Tests / Implement"], ["review", "Review"], ["tier1", "Judge, tier 1"], ["tier2", "Judge, tier 2"],
  ["triage", "Incident triage"], ["postmortem", "Post-mortem"],
];

function SuiteCard({ suite, chosen, onPick, busy, limits }: {
  suite: ModelSuite; chosen: boolean; onPick: () => void; busy: boolean; limits: Record<string, ModelLimits>;
}) {
  return (
    <button
      type="button" role="radio" aria-checked={chosen} disabled={busy} onClick={onPick} data-testid={`suite-${suite.id}`}
      className={cn("flex flex-col justify-start rounded-lg border p-3 text-left transition-colors hover:bg-accent", chosen && "border-primary ring-1 ring-primary")}
    >
      <div className="mb-2 flex items-center gap-2 font-medium">
        {suite.id}
        {chosen && <Check className="ml-auto size-4 text-primary" aria-label="Default" />}
      </div>
      <dl className="space-y-1 text-xs">
        {ROLES.filter(([r]) => suite.models[r]).map(([r, label]) => (
          <div key={r}>
            <dt className="text-muted-foreground">{label}</dt>
            <dd className="break-all font-mono">{suite.models[r]}</dd>
            <dd><LimitsLine limits={limits[baseSlug(suite.models[r])]} /></dd>
          </div>
        ))}
      </dl>
    </button>
  );
}

export default function SettingsPage() {
  const qc = useQueryClient();
  const { data: suites = [] } = useQuery({ queryKey: ["model-suites"], queryFn: api.suites });
  const { data: stages = [] } = useQuery({ queryKey: ["models"], queryFn: api.models });
  const { data: limits = {} } = useQuery({ queryKey: ["model-limits"], queryFn: api.modelLimits, staleTime: 3600_000 });
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const current = suites.find((s) => s.default)?.id ?? "";
  const pick = async (id: string) => {
    setBusy(true);
    setError(null);
    try {
      qc.setQueryData(["model-suites"], await api.setDefaultSuite(id));
      await qc.invalidateQueries({ queryKey: ["models"] });
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  };
  return (
    <div className="max-w-5xl space-y-4">
      <h1 className="text-xl font-semibold">Settings</h1>
      <Card>
        <CardHeader>
          <CardTitle className="flex items-center gap-2 text-base"><Cpu className="size-4" aria-hidden /> Models</CardTitle>
          <CardDescription>
            The default model suite for every run, forge runs included. A run can still pick its own suite or per-stage
            models on New run. The change applies to model calls from now on, also in runs already going that did not pick
            a suite. Saved in <span className="font-mono">settings.toml</span> next to config.toml, and kept across restarts.
            Token limits come from OpenRouter; the output cap can differ by host (hover for each host). Blocked hosts
            don&apos;t count.
          </CardDescription>
        </CardHeader>
        <CardContent className="space-y-4">
          <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3" role="radiogroup" aria-label="Default model suite">
            <button
              type="button" role="radio" aria-checked={current === ""} disabled={busy} onClick={() => pick("")} data-testid="suite-config"
              className={cn("flex flex-col justify-start rounded-lg border p-3 text-left transition-colors hover:bg-accent", current === "" && "border-primary ring-1 ring-primary")}
            >
              <div className="mb-2 flex items-center gap-2 font-medium">
                config.toml
                {current === "" && <Check className="ml-auto size-4 text-primary" aria-label="Default" />}
              </div>
              <p className="text-xs text-muted-foreground">No suite: each stage uses its model from <span className="font-mono">[models]</span> in config.toml.</p>
            </button>
            {suites.map((s) => <SuiteCard key={s.id} suite={s} chosen={current === s.id} busy={busy} onPick={() => pick(s.id)} limits={limits} />)}
          </div>
          {error && <p className="text-sm text-destructive">{error}</p>}
          <div>
            <h3 className="mb-1 text-sm font-medium">What a new run uses now</h3>
            <ul className="grid gap-x-6 gap-y-0.5 text-xs sm:grid-cols-2" data-testid="effective-models">
              {stages.filter((m) => m.id !== "codergen").map((m) => (
                <li key={m.id} className="flex flex-wrap gap-x-2">
                  <span className="w-44 shrink-0 text-muted-foreground">{m.label}</span>
                  <span className="truncate font-mono" title={m.default}>{m.default}</span>
                  <LimitsLine limits={limits[baseSlug(m.default)]} />
                </li>
              ))}
            </ul>
          </div>
        </CardContent>
      </Card>
    </div>
  );
}
