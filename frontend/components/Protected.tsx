"use client";  // client component: reads the session
/**
 * components/Protected.tsx - the sign-in gate for a page.
 *
 * Purpose : every page except /login needs a signed-in user - the answers depend on who asks. While the session is being checked this shows a
 *           short line; with no valid token it sends the visitor to /login. The backend enforces the same rule
 *           on every call - this only avoids showing empty pages and error messages to signed-out visitors.
 * Outcome : <div class="page">{children}</div> once signed in. The children are mounted afresh for every user, so
 *           nothing one user saw (answers, document lists) survives a sign-out and sign-in as someone else.
 * Used by : app/page.tsx, app/documents/page.tsx, app/documents/[id]/page.tsx, app/admin/page.tsx, app/system/page.tsx.
 * Uses    : lib/session.tsx (useSession), next/navigation (useRouter).
 */
import { useRouter } from "next/navigation";
import { useEffect } from "react";  // React effect hook
import { useSession } from "@/lib/session"; // who is signed in

// used by app/admin/page.tsx, app/documents/[id]/page.tsx, app/documents/page.tsx, app/page.tsx, app/system/page.tsx
export default function Protected({ children }: { children: React.ReactNode }) {
  const { user, loading } = useSession(); // session state
  const router = useRouter(); // navigation

  useEffect(() => {  // after render: signed out -> go to the sign-in page
    if (!loading && !user) router.replace("/login"); // signed out: go and sign in
  }, [loading, user, router]);  // re-checked when the session changes

  // key = the user: Next.js 16 keeps visited pages alive (hidden) between navigations, so without it the answers
  // and lists of the previous user would still be in memory after signing in as someone else in the same tab
  return (
    // keyed by user: a new sign-in starts with fresh state (no answers of the previous person)
    <div className="page" key={user?.id ?? "signed-out"}>
      {user ? children : <p className="muted">Checking your sign-in…</p>}{/* the page, or a short wait message */}
    </div>
  );
}
