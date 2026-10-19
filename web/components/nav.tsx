"use client";
import Link from "next/link";
import { usePathname } from "next/navigation";
import {
  Activity, BookOpen, Brain, ChevronDown, Factory, Gauge, Inbox, Lightbulb, Menu, Plus, Rocket, Server, Settings, Siren, X,
} from "lucide-react";
import { useEffect, useState } from "react";
import { cn } from "@/lib/utils";
import { ThemeToggle } from "./theme-toggle";

type Item = { href: string; label: string; Icon: typeof Activity };

const GROUPS: { title: string; items: Item[] }[] = [
  {
    title: "Work",
    items: [
      { href: "/", label: "Runs", Icon: Activity },
      { href: "/new/", label: "New run", Icon: Plus },
      { href: "/queue/", label: "Queue", Icon: Inbox },
    ],
  },
  {
    title: "Delivery",
    items: [
      { href: "/releases/", label: "Releases", Icon: Rocket },
      { href: "/incidents/", label: "Incidents", Icon: Siren },
    ],
  },
  {
    title: "Learning",
    items: [
      { href: "/memory/", label: "Memory", Icon: Brain },
      { href: "/lessons/", label: "Lessons", Icon: Lightbulb },
      { href: "/calibration/", label: "Calibration", Icon: Gauge },
      { href: "/providers/", label: "Providers", Icon: Server },
    ],
  },
];
const FOOTER: Item[] = [
  { href: "/settings/", label: "Settings", Icon: Settings },
  { href: "/help/", label: "Guide", Icon: BookOpen },
];

const COLLAPSED_KEY = "factory-nav-collapsed";

function NavLink({ href, label, Icon, path, onNavigate }: Item & { path: string; onNavigate: () => void }) {
  const active = href === "/" ? path === "/" || path.startsWith("/runs") : path.startsWith(href);
  return (
    <Link
      href={href}
      onClick={onNavigate}
      aria-current={active ? "page" : undefined}
      className={cn(
        "flex items-center gap-2 rounded-md px-2.5 py-1.5 text-sm text-muted-foreground hover:bg-accent hover:text-foreground",
        active && "bg-accent font-medium text-foreground",
      )}
    >
      <Icon className="size-4" aria-hidden />
      {label}
    </Link>
  );
}

/**
 * Left-hand navigation: pages grouped into menus that fold away (remembered per browser), with Settings and the
 * Guide at the bottom. Below the md breakpoint it is a drawer behind a top bar's menu button.
 */
export function Nav() {
  const path = usePathname();
  const [open, setOpen] = useState(false);
  const [collapsed, setCollapsed] = useState<string[]>([]);
  useEffect(() => {
    try {
      setCollapsed(JSON.parse(localStorage.getItem(COLLAPSED_KEY) ?? "[]"));
    } catch {}
  }, []);
  const toggle = (title: string) => {
    const next = collapsed.includes(title) ? collapsed.filter((t) => t !== title) : [...collapsed, title];
    setCollapsed(next);
    try {
      localStorage.setItem(COLLAPSED_KEY, JSON.stringify(next));
    } catch {}
  };
  const close = () => setOpen(false);
  return (
    <>
      <header className="sticky top-0 z-30 flex h-12 items-center gap-2 border-b bg-background/90 px-4 backdrop-blur md:hidden">
        <button type="button" className="rounded-md p-1.5 hover:bg-accent" onClick={() => setOpen(true)} aria-label="Open menu">
          <Menu className="size-5" />
        </button>
        <Link href="/" className="flex items-center gap-2 font-semibold"><Factory className="size-5" aria-hidden /> Factory</Link>
      </header>
      {open && <div className="fixed inset-0 z-40 bg-black/40 md:hidden" onClick={close} aria-hidden />}
      <aside
        className={cn(
          "fixed inset-y-0 left-0 z-50 flex w-56 shrink-0 flex-col border-r bg-background transition-transform md:sticky md:top-0 md:z-auto md:h-screen md:translate-x-0",
          // Closed, the drawer is also invisible so its links leave the tab order; md and up always show it.
          open ? "translate-x-0" : "invisible -translate-x-full md:visible",
        )}
      >
        <div className="flex h-12 items-center justify-between px-4">
          <Link href="/" onClick={close} className="flex items-center gap-2 font-semibold">
            <Factory className="size-5" aria-hidden /> Factory
          </Link>
          <button type="button" className="rounded-md p-1 hover:bg-accent md:hidden" onClick={close} aria-label="Close menu">
            <X className="size-4" />
          </button>
        </div>
        <nav className="flex flex-1 flex-col gap-3 overflow-y-auto px-2 pb-2" aria-label="Main">
          {GROUPS.map((g) => {
            const shut = collapsed.includes(g.title);
            return (
              <div key={g.title}>
                <button
                  type="button" onClick={() => toggle(g.title)} aria-expanded={!shut}
                  className="flex w-full items-center justify-between px-2.5 py-1 text-xs font-semibold uppercase tracking-wide text-muted-foreground hover:text-foreground"
                >
                  {g.title}
                  <ChevronDown className={cn("size-3.5 transition-transform", shut && "-rotate-90")} aria-hidden />
                </button>
                {!shut && (
                  <div className="mt-0.5 space-y-0.5">
                    {g.items.map((i) => <NavLink key={i.href} {...i} path={path} onNavigate={close} />)}
                  </div>
                )}
              </div>
            );
          })}
          <div className="mt-auto space-y-0.5 border-t pt-2">
            {FOOTER.map((i) => <NavLink key={i.href} {...i} path={path} onNavigate={close} />)}
          </div>
        </nav>
        <div className="flex items-center justify-between border-t px-4 py-2 text-xs text-muted-foreground">
          Theme <ThemeToggle />
        </div>
      </aside>
    </>
  );
}
