/**
 * lib/session-store.ts - where the browser keeps the access token.
 *
 * Purpose : the dev token from POST /auth/dev-token lives in sessionStorage: it survives a page reload but
 *           not closing the tab, and each tab can sign in as a different test user (handy to ask the same question
 *           as the CFO and as the intern side by side). Storage can be unavailable (private modes, embedded
 *           views), so every access is wrapped in try/catch and falls back to memory.
 * Outcome : getToken(), setToken(token), clearToken(); clearToken() also fires the "k1:signed-out" window
 *           event, so lib/session.tsx notices a token rejected by the backend (401) and shows the sign-in page.
 * Used by : lib/api.ts (adds the token to calls), lib/session.tsx (sign-in / sign-out).
 * Note    : with AUTH_MODE=entra the token would come from MSAL (Microsoft sign-in) instead; the rest of the
 *           frontend would not change.
 */
// used here by clearToken, getToken, setToken
const KEY = "k1.token"; // sessionStorage key
let memoryToken: string | null = null; // fallback when sessionStorage throws

/** The stored token, or null when signed out. */
export function getToken(): string | null {  // used by lib/api.ts, lib/session.tsx, lib/stream.ts
  if (typeof window === "undefined") return null; // server render: no token
  try {  // localStorage can throw (private mode, blocked storage)
    return window.sessionStorage.getItem(KEY) ?? memoryToken; // stored token
  } catch {  // no storage: nobody is signed in
    return memoryToken; // storage blocked
  }
}

/** Store the token after sign-in. */
export function setToken(token: string): void {  // used by lib/session.tsx
  memoryToken = token; // always keep a copy in memory
  try {  // localStorage can throw
    window.sessionStorage.setItem(KEY, token); // survive reloads
  } catch {  // no storage: the token lives only in memory for this page
    /* storage blocked: memory copy is enough for this page */
  }
}

/** Forget the token (sign-out or 401) and tell the session. */
export function clearToken(): void {  // used by lib/api.ts, lib/session.tsx, lib/stream.ts
  memoryToken = null; // forget the copy
  try {  // localStorage can throw
    window.sessionStorage.removeItem(KEY); // forget the stored token
  } catch {  // nothing to clear
    /* storage blocked: nothing stored */
  }
  window.dispatchEvent(new Event("k1:signed-out")); // lib/session.tsx listens and signs the user out
}
