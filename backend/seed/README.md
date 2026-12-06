# backend/data/ - the backend's working data (safe to delete)

This folder is **generated** from the committed seed `backend/seed/` by `backend/app/bootstrap.py`. Delete it at
any time - also while the backend runs: the backend recreates it when it starts, and while running it checks it
before every request and every `FOLDER_CHECK_SECONDS` (default 5, in `.env`; `backend/app/datawatch.py`), so it
comes back within a few seconds even when nobody uses the backend. A file you edited here (for example a test user
you added) is never overwritten; a file you did not touch is updated when the seed changes.

| File | From | Read by | What it is |
|---|---|---|---|
| `users.json` | `backend/seed/users.json` | `app/auth.py` (`dev_users`, `mint_dev_token`) | Test users for `AUTH_MODE=dev` (only with `ENV=local`): alice (engineering, on-call), bob (finance), carol (CFO), dave (HR confidential), erin (intern), frank (security, `Admin`), gina (legal), zed (another tenant). Their `tenant`, `groups` and `clearance` go into the dev token and decide which documents they can search. The sign-in page lists them via `GET /auth/dev-users`. |
| `README.md` | `backend/seed/README.md` | you | this file |
| `.seed-state.json` | generated | `app/bootstrap.py` | which seed version of each file was copied |
| `group_map.json` | optional, you | `app/auth.py` (`_group_map`) | With `AUTH_MODE=entra`: maps Entra group object ids (GUIDs) to names, e.g. `{"0b1c...": "SecOps"}`. Not in the seed. |

Format of `users.json` (one entry per user; the key is the user id put in the token's `sub`):

```json
{"frank": {"name": "Frank Iyer", "tenant": "acme", "groups": ["all-staff", "security", "eng"], "clearance": 2,
           "title": "Security Engineer", "roles": ["Admin"]}}
```

`clearance` is 0..3: a user may read documents whose `sensitivity` is at most their clearance. To change the shipped
test users for everyone, edit `USERS` in `ai/scripts/make_corpus.py` and run it (it writes `ai/seed/users.json` and
`backend/seed/users.json`, which must agree), or edit both files by hand.
