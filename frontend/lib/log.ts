/**
 * lib/log.ts - server-side log lines in the same format as the backend and the agent service.
 *
 * Purpose : the three logs line up when read side by side, and grep for a request id finds it everywhere:
 *             2026-12-06 11:02:13,095 INFO  [frontend] proxy: rid=7f3a9c01d2e4 POST /k1/ask 200 470.2ms
 *             2026-12-06 11:02:13,102 INFO  [backend] api: rid=7f3a9c01d2e4 user=carol POST /k1/ask 200 455.1ms
 *             2026-12-06 11:02:13,481 INFO  [agent] api: rid=7f3a9c01d2e4 POST /v1/ask 200 412.8ms
 *           Lines go to stdout/stderr; start-all.sh / start-all.ps1 append them to logs/frontend.log.
 * Outcome : log.info(logger, message), log.warn(...), log.error(...).
 * Used by : app/api/[...path]/route.ts (one line per proxied call), instrumentation.ts (start-up, errors).
 * Note    : server-only (never imported by "use client" files).
 */
// used here by write
type Level = "INFO" | "WARN" | "ERROR"; // levels used here (Python prints WARNING as "WARNI" with %-5s; WARN is close)

/** Local time as "YYYY-MM-DD HH:MM:SS,mmm" - the format Python's logging uses for %(asctime)s. */
function stamp(d = new Date()): string {  // used here by write
  const p = (n: number, w = 2) => String(n).padStart(w, "0"); // zero padding
  return (  // "2026-12-07 17:49:02,123" - the same format as the Python services' logs
    `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ` + // date
    `${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())},${p(d.getMilliseconds(), 3)}` // time,ms
  );
}

/** Write one line: timestamp, level padded to 5, [frontend], logger name, message. */
function write(level: Level, logger: string, message: string): void {  // used here by log
  const line = `${stamp()} ${level.padEnd(5)} [frontend] ${logger}: ${message}`; // same shape as Python's FORMAT
  if (level === "ERROR") console.error(line); // stderr
  else console.log(line); // stdout
}

export const log = {  // used by app/api/[...path]/route.ts, instrumentation.ts; used here by write
  info: (logger: string, message: string) => write("INFO", logger, message), // normal events
  warn: (logger: string, message: string) => write("WARN", logger, message), // degraded but working
  error: (logger: string, message: string) => write("ERROR", logger, message), // failures
};
