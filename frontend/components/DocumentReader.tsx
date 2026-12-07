"use client";  // client component: reads the URL hash and scrolls
/**
 * components/DocumentReader.tsx - one document, passage by passage, as K1 indexed it.
 *
 * Purpose : where a margin note on an answer leads. It shows the document's passages (the chunks the search
 *           returns and the answers cite) with their section path; the passage named in the URL fragment
 *           ("#p-fin-004-0") is highlighted and scrolled into view. A document that does not exist and one the
 *           user may not read get the same message - the backend answers 404 for both, so the page cannot be
 *           used to test whether a restricted document exists.
 * Outcome : title, department, sensitivity, source, then the passages.
 * Used by : app/documents/[id]/page.tsx.
 * Uses    : lib/useApi.ts (GET /k1/documents/{id}), lib/format.ts, components/Marks.tsx.
 */
import Link from "next/link";
import { useEffect, useState } from "react";  // React hooks
import { ApiError } from "@/lib/api"; // status of a failed call
import { departmentName, passageAnchor, sourceName } from "@/lib/format"; // wording, anchors
import type { DocumentPage } from "@/lib/types"; // payload
import { errorText, useApi } from "@/lib/useApi"; // data loading
import { SensitivityMark } from "./Marks"; // sensitivity label

/** "[Annual Leave Policy > Entitlement]\nText..." -> ["Annual Leave Policy > Entitlement", "Text..."]. */
function split(text: string): [string, string] {  // used here by DocumentReader
  const m = /^\[([^\]]*)\]\n/.exec(text); // breadcrumb added by the markdown chunker
  return m ? [m[1].replace(/ > /g, " / "), text.slice(m[0].length)] : ["", text]; // path + body
}

export default function DocumentReader({ id }: { id: string }) {  // used by app/documents/[id]/page.tsx
  const { data, error } = useApi<DocumentPage>(`/k1/documents/${encodeURIComponent(id)}`); // the document
  const [cited, setCited] = useState(""); // passage named in the URL fragment

  useEffect(() => {  // on first render: which passage does the URL point at (#p-fin-004-0)?
    // the passages render after the fragment navigation, so CSS :target never matches them: track the fragment here
    const read = () => setCited(window.location.hash.slice(1)); // "p-fin-004-0"
    read(); // now
    window.addEventListener("hashchange", read); // and when another margin note is followed
    return () => window.removeEventListener("hashchange", read); // clean up
  }, []);  // once

  useEffect(() => {  // when the passages are loaded: scroll to the cited one
    if (!data || !cited) return; // nothing to jump to yet
    document.getElementById(cited)?.scrollIntoView({ block: "center" }); // bring the cited passage into view
  }, [data, cited]);  // again when the data or the target changes

  if (error instanceof ApiError && error.status === 404) {  // 404: hidden and missing documents look the same
    return (  // one message for both
      <div className="empty">{/* empty-state box */}
        <p>{/* one paragraph */}
          {/* what happened (without saying which) */}
          <strong>This document does not exist, or your access does not include it.</strong>{" "}
          <Link href="/documents">See the documents you can read</Link>{/* where to go instead */}
        </p>
      </div>
    );
  }
  if (error) return <p className="notice notice-error">{errorText(error)}</p>; // other failures
  if (!data) return <p className="muted">Opening the document…</p>; // loading

  return (  // the reader
    <>{/* siblings without a wrapper */}
      <p className="small">{/* back link */}
        <Link href="/documents">All your documents</Link>{/* to the Documents page */}
      </p>
      <h1 className="page-title">{data.title}</h1>{/* the document's title */}
      <div className="reader-meta">{/* metadata line */}
        <span>{data.doc_id}</span>{/* document id */}
        <span>{departmentName(data.department)}</span>{/* department */}
        <SensitivityMark level={data.sensitivity} />{/* sensitivity */}
        <span>From {sourceName(data.source)}</span>{/* source file */}
      </div>
      <div className="reader">{/* the passages */}
        {data.chunks.map((c) => {  // each passage
          const [path, body] = split(c.text); // section path + text
          return (  // one section per passage
            <section  // the passage
              key={c.chunk_id}  // React key
              id={passageAnchor(c.chunk_id)}  // the anchor answers link to
              // highlighted when an answer cited it
              className={passageAnchor(c.chunk_id) === cited ? "passage passage-cited" : "passage"}
              aria-label={path || c.chunk_id}  // named by its heading path for screen readers
            >
              <p className="passage-path">{/* where it sits in the document */}
                {path ? `${path}, ` : ""}passage {c.chunk_id}{/* heading path and passage id */}
              </p>
              <p className="passage-text">{body}</p>{/* the passage text */}
            </section>
          );
        })}
      </div>
    </>
  );
}
