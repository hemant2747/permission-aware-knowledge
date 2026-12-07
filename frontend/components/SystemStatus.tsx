"use client";  // client component: loads /ready and /metrics, reloads on demand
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
  // per graph step: runs and timings; and request counters
  agent: { latency: Record<string, { count: number; p50_ms: number; p95_ms: number; max_ms: number }>; counters: Record<string, number> };
}

/** "k1.acl_recheck" -> "ACL re-check", "k1.retrieve_source" -> "Retrieve source". */
function stepName(span: string): string {  // used here by SystemStatus
  // step names shown in words (the others are shown as they are)
  const names: Record<string, string> = { acl_recheck: "ACL re-check", deny_probe: "Denial probe", graph_context: "Graph context" };
  const key = span.replace(/^k1\./, ""); // drop the prefix
  const words = names[key] ?? key.replace(/_/g, " "); // readable
  return words.charAt(0).toUpperCase() + words.slice(1); // sentence case
}

/** key/value list for a settings object. */
function KV({ data }: { data: Record<string, unknown> | undefined }) {  // used here by SystemStatus
  if (!data) return null; // nothing to show
  return (  // a label/value list
    <dl className="kv">{/* definition list */}
      {Object.entries(data).map(([k, v]) => (  // each entry
        <div key={k} style={{ display: "contents" }}>{/* the wrapper does not create a box (grid layout of the list) */}
          <dt className="kv-key">{k.replace(/_/g, " ")}</dt>{/* label (underscores as spaces) */}
          {/* value (booleans as yes / no) */}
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

  return (  // the System page
    <>{/* siblings without a wrapper */}
      <div className="page-head">{/* heading row */}
        <div>{/* title + introduction */}
          <h1 className="page-title">System</h1>{/* the page heading */}
          {/* introduction */}
          <p className="page-lede">Status of the frontend, backend and agent service, and the models and stores they use.</p>
        </div>
        <button  // reload both
          type="button"  // not a form submit
          className="button-quiet"  // quiet style
          onClick={() => {  // on click
            status.reload(); // readiness again
            metricsQ.reload(); // latency again
          }}
        >
          Refresh{/* the button's text */}
        </button>
      </div>

      {error && (  // a service could not be reached
        <p className="notice notice-error">{/* error box */}
          {/* the message and where to look */}
          {error}. If a service is down, check its log in the logs folder (frontend.log, backend.log, agent.log).
        </p>
      )}

      <div className="panels">{/* three panels side by side */}
        <section className="panel">{/* frontend panel */}
          <h2 className="section-title">Frontend</h2>{/* heading */}
          <p className="verdict verdict-good">Running</p>{/* it serves this page, so it runs */}
          <p className="muted">Next.js, serving this page. Log: logs/frontend.log</p>{/* what it is and its log */}
        </section>
        <section className="panel">{/* backend panel */}
          <h2 className="section-title">Backend</h2>{/* heading */}
          {/* reachable or not */}
          <p className={ready ? "verdict verdict-good" : "verdict verdict-bad"}>{ready ? "Running" : "Not reachable"}</p>
          <KV data={ready?.backend} />{/* its settings */}
          <p className="muted">Log: logs/backend.log</p>{/* its log */}
        </section>
        <section className="panel">{/* agent panel */}
          <h2 className="section-title">Agent service</h2>{/* heading */}
          <p className={agentReady ? "verdict verdict-good" : "verdict verdict-bad"}>{/* ready, not ready, or not reachable */}
            {agentReady ? "Ready" : ready?.agent_status === 0 ? "Not reachable" : "Not ready"}{/* the agent's state in words */}
          </p>
          {/* its configuration and readiness checks */}
          <KV data={ready?.agent ? { ...(ready.agent.config ?? {}), ...(ready.agent.checks ?? {}) } : undefined} />
          <p className="muted">Log: logs/agent.log</p>{/* its log */}
        </section>
      </div>

      <section className="block">{/* timing table */}
        <h2 className="section-title">Time per graph step</h2>{/* heading */}
        {latency.length === 0 ? (  // nothing timed yet
          <p className="muted">No timings yet. Ask a question once to fill this table.</p>  // what to do
        ) : (  // otherwise
          <table className="table">{/* the table */}
            <thead>{/* column headings */}
              <tr>{/* one row */}
                <th className="th" scope="col">{/* column 1 */}
                  Graph step{/* heading text */}
                </th>
                <th className="th td-num" scope="col">{/* column 2 */}
                  Runs{/* heading text */}
                </th>
                <th className="th td-num" scope="col">{/* column 3 */}
                  Median{/* heading text */}
                </th>
                <th className="th td-num" scope="col">{/* column 4 */}
                  95th percentile{/* heading text */}
                </th>
              </tr>
            </thead>
            <tbody>{/* the rows */}
              {latency.map(([name, v]) => (  // each graph step
                <tr key={name}>{/* one row */}
                  <td className="td">{stepName(name)}</td>{/* step name */}
                  <td className="td td-num">{v.count}</td>{/* how often it ran */}
                  <td className="td td-num">{v.p50_ms.toFixed(1)} ms</td>{/* median time */}
                  <td className="td td-num">{v.p95_ms.toFixed(1)} ms</td>{/* 95th percentile */}
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </section>
    </>
  );
}
