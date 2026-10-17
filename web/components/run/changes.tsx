"use client";
import { useQuery } from "@tanstack/react-query";
import { Check, Copy, Download, ExternalLink, FileCode, FileDiff, FolderOpen, GitCommitHorizontal, Lock } from "lucide-react";
import { useMemo, useState } from "react";
import { api, type Commit, type FileStat, type ForgeRun, type GitView } from "@/lib/api";
import { ago, cn, editorHref, shortSha } from "@/lib/utils";
import { Badge } from "../ui/badge";
import { Button } from "../ui/button";
import { Card, CardContent } from "../ui/card";
import { DiffView } from "./diff-view";

const STATUS = {
  A: { label: "added", className: "text-status-passed" },
  M: { label: "modified", className: "text-status-paused" },
  D: { label: "deleted", className: "text-status-failed" },
} as const;

/** Split a multi-file unified diff into one chunk per path. */
function splitDiff(diff: string): Record<string, string> {
  const out: Record<string, string> = {};
  for (const chunk of diff.split(/^(?=diff --git )/m)) {
    const m = /^diff --git a\/(.+?) b\//.exec(chunk);
    if (m) out[m[1]] = chunk;
  }
  return out;
}

function totals(files: FileStat[]) {
  return files.reduce((t, f) => ({ add: t.add + (f.additions ?? 0), del: t.del + (f.deletions ?? 0) }), { add: 0, del: 0 });
}

function Counts({ add, del }: { add: number | null; del: number | null }) {
  if (add == null) return <span className="text-xs text-muted-foreground">binary</span>;
  return (
    <span className="font-mono text-xs tabular-nums">
      <span className="text-status-passed">+{add}</span> <span className="text-status-failed">−{del}</span>
    </span>
  );
}

function CopyPath({ path }: { path: string }) {
  const [done, setDone] = useState(false);
  return (
    <Button
      size="icon" variant="ghost" className="size-7" title={`Copy ${path}`} aria-label={`Copy path ${path}`}
      onClick={async (e) => {
        e.stopPropagation();
        await navigator.clipboard?.writeText(path);
        setDone(true);
        setTimeout(() => setDone(false), 1200);
      }}
    >
      {done ? <Check className="text-status-passed" /> : <Copy />}
    </Button>
  );
}

/** Open in editor, copy the absolute path, and (forge runs) view on the forge. */
function FileLinks({ git, path, forge }: { git: GitView; path: string; forge?: ForgeRun | null }) {
  const abs = git.work_dir ? `${git.work_dir}/${path}` : path;
  return (
    <span className="flex shrink-0 items-center" onClick={(e) => e.stopPropagation()}>
      {git.work_dir && (
        <Button asChild size="icon" variant="ghost" className="size-7" title={`Open ${abs} in your editor`}>
          <a href={editorHref(git.editor_url, abs)} aria-label={`Open ${path} in editor`}><ExternalLink /></a>
        </Button>
      )}
      <CopyPath path={abs} />
      {forge && (
        <a
          className="px-1 text-xs text-muted-foreground hover:underline"
          href={`/api/forge/link?repo=${forge.repo}&branch=${encodeURIComponent(forge.branch)}&path=${encodeURIComponent(path)}`}
          title="View on the forge (pushed branch)"
        >
          forge
        </a>
      )}
    </span>
  );
}

function FileRow({ f, active, onClick, git, forge }: { f: FileStat; active: boolean; onClick: () => void; git: GitView; forge?: ForgeRun | null }) {
  const st = STATUS[f.status];
  return (
    <li>
      <div
        role="button" tabIndex={0} data-file={f.path}
        onClick={onClick} onKeyDown={(e) => (e.key === "Enter" || e.key === " ") && onClick()}
        className={cn("flex items-center gap-2 rounded-md px-2 py-1 text-sm hover:bg-accent", active && "bg-accent")}
      >
        <span className={cn("w-3 font-mono text-xs font-bold", st.className)} title={st.label}>{f.status}</span>
        <span className="sr-only">{st.label}</span>
        <span className="min-w-0 flex-1 truncate font-mono text-xs" title={f.path}>
          <span className="text-muted-foreground">{f.path.includes("/") ? f.path.slice(0, f.path.lastIndexOf("/") + 1) : ""}</span>
          {f.path.split("/").pop()}
        </span>
        <Counts add={f.additions} del={f.deletions} />
        <FileLinks git={git} path={f.path} forge={forge} />
      </div>
    </li>
  );
}

