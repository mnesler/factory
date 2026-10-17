"use client";
import { useQuery } from "@tanstack/react-query";
import Link from "next/link";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { api } from "@/lib/api";
import { StatusBadge } from "@/lib/status";
import { runHref, shortSha } from "@/lib/utils";

const ENVS = ["dev", "staging", "prod"];

export default function ReleasesPage() {
  const { data = [] } = useQuery({ queryKey: ["releases"], queryFn: api.releases, refetchInterval: 30000 });
  const apps = [...new Set(data.map((d: any) => d.app))];
  const latest = (app: string, env: string) => [...data].reverse().find((d: any) => d.app === app && d.environment === env);
  return (
    <div className="space-y-4">
      <h1 className="text-xl font-semibold">Releases</h1>
      {!apps.length && <p className="text-sm text-muted-foreground">No deployments recorded yet.</p>}
      {apps.map((app) => (
        <Card key={app}>
          <CardHeader><CardTitle>{app}</CardTitle></CardHeader>
          <CardContent className="grid gap-3 md:grid-cols-3">
            {ENVS.map((env) => {
              const d = latest(app, env);
              return (
                <div key={env} className="rounded-md border p-3 text-sm">
                  <div className="mb-1 flex items-center justify-between font-medium">{env} {d && <StatusBadge status={d.status === "healthy" ? "success" : d.status} />}</div>
                  {d ? (
                    <div className="space-y-0.5 text-muted-foreground">
                      <div className="font-mono">{shortSha(d.git_sha)} · {String(d.digest ?? "").slice(0, 19)}</div>
                      {d.pr_number && <div>PR #{d.pr_number}</div>}
                      {d.run_id && <Link className="hover:underline" href={runHref(d.run_id)}>run {d.run_id}</Link>}
                      {d.promotion_pr && <div>promotion PR #{d.promotion_pr}</div>}
                    </div>
                  ) : <div className="text-muted-foreground">not deployed</div>}
                </div>
              );
            })}
          </CardContent>
        </Card>
      ))}
    </div>
  );
}
