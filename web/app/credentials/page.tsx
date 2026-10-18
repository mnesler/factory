"use client";
import { useEffect, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Input, NativeSelect } from "@/components/ui/inputs";
import { api, type CredentialRef, type CredentialValue } from "@/lib/api";

const refKey = (r: CredentialRef) => [r.name, r.env ?? "", r.repo ?? ""].join("|");

/** A write-only value: shows whether it is set and lets you replace or remove it, never what it is. */
function Secret({ cref, value, optional, editing, setEditing, onDone }: {
  cref: CredentialRef;
  value: CredentialValue;
  optional?: boolean;
  editing: string | null;
  setEditing: (k: string | null) => void;
  onDone: () => void;
}) {
  const [text, setText] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const open = editing === refKey(cref);
  const run = async (fn: () => Promise<unknown>) => {
    setBusy(true);
    setError("");
    try {
      await fn();
      setText("");
      setEditing(null);
      onDone();
    } catch (e) {
      setError(String((e as Error).message));
    } finally {
      setBusy(false);
    }
  };
  if (open)
    return (
      <form className="flex min-w-56 flex-col gap-1" onSubmit={(e) => { e.preventDefault(); run(() => api.setCredential(cref, text)); }}>
        <Input type="password" autoComplete="off" spellCheck={false} autoFocus placeholder="Paste the value" value={text}
               onChange={(e) => setText(e.target.value)} aria-label={`Value for ${cref.name}${cref.env ? ` (${cref.env})` : ""}`} />
        <div className="flex gap-1">
          <Button size="sm" type="submit" disabled={busy || !text.trim()}>Save</Button>
          <Button size="sm" type="button" variant="ghost" onClick={() => setEditing(null)}>Cancel</Button>
        </div>
        {error && <p className="text-xs text-destructive">{error}</p>}
      </form>
    );
  return (
    <div className="flex flex-wrap items-center gap-1.5">
      {value.set ? (
        <Badge variant="secondary" title={value.set_at ? `set ${new Date(value.set_at).toLocaleString()}${value.set_by ? ` by ${value.set_by}` : ""}` : undefined}>
          set {value.fingerprint && <span className="font-mono">{value.fingerprint}</span>}
        </Badge>
      ) : optional ? <Badge variant="outline">optional</Badge> : <Badge variant="destructive">missing</Badge>}
      <Button size="sm" variant="outline" onClick={() => setEditing(refKey(cref))}>{value.set ? "Replace" : "Set"}</Button>
      {value.set && (
        <Button size="sm" variant="ghost" disabled={busy}
                onClick={() => confirm(`Delete ${value.secret}? Deploys that need it will fail.`) && run(() => api.deleteCredential(cref))}>
          Delete
        </Button>
      )}
      {error && <p className="w-full text-xs text-destructive">{error}</p>}
    </div>
  );
}

