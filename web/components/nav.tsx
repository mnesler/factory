"use client";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { Activity, BookOpen, Brain, Factory, Gauge, Inbox, KeyRound, Lightbulb, Plus, Rocket, Siren } from "lucide-react";
import { cn } from "@/lib/utils";
import { ThemeToggle } from "./theme-toggle";

const LINKS = [
  { href: "/", label: "Runs", Icon: Activity },
  { href: "/new/", label: "New run", Icon: Plus },
  { href: "/queue/", label: "Queue", Icon: Inbox },
  { href: "/memory/", label: "Memory", Icon: Brain },
  { href: "/lessons/", label: "Lessons", Icon: Lightbulb },
  { href: "/calibration/", label: "Calibration", Icon: Gauge },
  { href: "/releases/", label: "Releases", Icon: Rocket },
  { href: "/incidents/", label: "Incidents", Icon: Siren },
  { href: "/credentials/", label: "Credentials", Icon: KeyRound },
  { href: "/help/", label: "Guide", Icon: BookOpen },
];

export function Nav() {
  const path = usePathname();
  return (
    <header className="sticky top-0 z-20 border-b bg-background/90 backdrop-blur">
      <div className="mx-auto flex h-12 max-w-screen-2xl items-center gap-4 px-4">
        <Link href="/" className="flex items-center gap-2 font-semibold">
          <Factory className="size-5" aria-hidden /> Factory
        </Link>
        <nav className="flex flex-1 items-center gap-1 overflow-x-auto" aria-label="Main">
          {LINKS.map(({ href, label, Icon }) => {
            const active = href === "/" ? path === "/" || path.startsWith("/runs") : path.startsWith(href);
            return (
              <Link
                key={href}
                href={href}
                aria-current={active ? "page" : undefined}
                className={cn(
                  "inline-flex items-center gap-1.5 rounded-md px-2.5 py-1.5 text-sm text-muted-foreground hover:bg-accent hover:text-foreground",
                  active && "bg-accent text-foreground",
                )}
              >
                <Icon className="size-4" aria-hidden />
                {label}
              </Link>
            );
          })}
        </nav>
        <ThemeToggle />
      </div>
    </header>
  );
}
