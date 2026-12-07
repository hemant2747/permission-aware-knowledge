"use client";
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
import { useEffect, useState } from "react";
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

  useEffect(() => {
    // the passages render after the fragment navigation, so CSS :target never matches them: track the fragment here
    const read = () => setCited(window.location.hash.slice(1)); // "p-fin-004-0"
    read(); // now
    window.addEventListener("hashchange", read); // and when another margin note is followed
    return () => window.removeEventListener("hashchange", read); // clean up
  }, []);

  useEffect(() => {
    if (!data || !cited) return; // nothing to jump to yet
    document.getElementById(cited)?.scrollIntoView({ block: "center" }); // bring the cited passage into view
  }, [data, cited]);

  if (error instanceof ApiError && error.status === 404) {
    return (
      <div className="empty">
        <p>
          <strong>This document does not exist, or your access does not include it.</strong>{" "}
          <Link href="/documents">See the documents you can read</Link>
        </p>
      </div>
    );
  }
  if (error) return <p className="notice notice-error">{errorText(error)}</p>; // other failures
  if (!data) return <p className="muted">Opening the document…</p>; // loading

  return (
    <>
      <p className="small">
        <Link href="/documents">All your documents</Link>
      </p>
      <h1 className="page-title">{data.title}</h1>
      <div className="reader-meta">
        <span>{data.doc_id}</span>
        <span>{departmentName(data.department)}</span>
        <SensitivityMark level={data.sensitivity} />
        <span>From {sourceName(data.source)}</span>
      </div>
      <div className="reader">
        {data.chunks.map((c) => {
          const [path, body] = split(c.text); // section path + text
          return (
            <section
              key={c.chunk_id}
              id={passageAnchor(c.chunk_id)}
              className={passageAnchor(c.chunk_id) === cited ? "passage passage-cited" : "passage"}
              aria-label={path || c.chunk_id}
            >
              <p className="passage-path">
                {path ? `${path}, ` : ""}passage {c.chunk_id}
              </p>
              <p className="passage-text">{body}</p>
            </section>
          );
        })}
      </div>
    </>
  );
}
