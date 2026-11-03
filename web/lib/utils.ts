import { clsx, type ClassValue } from "clsx";
import { twMerge } from "tailwind-merge";

export function cn(...inputs: ClassValue[]) {
  return twMerge(clsx(inputs));
}

export function shortSha(sha?: string | null) {
  return sha ? sha.slice(0, 10) : "";
}

export function duration(start?: string | null, end?: string | null) {
  if (!start) return "";
  const ms = (end ? new Date(end).getTime() : Date.now()) - new Date(start).getTime();
  const s = Math.max(0, Math.round(ms / 1000));
  if (s < 60) return `${s}s`;
  const m = Math.floor(s / 60);
  if (m < 60) return `${m}m ${s % 60}s`;
  return `${Math.floor(m / 60)}h ${m % 60}m`;
}

export function runHref(id: string) {
  return `/runs/?id=${encodeURIComponent(id)}`;
}

/** Local date and time, e.g. "Oct 18, 9:29 PM"; the year is added when it is not this year. */
export function dateTime(at?: string | null) {
  if (!at) return "";
  const d = new Date(at);
  const year = d.getFullYear() === new Date().getFullYear() ? undefined : "numeric";
  return d.toLocaleString(undefined, { year, month: "short", day: "numeric", hour: "numeric", minute: "2-digit" });
}

export function ago(at?: string | null) {
  if (!at) return "";
  const s = Math.max(0, Math.round((Date.now() - new Date(at).getTime()) / 1000));
  if (s < 60) return `${s}s ago`;
  if (s < 3600) return `${Math.floor(s / 60)}m ago`;
  if (s < 86400) return `${Math.floor(s / 3600)}h ago`;
  return `${Math.floor(s / 86400)}d ago`;
}

/** Fill an editor link template ({path}, optional {line}) for an absolute path; with no line, `:{line}` is dropped. */
export function editorHref(template: string, path: string, line?: number | null) {
  const slashed = path.replaceAll("\\", "/"); // a Windows path (backslashes) becomes forward slashes
  const p = slashed.startsWith("/") ? slashed : `/${slashed}`;
  const t = line == null ? template.replace(/:?\{line\}/, "") : template.replace("{line}", String(line));
  return t.replace("{path}", encodeURI(p));
}

/** A token count in short decimal form: 131072 → "131K", 1048576 → "1.05M". */
export function tokens(n?: number | null) {
  if (n == null) return "—";
  if (n >= 1e6) return `${+(n / 1e6).toFixed(2)}M`;
  return n >= 1e3 ? `${Math.round(n / 1e3)}K` : String(n);
}

/** USD, with cents; under a cent shows as "<$0.01" so a cheap run is not mistaken for a free one. */
export function usd(n?: number | null) {
  if (n == null) return "";
  return n > 0 && n < 0.01 ? "<$0.01" : `$${n.toFixed(2)}`;
}
