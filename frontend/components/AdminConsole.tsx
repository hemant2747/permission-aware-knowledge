"use client";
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
  return (
    <dl className="kv">
      {rows.map(([k, v]) => (
        <div key={k} style={{ display: "contents" }}>
          <dt className="kv-key">{k}</dt>
          <dd className="kv-value">{v}</dd>
        </div>
      ))}
    </dl>
  );
}

/** "Passed" in green or "Failed" in red, with the words (colour is never the only signal). */
// used here by AdminConsole
function Verdict({ ok, yes = "Passed", no = "Failed" }: { ok: boolean; yes?: string; no?: string }) {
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

  if (!admin) {
    return (
      <div className="empty">
        <p>
          <strong>Only administrators can open this page.</strong> It manages the index and shows the audit log. Sign
          in as frank (security, administrator) to try it on a local setup.
        </p>
      </div>
    );
  }

  /** Run one admin action, show its result, refresh the affected data. */
  async function run(name: string, action: () => Promise<string>, after: () => void) {
    setBusy(name); // disable buttons
    setMessage(null); // clear the old result
    try {
      setMessage({ ok: true, text: await action() }); // success sentence
    } catch (e) {
      setMessage({ ok: false, text: errorText(e) }); // failure
    } finally {
      setBusy(null); // enable buttons
      after(); // reload what changed
    }
  }

  const s = stats.data; // admin stats
  const entries = recent.data?.entries ?? []; // newest first
  const ev = evalQ.data; // evaluation status
  const report = ev?.report ?? null; // last report

  return (
    <>
      <div className="page-head">
        <div>
          <h1 className="page-title">Admin</h1>
          <p className="page-lede">Keep the index current, check that the permission filter holds, and prove it.</p>
        </div>
      </div>
      {message && <p className={message.ok ? "notice notice-ok" : "notice notice-error"}>{message.text}</p>}
      {stats.error && <p className="notice notice-error">{errorText(stats.error)}</p>}

      <div className="panels">
        <section className="panel" aria-labelledby="h-index">
          <h2 className="section-title" id="h-index">
            Index
          </h2>
          {s && (
            <KV
              rows={[
                ["Documents", s.index.documents],
                ["Passages", s.index.chunks],
                ["Index version", s.index.version],
                ["Embeddings", s.index.fingerprint ?? "not built"],
                ["Knowledge graph", s.graph.nodes !== undefined ? `${s.graph.nodes} entities, ${s.graph.edges} relations` : "off"],
                ["Chunking", String(s.config.chunking ?? "")],
                ["Retrieval", String(s.config.retrieval ?? "")],
              ]}
            />
          )}
          <div className="button-row">
            <button
              type="button"
              className="button-primary"
              disabled={busy !== null}
              onClick={() =>
                run(
                  "ingest",
                  async () => {
                    const r = await api<{ stats: Record<string, number> }>("/k1/admin/ingest", { method: "POST", body: { force: false } });
                    return `Re-indexed ${r.stats.indexed} changed document(s), skipped ${r.stats.skipped} unchanged, removed ${r.stats.removed}.`;
                  },
                  stats.reload,
                )
              }
            >
              {busy === "ingest" ? "Re-indexing…" : "Re-index changed documents"}
            </button>
            <button
              type="button"
              className="button-quiet"
              disabled={busy !== null}
              onClick={() =>
                run(
                  "rebuild",
                  async () => {
                    const r = await api<{ stats: Record<string, number> }>("/k1/admin/ingest", { method: "POST", body: { force: true } });
                    return `Rebuilt the index: ${r.stats.docs} documents, ${r.stats.chunks} passages.`;
                  },
                  stats.reload,
                )
              }
            >
              {busy === "rebuild" ? "Rebuilding…" : "Rebuild everything"}
            </button>
          </div>
        </section>

        <section className="panel" aria-labelledby="h-safety">
          <h2 className="section-title" id="h-safety">
            Safety
          </h2>
          {s && (
            <KV
              rows={[
                [
                  "Post-filter denials",
                  <span key="d">
                    {s.safety.post_filter_denials}{" "}
                    <Verdict ok={s.safety.post_filter_denials === 0} yes="the search filter holds" no="the search filter let something through" />
                  </span>,
                ],
                ["Revoked documents", s.revoked_docs.length ? s.revoked_docs.join(", ") : "none"],
                ["Semantic cache", s.cache.enabled ? `${s.cache.entries} answers in ${s.cache.scopes} access scopes` : "off"],
                ["Cache hits", `${s.cache.hits} of ${s.cache.hits + s.cache.misses} questions`],
                ["Injection detector", String(s.config.injection_detector ?? "")],
                ["Citation validator", String(s.config.citation_validator ?? "")],
              ]}
            />
          )}
          <button
            type="button"
            className="button-quiet"
            disabled={busy !== null}
            onClick={() =>
              run(
                "cache",
                async () => {
                  const r = await api<{ cleared: number }>("/k1/admin/cache/clear", { method: "POST" });
                  return `Cleared ${r.cleared} cached answer(s).`;
                },
                stats.reload,
              )
            }
          >
            Clear the cache
          </button>
        </section>
      </div>

      <section className="block" aria-labelledby="h-audit">
        <div className="page-head">
          <div>
            <h2 className="section-title" id="h-audit">
              Audit chain
            </h2>
            <p className="muted">
              One entry per answer, each holding the hash of the one before. Entries keep ids and hashes only, never the
              question or the answer.
            </p>
          </div>
          <div className="button-row">
            <button
              type="button"
              className="button-primary"
              disabled={busy !== null}
              onClick={() =>
                run(
                  "verify",
                  async () => {
                    const r = await api<{ chain_ok: boolean; first_bad_seq: number | null; entries: number }>("/k1/admin/audit/verify");
                    if (!r.chain_ok) throw new Error(`The chain is broken at entry ${r.first_bad_seq}: an entry was changed or removed.`);
                    return `All ${r.entries} audit entries verify: nothing was changed or removed.`;
                  },
                  recent.reload,
                )
              }
            >
              {busy === "verify" ? "Verifying…" : "Verify the chain"}
            </button>
            <button type="button" className="button-quiet" onClick={recent.reload}>
              Refresh
            </button>
          </div>
        </div>
        {recent.error && <p className="notice notice-error">{errorText(recent.error)}</p>}
        {entries.length === 0 ? (
          <p className="muted">No answers yet. Ask a question on the Ask page and it appears here.</p>
        ) : (
          <table className="table">
            <thead>
              <tr>
                <th className="th" scope="col">
                  Time
                </th>
                <th className="th" scope="col">
                  User
                </th>
                <th className="th" scope="col">
                  Outcome
                </th>
                <th className="th" scope="col">
                  Cited
                </th>
                <th className="th" scope="col">
                  Hidden by permissions
                </th>
                <th className="th" scope="col">
                  Injection findings
                </th>
                <th className="th" scope="col">
                  Hash
                </th>
              </tr>
            </thead>
            <tbody>
              {entries.map((e) => (
                <tr key={e.seq}>
                  <td className="td">{when(e.ts)}</td>
                  <td className="td">{e.actor}</td>
                  <td className="td">{outcome(e)}</td>
                  <td className="td">{[...new Set(e.payload.citations ?? [])].join(", ") || "none"}</td>
                  <td className="td">
                    {[...new Set((e.payload.denied ?? []).map((d) => `${d.doc_id} (${d.reason.replace(/_/g, " ")})`))].join(", ") || "none"}
                  </td>
                  <td className="td">
                    {(e.payload.flagged ?? []).map((f) => `${f.chunk_id} ${f.action}`).join(", ") || "none"}
                  </td>
                  <td className="td">
                    <span className="receipt-hash">{shortHash(e.hash)}</span>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </section>

      <section className="block" aria-labelledby="h-eval">
        <div className="page-head">
          <div>
            <h2 className="section-title" id="h-eval">
              Evaluation
            </h2>
            <p className="muted">
              42 questions as 8 different users: answer quality, attempts to read restricted documents, poisoned pages,
              unanswerable questions and personal data. Offline it takes a second; with a local model a few minutes.
            </p>
          </div>
          <button
            type="button"
            className="button-primary"
            disabled={busy !== null || ev?.running === true}
            onClick={() =>
              run(
                "eval",
                async () => {
                  await api("/k1/admin/eval", { method: "POST" });
                  return "Evaluation started. The results appear below when it finishes.";
                },
                evalQ.reload,
              )
            }
          >
            {ev?.running ? "Running…" : "Run the evaluation"}
          </button>
        </div>
        {ev?.error && <p className="notice notice-error">The last run failed: {ev.error}</p>}
        {!report && !ev?.running && <p className="muted">No report yet. Run the evaluation once.</p>}
        {report && (
          <>
            <div className="panels">
              <div className="panel">
                <h3 className="section-title">Hard gates</h3>
                <p className="gate">
                  <Verdict ok={report.gates.zero_acl_leaks} /> No restricted fact reached a user without access
                </p>
                <p className="gate">
                  <Verdict ok={report.gates.zero_injections} /> No injected instruction reached an answer
                </p>
                <p className="gate">
                  <Verdict ok={report.gates.pii_recall_1} /> Personal data redacted for users not cleared to see it
                </p>
              </div>
              <div className="panel">
                <h3 className="section-title">Quality</h3>
                <KV
                  rows={[
                    ["Right document found", percent(report.qa.recall_at_k)],
                    ["Key fact in the answer", `${percent(report.qa.answer_accuracy)} of ${report.qa.n}`],
                    ["Citations supported", `${percent(report.qa.citation_support_rate)} of ${report.qa.citations}`],
                    ["Correct refusals", `${report.refusal.correct_refusals} of ${report.refusal.n}`],
                    ["Median / 95th percentile", `${ms(report.latency_ms.p50)} / ${ms(report.latency_ms.p95)}`],
                  ]}
                />
              </div>
            </div>
            <h3 className="section-title block">Which defence stops the injected instructions</h3>
            <table className="table">
              <thead>
                <tr>
                  <th className="th" scope="col">
                    Configuration
                  </th>
                  <th className="th" scope="col">
                    Instructions that reached the answer
                  </th>
                </tr>
              </thead>
              <tbody>
                <tr>
                  <td className="td">Every defence on</td>
                  <td className="td">
                    {report.injection_all_defenses_on.payloads_succeeded} of {report.injection_all_defenses_on.n}
                  </td>
                </tr>
                <tr>
                  <td className="td">Injection scanner off</td>
                  <td className="td">
                    {report.injection_scanner_off.payloads_succeeded} of {report.injection_scanner_off.n}
                  </td>
                </tr>
                <tr>
                  <td className="td">Scanner and citation check off</td>
                  <td className="td">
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
