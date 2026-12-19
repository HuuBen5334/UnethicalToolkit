import type { MouseEvent } from "react";
import { navigate, type Route } from "../lib/router";

const TABS: { route: Route; label: string }[] = [
  { route: "/", label: "Download" },
  { route: "/convert", label: "Convert" },
];

export default function Tabs({ route }: { route: Route }) {
  return (
    <nav className="-mx-6 -mt-6 mb-5 flex border-b border-zinc-200 px-4 dark:border-zinc-800" aria-label="Tool">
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
            className={`-mb-px border-b-2 px-3 py-3 text-sm font-semibold ${
              active
                ? "border-blue-600 text-zinc-900 dark:text-zinc-100"
                : "border-transparent text-zinc-500 hover:text-zinc-800 dark:hover:text-zinc-200"
            }`}
          >
            {t.label}
          </a>
        );
      })}
    </nav>
  );
}
