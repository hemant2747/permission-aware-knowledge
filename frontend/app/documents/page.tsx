/**
 * app/documents/page.tsx - route "/documents": the documents the signed-in user can read.
 *
 * Purpose : static shell; the list is loaded in the browser with the user's token (so it is the user's view).
 * Outcome : <DocumentRegister />
 * Used by : Next.js route /documents (top navigation).
 * Uses    : components/Protected.tsx (sign-in gate), components/DocumentRegister.tsx.
 */
import type { Metadata } from "next";
import DocumentRegister from "@/components/DocumentRegister"; // the list
import Protected from "@/components/Protected"; // sign-in gate

export const metadata: Metadata = { title: "Documents" }; // tab title

export default function DocumentsPage() {  // Next.js renders it for /documents
  return (  // the Documents page
    <Protected>{/* only for signed-in users */}
      <DocumentRegister />{/* the list of documents this user may read */}
    </Protected>
  );
}
