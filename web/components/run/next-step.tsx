"use client";
import { CheckCircle2, CirclePause, Download, GitMerge, Loader2, Hourglass, FolderPlus, XCircle, MinusCircle } from "lucide-react";
import { useState } from "react";
import { api, type ForgeRun, type Run } from "@/lib/api";
import { cn } from "@/lib/utils";
import { Button } from "../ui/button";
import { Input } from "../ui/inputs";

type Applied = Record<string, any> | null;

function describeApplied(a: Record<string, any>) {
  if (a.merged) return `Merged ${a.merged} into ${a.branch} of ${a.repo}.`;
  if (a.patch) return `Patch written to ${a.patch}.`;
  if (a.repo) return `Created ${a.repo} on ${a.branch}.`;
  return "Delivered.";
}

function Banner({ tone, icon, title, children, testId }: {
  tone: "info" | "action" | "done" | "bad" | "muted"; icon: React.ReactNode; title: string; children?: React.ReactNode; testId?: string;
}) {
  const border = { info: "border-status-running", action: "border-status-paused", done: "border-status-passed", bad: "border-status-failed", muted: "" }[tone];
  const bg = { info: "bg-status-running/5", action: "bg-status-paused/10", done: "bg-status-passed/5", bad: "bg-status-failed/5", muted: "bg-muted/40" }[tone];
  return (
    <section className={cn("flex gap-3 rounded-lg border p-3", border, bg)} data-testid={testId ?? "next-step"} aria-label="Next step">
      <span className="mt-0.5">{icon}</span>
      <div className="min-w-0 flex-1 space-y-2">
        <p className="text-sm font-semibold">{title}</p>
        {children}
      </div>
    </section>
  );
}

/** Standalone delivery from the UI, the same three choices as `factory apply`. */
function Deliver({ run }: { run: Run }) {
  const [busy, setBusy] = useState<string | null>(null);
  const [name, setName] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [done, setDone] = useState<string | null>(null);
  const go = async (key: string, body: { merge?: boolean; new_repo?: string }) => {
    setBusy(key);
    setError(null);
    setDone(null);
    try {
      // Report from the response itself; the `applied` event then flips the banner over SSE.
      setDone(describeApplied(await api.apply(run.id, body)));
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(null);
    }
  };
  const download = async () => {
    setBusy("patch");
    setError(null);
    setDone(null);
    try {
      await api.downloadPatch(run.id);
      setDone(`Downloaded ${run.id}.patch.`);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(null);
    }
  };
  return (
    <div className="space-y-2" data-testid="deliver">
      <div className="flex flex-wrap items-center gap-2">
        {run.repo_path && (
          <Button size="sm" disabled={!!busy} onClick={() => go("merge", { merge: true })} title={`git merge factory/${run.id} in ${run.repo_path}`}>
            {busy === "merge" ? <Loader2 className="animate-spin" /> : <GitMerge />} Merge into {run.repo_path.split(/[\\/]/).pop()}
          </Button>
        )}
        <Button size="sm" variant="outline" disabled={!!busy} onClick={download}>
          {busy === "patch" ? <Loader2 className="animate-spin" /> : <Download />} Download patch
        </Button>
        <span className="flex items-center gap-1">
          <Input className="h-8 w-44" placeholder="new-repo-name" value={name} onChange={(e) => setName(e.target.value)} aria-label="New repository name" />
          <Button size="sm" variant="outline" disabled={!name || !!busy} onClick={() => go("new", { new_repo: name })}>
            {busy === "new" ? <Loader2 className="animate-spin" /> : <FolderPlus />} New repo
          </Button>
        </span>
      </div>
      {run.repo_path && (
        <p className="text-xs text-muted-foreground">
          Merge needs a clean checkout at <span className="font-mono">{run.repo_path}</span>; it merges branch{" "}
          <span className="font-mono">factory/{run.id}</span> into your starting branch.
        </p>
      )}
      {done && <p className="text-sm text-status-passed" role="status">{done}</p>}
      {error && <p className="text-sm text-status-failed" role="alert">{error}</p>}
    </div>
  );
}

/** One line on what the run is doing now and what, if anything, it needs from you. */
export function NextStep({ run, forge, applied, phase, onShowChanges }: {
  run: Run; forge: ForgeRun | null; applied: Applied; phase?: { label: string; blurb: string }; onShowChanges: () => void;
}) {
  const review = (
    <Button size="sm" variant="link" className="h-auto p-0" onClick={onShowChanges}>Review the changes</Button>
  );
  if (run.pause?.kind === "human")
    return (
      <Banner tone="action" icon={<CirclePause className="size-5 text-status-paused" />} title="Factory needs your decision">
        <p className="text-sm text-muted-foreground">{run.pause.summary || `Paused at ${run.pause.node_id}.`} Answer in the card below; the run waits until you do.</p>
      </Banner>
    );
  if (run.status === "running" && run.waiting_for_worker)
    return (
      <Banner tone="muted" icon={<Hourglass className="size-5 text-muted-foreground" />} title={`Waiting for a free worker: ${run.waiting_for_worker} is queued`} testId="next-step">
        <p className="text-sm text-muted-foreground">
          Every coding slot is busy with other runs (<span className="font-mono">daemon.concurrency</span> in config.toml). It starts on its own when one finishes.
        </p>
      </Banner>
    );
  switch (run.status) {
    case "queued":
      return <Banner tone="muted" icon={<Hourglass className="size-5 text-muted-foreground" />} title="Queued: waiting for a free slot. It starts on its own." />;
    case "running":
    case "awaiting_merge":
      return (
        <Banner tone="info" icon={<Loader2 className="size-5 animate-spin text-status-running" />}
          title={forge?.pr_number && run.status === "awaiting_merge" ? `Waiting on PR #${forge.pr_number}: CI and merge` : `${phase?.label ?? "Working"}: ${run.current_node ?? "starting"}`}>
          <p className="text-sm text-muted-foreground">
            {phase?.blurb}. Nothing needed from you; you can {review} as they land, or steer the current node if it is heading the wrong way.
          </p>
        </Banner>
      );
    case "succeeded":
      if (run.mode !== "standalone")
        return (
          <Banner tone="done" icon={<CheckCircle2 className="size-5 text-status-passed" />}
            title={forge?.pr_number ? `Done: delivered through PR #${forge.pr_number}` : "Done"} />
        );
      if (applied)
        return (
          <Banner tone="done" icon={<CheckCircle2 className="size-5 text-status-passed" />} title="Delivered" testId="next-step">
            <p className="text-sm text-muted-foreground">{describeApplied(applied)} You can still deliver again below.</p>
            <Deliver run={run} />
          </Banner>
        );
      return (
        <Banner tone="action" icon={<CheckCircle2 className="size-5 text-status-passed" />} title="Done: the tests pass. Your turn to deliver it.">
          <p className="text-sm text-muted-foreground">1. {review}. 2. Deliver it: merge into your repo, download a patch, or start a new repo.</p>
          <Deliver run={run} />
        </Banner>
      );
    case "failed":
      return (
        <Banner tone="bad" icon={<XCircle className="size-5 text-status-failed" />} title={`Failed${run.current_node ? ` at ${run.current_node}` : ""}`}>
          <p className="text-sm text-muted-foreground">
            {run.error ? `${run.error}. ` : ""}The post-mortem below explains what went wrong and proposes lessons; the partial work is still in the
            Changes tab.
          </p>
        </Banner>
      );
    case "stopped":
      return <Banner tone="muted" icon={<MinusCircle className="size-5 text-muted-foreground" />} title="Stopped. Partial work is in the Changes tab." />;
    default:
      return null;
  }
}
