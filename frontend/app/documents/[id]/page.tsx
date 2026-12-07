/**
 * app/documents/[id]/page.tsx - route "/documents/<doc id>": one document, passage by passage.
 *
 * Purpose : read the document id from the URL and render the client reader. With Cache Components (Next.js 16)
 *           route params are request-time data, so they are awaited inside a <Suspense> boundary; the static
 *           shell (top bar) is served at once and the reader streams in.
 * Outcome : <DocumentReader id="fin-004" />
 * Used by : Next.js route /documents/[id] (links from the register and from the margin notes of answers).
 * Uses    : components/Protected.tsx (sign-in gate), components/DocumentReader.tsx.
 */
import { Suspense } from "react";
import DocumentReader from "@/components/DocumentReader"; // the reader
import Protected from "@/components/Protected"; // sign-in gate

/** Awaits the params (request-time data) and renders the reader. */
async function Doc({ params }: { params: Promise<{ id: string }> }) {  // used here by DocumentPage
  const { id } = await params; // document id from the URL
  return <DocumentReader id={decodeURIComponent(id)} />; // client component loads the data
}

export default function DocumentPage(props: PageProps<"/documents/[id]">) {  // Next.js renders it for /documents/[id]
  return (  // one document
    <Protected>{/* only for signed-in users */}
      <Suspense fallback={<p className="muted">Opening the document…</p>}>{/* shown while the route parameter is read */}
        <Doc params={props.params} />{/* reads the document id from the URL */}
      </Suspense>
    </Protected>
  );
}
