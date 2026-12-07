/**
 * lib/stream.ts - ask a question over Server-Sent Events and report each graph step as it finishes.
 *
 * Purpose : EventSource only supports GET without headers, but the question needs POST and a bearer token, so
 *           this reads the SSE stream from fetch() by hand: split the bytes into messages at blank lines, read
 *           the "event:" and "data:" fields, and call back per event. The UI then shows "Searching documents you
 *           can access", "Re-checking permissions", ... while the graph runs, and the answer at the end.
 * Outcome : askStream(query, { onStep, signal }) -> the final AskResponse, or throws ApiError (HTTP error before
 *           the stream started, an "error" event, or a stream that ended without an answer).
 * Used by : components/AskDesk.tsx.
 * Uses    : lib/api.ts (ApiError, newRequestId, describe), lib/session-store.ts (token).
 */
import { ApiError, describe, newRequestId } from "./api"; // errors and request ids
import { clearToken, getToken } from "./session-store"; // bearer token
import type { AskResponse, StepEvent } from "./types"; // payloads

interface Handlers {  // used here by askStream
  onStep?: (step: StepEvent) => void; // one call per finished graph node
  signal?: AbortSignal; // cancel the request (component unmounted, new question)
}

/** Parse one SSE message ("event: x\ndata: {...}") into its event name and JSON data. */
function parseMessage(raw: string): { event: string; data: unknown } | null {  // used here by askStream
  let event = "message"; // SSE default event name
  const data: string[] = []; // data lines (may be several)
  for (const line of raw.split("\n")) {  // an SSE message is "event: x" and "data: {...}" lines
    if (line.startsWith("event:")) event = line.slice(6).trim(); // event name
    else if (line.startsWith("data:")) data.push(line.slice(5).trimStart()); // payload line
  }
  if (data.length === 0) return null; // comment or keep-alive
  try {  // the data part is JSON
    return { event, data: JSON.parse(data.join("\n")) }; // our payloads are JSON
  } catch {  // not JSON: keep the raw text
    return { event, data: data.join("\n") }; // keep raw text
  }
}

/** POST /k1/ask/stream and resolve with the final answer. */
// used by components/AskDesk.tsx
export async function askStream(query: string, { onStep, signal }: Handlers = {}): Promise<AskResponse> {
  const rid = newRequestId(); // one id through all three services
  const headers: Record<string, string> = { "Content-Type": "application/json", "x-request-id": rid }; // JSON body
  const token = getToken(); // stored at sign-in
  if (token) headers.Authorization = `Bearer ${token}`; // authenticate
  let res: Response; // the response
  try {  // network errors become an ApiError with status 0
    // POST through the /api proxy, with the token; never cached
    res = await fetch("/api/k1/ask/stream", { method: "POST", headers, body: JSON.stringify({ query }), signal, cache: "no-store" });
  } catch (e) {  // the frontend server is not reachable
    if (signal?.aborted) throw e; // cancelled on purpose: let the caller ignore it
    throw new ApiError(0, "The frontend server is not reachable. Is it still running?", rid); // network failure
  }
  const responseRid = res.headers.get("x-request-id") ?? rid; // the id the services logged
  if (!res.ok || !res.body) {  // an HTTP error before the stream started
    const text = await res.text(); // error body (JSON from FastAPI)
    let body: unknown = text; // parsed below
    try {  // its body explains why
      body = JSON.parse(text); // {"detail": "..."}
    } catch {  // no JSON body
      /* plain text */
    }
    if (res.status === 401) clearToken(); // expired: sign in again
    throw new ApiError(res.status, describe(body, res.status), responseRid); // readable error (429, 503, ...)
  }
  const reader = res.body.pipeThrough(new TextDecoderStream()).getReader(); // text chunks
  let buffer = ""; // incomplete message
  for (;;) {  // read the stream chunk by chunk until it ends
    const { value, done } = await reader.read(); // next chunk
    if (done) break; // stream ended
    buffer += value.replace(/\r\n/g, "\n"); // normalise line endings
    let cut: number; // end of the next complete message
    while ((cut = buffer.indexOf("\n\n")) >= 0) {  // one complete message per blank line
      const msg = parseMessage(buffer.slice(0, cut)); // one message
      buffer = buffer.slice(cut + 2); // rest
      if (!msg) continue; // nothing in it
      if (msg.event === "step") onStep?.(msg.data as StepEvent); // progress
      else if (msg.event === "answer") return msg.data as AskResponse; // done
      // the backend could not finish the stream
      else if (msg.event === "error") throw new ApiError(502, "The answer could not be completed. Try again.", responseRid);
    }
  }
  throw new ApiError(502, "The answer stream ended early. Try again.", responseRid); // no answer event
}
