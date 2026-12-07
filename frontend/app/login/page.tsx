"use client";
/**
 * app/login/page.tsx - sign in as one of the local test users.
 *
 * Purpose : with AUTH_MODE=dev (local development) the backend mints tokens for the users in
 *           backend/data/users.json. This page lists them (GET /auth/dev-users) with what decides their answers -
 *           company, groups and clearance - and signs in with one click. Ask the same question as carol (CFO) and
 *           as erin (intern) to see permission-aware answers; frank is the administrator; zed works for another
 *           company and sees none of acme's documents.
 * Outcome : a list of test users; choosing one stores a token and opens the Ask page.
 * Used by : Next.js route /login (components/Protected.tsx sends signed-out visitors here).
 * Uses    : lib/api.ts, lib/session.tsx, lib/format.ts, components/Marks.tsx, lib/types.ts.
 */
import { useRouter } from "next/navigation";
import { useEffect, useState } from "react";
import { ClearanceTicks } from "@/components/Marks"; // clearance meter
import { api, ApiError } from "@/lib/api"; // backend calls
import { groupList, sensitivityName } from "@/lib/format"; // wording
import { useSession } from "@/lib/session"; // signIn
import type { DevUser } from "@/lib/types"; // user shape

export default function LoginPage() {  // Next.js renders it for /login
  const { user, signIn } = useSession(); // session
  const router = useRouter(); // navigation
  const [users, setUsers] = useState<DevUser[] | null>(null); // test users
  const [error, setError] = useState<string | null>(null); // problem to show
  const [busy, setBusy] = useState<string | null>(null); // user being signed in

  useEffect(() => {
    if (user) router.replace("/"); // already signed in
  }, [user, router]);

  useEffect(() => {
    api<{ users: DevUser[] }>("/auth/dev-users", { auth: false }) // list (local dev only)
      .then((r) => setUsers(r.users))
      .catch((e: unknown) =>
        setError(
          e instanceof ApiError && e.status === 403
            ? "Test users are turned off. Set ENV=local and AUTH_MODE=dev in .env, or sign in with Microsoft Entra ID."
            : e instanceof ApiError
              ? `${e.message} (request ${e.requestId})`
              : String(e),
        ),
      );
  }, []);

  async function choose(id: string) {
    setBusy(id); // show progress on that row
    setError(null); // clear old errors
    try {
      await signIn(id); // token + /auth/me
      router.replace("/"); // Ask page
    } catch (e) {
      setError(e instanceof ApiError ? `${e.message} (request ${e.requestId})` : String(e)); // show why
    } finally {
      setBusy(null); // Next.js keeps this page alive after leaving it: be ready for the next sign-in
    }
  }

  return (
    <div className="signin">
      <h1 className="page-title">Sign in</h1>
      <p className="page-lede">
        Choose who you are. Each person gets answers only from the documents their company, groups and clearance
        allow. Ask the same question as two people and compare.
      </p>
      {error && <p className="notice notice-error">{error}</p>}
      {users && (
        <ul className="people">
          {users.map((u) => (
            <li key={u.id}>
              <button type="button" className="person" onClick={() => choose(u.id)} disabled={busy !== null}>
                <span>
                  <span className="person-name">{u.name}</span> <span className="muted">{u.title}</span>
                </span>
                <span className="person-scope">
                  {u.tenant}, groups {groupList(u.groups)}
                </span>
                <span className="person-side">
                  <span>
                    <ClearanceTicks level={u.clearance} /> up to {sensitivityName(u.clearance)}
                  </span>
                  {busy === u.id ? <span>Signing in…</span> : u.roles.includes("Admin") && <span className="tag">Administrator</span>}
                </span>
              </button>
            </li>
          ))}
        </ul>
      )}
      {!users && !error && <p className="muted">Loading test users…</p>}
      <p className="muted small">Test users come from backend/data/users.json and only work on a local setup.</p>
    </div>
  );
}
