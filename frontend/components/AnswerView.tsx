"use client";  // client component: hover state links answer and sources
/**
 * components/AnswerView.tsx - one answer, read like an annotated document.
 *
 * Purpose : the agent returns text with citations such as "... 24 days ... [hr-001#0]." This turns every
 *           citation into a small superscript number and lists the sources in the margin as numbered notes
 *           (title, department, sensitivity, link to the exact passage). Pointing at a number highlights its
 *           note and the other way round. Redactions ("[REDACTED:email]") become a dark "email withheld" bar.
 *           A refusal is shown as a calm boundary, not an error: nothing in the documents this person can read
 *           answers the question - and the page says nothing about what else might exist.
 * Outcome : <div class="answer-grid"> answer + margin notes, or the refusal block.
 * Used by : components/AskDesk.tsx.
 * Uses    : components/Marks.tsx, lib/format.ts, lib/types.ts.
 */
import Link from "next/link";
import { Fragment, useState } from "react";  // React list fragments and state
import { departmentName, passageAnchor } from "@/lib/format"; // wording, links
import type { AskResponse, DocumentRow } from "@/lib/types"; // payloads
import { SensitivityMark } from "./Marks"; // sensitivity label

// used here by parse
const TOKEN = /\[([A-Za-z0-9_-]+#\d+)\]|\[REDACTED:([a-z_]+)\]/g; // a citation or a redaction marker

// used here by parse
type Part = { kind: "text"; text: string } | { kind: "cite"; chunk: string } | { kind: "redacted"; what: string };

/** Split the answer into text, citations and redactions. */
function parse(answer: string): Part[] {  // used here by AnswerView
  const parts: Part[] = []; // result
  let last = 0; // end of the previous token
  for (const m of answer.matchAll(TOKEN)) {  // each citation or redaction marker in the answer
    const before = answer.slice(last, m.index); // text before this token
    if (before) parts.push({ kind: "text", text: m[1] ? before.replace(/\s+$/, "") : before }); // no gap before a number
    parts.push(m[1] ? { kind: "cite", chunk: m[1] } : { kind: "redacted", what: m[2].replace(/_/g, " ") }); // token
    last = (m.index ?? 0) + m[0].length; // move on
  }
  if (last < answer.length) parts.push({ kind: "text", text: answer.slice(last) }); // tail
  return parts; // in order
}

interface Props {  // used here by AnswerView
  id: string; // unique per exchange (anchors)
  response: AskResponse; // the answer
  docs: Map<string, DocumentRow>; // the user's documents (department and sensitivity for the notes)
}

export default function AnswerView({ id, response, docs }: Props) {  // used by components/AskDesk.tsx
  const [active, setActive] = useState<number | null>(null); // number being pointed at

  if (response.refused) {  // a refusal: the fixed sentence and what to do
    return (  // refusal view
      <div className="refusal">{/* styled by .refusal */}
        <p className="refusal-text">{response.answer}</p>{/* the fixed refusal sentence */}
        <p className="muted">{/* explanation */}
          {/* why there is no answer ... */}
          K1 answers only from documents your groups and clearance allow, and it does not guess. If you think you
          should be able to read the source, ask its owner for access.{/* ... and what to do about it */}
        </p>
      </div>
    );
  }

  const parts = parse(response.answer); // text, citations, redactions
  const order: string[] = []; // chunk ids in order of first citation
  for (const p of parts) if (p.kind === "cite" && !order.includes(p.chunk)) order.push(p.chunk); // number them
  const num = (chunk: string) => order.indexOf(chunk) + 1; // 1-based

  return (  // the answer view
    <div className="answer-grid">{/* answer and sources side by side */}
      <p className="answer">{/* the answer text */}
        {parts.map((p, i) => {  // each piece: text, citation or redaction
          if (p.kind === "text") return <Fragment key={i}>{p.text}</Fragment>; // plain text
          if (p.kind === "redacted")  // a redacted value
            return (  // shown as a marked gap
              // the tooltip says why
              <span key={i} className="redacted" title="Withheld by the personal-data policy for your groups">
                {p.what} withheld{/* e.g. "email withheld" */}
              </span>
            );
          const n = num(p.chunk); // its number
          return (  // a citation number
            <a  // links to its source note
              key={i}  // React key
              href={`#note-${id}-${n}`}  // the note below
              className={active === n ? "cite cite-active" : "cite"}  // highlighted while its note is hovered
              aria-label={`Source ${n}`}  // read as "Source 2"
              onMouseEnter={() => setActive(n)}  // hover highlights the note
              onMouseLeave={() => setActive(null)}  // and stops when the pointer leaves
              onFocus={() => setActive(n)}  // keyboard focus does the same
              onBlur={() => setActive(null)}  // and blur clears it
            >
              {n}{/* the number */}
            </a>
          );
        })}
      </p>
      <ol className="notes" aria-label="Sources">{/* the numbered sources */}
        {order.map((chunk, i) => {  // each cited passage, in order of first use
          const n = i + 1; // note number
          const cite = response.citations.find((c) => c.chunk_id === chunk); // what the validator recorded
          const docId = cite?.doc_id ?? chunk.split("#")[0]; // document id
          const doc = docs.get(docId); // department, sensitivity (from the user's own document list)
          return (  // one note
            <li  // the list item
              key={chunk}  // React key: the chunk id
              id={`note-${id}-${n}`}  // the citation links here
              className={active === n ? "note note-active" : "note"}  // highlighted with its citation number
              onMouseEnter={() => setActive(n)}  // hover highlights the citation
              onMouseLeave={() => setActive(null)}  // and stops when the pointer leaves
            >
              <span className="note-number">{n}</span>{/* the number */}
              <span>{/* title and metadata */}
                {/* opens the document at the cited passage */}
                <Link className="note-title" href={`/documents/${encodeURIComponent(docId)}#${passageAnchor(chunk)}`}>
                  {cite?.title ?? doc?.title ?? docId}{/* the passage's title, else the document's, else its id */}
                </Link>
                <span className="note-meta">{/* document id, department, sensitivity */}
                  <span>{docId}</span>{/* e.g. "fin-004" */}
                  {doc && <span>{departmentName(doc.department)}</span>}{/* e.g. "Finance" */}
                  {doc && <SensitivityMark level={doc.sensitivity} />}{/* e.g. "Restricted" */}
                </span>
              </span>
            </li>
          );
        })}
      </ol>
    </div>
  );
}
