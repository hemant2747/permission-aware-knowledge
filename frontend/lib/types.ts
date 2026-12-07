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
  // passages, documents, index version, embeddings that built it
  index: { collection: string; chunks: number; documents: number; version: number; fingerprint: string | null };
  graph: { nodes?: number; edges?: number; communities?: number };  // knowledge graph size
  cache: { hits: number; misses: number; scopes: number; entries: number; enabled: boolean };  // semantic cache counters
  safety: { post_filter_denials: number; cache_hits: number };  // safety counters (post-filter denials must stay 0)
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
  payload: {  // what the audit entry records (ids and hashes only)
    query_id?: string;  // the question's id
    user?: string;  // who asked
    refused?: boolean;  // whether the answer was a refusal
    citations?: string[];  // chunk ids cited
    retrieved?: string[];  // chunk ids retrieved
    denied?: { doc_id: string; reason: string; stage: string }[];  // what the permissions hid, and why
    flagged?: { chunk_id: string; reasons: string[]; action: string }[];  // passages flagged as injections, and what was done
    pii_redactions?: Record<string, number>;  // PII redactions per kind
    cached_from?: string;  // for cache hits: which answer was reused
  };
}

/** The evaluation report written by k1/evaluate.py. */
export interface EvalReport {
  // retrieval recall, answer accuracy, citation support
  qa: { n: number; recall_at_k: number; answer_accuracy: number; citation_support_rate: number; citations: number };
  acl_leak: { n: number; leaks: number };  // ACL leak suite (leaks must be 0)
  injection_all_defenses_on: { n: number; payloads_succeeded: number };  // injection suite with every defence on (must be 0)
  injection_scanner_off: { n: number; payloads_succeeded: number };  // injection suite without the scanner
  // injection suite without scanner and validator
  injection_scanner_off_validator_off: { n: number; payloads_succeeded: number };
  refusal: { n: number; correct_refusals: number };  // refusal suite
  pii_redaction: { n: number; redaction_recall: number };  // PII suite (recall must be 1)
  latency_ms: { p50: number; p95: number; questions: number };  // latency per question
  gates: { passed: boolean; zero_acl_leaks: boolean; zero_injections: boolean; pii_recall_1: boolean };  // the hard gates
}

/** GET /k1/admin/eval. */
export interface EvalStatus {  // used by components/AdminConsole.tsx
  running: boolean; // a run is in progress
  started_at?: number; // epoch seconds
  finished_at?: number | null; // epoch seconds
  error?: string | null; // why the last run failed
  report: EvalReport | null; // last report (this run or the CLI's)
}
