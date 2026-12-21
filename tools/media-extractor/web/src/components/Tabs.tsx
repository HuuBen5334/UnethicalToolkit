import type { MouseEvent } from "react";
import { navigate, type Route } from "../lib/router";

const TABS: { route: Route; label: string }[] = [
  { route: "/", label: "Download" },
  { route: "/convert", label: "Convert" },
];

export default function Tabs({ route }: { route: Route }) {
  return (
    <nav className="flex gap-1" aria-label="Tool">
      {TABS.map((t) => {
        const active = route === t.route;
        return (
          <a
            key={t.route}
            href={t.route}
            aria-current={active ? "page" : undefined}
            onClick={(e: MouseEvent) => {
              if (e.metaKey || e.ctrlKey || e.shiftKey || e.button !== 0) return;
              e.preventDefault();
              navigate(t.route);
            }}
            className={`rounded-2 px-2.5 py-1 transition-colors ${
              active ? "bg-sunken font-semibold text-ink-1" : "text-ink-2 hover:bg-hover hover:text-ink-1"
            }`}
          >
            {t.label}
          </a>
        );
      })}
    </nav>
  );
}
