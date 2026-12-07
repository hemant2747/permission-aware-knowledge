"use client";
/**
 * lib/session.tsx - who is signed in, shared with every page through React context.
 *
 * Purpose : on load, read the stored token and ask the backend who it belongs to (GET /auth/me). Pages then
 *           know the user's name, their permission scope (tenant, groups, clearance - shown above every answer) and
 *           whether they are an admin (only admins see the Admin page; the backend enforces the same rule anyway).
 * Outcome : <SessionProvider> and useSession() -> { user, loading, signIn(userId), signOut() }.
 * Used by : components/AppShell.tsx (provider, navigation), components/Protected.tsx (sign-in gate),
 *           app/login/page.tsx (signIn), components/AskDesk.tsx (scope), components/AdminConsole.tsx (is_admin).
 * Uses    : lib/api.ts (calls), lib/session-store.ts (token), lib/types.ts (Me).
 */
import { createContext, useCallback, useContext, useEffect, useMemo, useState } from "react";
import { api } from "./api"; // backend calls
import { clearToken, getToken, setToken } from "./session-store"; // token storage
import type { Me } from "./types"; // GET /auth/me shape

interface Session {  // used here by SessionContext, useSession
  user: Me | null; // null = signed out
  loading: boolean; // true until /auth/me has answered
  signIn: (userId: string) => Promise<void>; // dev sign-in as a test user
  signOut: () => void; // forget the token
}

// used here by SessionProvider, useSession
const SessionContext = createContext<Session | null>(null); // filled by SessionProvider

/** Provides the session to everything below it (wrapped around the whole app in components/AppShell.tsx). */
// used by components/AppShell.tsx; used here by SessionContext, useSession
export function SessionProvider({ children }: { children: React.ReactNode }) {
  const [user, setUser] = useState<Me | null>(null); // the signed-in user
  const [loading, setLoading] = useState(true); // waiting for /auth/me

  /** Ask the backend who the stored token belongs to (null when there is no valid token). */
  const fetchMe = useCallback(async (): Promise<Me | null> => {
    if (!getToken()) return null; // nobody signed in
    try {
      return await api<Me>("/auth/me"); // who the token belongs to
    } catch {
      return null; // invalid or expired (api() already cleared it on 401)
    }
  }, []);

  useEffect(() => {
    let alive = true; // ignore the answer after unmount
    fetchMe().then((me) => {
      if (!alive) return; // unmounted
      setUser(me); // signed in or not
      setLoading(false); // done
    });
    const onSignedOut = () => setUser(null); // token cleared somewhere (401 or sign-out)
    window.addEventListener("k1:signed-out", onSignedOut); // see lib/session-store.ts
    return () => {
      alive = false; // stop
      window.removeEventListener("k1:signed-out", onSignedOut); // clean up
    };
  }, [fetchMe]);

  const signIn = useCallback(
    async (userId: string) => {
      const res = await api<{ access_token: string }>(`/auth/dev-token?user=${encodeURIComponent(userId)}`, {
        method: "POST", // mint a dev token (ENV=local only)
        auth: false, // no token yet
      });
      setToken(res.access_token); // keep it for later calls
      const me = await fetchMe(); // who we are now
      if (!me) throw new Error("Signed in, but the backend did not accept the token."); // should not happen
      setUser(me); // signed in
    },
    [fetchMe],
  );

  const signOut = useCallback(() => {
    clearToken(); // forget the token (fires k1:signed-out, which clears the user)
  }, []);

  const value = useMemo(() => ({ user, loading, signIn, signOut }), [user, loading, signIn, signOut]); // stable object
  return <SessionContext.Provider value={value}>{children}</SessionContext.Provider>;
}

/** The current session (must be used inside SessionProvider). */
// used by app/login/page.tsx, components/AdminConsole.tsx, components/AppShell.tsx, components/AskDesk.tsx,
//   components/DocumentRegister.tsx +1 more
export function useSession(): Session {
  const s = useContext(SessionContext); // nearest provider
  if (!s) throw new Error("useSession must be used inside <SessionProvider>"); // programming error
  return s; // session
}
