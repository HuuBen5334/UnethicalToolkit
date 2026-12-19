import { useEffect, useState } from "react";

// A few pages don't justify a router dependency: pushState + popstate is enough.
// The local server (and Vite) serve index.html for every path.

export type Route = "/" | "/convert";

function current(): Route {
  const p = window.location.pathname.replace(/\/+$/, "");
  return p === "/convert" ? "/convert" : "/";
}

export function navigate(to: Route): void {
  if (to !== current()) window.history.pushState(null, "", to);
  window.dispatchEvent(new PopStateEvent("popstate"));
}

export function useRoute(): Route {
  const [route, setRoute] = useState<Route>(current);
  useEffect(() => {
    const onPop = () => setRoute(current());
    window.addEventListener("popstate", onPop);
    return () => window.removeEventListener("popstate", onPop);
  }, []);
  return route;
}
