"use client";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import type { ColumnDef } from "@tanstack/react-table";
import { Ban, Gauge, History, Pin, X } from "lucide-react";
import { useState } from "react";
import { DataTable } from "@/components/data-table";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input, NativeSelect } from "@/components/ui/inputs";
import { LimitsLine } from "@/components/token-limits";
import { api, type ProviderRow, type ProviderStats } from "@/lib/api";
import { cn, tokens } from "@/lib/utils";

const PERIODS: [string, number | undefined][] = [["All time", undefined], ["Last 7 days", 7], ["Last 24 hours", 1]];
const num = (v: number | null | undefined) => (v == null ? "—" : v.toLocaleString());
const pct = (v: number) => `${(v * 100).toFixed(v > 0 && v < 0.01 ? 2 : 1)}%`;
const ago = (iso: string | null) => {
  if (!iso) return "—";
  const h = (Date.now() - new Date(iso).getTime()) / 3.6e6;
  return h < 1 ? `${Math.max(1, Math.round(h * 60))}m ago` : h < 48 ? `${Math.round(h)}h ago` : `${Math.round(h / 24)}d ago`;
};
/** A block entry as the API takes it: "model@Host" blocks the host for one model, "Host" for every model. */
const parseEntry = (entry: string) => (entry.includes("@") ? { model: entry.split("@")[0], provider: entry.split("@")[1] } : { model: "", provider: entry });

