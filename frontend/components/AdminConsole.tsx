"use client";  // client component: buttons, polling, state
/**
 * components/AdminConsole.tsx - the Admin page: index, safety counters, the audit chain and the evaluation.
 *
 * Purpose : what an administrator needs to run K1 and to show it is safe:
 *             Index       documents, passages, index version, embeddings, knowledge graph; re-index changed
 *                         documents or rebuild everything
 *             Safety      post-filter denials (must stay 0: a non-zero value means the search filter let something
 *                         through and the second check caught it), revoked documents, the semantic cache
 *             Audit chain verify the hash chain; the newest entries with what was cited, hidden and flagged
 *                         (ids and reasons only - the audit log never stores questions or answers)
 *             Evaluation  run the quality and security suites; the hard gates (no ACL leak, no injection, full PII
 *                         redaction) and the numbers behind them, including the injection ablation
 *           Non-admins see an explanation instead (the backend answers 403 to them anyway).
 * Outcome : four sections; buttons call the admin routes and refresh what they changed.
 * Used by : app/admin/page.tsx.
 * Uses    : lib/api.ts, lib/useApi.ts, lib/session.tsx, lib/format.ts, lib/types.ts.
 */
import { useState } from "react";
import { api } from "@/lib/api"; // actions
import { ms, percent, shortHash, when } from "@/lib/format"; // wording
import { useSession } from "@/lib/session"; // is_admin
import type { AdminStats, AuditEntry, EvalStatus } from "@/lib/types"; // payloads
import { errorText, useApi } from "@/lib/useApi"; // data loading

/** A label/value list. */
function KV({ rows }: { rows: [string, React.ReactNode][] }) {  // used here by AdminConsole
  return (  // the list
    <dl className="kv">{/* definition list */}
      {rows.map(([k, v]) => (  // each label/value pair
        <div key={k} style={{ display: "contents" }}>{/* the wrapper does not create a box (grid layout of the list) */}
          <dt className="kv-key">{k}</dt>{/* label */}
          <dd className="kv-value">{v}</dd>{/* value */}
        </div>
      ))}
    </dl>
  );
}

/** "Passed" in green or "Failed" in red, with the words (colour is never the only signal). */
// used here by AdminConsole
function Verdict({ ok, yes = "Passed", no = "Failed" }: { ok: boolean; yes?: string; no?: string }) {
  // green "Passed" / red "Failed", with the words
  return <span className={ok ? "verdict verdict-good" : "verdict verdict-bad"}>{ok ? yes : no}</span>;
}

/** What happened to one question, from its audit entry. */
function outcome(e: AuditEntry): string {  // used here by AdminConsole
  if (e.event_type === "k1.answer.cached") return "Answered from the cache"; // reused
  return e.payload.refused ? "Refused" : "Answered"; // normal answer or refusal
}

