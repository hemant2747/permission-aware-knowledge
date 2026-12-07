"use client";
/**
 * components/SystemStatus.tsx - are the three services up, and which models and stores are in use?
 *
 * Purpose : the first place to look when something does not work. It shows:
 *             frontend  - reachable (this page loaded)
 *             backend   - GET /ready: auth mode, agent URL, whether the shared service token is set
 *             agent     - the agent's own /ready (indexed passages, embedding match, knowledge graph) and its
 *                         configuration (LLM provider and model, embeddings, vector backend, retrieval, chunking,
 *                         citation validator, injection detector, cache, checkpointer)
 *             latency   - per-graph-step percentiles from /metrics (after some questions)
 *           Secrets are never shown - the services only report whether a key is set.
 * Outcome : three service panels and a latency table; a Refresh button.
 * Used by : app/system/page.tsx.
 * Uses    : lib/useApi.ts (GET /ready, GET /metrics).
 */
import { errorText, useApi } from "@/lib/useApi"; // data loading

interface Ready {  // used here by SystemStatus
  ready: boolean; // backend's overall verdict
  backend: Record<string, string | boolean>; // backend settings summary
  agent: { ready?: boolean; checks?: Record<string, unknown>; config?: Record<string, unknown>; error?: string }; // agent view
  agent_status: number; // agent HTTP status (0 = unreachable)
}

interface Metrics {  // used here by SystemStatus
  backend: { counters: Record<string, number> }; // per-status counts
  agent: { latency: Record<string, { count: number; p50_ms: number; p95_ms: number; max_ms: number }>; counters: Record<string, number> };
}

/** "k1.acl_recheck" -> "ACL re-check", "k1.retrieve_source" -> "Retrieve source". */
function stepName(span: string): string {  // used here by SystemStatus
  const names: Record<string, string> = { acl_recheck: "ACL re-check", deny_probe: "Denial probe", graph_context: "Graph context" };
  const key = span.replace(/^k1\./, ""); // drop the prefix
  const words = names[key] ?? key.replace(/_/g, " "); // readable
  return words.charAt(0).toUpperCase() + words.slice(1); // sentence case
}

/** key/value list for a settings object. */
function KV({ data }: { data: Record<string, unknown> | undefined }) {  // used here by SystemStatus
  if (!data) return null; // nothing to show
  return (
    <dl className="kv">
      {Object.entries(data).map(([k, v]) => (
        <div key={k} style={{ display: "contents" }}>
          <dt className="kv-key">{k.replace(/_/g, " ")}</dt>
          <dd className="kv-value">{typeof v === "boolean" ? (v ? "yes" : "no") : String(v)}</dd>
        </div>
      ))}
    </dl>
  );
}

export default function SystemStatus() {  // used by app/system/page.tsx
  // 503 = the agent is not ready yet; the body still explains why, so accept it
  const status = useApi<Ready>("/ready", { auth: false, acceptStatus: [503] }); // readiness of both services
  const metricsQ = useApi<Metrics>("/metrics"); // needs a token; fails while the agent is down
  const ready = status.data; // last readiness answer
  const metrics = metricsQ.error ? null : metricsQ.data; // hide stale latency when the agent is down
  const error = status.error ? errorText(status.error) : null; // backend not reachable

  const agentReady = ready?.agent?.ready === true; // index present, embeddings match, graph built
  const latency = Object.entries(metrics?.agent.latency ?? {}); // per-node latency rows

  return (
    <>
      <div className="page-head">
        <div>
          <h1 className="page-title">System</h1>
          <p className="page-lede">Status of the frontend, backend and agent service, and the models and stores they use.</p>
        </div>
        <button
          type="button"
          className="button-quiet"
          onClick={() => {
            status.reload(); // readiness again
            metricsQ.reload(); // latency again
          }}
        >
          Refresh
        </button>
      </div>

      {error && (
        <p className="notice notice-error">
          {error}. If a service is down, check its log in the logs folder (frontend.log, backend.log, agent.log).
        </p>
      )}

      <div className="panels">
        <section className="panel">
          <h2 className="section-title">Frontend</h2>
          <p className="verdict verdict-good">Running</p>
          <p className="muted">Next.js, serving this page. Log: logs/frontend.log</p>
        </section>
        <section className="panel">
          <h2 className="section-title">Backend</h2>
          <p className={ready ? "verdict verdict-good" : "verdict verdict-bad"}>{ready ? "Running" : "Not reachable"}</p>
          <KV data={ready?.backend} />
          <p className="muted">Log: logs/backend.log</p>
        </section>
        <section className="panel">
          <h2 className="section-title">Agent service</h2>
          <p className={agentReady ? "verdict verdict-good" : "verdict verdict-bad"}>
            {agentReady ? "Ready" : ready?.agent_status === 0 ? "Not reachable" : "Not ready"}
          </p>
          <KV data={ready?.agent ? { ...(ready.agent.config ?? {}), ...(ready.agent.checks ?? {}) } : undefined} />
          <p className="muted">Log: logs/agent.log</p>
        </section>
      </div>

      <section className="block">
        <h2 className="section-title">Time per graph step</h2>
        {latency.length === 0 ? (
          <p className="muted">No timings yet. Ask a question once to fill this table.</p>
        ) : (
          <table className="table">
            <thead>
              <tr>
                <th className="th" scope="col">
                  Graph step
                </th>
                <th className="th td-num" scope="col">
                  Runs
                </th>
                <th className="th td-num" scope="col">
                  Median
                </th>
                <th className="th td-num" scope="col">
                  95th percentile
                </th>
              </tr>
            </thead>
            <tbody>
              {latency.map(([name, v]) => (
                <tr key={name}>
                  <td className="td">{stepName(name)}</td>
                  <td className="td td-num">{v.count}</td>
                  <td className="td td-num">{v.p50_ms.toFixed(1)} ms</td>
                  <td className="td td-num">{v.p95_ms.toFixed(1)} ms</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </section>
    </>
  );
}