export default function CredentialsPage() {
  const qc = useQueryClient();
  const { data: apps, error: appsError } = useQuery({ queryKey: ["credential-apps"], queryFn: api.credentialApps });
  const [app, setApp] = useState("");
  useEffect(() => {
    if (!app && apps?.apps.length) setApp(apps.apps[0]);
  }, [app, apps]);
  const { data: st, error } = useQuery({ queryKey: ["credentials", app], queryFn: () => api.credentials(app), enabled: !!app });
  const [editing, setEditing] = useState<string | null>(null);
  const [sync, setSync] = useState<{ busy?: boolean; pr?: number; message?: string }>({});
  const refresh = () => qc.invalidateQueries({ queryKey: ["credentials", app] });
  const syncPipeline = async () => {
    setSync({ busy: true });
    try {
      const res = await api.syncCredentials(app);
      setSync(res.changed ? { pr: res.pr } : { message: "The deploy pipeline is already up to date." });
      refresh();
    } catch (e) {
      setSync({ message: String((e as Error).message) });
    }
  };
  const shared = { editing, setEditing, onDone: refresh };

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h1 className="text-xl font-semibold">Credentials</h1>
        {(apps?.apps.length ?? 0) > 1 && (
          <NativeSelect className="w-auto" value={app} onChange={(e) => { setApp(e.target.value); setSync({}); }} aria-label="App">
            {apps!.apps.map((a) => <option key={a}>{a}</option>)}
          </NativeSelect>
        )}
      </div>
      <p className="max-w-3xl text-sm text-muted-foreground">
        Values go straight to Drone secrets and are never stored or shown by Factory; agents never see them.
        An app declares what it needs in <code className="font-mono">.factory/secrets.toml</code>.
      </p>
      {appsError && <p className="text-sm text-destructive">{String((appsError as Error).message)}</p>}
      {apps && !apps.apps.length && <p className="text-sm text-muted-foreground">Credentials need forge mode with at least one repo.</p>}
      {error && <p className="text-sm text-destructive">{String((error as Error).message)}</p>}

      {st && (
        <>
          {st.manifest_error && <p className="rounded-md border border-destructive p-3 text-sm text-destructive">{st.manifest_error}</p>}
          {!st.in_ci.deploy && (
            <p className="rounded-md border p-3 text-sm">{st.deploy_repo} is not active in Drone, so app credentials cannot be set yet.</p>
          )}

          <Card>
            <CardHeader><CardTitle>App credentials · {st.app}</CardTitle></CardHeader>
            <CardContent className="space-y-3">
              {st.pipeline_synced === false && (
                <div className="flex flex-wrap items-center gap-2 rounded-md border p-3 text-sm">
                  <span className="flex-1">The deploy pipeline in {st.deploy_repo} does not pass the declared credentials to the app yet.</span>
                  <Button size="sm" disabled={sync.busy} onClick={syncPipeline}>Open PR on deploy repo</Button>
                </div>
              )}
              {sync.pr && (
                <p className="text-sm">
                  Opened <a className="underline" href={`/api/forge/link?repo=${encodeURIComponent(st.deploy_repo)}&pr=${sync.pr}`} target="_blank" rel="noreferrer">PR #{sync.pr}</a> on {st.deploy_repo}. Merge it to start passing credentials to deploys.
                </p>
              )}
              {sync.message && <p className="text-sm text-muted-foreground">{sync.message}</p>}
              {!st.env.length ? (
                <p className="text-sm text-muted-foreground">
                  {st.app} declares no credentials. Add <code className="font-mono">[NAME]</code> tables to <code className="font-mono">{st.manifest_path}</code>.
                </p>
              ) : (
                <div className="overflow-x-auto">
                  <table className="w-full text-sm">
                    <thead>
                      <tr className="border-b text-left text-muted-foreground">
                        <th className="py-2 pr-4 font-medium">Variable</th>
                        {st.envs.map((env) => <th key={env} className="py-2 pr-4 font-medium">{env}</th>)}
                      </tr>
                    </thead>
                    <tbody>
                      {st.env.map((row) => (
                        <tr key={row.name} className="border-b align-top last:border-0">
                          <td className="py-2 pr-4">
                            <div className="font-mono">{row.name}</div>
                            {row.description && <div className="text-xs text-muted-foreground">{row.description}</div>}
                          </td>
                          {st.envs.map((env) => (
                            <td key={env} className="py-2 pr-4">
                              {row.values[env] ? (
                                <Secret cref={{ app: st.app, name: row.name, env }} value={row.values[env]!} optional={row.optional} {...shared} />
                              ) : <span className="text-muted-foreground">not used</span>}
                            </td>
                          ))}
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
              {st.orphans.length > 0 && (
                <div className="space-y-1 text-sm">
                  <div className="text-muted-foreground">No longer declared, still in Drone:</div>
                  {st.orphans.map((name) => (
                    <div key={name} className="flex items-center gap-2">
                      <span className="font-mono">{name}</span>
                      <Secret cref={{ app: st.app, name }} value={{ secret: name, set: true }} {...shared} />
                    </div>
                  ))}
                </div>
              )}
            </CardContent>
          </Card>

          <Card>
            <CardHeader><CardTitle>Pipeline secrets</CardTitle></CardHeader>
            <CardContent className="overflow-x-auto">
              <table className="w-full text-sm">
                <thead>
                  <tr className="border-b text-left text-muted-foreground">
                    <th className="py-2 pr-4 font-medium">Secret</th>
                    <th className="py-2 pr-4 font-medium">Repo</th>
                    <th className="py-2 pr-4 font-medium">Value</th>
                  </tr>
                </thead>
                <tbody>
                  {st.pipeline.map((p) => (
                    <tr key={`${p.repo}:${p.name}`} className="border-b align-top last:border-0">
                      <td className="py-2 pr-4">
                        <div className="font-mono">{p.name}</div>
                        <div className="text-xs text-muted-foreground">{p.description}</div>
                      </td>
                      <td className="py-2 pr-4">{p.repo_name}</td>
                      <td className="py-2 pr-4">
                        {st.in_ci[p.repo] ? <Secret cref={{ app: st.app, name: p.name, repo: p.repo }} value={p} optional={p.optional} {...shared} />
                          : <span className="text-muted-foreground">repo not active in Drone</span>}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </CardContent>
          </Card>
        </>
      )}
    </div>
  );
}
