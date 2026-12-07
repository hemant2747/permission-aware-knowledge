/**
 * lib/api.ts - how the browser talks to the backend.
 *
 * Purpose : every data call goes to /api/... on the Next.js server (app/api/[...path]/route.ts), which
 *           forwards it to the backend. The browser therefore never needs the backend's address and no
 *           CORS is involved. This wrapper adds the bearer token, a request id (so one id can be followed
 *           through logs/frontend.log, logs/backend.log and logs/agent.log) and readable errors.
 * Outcome : api<T>(path, options) -> parsed JSON of type T, or throws ApiError(status, message, requestId).
 *           options: method, body (JSON), auth (false = no token), acceptStatus (non-2xx statuses whose body
 *           the caller wants, e.g. /ready answers 503 with details while the agent is not ready).
 *           A 401 clears the stored token; the session notices and AppShell shows the sign-in page.
 * Used by : lib/session.tsx and every component that loads or changes data.
 * Uses    : lib/session-store.ts (token storage helpers).
 */
import { clearToken, getToken } from "./session-store"; // where the token is kept

/** Error with the HTTP status, the backend's explanation and the request id to quote in a bug report. */
export class ApiError extends Error {
  constructor(  // the three fields every caller can show
    public status: number, // HTTP status (0 = the frontend server could not be reached)
    message: string, // the backend's "detail" text, or a fallback
    public requestId: string, // x-request-id of the failed call
  ) {  // public = also stored as fields of the error
    super(message); // Error.message
  }
}

/** A short random id for x-request-id (12 hex characters, like the Python services). */
export function newRequestId(): string {  // used by lib/stream.ts; used here by api
  return crypto.randomUUID().replace(/-/g, "").slice(0, 12); // 12 hex chars
}

/** Turn FastAPI's error body into one readable sentence. */
export function describe(body: unknown, status: number): string {  // used by lib/stream.ts; used here by api
  if (body && typeof body === "object" && "detail" in body) {  // FastAPI errors carry {"detail": ...}
    const d = (body as { detail: unknown }).detail; // FastAPI puts the reason in "detail"
    if (typeof d === "string") return d; // plain message
    if (Array.isArray(d)) return d.map((e) => e?.msg ?? String(e)).join("; "); // validation errors (422)
  }
  return `Request failed with status ${status}`; // fallback
}

/** Call the backend through the /api proxy. `path` starts with "/", e.g. "/k1/documents". */
// used by app/login/page.tsx, components/AdminConsole.tsx, lib/session.tsx, lib/useApi.ts; used here by describe
export async function api<T>(
  path: string,  // backend path without /api, e.g. "/k1/documents"
  options: { method?: string; body?: unknown; auth?: boolean; acceptStatus?: number[] } = {}, // acceptStatus: e.g. [503] for /ready
): Promise<T> {  // -> the parsed JSON body, or an ApiError
  const rid = newRequestId(); // one id for this call, through all three services
  const headers: Record<string, string> = { "x-request-id": rid }; // always sent
  const token = getToken(); // stored at sign-in
  if (options.auth !== false && token) headers.Authorization = `Bearer ${token}`; // authenticate
  if (options.body !== undefined) headers["Content-Type"] = "application/json"; // JSON body
  let res: Response; // the response
  try {  // network errors become an ApiError with status 0
    res = await fetch(`/api${path}`, {  // through the frontend's /api proxy (same origin: no CORS)
      method: options.method ?? "GET", // GET by default
      headers, // token, request id, content type
      body: options.body === undefined ? undefined : JSON.stringify(options.body), // JSON body
      cache: "no-store", // always fresh: permissions and the index can change at any time
    });
  } catch {  // the frontend server itself is not reachable
    throw new ApiError(0, "The frontend server is not reachable. Is it still running?", rid); // network failure
  }
  const text = await res.text(); // read once
  let body: unknown = null; // parsed body
  try {  // the body may not be JSON (e.g. an HTML error page)
    body = text ? JSON.parse(text) : null; // JSON (all our endpoints return JSON)
  } catch {  // keep going without a body
    body = text; // keep raw text for the error message
  }
  if (res.status === 401 && options.auth !== false && getToken()) clearToken(); // expired or invalid: sign in again
  if (options.acceptStatus?.includes(res.status)) return body as T; // caller wants this body too (e.g. "not ready")
  if (!res.ok) throw new ApiError(res.status, describe(body, res.status), res.headers.get("x-request-id") ?? rid); // readable error
  return body as T; // success
}
