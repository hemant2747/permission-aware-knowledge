/**
 * instrumentation.ts - Next.js server hooks: a start-up line and server errors in logs/frontend.log.
 *
 * Purpose : register() runs once when the Next.js server starts; it logs which backend the /api proxy
 *           will call. onRequestError() runs when rendering or a Route Handler throws on the server; it logs
 *           the path and the error in the shared format so failures show up next to backend/agent errors.
 * Outcome : log lines only.
 * Used by : Next.js (loaded automatically from the project root).
 * Uses    : lib/log.ts.
 */
import type { Instrumentation } from "next";
import { log } from "./lib/log"; // shared log format

/** Called once per server start. */
export function register(): void {
  if (process.env.NEXT_RUNTIME !== "nodejs") return; // only the Node.js server writes our logs
  // which backend the proxy calls, and the mode (development = next dev, production = next start)
  log.info("server", `Next.js ${process.env.NODE_ENV} server started; /api -> ${process.env.BACKEND_URL ?? "http://127.0.0.1:8010"}`);
}

/** Called for errors thrown while handling a request on the server. */
export const onRequestError: Instrumentation.onRequestError = async (err, request, context) => {
  const message = err instanceof Error ? err.message : String(err); // error text
  log.error("server", `${request.method} ${request.path} (${context.routeType} ${context.routePath}): ${message}`); // one line
};
