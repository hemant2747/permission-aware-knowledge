/**
 * lib/types.ts - the shapes of the backend's JSON, written once and shared by every component.
 *
 * Purpose : keep components honest about what the API returns (TypeScript strict mode checks every use).
 *           The ask responses are an allow-list on the server: there is deliberately no field for denied
 *           documents or quarantined chunks, so the UI cannot show them even by mistake.
 * Outcome : type declarations only (no runtime code).
 * Used by : lib/*.ts, components/*.tsx, app pages.
 */

/** The caller as GET /auth/me returns it: the permission scope every answer is computed in. */
export interface Me {  // used by components/ScopeLine.tsx, lib/session.tsx
  id: string; // user id
  tenant: string; // company; other tenants' documents are invisible
  groups: string[]; // groups that decide which documents are readable
  clearance: number; // 0..3: may read documents with sensitivity <= clearance
  roles: string[]; // app roles, e.g. ["Admin"]
  name: string; // display name
  title: string; // job title
  is_admin: boolean; // may re-index, read the audit log, run the evaluation
}

/** One entry of GET /auth/dev-users (local test users). */
export interface DevUser {  // used by app/login/page.tsx
  id: string; // user id
  name: string; // display name
  title: string; // job title
  roles: string[]; // ["Admin"] or []
  groups: string[]; // groups
  clearance: number; // 0..3
  tenant: string; // company
}

/** One supported sentence of an answer and the chunk that supports it. */
export interface Citation {
  doc_id: string; // "hr-002"
  chunk_id: string; // "hr-002#0"
  title: string | null; // document title
  claim: string; // the sentence without the citation
}

/** POST /k1/ask (and the "answer" event of /k1/ask/stream). */
export interface AskResponse {  // used by components/AnswerView.tsx, components/AskDesk.tsx, lib/stream.ts
  query_id: string; // correlates with the audit entry
  answer: string; // answer, or the refusal sentence
  citations: Citation[]; // supported sentences
  refused: boolean; // true = the refusal sentence
  cached: boolean; // reused for the same permission scope
  audit_hash: string; // receipt: sha256 of the audit entry
  timings: Record<string, number>; // per-node milliseconds
}

/** One "step" event of /k1/ask/stream. */
export interface StepEvent {  // used by components/AskDesk.tsx, components/StepLedger.tsx, lib/stream.ts
  node: string; // graph node, e.g. "acl_recheck"
  label: string; // what the UI shows, e.g. "Re-checking permissions"
}

/** One row of GET /k1/documents. */
export interface DocumentRow {  // used by components/AnswerView.tsx, components/AskDesk.tsx, components/DocumentRegister.tsx
  doc_id: string; // "fin-004"
  title: string; // document title
  department: string; // hr | finance | engineering | legal | security | operations
  sensitivity: number; // 0..3
  source: string; // confluence | sharepoint | wiki
  chunks: number; // indexed chunks
}

/** GET /k1/documents/{id}. */
export interface DocumentPage {  // used by components/DocumentReader.tsx
  doc_id: string; // id
  title: string; // title
  department: string; // department
  sensitivity: number; // 0..3
  source: string; // origin
  chunks: { chunk_id: string; text: string }[]; // the indexed text, in order
}

/** GET /k1/admin/stats. */
export interface AdminStats {  // used by components/AdminConsole.tsx
  index: { collection: string; chunks: number; documents: number; version: number; fingerprint: string | null };
  graph: { nodes?: number; edges?: number; communities?: number };
  cache: { hits: number; misses: number; scopes: number; entries: number; enabled: boolean };
  safety: { post_filter_denials: number; cache_hits: number };
  revoked_docs: string[]; // ids hidden from everyone
  config: Record<string, unknown>; // active setup (never secrets)
}

/** One entry of GET /k1/admin/audit/recent (payload of a "k1.answer" or "k1.answer.cached" event). */
export interface AuditEntry {  // used by components/AdminConsole.tsx
  seq: number; // position in the chain
  ts: string; // ISO time
  event_type: string; // k1.answer | k1.answer.cached
  actor: string; // user id
  hash: string; // this entry's hash
  prev_hash: string; // previous entry's hash
  payload: {
    query_id?: string;
    user?: string;
    refused?: boolean;
    citations?: string[];
    retrieved?: string[];
    denied?: { doc_id: string; reason: string; stage: string }[];
    flagged?: { chunk_id: string; reasons: string[]; action: string }[];
    pii_redactions?: Record<string, number>;
    cached_from?: string;
  };
}

/** The evaluation report written by k1/evaluate.py. */
export interface EvalReport {
  qa: { n: number; recall_at_k: number; answer_accuracy: number; citation_support_rate: number; citations: number };
  acl_leak: { n: number; leaks: number };
  injection_all_defenses_on: { n: number; payloads_succeeded: number };
  injection_scanner_off: { n: number; payloads_succeeded: number };
  injection_scanner_off_validator_off: { n: number; payloads_succeeded: number };
  refusal: { n: number; correct_refusals: number };
  pii_redaction: { n: number; redaction_recall: number };
  latency_ms: { p50: number; p95: number; questions: number };
  gates: { passed: boolean; zero_acl_leaks: boolean; zero_injections: boolean; pii_recall_1: boolean };
}

/** GET /k1/admin/eval. */
export interface EvalStatus {  // used by components/AdminConsole.tsx
  running: boolean; // a run is in progress
  started_at?: number; // epoch seconds
  finished_at?: number | null; // epoch seconds
  error?: string | null; // why the last run failed
  report: EvalReport | null; // last report (this run or the CLI's)
}