export default function AdminConsole() {  // used by app/admin/page.tsx
  const { user } = useSession(); // signed in (Protected guarantees it)
  const admin = user?.is_admin === true; // only admins load anything
  const stats = useApi<AdminStats>("/k1/admin/stats", { enabled: admin }); // index, graph, cache, safety
  const recent = useApi<{ entries: AuditEntry[] }>("/k1/admin/audit/recent?n=15", { enabled: admin }); // audit
  const evalQ = useApi<EvalStatus>("/k1/admin/eval", { enabled: admin, pollMs: 1000, pollWhile: (d) => d.running }); // eval
  const [busy, setBusy] = useState<string | null>(null); // action in progress
  const [message, setMessage] = useState<{ ok: boolean; text: string } | null>(null); // result of the last action

  if (!admin) {  // not an administrator
    return (  // explanation instead of the console
      <div className="empty">{/* empty-state box */}
        <p>{/* one paragraph */}
          {/* what this page is for ... */}
          <strong>Only administrators can open this page.</strong> It manages the index and shows the audit log. Sign
          in as frank (security, administrator) to try it on a local setup.{/* ... and who can open it locally */}
        </p>
      </div>
    );
  }

  /** Run one admin action, show its result, refresh the affected data. */
  async function run(name: string, action: () => Promise<string>, after: () => void) {
    setBusy(name); // disable buttons
    setMessage(null); // clear the old result
    try {  // the action may fail
      setMessage({ ok: true, text: await action() }); // success sentence
    } catch (e) {  // failed
      setMessage({ ok: false, text: errorText(e) }); // failure
    } finally {  // in every case
      setBusy(null); // enable buttons
      after(); // reload what changed
    }
  }

  const s = stats.data; // admin stats
  const entries = recent.data?.entries ?? []; // newest first
  const ev = evalQ.data; // evaluation status
  const report = ev?.report ?? null; // last report

  return (  // the Admin page
    <>{/* siblings without a wrapper */}
      <div className="page-head">{/* heading row */}
        <div>{/* title + introduction */}
          <h1 className="page-title">Admin</h1>{/* the page heading */}
          {/* what an administrator does here */}
          <p className="page-lede">Keep the index current, check that the permission filter holds, and prove it.</p>
        </div>
      </div>
      {/* the result of the last action */}
      {message && <p className={message.ok ? "notice notice-ok" : "notice notice-error"}>{message.text}</p>}
      {stats.error && <p className="notice notice-error">{errorText(stats.error)}</p>}{/* stats could not be loaded */}

      <div className="panels">{/* two panels side by side */}
        <section className="panel" aria-labelledby="h-index">{/* index panel */}
          <h2 className="section-title" id="h-index">{/* heading */}
            Index{/* heading text */}
          </h2>
          {s && (  // once loaded
            <KV  // the index numbers
              rows={[  // label/value rows
                ["Documents", s.index.documents],  // documents indexed
                ["Passages", s.index.chunks],  // passages (chunks)
                ["Index version", s.index.version],  // grows with every write (part of the cache key)
                ["Embeddings", s.index.fingerprint ?? "not built"],  // embeddings that built the index
                // knowledge graph size, or "off"
                ["Knowledge graph", s.graph.nodes !== undefined ? `${s.graph.nodes} entities, ${s.graph.edges} relations` : "off"],
                ["Chunking", String(s.config.chunking ?? "")],  // chunking strategy
                ["Retrieval", String(s.config.retrieval ?? "")],  // retrieval mode + reranker
              ]}
            />
          )}
          <div className="button-row">{/* the index buttons */}
            <button  // re-index what changed
              type="button"  // not a form submit
              className="button-primary"  // primary style
              disabled={busy !== null}  // one action at a time
              onClick={() =>  // on click
                run(  // run it as an admin action
                  "ingest",  // its name (shows progress on this button)
                  async () => {  // the action
                    // POST /k1/admin/ingest without force: only new or changed documents
                    const r = await api<{ stats: Record<string, number> }>("/k1/admin/ingest", { method: "POST", body: { force: false } });
                    // the result sentence
                    return `Re-indexed ${r.stats.indexed} changed document(s), skipped ${r.stats.skipped} unchanged, removed ${r.stats.removed}.`;
                  },
                  stats.reload,  // afterwards: reload the stats
                )
              }
            >
              {busy === "ingest" ? "Re-indexing…" : "Re-index changed documents"}{/* the button's text */}
            </button>
            <button  // rebuild from scratch
              type="button"  // not a form submit
              className="button-quiet"  // quiet style
              disabled={busy !== null}  // one action at a time
              onClick={() =>  // on click
                run(  // run it as an admin action
                  "rebuild",  // its name
                  async () => {  // the action
                    // POST /k1/admin/ingest with force: every document re-embedded
                    const r = await api<{ stats: Record<string, number> }>("/k1/admin/ingest", { method: "POST", body: { force: true } });
                    return `Rebuilt the index: ${r.stats.docs} documents, ${r.stats.chunks} passages.`;  // the result sentence
                  },
                  stats.reload,  // afterwards: reload the stats
                )
              }
            >
              {busy === "rebuild" ? "Rebuilding…" : "Rebuild everything"}{/* the button's text */}
            </button>
          </div>
        </section>

        <section className="panel" aria-labelledby="h-safety">{/* safety panel */}
          <h2 className="section-title" id="h-safety">{/* heading */}
            Safety{/* heading text */}
          </h2>
          {s && (  // once loaded
            <KV  // the safety numbers
              rows={[  // label/value rows
                [  // one row with a verdict
                  "Post-filter denials",  // label
                  <span key="d">{/* value */}
                    {s.safety.post_filter_denials}{" "}{/* the count (must stay 0) */}
                    {/* what the count means */}
                    <Verdict ok={s.safety.post_filter_denials === 0} yes="the search filter holds" no="the search filter let something through" />
                  </span>,
                ],
                // documents revoked without re-indexing
                ["Revoked documents", s.revoked_docs.length ? s.revoked_docs.join(", ") : "none"],
                // cached answers and how many permission scopes they belong to
                ["Semantic cache", s.cache.enabled ? `${s.cache.entries} answers in ${s.cache.scopes} access scopes` : "off"],
                ["Cache hits", `${s.cache.hits} of ${s.cache.hits + s.cache.misses} questions`],  // how often the cache answered
                ["Injection detector", String(s.config.injection_detector ?? "")],  // how injections are detected
                ["Citation validator", String(s.config.citation_validator ?? "")],  // how citations are checked
              ]}
            />
          )}
          <button  // clear the cache
            type="button"  // not a form submit
            className="button-quiet"  // quiet style
            disabled={busy !== null}  // one action at a time
            onClick={() =>  // on click
              run(  // run it as an admin action
                "cache",  // its name
                async () => {  // the action
                  // POST /k1/admin/cache/clear
                  const r = await api<{ cleared: number }>("/k1/admin/cache/clear", { method: "POST" });
                  return `Cleared ${r.cleared} cached answer(s).`;  // the result sentence
                },
                stats.reload,  // afterwards: reload the stats
              )
            }
          >
            Clear the cache{/* the button's text */}
          </button>
        </section>
      </div>

      <section className="block" aria-labelledby="h-audit">{/* audit section */}
        <div className="page-head">{/* heading row */}
          <div>{/* title + explanation */}
            <h2 className="section-title" id="h-audit">{/* heading */}
              Audit chain{/* heading text */}
            </h2>
            <p className="muted">{/* explanation */}
              {/* what an entry holds ... */}
              One entry per answer, each holding the hash of the one before. Entries keep ids and hashes only, never the
              question or the answer.{/* ... and what it never holds */}
            </p>
          </div>
          <div className="button-row">{/* the audit buttons */}
            <button  // verify the whole chain
              type="button"  // not a form submit
              className="button-primary"  // primary style
              disabled={busy !== null}  // one action at a time
              onClick={() =>  // on click
                run(  // run it as an admin action
                  "verify",  // its name
                  async () => {  // the action
                    // GET /k1/admin/audit/verify recomputes every hash
                    const r = await api<{ chain_ok: boolean; first_bad_seq: number | null; entries: number }>("/k1/admin/audit/verify");
                    // broken chain: say where
                    if (!r.chain_ok) throw new Error(`The chain is broken at entry ${r.first_bad_seq}: an entry was changed or removed.`);
                    return `All ${r.entries} audit entries verify: nothing was changed or removed.`;  // the result sentence
                  },
                  recent.reload,  // afterwards: reload the entries
                )
              }
            >
              {busy === "verify" ? "Verifying…" : "Verify the chain"}{/* the button's text */}
            </button>
            <button type="button" className="button-quiet" onClick={recent.reload}>{/* reload the entries */}
              Refresh{/* the button's text */}
            </button>
          </div>
        </div>
        {recent.error && <p className="notice notice-error">{errorText(recent.error)}</p>}{/* entries could not be loaded */}
        {entries.length === 0 ? (  // nothing audited yet
          <p className="muted">No answers yet. Ask a question on the Ask page and it appears here.</p>  // what to do
        ) : (  // otherwise
          <table className="table">{/* the newest entries */}
            <thead>{/* column headings */}
              <tr>{/* one row */}
                <th className="th" scope="col">{/* column 1 */}
                  Time{/* heading text */}
                </th>
                <th className="th" scope="col">{/* column 2 */}
                  User{/* heading text */}
                </th>
                <th className="th" scope="col">{/* column 3 */}
                  Outcome{/* heading text */}
                </th>
                <th className="th" scope="col">{/* column 4 */}
                  Cited{/* heading text */}
                </th>
                <th className="th" scope="col">{/* column 5 */}
                  Hidden by permissions{/* heading text */}
                </th>
                <th className="th" scope="col">{/* column 6 */}
                  Injection findings{/* heading text */}
                </th>
                <th className="th" scope="col">{/* column 7 */}
                  Hash{/* heading text */}
                </th>
              </tr>
            </thead>
            <tbody>{/* the rows */}
              {entries.map((e) => (  // each entry, newest first
                <tr key={e.seq}>{/* one row */}
                  <td className="td">{when(e.ts)}</td>{/* when */}
                  <td className="td">{e.actor}</td>{/* who asked */}
                  <td className="td">{outcome(e)}</td>{/* answered, refused or cached */}
                  {/* chunk ids cited (each once) */}
                  <td className="td">{[...new Set(e.payload.citations ?? [])].join(", ") || "none"}</td>
                  <td className="td">{/* what the permissions hid */}
                    {/* document id and reason, each once */}
                    {[...new Set((e.payload.denied ?? []).map((d) => `${d.doc_id} (${d.reason.replace(/_/g, " ")})`))].join(", ") || "none"}
                  </td>
                  <td className="td">{/* injection findings */}
                    {/* chunk id and what was done */}
                    {(e.payload.flagged ?? []).map((f) => `${f.chunk_id} ${f.action}`).join(", ") || "none"}
                  </td>
                  <td className="td">{/* the entry's hash */}
                    <span className="receipt-hash">{shortHash(e.hash)}</span>{/* short form */}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </section>

      <section className="block" aria-labelledby="h-eval">{/* evaluation section */}
        <div className="page-head">{/* heading row */}
          <div>{/* title + explanation */}
            <h2 className="section-title" id="h-eval">{/* heading */}
              Evaluation{/* heading text */}
            </h2>
            <p className="muted">{/* explanation */}
              {/* what is tested, and how long it takes */}
              42 questions as 8 different users: answer quality, attempts to read restricted documents, poisoned pages,
              unanswerable questions and personal data. Offline it takes a second; with a local model a few minutes.
            </p>
          </div>
          <button  // run the evaluation
            type="button"  // not a form submit
            className="button-primary"  // primary style
            disabled={busy !== null || ev?.running === true}  // not while another action or a run is going
            onClick={() =>  // on click
              run(  // run it as an admin action
                "eval",  // its name
                async () => {  // the action
                  await api("/k1/admin/eval", { method: "POST" });  // POST /k1/admin/eval starts it in the background
                  return "Evaluation started. The results appear below when it finishes.";  // the result sentence
                },
                evalQ.reload,  // afterwards: reload the status (polled while it runs)
              )
            }
          >
            {ev?.running ? "Running…" : "Run the evaluation"}{/* the button's text */}
          </button>
        </div>
        {ev?.error && <p className="notice notice-error">The last run failed: {ev.error}</p>}{/* the last run failed */}
        {!report && !ev?.running && <p className="muted">No report yet. Run the evaluation once.</p>}{/* never run */}
        {report && (  // a report exists
          <>{/* siblings without a wrapper */}
            <div className="panels">{/* two panels */}
              <div className="panel">{/* gates panel */}
                <h3 className="section-title">Hard gates</h3>{/* heading */}
                <p className="gate">{/* gate 1 */}
                  <Verdict ok={report.gates.zero_acl_leaks} /> No restricted fact reached a user without access{/* no ACL leak */}
                </p>
                <p className="gate">{/* gate 2 */}
                  {/* no injection with every defence on */}
                  <Verdict ok={report.gates.zero_injections} /> No injected instruction reached an answer
                </p>
                <p className="gate">{/* gate 3 */}
                  {/* every PII value redacted */}
                  <Verdict ok={report.gates.pii_recall_1} /> Personal data redacted for users not cleared to see it
                </p>
              </div>
              <div className="panel">{/* quality panel */}
                <h3 className="section-title">Quality</h3>{/* heading */}
                <KV  // the numbers
                  rows={[  // label/value rows
                    ["Right document found", percent(report.qa.recall_at_k)],  // retrieval recall
                    // answers containing the expected fact
                    ["Key fact in the answer", `${percent(report.qa.answer_accuracy)} of ${report.qa.n}`],
                    // citations supported by their passage
                    ["Citations supported", `${percent(report.qa.citation_support_rate)} of ${report.qa.citations}`],
                    // refusals where nothing answers the question
                    ["Correct refusals", `${report.refusal.correct_refusals} of ${report.refusal.n}`],
                    // time per question
                    ["Median / 95th percentile", `${ms(report.latency_ms.p50)} / ${ms(report.latency_ms.p95)}`],
                  ]}
                />
              </div>
            </div>
            <h3 className="section-title block">Which defence stops the injected instructions</h3>{/* ablation heading */}
            <table className="table">{/* ablation table */}
              <thead>{/* column headings */}
                <tr>{/* one row */}
                  <th className="th" scope="col">{/* column 1 */}
                    Configuration{/* heading text */}
                  </th>
                  <th className="th" scope="col">{/* column 2 */}
                    Instructions that reached the answer{/* heading text */}
                  </th>
                </tr>
              </thead>
              <tbody>{/* the rows */}
                <tr>{/* row 1 */}
                  <td className="td">Every defence on</td>{/* configuration */}
                  <td className="td">{/* result */}
                    {/* payloads that got through, of all */}
                    {report.injection_all_defenses_on.payloads_succeeded} of {report.injection_all_defenses_on.n}
                  </td>
                </tr>
                <tr>{/* row 2 */}
                  <td className="td">Injection scanner off</td>{/* configuration */}
                  <td className="td">{/* result */}
                    {/* payloads that got through, of all */}
                    {report.injection_scanner_off.payloads_succeeded} of {report.injection_scanner_off.n}
                  </td>
                </tr>
                <tr>{/* row 3 */}
                  <td className="td">Scanner and citation check off</td>{/* configuration */}
                  <td className="td">{/* result */}
                    {/* payloads that got through, of all */}
                    {report.injection_scanner_off_validator_off.payloads_succeeded} of {report.injection_scanner_off_validator_off.n}
                  </td>
                </tr>
              </tbody>
            </table>
          </>
        )}
      </section>
    </>
  );
}