export default function ProvidersPage() {
  const qc = useQueryClient();
  const [period, setPeriod] = useState(0);
  const [host, setHost] = useState("");
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<string | null>(null);
  const days = PERIODS[period][1];
  const { data } = useQuery({ queryKey: ["providers", days], queryFn: () => api.providers(days) });
  const { data: limits = {} } = useQuery({ queryKey: ["model-limits"], queryFn: api.modelLimits, staleTime: 3600_000 });

  const act = async (fn: () => Promise<ProviderStats | { added: number }>) => {
    setBusy(true);
    setMessage(null);
    try {
      const res = await fn();
      if ("added" in res) setMessage(`Imported ${res.added} responses from past runs.`);
      await qc.invalidateQueries({ queryKey: ["providers"] });
      await qc.invalidateQueries({ queryKey: ["model-limits"] });
    } catch (e) {
      setMessage((e as Error).message);
    } finally {
      setBusy(false);
    }
  };
  const block = (provider: string, model: string, blocked: boolean) => act(() => api.setProviderBlocked(provider, model, blocked));
  const pin = (provider: string, model: string, pinned: boolean) => act(() => api.setProviderPinned(provider, model, pinned));
  const cap = data?.max_output;

  const columns: ColumnDef<ProviderRow>[] = [
    { accessorKey: "model", header: "Model", cell: ({ row }) => <span className="font-mono text-xs">{row.original.model}</span> },
    { accessorKey: "provider", header: "Host", cell: ({ row }) => row.original.provider ?? <span className="text-muted-foreground">unknown</span> },
    { accessorKey: "context", header: "Context", cell: ({ row }) => <span title={num(row.original.context)}>{tokens(row.original.context)}</span> },
    { accessorKey: "max_output", header: "Max output", cell: ({ row }) => <span title={num(row.original.max_output)}>{tokens(row.original.max_output)}</span> },
    { accessorKey: "requests", header: "Responses", cell: ({ row }) => num(row.original.requests) },
    {
      accessorKey: "truncated_rate", header: "Cut off",
      cell: ({ row }) => {
        const r = row.original;
        return <span className={cn(r.truncated > 0 && "font-medium text-destructive")}
          title="Responses that ran into the output-token limit: stopped for length, or as long as the cap, whatever the host reported">
          {r.truncated} ({pct(r.truncated_rate)})
        </span>;
      },
    },
    { accessorKey: "output_tokens", header: "Output tokens", cell: ({ row }) => num(row.original.output_tokens) },
    { accessorKey: "cost", header: "Cost", cell: ({ row }) => (row.original.cost == null ? "—" : `$${row.original.cost.toFixed(2)}`) },
    { accessorKey: "avg_ms", header: "Avg time", cell: ({ row }) => (row.original.avg_ms == null ? "—" : `${(row.original.avg_ms / 1000).toFixed(1)}s`) },
    { accessorKey: "runs", header: "Runs" },
    { accessorKey: "last_seen", header: "Last used", cell: ({ row }) => ago(row.original.last_seen) },
    {
      id: "blocked", header: "", enableSorting: false,
      cell: ({ row }) => {
        const r = row.original;
        if (!r.provider) return null;
        if (r.blocked_by) {
          const e = parseEntry(r.blocked_by);
          return (
            <div className="flex items-center gap-2">
              <Badge variant="destructive"><Ban aria-hidden /> Blocked{e.model ? "" : " for all"}</Badge>
              <Button size="sm" variant="ghost" disabled={busy} onClick={() => block(e.provider, e.model, false)}>Unblock</Button>
            </div>
          );
        }
        return (
          <div className="flex items-center gap-2">
            {r.pinned ? (
              <>
                <Badge><Pin aria-hidden /> Pinned</Badge>
                <Button size="sm" variant="ghost" disabled={busy} onClick={() => pin(r.provider!, r.model, false)}>Unpin</Button>
              </>
            ) : (
              <>
                {r.unpinned && <span className="text-xs text-muted-foreground" title="Other hosts are pinned for this model, so requests don't go here">Not used</span>}
                <Button size="sm" variant="outline" disabled={busy} onClick={() => pin(r.provider!, r.model, true)}
                  data-testid={`pin-${r.model}-${r.provider}`}>Pin</Button>
                <Button size="sm" variant="outline" disabled={busy} onClick={() => block(r.provider!, r.model, true)}
                  data-testid={`block-${r.model}-${r.provider}`}>Block</Button>
              </>
            )}
          </div>
        );
      },
    },
  ];

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center gap-3">
        <h1 className="text-xl font-semibold">Providers</h1>
        <NativeSelect className="ml-auto w-40" value={period} onChange={(e) => setPeriod(Number(e.target.value))} aria-label="Period">
          {PERIODS.map(([label], i) => <option key={label} value={i}>{label}</option>)}
        </NativeSelect>
        <Button size="sm" variant="outline" disabled={busy} onClick={() => act(api.backfillProviders)}
          title="Add responses from runs recorded before this page existed. Safe to repeat.">
          <History aria-hidden /> Import past runs
        </Button>
      </div>
      <p className="text-sm text-muted-foreground">
        OpenRouter sends each request to one of several hosts that serve the model, and the same model can behave
        differently from host to host. <strong>Cut off</strong> counts responses that ran into the output-token limit:
        the model kept generating until it was stopped, which usually breaks the tool call and fails the stage. Blocking a
        host tells OpenRouter never to use it for that model; it applies to the next request, in running runs too.
        <strong> Pinning</strong> hosts for a model sends its requests only to them. <strong>Context</strong> and{" "}
        <strong>Max output</strong> are the host&apos;s token limits as OpenRouter lists them. Factory itself caps each
        response at {cap ? `${cap.toLocaleString()} tokens` : "a set number of tokens"} (<span className="font-mono">[models] max_output</span>):
        a cut-off response is dropped and asked for again, once more at the cap and then at the host&apos;s own limit.
      </p>
      {message && <p className="text-sm">{message}</p>}
      <DataTable columns={columns} data={data?.rows ?? []} filterPlaceholder="Filter by model or host…" testId="providers-table"
        empty="No model responses recorded yet. Import past runs to fill this in." />
      <Card>
        <CardHeader>
          <CardTitle className="flex items-center gap-2 text-base"><Gauge className="size-4" aria-hidden /> Token limits</CardTitle>
          <CardDescription>
            For every model a stage or suite uses, from OpenRouter (refreshed hourly). A request whose prompt plus output
            would pass the context window is refused by the host. The summary counts only hosts requests can go to: not
            blocked, and pinned if the model has pins.
          </CardDescription>
        </CardHeader>
        <CardContent className="space-y-1" data-testid="model-limits">
          {Object.keys(limits).length === 0 && <span className="text-sm text-muted-foreground">Could not load limits from OpenRouter.</span>}
          {Object.entries(limits).map(([model, l]) => (
            <details key={model} className="text-sm">
              <summary className="cursor-pointer py-0.5">
                <span className="font-mono text-xs">{model}</span> <span className="text-xs"><LimitsLine limits={l} /></span>
              </summary>
              <table className="my-1 ml-4 text-xs">
                <thead className="text-muted-foreground">
                  <tr><th className="pr-6 text-left font-normal">Host</th><th className="pr-6 text-right font-normal">Context</th><th className="text-right font-normal">Max output</th></tr>
                </thead>
                <tbody>
                  {l.hosts.map((h) => (
                    <tr key={h.provider} className={cn(h.blocked_by && "text-muted-foreground line-through",
                      !h.blocked_by && !h.pinned && l.hosts.some((x) => x.pinned) && "text-muted-foreground")}>
                      <td className="pr-6">{h.provider}{h.pinned && <Pin className="ml-1 inline size-3" aria-label="pinned" />}</td>
                      <td className="pr-6 text-right" title={num(h.context)}>{tokens(h.context)}</td>
                      <td className="text-right" title={num(h.max_output)}>{tokens(h.max_output)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </details>
          ))}
        </CardContent>
      </Card>
      <Card>
        <CardHeader>
          <CardTitle className="flex items-center gap-2 text-base"><Ban className="size-4" aria-hidden /> Blocked and pinned hosts</CardTitle>
          <CardDescription>
            Saved as <span className="font-mono">blocked_providers</span> and <span className="font-mono">pinned_providers</span> in
            settings.toml. A host blocked for every model is skipped for all of them; use the table to block or pin a host for one model.
          </CardDescription>
        </CardHeader>
        <CardContent className="space-y-3">
          <div className="flex flex-wrap gap-2" data-testid="blocked-list">
            {(data?.blocked ?? []).length === 0 && <span className="text-sm text-muted-foreground">Nothing blocked.</span>}
            {(data?.blocked ?? []).map((entry) => {
              const e = parseEntry(entry);
              return (
                <Badge key={entry} variant="outline" className="py-1">
                  {e.provider}
                  <span className="text-muted-foreground">{e.model ? `for ${e.model}` : "for every model"}</span>
                  <button type="button" disabled={busy} onClick={() => block(e.provider, e.model, false)} aria-label={`Unblock ${entry}`}
                    className="rounded hover:bg-accent"><X aria-hidden /></button>
                </Badge>
              );
            })}
          </div>
          <div className="flex flex-wrap gap-2" data-testid="pinned-list">
            {(data?.pinned ?? []).length === 0 && <span className="text-sm text-muted-foreground">Nothing pinned: OpenRouter picks among the hosts not blocked.</span>}
            {(data?.pinned ?? []).map((entry) => {
              const e = parseEntry(entry);
              return (
                <Badge key={entry} variant="outline" className="py-1">
                  <Pin aria-hidden /> {e.provider}
                  <span className="text-muted-foreground">for {e.model}</span>
                  <button type="button" disabled={busy} onClick={() => pin(e.provider, e.model, false)} aria-label={`Unpin ${entry}`}
                    className="rounded hover:bg-accent"><X aria-hidden /></button>
                </Badge>
              );
            })}
          </div>
          <form className="flex max-w-md gap-2" onSubmit={(ev) => { ev.preventDefault(); if (host.trim()) block(host.trim(), "", true).then(() => setHost("")); }}>
            <Input placeholder="Host name, e.g. CoreWeave" value={host} onChange={(e) => setHost(e.target.value)} aria-label="Host to block for every model" />
            <Button type="submit" variant="outline" disabled={busy || !host.trim()}>Block for every model</Button>
          </form>
        </CardContent>
      </Card>
    </div>
  );
}
