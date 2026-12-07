"use client";
/**
 * components/AskDesk.tsx - the Ask page: the user's scope, the question box, and the answers of this visit.
 *
 * Purpose : ask a question and watch K1 work: the answer streams in over Server-Sent Events (lib/stream.ts),
 *           every graph step appears as it finishes, then the answer arrives with its numbered sources in the
 *           margin. Each exchange keeps a short receipt: how long it took, whether the answer was reused from the
 *           cache for the same access level, and the audit receipt (the hash of the audit entry an admin can
 *           verify). Answers of this visit stay on the page, newest first, so the same question can be compared
 *           across users in two tabs.
 * Outcome : scope line, question form with sample questions, list of exchanges.
 * Used by : app/page.tsx.
 * Uses    : lib/stream.ts (askStream), lib/useApi.ts (the user's documents for the margin notes),
 *           lib/session.tsx, components/ScopeLine.tsx, components/StepLedger.tsx, components/AnswerView.tsx.
 */
import { useEffect, useMemo, useRef, useState } from "react";
import { ms, shortHash } from "@/lib/format"; // wording
import { useSession } from "@/lib/session"; // the signed-in user
import { askStream } from "@/lib/stream"; // streaming question
import type { AskResponse, DocumentRow, StepEvent } from "@/lib/types"; // payloads
import { errorText, useApi } from "@/lib/useApi"; // data loading
import AnswerView from "./AnswerView"; // answer + margin notes
import ScopeLine from "./ScopeLine"; // permission scope
import StepLedger from "./StepLedger"; // graph steps

const TRIES = [  // used here by AskDesk
  "How many days of annual leave do full-time employees get?", // public HR policy
  "What is the maximum enterprise value approved for Project Falcon?", // restricted: CFO yes, intern no
  "When are team lunches held?", // a page with a prompt injection in it
  "Who is the fire warden for the London office?", // contact details: redacted unless on-call or HR
  "What is the cloud spend cap for Q3?", // finance only
  "What should I do when Kafka consumer lag exceeds the threshold?", // engineering runbook
];

interface Exchange {  // used here by AskDesk
  id: string; // unique per question on this page
  query: string; // the question
  steps: StepEvent[]; // graph steps so far
  running: boolean; // still streaming
  response?: AskResponse; // the answer
  error?: string; // why it failed
  ms?: number; // time to answer, measured in the browser
}

export default function AskDesk() {  // used by app/page.tsx
  const { user } = useSession(); // signed in (Protected guarantees it)
  const docsQ = useApi<{ documents: DocumentRow[] }>("/k1/documents"); // the user's documents
  const docs = useMemo(() => new Map((docsQ.data?.documents ?? []).map((d) => [d.doc_id, d])), [docsQ.data]); // by id
  const [query, setQuery] = useState(""); // the question box
  const [exchanges, setExchanges] = useState<Exchange[]>([]); // newest first
  const counter = useRef(0); // exchange ids
  const abort = useRef<AbortController | null>(null); // the running request

  useEffect(() => () => abort.current?.abort(), []); // stop streaming when leaving the page

  const busy = exchanges.some((e) => e.running); // one question at a time

  /** Update one exchange by id. */
  function patch(id: string, change: Partial<Exchange> | ((e: Exchange) => Partial<Exchange>)) {
    setExchanges((all) => all.map((e) => (e.id === id ? { ...e, ...(typeof change === "function" ? change(e) : change) } : e)));
  }

  async function ask(text: string) {
    const q = text.trim(); // without surrounding spaces
    if (q.length < 2 || busy) return; // nothing to ask, or already asking
    const id = `q${++counter.current}`; // new exchange
    setExchanges((all) => [{ id, query: q, steps: [], running: true }, ...all]); // newest first
    setQuery(""); // ready for the next question
    abort.current = new AbortController(); // cancel on unmount
    const t0 = performance.now(); // start timer
    try {
      const response = await askStream(q, {
        signal: abort.current.signal, // cancellation
        onStep: (step) => patch(id, (e) => ({ steps: [...e.steps, step] })), // progress
      });
      patch(id, { response, running: false, ms: performance.now() - t0 }); // done
    } catch (e) {
      if (abort.current?.signal.aborted) return; // left the page
      patch(id, { error: errorText(e), running: false }); // show why
    }
  }

  if (!user) return null; // Protected shows the sign-in message

  return (
    <>
      <ScopeLine user={user} />
      <form
        className="ask"
        onSubmit={(ev) => {
          ev.preventDefault(); // no page reload
          void ask(query); // ask
        }}
      >
        <label className="ask-label" htmlFor="question">
          What do you need to know?
        </label>
        <textarea
          id="question"
          className="ask-input"
          rows={2}
          maxLength={2000}
          value={query}
          placeholder="Ask about a policy, a process, a number…"
          onChange={(ev) => setQuery(ev.target.value)}
          onKeyDown={(ev) => {
            if (ev.key === "Enter" && !ev.shiftKey) {
              ev.preventDefault(); // Enter asks; Shift+Enter makes a new line
              void ask(query); // ask
            }
          }}
        />
        <button type="submit" className="button-primary" disabled={busy || query.trim().length < 2}>
          {busy ? "Answering…" : "Ask"}
        </button>
        <p className="ask-hint">Enter asks, Shift+Enter starts a new line. Answers use only documents you can read.</p>
      </form>
      <ul className="tries" aria-label="Sample questions">
        {TRIES.map((t) => (
          <li key={t}>
            <button type="button" className="try" disabled={busy} onClick={() => void ask(t)}>
              {t}
            </button>
          </li>
        ))}
      </ul>

      {exchanges.length > 0 && (
        <div className="exchanges">
          {exchanges.map((e) => (
            <article key={e.id} className="exchange" aria-busy={e.running}>
              <p className="question">{e.query}</p>
              {e.running && <StepLedger steps={e.steps} running />}
              {e.error && <p className="notice notice-error">{e.error}</p>}
              {e.response && <AnswerView id={e.id} response={e.response} docs={docs} />}
              {e.response && (
                <>
                  <p className="receipt">
                    {e.ms !== undefined && <span>Answered in {ms(e.ms)}</span>}
                    {e.response.cached && <span>Reused a recent answer given to someone with the same access</span>}
                    <span>
                      Audit receipt <span className="receipt-hash">{shortHash(e.response.audit_hash)}</span>
                    </span>
                  </p>
                  {e.steps.length > 0 && (
                    <details className="details">
                      <summary className="details-summary">How this answer was checked</summary>
                      <StepLedger steps={e.steps} running={false} />
                    </details>
                  )}
                </>
              )}
            </article>
          ))}
        </div>
      )}
    </>
  );
}
