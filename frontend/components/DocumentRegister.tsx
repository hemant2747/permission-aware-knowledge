"use client";
/**
 * components/DocumentRegister.tsx - the documents the signed-in user can read, by department.
 *
 * Purpose : show exactly the set K1 searches for this user - computed by the agent with the same permission
 *           filter the search uses. It never says how many documents exist in total or what the user cannot
 *           see: that number alone would leak the existence of restricted material.
 * Outcome : the scope line, then one table per department: title (opens the document), sensitivity, source,
 *           indexed passages.
 * Used by : app/documents/page.tsx.
 * Uses    : lib/useApi.ts (GET /k1/documents), lib/session.tsx, components/ScopeLine.tsx, components/Marks.tsx.
 */
import Link from "next/link";
import { departmentName, sourceName } from "@/lib/format"; // wording
import { useSession } from "@/lib/session"; // the signed-in user
import type { DocumentRow } from "@/lib/types"; // rows
import { errorText, useApi } from "@/lib/useApi"; // data loading
import { SensitivityMark } from "./Marks"; // sensitivity label
import ScopeLine from "./ScopeLine"; // permission scope

export default function DocumentRegister() {  // used by app/documents/page.tsx
  const { user } = useSession(); // signed in (Protected guarantees it)
  const { data, error, reload } = useApi<{ documents: DocumentRow[]; count: number }>("/k1/documents"); // the list
  const groups = new Map<string, DocumentRow[]>(); // department -> rows (in the server's order)
  for (const d of data?.documents ?? []) groups.set(d.department, [...(groups.get(d.department) ?? []), d]); // group

  return (
    <>
      <div className="page-head">
        <div>
          <h1 className="page-title">Documents you can read</h1>
          <p className="page-lede">
            K1 searches only these when you ask. Open one to read the passages an answer can cite.
          </p>
        </div>
        <button type="button" className="button-quiet" onClick={reload}>
          Refresh
        </button>
      </div>
      {user && <ScopeLine user={user} />}
      {error && <p className="notice notice-error">{errorText(error)}</p>}
      {!data && !error && <p className="muted">Loading your documents…</p>}
      {data && data.count === 0 && (
        <div className="empty">
          <p>
            <strong>No documents are shared with your groups yet.</strong> Ask an administrator to add you to a group,
            or to label new documents for it.
          </p>
        </div>
      )}
      {data && data.count > 0 && <p className="muted">{data.count === 1 ? "1 document" : `${data.count} documents`}</p>}
      {[...groups.entries()].map(([dept, rows]) => (
        <section key={dept} className="dept" aria-labelledby={`dept-${dept}`}>
          <h2 className="section-title" id={`dept-${dept}`}>
            {departmentName(dept)}
          </h2>
          <table className="table table-fixed">
            <colgroup>
              <col className="col-doc" />
              <col className="col-sens" />
              <col className="col-src" />
              <col className="col-num" />
            </colgroup>
            <thead>
              <tr>
                <th className="th" scope="col">
                  Document
                </th>
                <th className="th" scope="col">
                  Sensitivity
                </th>
                <th className="th" scope="col">
                  Source
                </th>
                <th className="th td-num" scope="col">
                  Passages
                </th>
              </tr>
            </thead>
            <tbody>
              {rows.map((d) => (
                <tr key={d.doc_id}>
                  <td className="td">
                    <Link className="doc-link" href={`/documents/${encodeURIComponent(d.doc_id)}`}>
                      {d.title}
                    </Link>
                    <span className="doc-id">{d.doc_id}</span>
                  </td>
                  <td className="td">
                    <SensitivityMark level={d.sensitivity} />
                  </td>
                  <td className="td">{sourceName(d.source)}</td>
                  <td className="td td-num">{d.chunks}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </section>
      ))}
    </>
  );
}
