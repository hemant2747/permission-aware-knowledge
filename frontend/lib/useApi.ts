"use client";  // client hook: runs in the browser
/**
 * lib/useApi.ts - load JSON from the backend in a component, with reload and optional polling.
 *
 * Purpose : one data-loading pattern for every page: start the request in an effect, put the result into
 *           state only when the request finishes (never synchronously inside the effect), ignore answers that
 *           arrive after the component unmounted or the path changed, and keep the last good data visible
 *           while a refresh is running or fails.
 * Outcome : useApi<T>(path, { pollMs, pollWhile, acceptStatus, auth, enabled }) -> { data, error, reload }
 *             enabled=false   - do not call at all (e.g. admin routes for a non-admin: hooks cannot be skipped)
 *             pollWhile(data) - keep refreshing every pollMs while it returns true (e.g. an evaluation running)
 * Used by : components/DocumentRegister.tsx, components/DocumentReader.tsx, components/AdminConsole.tsx,
 *           components/SystemStatus.tsx.
 * Uses    : lib/api.ts.
 */
import { useCallback, useEffect, useState } from "react";
import { api, ApiError } from "./api"; // backend calls

interface Options<T> {  // used here by useApi
  pollMs?: number; // refresh interval while pollWhile is true
  pollWhile?: (data: T) => boolean; // decides whether to keep polling
  acceptStatus?: number[]; // non-2xx statuses whose body is still wanted
  auth?: boolean; // false = call without the token
  enabled?: boolean; // false = make no request (data stays null)
}

// used by components/AdminConsole.tsx, components/AskDesk.tsx, components/DocumentReader.tsx, components/DocumentRegister.tsx,
//   components/SystemStatus.tsx
export function useApi<T>(path: string, opts: Options<T> = {}) {
  const [data, setData] = useState<T | null>(null); // last good answer
  const [error, setError] = useState<ApiError | Error | null>(null); // last failure (cleared on success)
  const [tick, setTick] = useState(0); // bump to reload
  const { pollMs = 2000, pollWhile, acceptStatus, auth, enabled = true } = opts; // options
  const accept = acceptStatus?.join(","); // stable dependency for the array

  useEffect(() => {  // load (again) whenever the path, the reload counter or the options change
    if (!enabled) return; // nothing to load
    let alive = true; // false once this request is outdated
    // GET through the /api proxy; statuses in accept are not errors
    api<T>(path, { auth, acceptStatus: accept ? accept.split(",").map(Number) : undefined })
      .then((d) => {  // success
        if (!alive) return; // outdated answer
        setData(d); // new data
        setError(null); // recovered
      })
      .catch((e: unknown) => {  // failure
        if (alive) setError(e instanceof Error ? e : new Error(String(e))); // keep old data, show the error
      });
    return () => {  // cleanup: ignore a late answer after the inputs changed
      alive = false; // path changed, reload started or component unmounted
    };
  }, [path, tick, auth, accept, enabled]);  // what triggers a reload

  const reload = useCallback(() => setTick((t) => t + 1), []); // trigger a new request

  const polling = data !== null && pollWhile ? pollWhile(data) : false; // keep refreshing?
  useEffect(() => {  // polling: reload every pollMs while pollWhile(data) is true
    if (!polling) return; // nothing to wait for
    const t = setInterval(() => setTick((n) => n + 1), pollMs); // refresh on a timer
    return () => clearInterval(t); // stop when done, hidden or unmounted
  }, [polling, pollMs]);  // restart the timer when polling starts or stops

  return { data, error, reload }; // what components use
}

/** Error text with the request id, for display. */
// used by components/AdminConsole.tsx, components/AskDesk.tsx, components/DocumentReader.tsx, components/DocumentRegister.tsx,
//   components/SystemStatus.tsx
export function errorText(e: unknown): string {
  // -> a message with the request id to quote
  return e instanceof ApiError ? `${e.message} (request ${e.requestId})` : e instanceof Error ? e.message : String(e);
}
