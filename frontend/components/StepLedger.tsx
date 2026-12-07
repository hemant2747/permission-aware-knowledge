/**
 * components/StepLedger.tsx - the steps the K1 graph took for one question, in order.
 *
 * Purpose : while an answer streams in, each finished graph node appears here ("Searching documents you can
 *           access", "Re-checking permissions", "Checking every citation", ...), with the step being worked on
 *           marked. Afterwards the same list explains how the answer was checked. Repeated nodes are folded into
 *           one line: the department searches run in parallel, and the synthesizer may write a second draft
 *           after the citation check.
 * Outcome : <ol class="ledger"> with one line per distinct step.
 * Used by : components/AskDesk.tsx.
 * Uses    : lib/types.ts (StepEvent).
 */
import type { StepEvent } from "@/lib/types"; // stream events

/** Fold repeated nodes: [{node, label, count}] in first-seen order. */
function fold(steps: StepEvent[]): { node: string; label: string; count: number }[] {  // used here by StepLedger
  const out: { node: string; label: string; count: number }[] = []; // result
  for (const s of steps) {  // each step event, in arrival order
    const seen = out.find((o) => o.node === s.node); // already listed?
    if (seen) seen.count += 1; // same node again
    else out.push({ node: s.node, label: s.label, count: 1 }); // new line
  }
  return out; // folded
}

/** The text of one folded line. */
function text(node: string, label: string, count: number): string {  // used here by StepLedger, fold
  if (node === "retrieve_source" && count > 1) return `${label} (${count} departments in parallel)`; // fan-out
  if (node === "synthesize" && count > 1) return `${label} (rewritten after the citation check)`; // retry
  if (node === "validate" && count > 1) return `${label} (twice)`; // checked both drafts
  return label; // plain
}

// used by components/AskDesk.tsx
export default function StepLedger({ steps, running }: { steps: StepEvent[]; running: boolean }) {
  const lines = fold(steps); // one line per node
  if (lines.length === 0 && running) return <p className="muted">Starting…</p>; // before the first event
  return (  // one line per graph step
    <ol className="ledger" aria-live="polite">{/* announced to screen readers as it grows */}
      {lines.map((l, i) => (  // each folded step
        // the last line is highlighted while the answer is still running
        <li key={l.node} className={running && i === lines.length - 1 ? "ledger-step ledger-current" : "ledger-step"}>
          {text(l.node, l.label, l.count)}{/* e.g. "Searching documents you can access (3 sources)" */}
        </li>
      ))}
    </ol>
  );
}
