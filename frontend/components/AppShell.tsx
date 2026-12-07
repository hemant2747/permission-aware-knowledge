"use client";  // client component: reads the session and the current route
/**
 * components/AppShell.tsx - the session provider and the top bar around every page.
 *
 * Purpose : provide the session (who is signed in) to every page and show the top bar: the K1 mark, the
 *           navigation (Ask, Documents, Admin for admins, System) and the current user with a sign-out button.
 *           The layout ALWAYS renders the page ({children}): Next.js 16 validates every route segment for
 *           instant navigation and a layout that leaves its children out breaks that check. The sign-in gate
 *           therefore lives inside the pages (components/Protected.tsx), not here.
 *           The navigation reads the URL (usePathname) to mark the current page; Next.js treats the URL as
 *           request-time data, so that part sits in <Suspense> (nothing is shown until it is known).
 * Outcome : <header> top bar + <main>{page}</main>
 * Used by : app/layout.tsx.
 * Uses    : lib/session.tsx (SessionProvider, useSession), next/navigation (usePathname, useRouter).
 */
import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";  // current URL and navigation
import { Suspense } from "react";  // wraps the parts that read the URL (Cache Components)
import { SessionProvider, useSession } from "@/lib/session"; // who is signed in

const NAV = [  // used here by Nav
  { href: "/", label: "Ask", admin: false }, // questions and cited answers
  { href: "/documents", label: "Documents", admin: false }, // what the user can read
  { href: "/admin", label: "Admin", admin: true }, // index, audit, evaluation (admins only)
  { href: "/system", label: "System", admin: false }, // service status
];

/** The K1 mark: a page of text with a highlighted seal - the cited source. */
function Mark() {  // used here by AppShell
  return (  // the small mark next to the name: a document with a highlighted dot
    <svg className="brand-mark" viewBox="0 0 26 26" aria-hidden="true">{/* decorative: hidden from screen readers */}
      <rect x="3" y="2" width="15" height="20" rx="1" fill="var(--sheet)" stroke="currentColor" strokeWidth="2" />{/* the page */}
      <path d="M6.5 7h8M6.5 11h8M6.5 15h5" stroke="currentColor" strokeWidth="1.8" />{/* three lines of text */}
      {/* the highlight: the passage that was cited */}
      <circle cx="19" cy="19" r="5" fill="var(--highlight)" stroke="currentColor" strokeWidth="2" />
    </svg>
  );
}

/** Navigation links and the signed-in user (only when someone is signed in). */
function Nav() {  // used here by AppShell
  const { user, signOut } = useSession(); // current user
  const pathname = usePathname(); // current route (request-time data)
  const router = useRouter(); // navigation
  if (!user) return null; // sign-in page: brand only

  return (  // navigation + who is signed in
    <>{/* two siblings without a wrapper element */}
      <nav className="nav" aria-label="Main">{/* the main navigation */}
        {NAV.filter((n) => !n.admin || user.is_admin).map((n) => {  // Admin is only listed for administrators
          const active = n.href === "/" ? pathname === "/" : pathname.startsWith(n.href); // current section
          return (  // one link
            // aria-current marks the page you are on
            <Link key={n.href} href={n.href} className="nav-link" aria-current={active ? "page" : undefined}>
              {n.label}{/* e.g. "Documents" */}
            </Link>
          );
        })}
      </nav>
      <div className="whoami">{/* right-hand side: the signed-in person */}
        <span>{/* name and title */}
          <span className="whoami-name">{user.name || user.id}</span> {user.title}{/* e.g. "Erin Walsh Intern" */}
        </span>
        <button  // sign out
          type="button"  // not a form submit
          className="button-quiet"  // quiet style
          onClick={() => {  // on click
            signOut(); // forget the token
            router.replace("/login"); // back to the sign-in page
          }}
        >
          Sign out{/* the button's text */}
        </button>
      </div>
    </>
  );
}

// the frame around every page (used by app/layout.tsx)
export default function AppShell({ children }: { children: React.ReactNode }) {
  return (  // every page
    <SessionProvider>{/* the signed-in user for every component below */}
      <header className="topbar">{/* the top bar */}
        <div className="topbar-inner">{/* aligned with the page content */}
          <Link className="brand" href="/">{/* the name links to the Ask page */}
            <Mark />{/* the mark */}
            K1 knowledge desk{/* the product name */}
          </Link>
          <Suspense fallback={null}>{/* Nav reads the URL: rendered when the request is known */}
            <Nav />{/* navigation + sign-out */}
          </Suspense>
        </div>
      </header>
      <main>{children}</main>{/* the page's own content */}
    </SessionProvider>
  );
}
