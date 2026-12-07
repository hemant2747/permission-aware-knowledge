"use client";  // client component: loads the list and reloads on demand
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

  return (  // the Documents page
    <>{/* siblings without a wrapper */}
      <div className="page-head">{/* heading row */}
        <div>{/* title + introduction */}
          <h1 className="page-title">Documents you can read</h1>{/* the page heading */}
          <p className="page-lede">{/* introduction */}
            K1 searches only these when you ask. Open one to read the passages an answer can cite.{/* what this list is for */}
          </p>
        </div>
        <button type="button" className="button-quiet" onClick={reload}>{/* reload the list */}
          Refresh{/* the button's text */}
        </button>
      </div>
      {user && <ScopeLine user={user} />}{/* whose permissions apply */}
      {error && <p className="notice notice-error">{errorText(error)}</p>}{/* an error, if any */}
      {!data && !error && <p className="muted">Loading your documents…</p>}{/* while loading */}
      {data && data.count === 0 && (  // nothing readable
        <div className="empty">{/* empty-state box */}
          <p>{/* one paragraph */}
            {/* what is going on and what to do ... */}
            <strong>No documents are shared with your groups yet.</strong> Ask an administrator to add you to a group,
            or to label new documents for it.{/* ... (the end of the advice) */}
          </p>
        </div>
      )}
      {/* how many documents */}
      {data && data.count > 0 && <p className="muted">{data.count === 1 ? "1 document" : `${data.count} documents`}</p>}
      {[...groups.entries()].map(([dept, rows]) => (  // one section per department
        <section key={dept} className="dept" aria-labelledby={`dept-${dept}`}>{/* labelled by its heading */}
          <h2 className="section-title" id={`dept-${dept}`}>{/* the department's heading */}
            {departmentName(dept)}{/* e.g. "Finance" */}
          </h2>
          <table className="table table-fixed">{/* one table per department */}
            <colgroup>{/* column widths */}
              <col className="col-doc" />{/* document */}
              <col className="col-sens" />{/* sensitivity */}
              <col className="col-src" />{/* source */}
              <col className="col-num" />{/* passages */}
            </colgroup>
            <thead>{/* column headings */}
              <tr>{/* one row */}
                <th className="th" scope="col">{/* column 1 */}
                  Document{/* heading text */}
                </th>
                <th className="th" scope="col">{/* column 2 */}
                  Sensitivity{/* heading text */}
                </th>
                <th className="th" scope="col">{/* column 3 */}
                  Source{/* heading text */}
                </th>
                <th className="th td-num" scope="col">{/* column 4 (numbers right-aligned) */}
                  Passages{/* heading text */}
                </th>
              </tr>
            </thead>
            <tbody>{/* the rows */}
              {rows.map((d) => (  // each document
                <tr key={d.doc_id}>{/* one row */}
                  <td className="td">{/* title + id */}
                    <Link className="doc-link" href={`/documents/${encodeURIComponent(d.doc_id)}`}>{/* opens the reader */}
                      {d.title}{/* the title */}
                    </Link>
                    <span className="doc-id">{d.doc_id}</span>{/* the document id under it */}
                  </td>
                  <td className="td">{/* sensitivity */}
                    <SensitivityMark level={d.sensitivity} />{/* coloured label */}
                  </td>
                  <td className="td">{sourceName(d.source)}</td>{/* source file */}
                  <td className="td td-num">{d.chunks}</td>{/* number of passages */}
                </tr>
              ))}
            </tbody>
          </table>
        </section>
      ))}
    </>
  );
}
