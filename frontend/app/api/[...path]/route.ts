/**
 * app/api/[...path]/route.ts - the frontend server's proxy to the backend.
 *
 * Purpose : the browser calls /api/<anything>; this Route Handler forwards it to BACKEND_URL/<anything>
 *           (default http://127.0.0.1:8010) and returns the answer unchanged - streamed, so the Server-Sent
 *           Events of /k1/ask/stream reach the browser step by step. Why a proxy instead of calling
 *           the backend from the browser:
 *             * the backend can stay on 127.0.0.1 - only the frontend's port is exposed to browsers;
 *             * no CORS configuration is needed;
 *             * every call gets one log line in logs/frontend.log with the same request id the backend and
 *               the agent service log (x-request-id is passed through).
 *           Only the headers the backend needs are forwarded (Authorization, Content-Type, x-request-id);
 *           cookies and other browser headers are dropped. Only the public areas of the backend are
 *           reachable (/k1, /auth, /ready, /health, /metrics) - not its /docs or anything added later.
 * Outcome : GET/POST /api/k1/documents -> GET/POST BACKEND_URL/k1/documents, etc. 502 when the backend is down.
 * Used by : lib/api.ts (every browser data call).
 * Uses    : lib/log.ts. Settings: BACKEND_URL, BACKEND_TIMEOUT_MS (from the shared .env via start-all.*).
 */
import type { NextRequest } from "next/server";
import { log } from "@/lib/log"; // shared log format

// used here by proxy
const BACKEND_URL = (process.env.BACKEND_URL ?? "http://127.0.0.1:8010").replace(/\/+$/, ""); // no trailing slash
// used here by proxy
const TIMEOUT_MS = Number(process.env.BACKEND_TIMEOUT_MS ?? 330_000); // a bit longer than the backend's agent timeout
// used here by proxy
const FORWARD = ["authorization", "content-type", "x-request-id"]; // request headers the backend needs
// used here by proxy
const ALLOWED = new Set(["k1", "auth", "ready", "health", "metrics"]); // backend areas the browser may reach

/** Forward one request to the backend and stream the answer back. */
async function proxy(request: NextRequest, ctx: RouteContext<"/api/[...path]">): Promise<Response> {
  const { path } = await ctx.params; // ["k1", "documents"]
  // only the public API areas, and no "." / ".." segments
  if (!ALLOWED.has(path[0]) || path.some((p) => p === ".." || p === ".")) {
    return Response.json({ detail: "Not found" }, { status: 404 }); // only the public API, no path tricks
  }
  const target = `${BACKEND_URL}/${path.map(encodeURIComponent).join("/")}${request.nextUrl.search}`; // keep the query
  const rid = request.headers.get("x-request-id") ?? crypto.randomUUID().replace(/-/g, "").slice(0, 12); // trace id
  const headers = new Headers({ "x-request-id": rid }); // always pass the id
  for (const h of FORWARD) {  // copy the allowed headers
    const v = request.headers.get(h); // header from the browser
    if (v && h !== "x-request-id") headers.set(h, v); // forward it
  }
  const t0 = performance.now(); // start timer
  const label = `rid=${rid} ${request.method} /${path.join("/")}`; // log prefix
  try {  // network errors and timeouts are answered below
    const body = request.method === "GET" || request.method === "HEAD" ? undefined : await request.arrayBuffer(); // raw body
    const res = await fetch(target, {  // forward to the backend
      method: request.method, // same method
      headers, // filtered headers
      body, // same body
      cache: "no-store", // never cache API data on the frontend server
      signal: AbortSignal.timeout(TIMEOUT_MS), // give up eventually
    });
    log.info("proxy", `${label} ${res.status} ${(performance.now() - t0).toFixed(1)}ms`); // one line per call
    const out = new Headers({ "x-request-id": res.headers.get("x-request-id") ?? rid }); // id back to the browser
    const type = res.headers.get("content-type"); // JSON normally, text/event-stream for streamed answers
    if (type) out.set("content-type", type); // keep it
    if (type?.startsWith("text/event-stream")) {  // a streamed answer
      out.set("cache-control", "no-cache, no-transform"); // no-transform: never compressed (= buffered) on the way
      out.set("x-accel-buffering", "no"); // and not buffered by a reverse proxy in front of this server
    }
    const retry = res.headers.get("retry-after"); // 429 from the rate limit
    if (retry) out.set("retry-after", retry); // tell the browser when to try again
    return new Response(res.body, { status: res.status, headers: out }); // stream the body through
  } catch (err) {  // the backend could not be reached in time
    const timedOut = err instanceof Error && err.name === "TimeoutError"; // AbortSignal.timeout fired
    log.error("proxy", `${label} failed after ${(performance.now() - t0).toFixed(1)}ms: ${String(err)}`); // the reason
    const detail = timedOut  // timeout or connection error
      ? "The backend took too long to answer." // timeout
      : `The backend is not reachable at ${BACKEND_URL}. Check logs/backend.log, or start it with ./start-all.sh.`; // down
    // 504 for a timeout, 502 otherwise; the request id goes back to the browser
    return Response.json({ detail, request_id: rid }, { status: timedOut ? 504 : 502, headers: { "x-request-id": rid } });
  }
}

export { proxy as GET, proxy as POST }; // the backend only uses GET and POST