function CommitRow({ c, active, onClick, git }: { c: Commit; active: boolean; onClick: () => void; git: GitView }) {
  const [node, seq] = c.subject.split(":");
  const t = totals(c.files);
  return (
    <button
        onClick={onClick} data-commit={c.sha}
        className={cn("flex w-full items-center gap-2 rounded-md px-2 py-1 text-left text-sm hover:bg-accent", active && "bg-accent")}
      >
        <GitCommitHorizontal className="size-4 shrink-0 text-muted-foreground" aria-hidden />
        <span className="font-mono text-xs text-muted-foreground">{shortSha(c.sha).slice(0, 7)}</span>
        <Badge variant="secondary">{node}</Badge>
        {seq && <span className="text-xs text-muted-foreground">#{seq}</span>}
        {c.sha === git.head && <Badge variant="outline">HEAD</Badge>}
        {c.sha === git.lock && (
          <Badge variant="outline" title="Acceptance tests were locked at this commit"><Lock /> tests locked</Badge>
        )}
        {c.parents.length > 1 && <Badge variant="outline">merge</Badge>}
        <span className="ml-auto flex shrink-0 items-center gap-2">
          <span className="text-xs text-muted-foreground">{c.files.length} file{c.files.length === 1 ? "" : "s"}</span>
          {c.files.length > 0 && <Counts add={t.add} del={t.del} />}
          <span className="w-16 text-right text-xs text-muted-foreground">{ago(c.at)}</span>
        </span>
    </button>
  );
}

function FileContent({ runId, sha, path }: { runId: string; sha: string; path: string }) {
  const { data, error } = useQuery({ queryKey: ["file", runId, sha, path], queryFn: () => api.file(runId, sha, path) });
  if (error) return <p className="text-sm text-muted-foreground">{(error as Error).message}</p>;
  if (!data) return <p className="text-sm text-muted-foreground">Loading…</p>;
  if (data.binary) return <p className="text-sm text-muted-foreground">Binary file, {data.size.toLocaleString()} bytes.</p>;
  const lines = (data.text ?? "").split("\n");
  return (
    <div className="max-h-[480px] overflow-auto rounded-md border font-mono text-xs" data-testid="file-content">
      <table className="w-full border-collapse">
        <tbody>
          {lines.map((l, i) => (
            <tr key={i}>
              <td className="w-10 select-none px-1 text-right align-top text-muted-foreground">{i + 1}</td>
              <td className="whitespace-pre px-2">{l}</td>
            </tr>
          ))}
        </tbody>
      </table>
      {data.truncated && <p className="p-2 text-muted-foreground">Truncated; open the file in your editor for the rest.</p>}
    </div>
  );
}

function PatchButton({ runId }: { runId: string }) {
  const [error, setError] = useState<string | null>(null);
  const download = () => {
    setError(null);
    api.downloadPatch(runId).catch((e) => setError((e as Error).message));
  };
  return (
    <>
      <Button size="sm" variant="outline" onClick={download}><Download /> Patch</Button>
      {error && <span className="text-xs text-status-failed" role="alert">{error}</span>}
    </>
  );
}

type Selection = { kind: "file"; path: string } | { kind: "commit"; sha: string; path?: string };

/**
 * The run's work as an abbreviated git view: every snapshot commit since the base (newest first) and the files changed
 * overall, each with its diff, its content at HEAD, and links to the file in the run's workspace.
 */
export function Changes({ runId, git, error, forge }: { runId: string; git?: GitView; error?: Error | null; forge?: ForgeRun | null }) {
  const [list, setList] = useState<"files" | "commits">("files");
  const [sel, setSel] = useState<Selection | null>(null);
  const [pane, setPane] = useState<"diff" | "file">("diff");

  const commit = sel?.kind === "commit" ? git?.commits.find((c) => c.sha === sel.sha) : undefined;
  const range = useMemo((): [string, string] | null => {
    if (!git?.base || !git.head) return null;
    if (commit) return [commit.parents[0] ?? git.base, commit.sha];
    return [git.base, git.head];
  }, [git?.base, git?.head, commit]);
  const diff = useQuery({
    queryKey: ["diff", runId, range?.[0], range?.[1]],
    queryFn: () => api.diff(runId, range![0], range![1]),
    enabled: !!range && range[0] !== range[1],
  });
  const byFile = useMemo(() => splitDiff(diff.data?.diff ?? ""), [diff.data]);

  if (error) return <p className="text-sm text-muted-foreground">{error.message}</p>;
  if (!git) return <p className="text-sm text-muted-foreground">Loading…</p>;
  if (!git.base || !git.work_dir) return <p className="text-sm text-muted-foreground">No workspace yet. Changes appear once the run starts editing.</p>;

  const t = totals(git.files);
  const path = sel?.kind === "file" ? sel.path : sel?.kind === "commit" ? sel.path : undefined;
  const shownDiff = path ? byFile[path] ?? "" : diff.data?.diff ?? "";
  const viewSha = commit?.sha ?? git.head!;
  const deleted = path && (commit?.files ?? git.files).find((f) => f.path === path)?.status === "D";

  return (
    <div className="space-y-3" data-testid="changes">
      <div className="flex flex-wrap items-center gap-x-4 gap-y-2 text-sm">
        <span>
          <strong>{git.files.length}</strong> file{git.files.length === 1 ? "" : "s"} changed ·{" "}
          <span className="text-status-passed">+{t.add}</span> <span className="text-status-failed">−{t.del}</span> ·{" "}
          <strong>{git.commits.length}{git.truncated ? "+" : ""}</strong> snapshot{git.commits.length === 1 ? "" : "s"}
        </span>
        <span className="font-mono text-xs text-muted-foreground">
          base {shortSha(git.base).slice(0, 7)} → head {shortSha(git.head).slice(0, 7)}
        </span>
        <span className="ml-auto flex flex-wrap items-center gap-1">
          <span className="flex items-center gap-1 rounded-md border px-2 py-0.5 font-mono text-xs" title="The run's working copy">
            <FolderOpen className="size-3.5 text-muted-foreground" aria-hidden />
            <a className="hover:underline" href={editorHref(git.editor_url, git.work_dir)} data-testid="workspace-link">{git.work_dir}</a>
            <CopyPath path={git.work_dir} />
          </span>
          {git.files.length > 0 && (
            <PatchButton runId={runId} />
          )}
        </span>
      </div>

      <div className="grid gap-3 lg:grid-cols-[minmax(320px,2fr)_3fr]">
        <Card>
          <CardContent className="space-y-2 p-2">
            <div className="flex gap-1">
              <Button size="sm" variant={list === "files" ? "secondary" : "ghost"} onClick={() => setList("files")}>
                <FileDiff /> Files ({git.files.length})
              </Button>
              <Button size="sm" variant={list === "commits" ? "secondary" : "ghost"} onClick={() => setList("commits")}>
                <GitCommitHorizontal /> History ({git.commits.length})
              </Button>
              {sel && (
                <Button size="sm" variant="link" className="ml-auto" onClick={() => setSel(null)}>All changes</Button>
              )}
            </div>
            {list === "files" ? (
              git.files.length ? (
                <ul className="max-h-[520px] overflow-auto" data-testid="changed-files">
                  {git.files.map((f) => (
                    <FileRow key={f.path} f={f} git={git} forge={forge} active={sel?.kind === "file" && sel.path === f.path}
                      onClick={() => setSel({ kind: "file", path: f.path })} />
                  ))}
                </ul>
              ) : (
                <p className="p-2 text-sm text-muted-foreground">No files changed yet.</p>
              )
            ) : (
              <ul className="max-h-[520px] overflow-auto" data-testid="commits">
                {git.commits.map((c) => (
                  <li key={c.sha}>
                    <CommitRow c={c} git={git} active={sel?.kind === "commit" && sel.sha === c.sha && !sel.path}
                      onClick={() => setSel({ kind: "commit", sha: c.sha })} />
                    {sel?.kind === "commit" && sel.sha === c.sha && c.files.length > 0 && (
                      <ul className="ml-6 border-l pl-1">
                        {c.files.map((f) => (
                          <FileRow key={f.path} f={f} git={git} forge={forge} active={sel.path === f.path}
                            onClick={() => setSel({ kind: "commit", sha: c.sha, path: f.path })} />
                        ))}
                      </ul>
                    )}
                  </li>
                ))}
                {git.truncated && <li className="p-2 text-xs text-muted-foreground">Older snapshots not shown.</li>}
                <li className="flex items-center gap-2 px-2 py-1 text-xs text-muted-foreground">
                  <GitCommitHorizontal className="size-4" aria-hidden /> {shortSha(git.base).slice(0, 7)} base
                </li>
              </ul>
            )}
          </CardContent>
        </Card>

        <div className="min-w-0 space-y-2">
          <div className="flex flex-wrap items-center gap-2 text-sm">
            <span className="min-w-0 truncate font-mono text-xs">
              {path ?? "All files"}
              <span className="text-muted-foreground">
                {" "}· {commit ? `${commit.subject} (${shortSha(commit.sha).slice(0, 7)})` : `base…head`}
              </span>
            </span>
            {path && (
              <span className="ml-auto flex items-center gap-1">
                <Button size="sm" variant={pane === "diff" ? "secondary" : "ghost"} onClick={() => setPane("diff")}><FileDiff /> Diff</Button>
                <Button size="sm" variant={pane === "file" ? "secondary" : "ghost"} disabled={!!deleted} onClick={() => setPane("file")}>
                  <FileCode /> File
                </Button>
              </span>
            )}
          </div>
          {path && pane === "file" && !deleted ? (
            <FileContent runId={runId} sha={viewSha} path={path} />
          ) : diff.isLoading ? (
            <p className="text-sm text-muted-foreground">Loading diff…</p>
          ) : (
            <DiffView diff={shownDiff} />
          )}
        </div>
      </div>
    </div>
  );
}
