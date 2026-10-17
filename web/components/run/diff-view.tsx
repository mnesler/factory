"use client";
import { useMemo, useState } from "react";
import { cn } from "@/lib/utils";
import { Button } from "../ui/button";

type Line = { kind: "add" | "del" | "ctx" | "hunk" | "file"; text: string; old?: number; new?: number };

function parse(diff: string): Line[] {
  const out: Line[] = [];
  let o = 0;
  let n = 0;
  for (const raw of diff.split("\n")) {
    if (raw.startsWith("diff --git")) out.push({ kind: "file", text: raw.replace(/^diff --git a\/(\S+) b\/.*/, "$1") });
    else if (raw.startsWith("@@")) {
      const m = /@@ -(\d+)(?:,\d+)? \+(\d+)/.exec(raw);
      o = m ? Number(m[1]) : 0;
      n = m ? Number(m[2]) : 0;
      out.push({ kind: "hunk", text: raw });
    } else if (raw.startsWith("+++") || raw.startsWith("---") || raw.startsWith("index ") || raw.startsWith("new file") || raw.startsWith("deleted file")) continue;
    else if (raw.startsWith("+")) out.push({ kind: "add", text: raw.slice(1), new: n++ });
    else if (raw.startsWith("-")) out.push({ kind: "del", text: raw.slice(1), old: o++ });
    else if (raw.startsWith(" ")) out.push({ kind: "ctx", text: raw.slice(1), old: o++, new: n++ });
  }
  return out;
}

const KEYWORDS = /\b(def|class|return|import|from|if|elif|else|for|while|in|not|and|or|with|as|try|except|finally|raise|async|await|lambda|yield|func|package|const|let|var|function|export|type|interface|struct|go|defer|fn|pub|use|impl|match|true|false|True|False|None|null|nil)\b/g;

/** A tiny tokenizer: strings, comments, keywords and numbers, colored from the theme. */
function highlight(text: string) {
  const parts: React.ReactNode[] = [];
  const re = /(#.*$|\/\/.*$)|("(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*'|`[^`]*`)|(\b\d+(?:\.\d+)?\b)|(\b[A-Za-z_]\w*\b)/g;
  let last = 0;
  let m: RegExpExecArray | null;
  let i = 0;
  while ((m = re.exec(text))) {
    if (m.index > last) parts.push(text.slice(last, m.index));
    const [tok] = m;
    if (m[1]) parts.push(<span key={i++} className="text-muted-foreground italic">{tok}</span>);
    else if (m[2]) parts.push(<span key={i++} className="text-status-passed">{tok}</span>);
    else if (m[3]) parts.push(<span key={i++} className="text-status-paused">{tok}</span>);
    else if (KEYWORDS.test(tok)) parts.push(<span key={i++} className="text-status-escalated font-medium">{tok}</span>);
    else parts.push(tok);
    KEYWORDS.lastIndex = 0;
    last = m.index + tok.length;
  }
  if (last < text.length) parts.push(text.slice(last));
  return parts;
}

const rowClass = { add: "bg-diff-add", del: "bg-diff-del", ctx: "", hunk: "bg-muted text-muted-foreground", file: "bg-secondary font-semibold" };

export function DiffView({ diff }: { diff: string }) {
  const [mode, setMode] = useState<"unified" | "split">("unified");
  const lines = useMemo(() => parse(diff), [diff]);
  if (!diff.trim()) return <p className="text-sm text-muted-foreground">No changes.</p>;
  return (
    <div className="space-y-2" data-testid="diff">
      <div className="flex gap-1">
        <Button size="sm" variant={mode === "unified" ? "secondary" : "ghost"} onClick={() => setMode("unified")}>Unified</Button>
        <Button size="sm" variant={mode === "split" ? "secondary" : "ghost"} onClick={() => setMode("split")}>Split</Button>
      </div>
      <div className="max-h-[480px] overflow-auto rounded-md border font-mono text-xs">
        {mode === "unified" ? (
          <table className="w-full border-collapse">
            <tbody>
              {lines.map((l, i) => (
                <tr key={i} className={rowClass[l.kind]}>
                  <td className="w-10 select-none px-1 text-right text-muted-foreground">{l.old ?? ""}</td>
                  <td className="w-10 select-none px-1 text-right text-muted-foreground">{l.new ?? ""}</td>
                  <td className="w-4 select-none text-center">{l.kind === "add" ? "+" : l.kind === "del" ? "−" : ""}</td>
                  <td className="whitespace-pre px-1">{l.kind === "file" || l.kind === "hunk" ? l.text : highlight(l.text)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        ) : (
          <SplitRows lines={lines} />
        )}
      </div>
    </div>
  );
}

function SplitRows({ lines }: { lines: Line[] }) {
  const rows: [Line | null, Line | null][] = [];
  let i = 0;
  while (i < lines.length) {
    const l = lines[i];
    if (l.kind === "del") {
      const dels: Line[] = [];
      const adds: Line[] = [];
      while (lines[i]?.kind === "del") dels.push(lines[i++]);
      while (lines[i]?.kind === "add") adds.push(lines[i++]);
      for (let k = 0; k < Math.max(dels.length, adds.length); k++) rows.push([dels[k] ?? null, adds[k] ?? null]);
    } else if (l.kind === "add") rows.push([null, lines[i++]]);
    else rows.push([l, l]), i++;
  }
  const cell = (l: Line | null, side: "old" | "new") => (
    <>
      <td className="w-10 select-none px-1 text-right text-muted-foreground">{l ? (side === "old" ? l.old : l.new) ?? "" : ""}</td>
      <td className={cn("w-1/2 whitespace-pre px-1", l && rowClass[l.kind])}>{l ? (l.kind === "file" || l.kind === "hunk" ? l.text : highlight(l.text)) : ""}</td>
    </>
  );
  return (
    <table className="w-full table-fixed border-collapse">
      <tbody>
        {rows.map(([a, b], k) => (
          <tr key={k}>
            {cell(a, "old")}
            {cell(b, "new")}
          </tr>
        ))}
      </tbody>
    </table>
  );
}
