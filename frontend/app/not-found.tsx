/**
 * app/not-found.tsx - shown for unknown routes.
 *
 * Purpose : say what happened and where to go, instead of a blank framework page.
 * Used by : Next.js (any URL without a matching route).
 * Outcome : a short message and a link to the Ask page, inside the normal page frame.
 */
import Link from "next/link";

export default function NotFound() {  // Next.js renders it for every URL without a page
  return (  // rendered for any unknown URL
    <div className="page">{/* the normal page frame */}
      <div className="empty">{/* centred empty-state box */}
        <p>{/* one paragraph */}
          {/* what happened and where to go instead */}
          <strong>There is no page at this address.</strong> <Link href="/">Ask a question</Link>
        </p>
      </div>
    </div>
  );
}
