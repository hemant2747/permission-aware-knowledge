# frontend/ - the K1 knowledge desk (Next.js)

The frontend is **Next.js 16** with the App Router, React 19 and TypeScript (strict). It is where employees ask
questions and read cited answers, and where an administrator keeps the index current and proves it is safe. It
listens on **127.0.0.1:3010** and is the only address a browser needs.

## Pages

| Route | What it shows |
|---|---|
| `/login` | the 8 local test users with what decides their answers (company, groups, clearance); one click signs in |
| `/` | **Ask**: the scope you are answering in, the question box with sample questions, then each answer as it streams in - the graph steps as they finish, the answer with numbered sources in the margin (hover a number to highlight its note), redactions shown as "email withheld", refusals as a calm boundary, and a receipt (time, cache, audit hash) |
| `/documents` | the documents you can read, by department, with their sensitivity - never a total of what exists |
| `/documents/[id]` | one document passage by passage; the passage an answer cited is highlighted. Hidden and missing documents get the same message |
| `/admin` | administrators: index (re-index changed documents, rebuild), safety (post-filter denials, revocations, cache), the audit chain (verify, newest entries with what was cited, hidden and flagged), the evaluation (run it; hard gates, quality, injection ablation) |
| `/system` | status and configuration of frontend, backend and agent service, and time per graph step |

## How it talks to the backend

The browser never calls the backend directly. Every data call goes to `/api/...` on this server;
`app/api/[...path]/route.ts` forwards it to `BACKEND_URL` (default `http://127.0.0.1:8010`), passing only
`Authorization`, `Content-Type` and `x-request-id`, and writes one log line per call. Responses are streamed through,
and `text/event-stream` responses are marked `no-cache, no-transform` so nothing buffers the steps of a streamed
answer. Only `/k1`, `/auth`, `/ready`, `/health` and `/metrics` are forwarded.

Questions are asked over Server-Sent Events: `lib/stream.ts` POSTs with the token and reads the stream from `fetch()`
(EventSource cannot POST or send headers). The access token from sign-in is kept in `sessionStorage` (per tab, gone
when the tab closes). With `AUTH_MODE=entra` the token would come from Microsoft sign-in (MSAL) instead; nothing else
changes. Pages remount for every user, so answers seen by one person never stay in memory for the next one signing
in to the same tab.

## Design

A records desk. Answers read like an annotated document - **Source Serif 4** for the answer, the documents and the
titles, with superscript source numbers and numbered notes in the margin - and **Public Sans** for the interface.
Sage-grey paper, pine ink, a highlighter yellow for the citation being looked at, and one colour per sensitivity level
(Public, Internal, Confidential, Restricted) used only on sensitivity marks, always with the level's name. The scope
line above the question shows who you are answering as, your company, groups and clearance (four ticks). Fonts are
self-hosted from npm packages - no request to Google or any CDN. Responsive down to phone width (the margin notes
move under the answer), visible keyboard focus, and the only motion (the step being worked on) stops for
`prefers-reduced-motion`.

## Run

`./start-all.sh` at the repository root does this (it passes `BACKEND_URL` from `.env`). By hand:

```bash
npm ci
npm run dev -- --port 3010          # development server (hot reload)
npm run build && npm run start      # production
npm run lint && npm run typecheck   # checks used by CI
```

## Layout

```text
app/layout.tsx                 fonts, styles, AppShell around every page
app/globals.css                the whole visual system (tokens + component styles)
app/page.tsx                   /                 -> components/AskDesk
app/documents/page.tsx         /documents        -> components/DocumentRegister
app/documents/[id]/page.tsx    /documents/x      -> components/DocumentReader
app/admin/page.tsx             /admin            -> components/AdminConsole
app/system/page.tsx            /system           -> components/SystemStatus
app/login/page.tsx             /login
app/api/[...path]/route.ts     proxy to the backend (logs each call, streams SSE)
instrumentation.ts             start-up line and server errors in logs/frontend.log
components/                    AppShell, Protected, AskDesk, AnswerView, StepLedger, ScopeLine, Marks,
                               DocumentRegister, DocumentReader, AdminConsole, SystemStatus
lib/                           api.ts (fetch wrapper), stream.ts (SSE over POST), useApi.ts (loading + polling),
                               session.tsx / session-store.ts, types.ts (API shapes), format.ts, log.ts
AGENTS.md                      note for coding agents: read the Next.js 16 docs in node_modules/next/dist/docs first
```
