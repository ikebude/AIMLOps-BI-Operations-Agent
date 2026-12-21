# Security and speed review

This is a pen-test style review of the app as it stands after stage 6. It was done by reading the
code and attacking it with automated tests (`tests/test_security.py`, `tests/test_sql_guard.py`,
`tests/test_workspaces_api.py`, `tests/test_datasets_api.py`, `tests/test_sheets.py`). It is not a
third-party penetration test. Get one before taking paying customers.

## What was checked

| Area | What an attacker would try | What stops it | Test |
|---|---|---|---|
| Passwords | Read the database and reuse passwords | scrypt hashes; session tokens and API keys stored only as SHA-256 hashes | `test_accounts.py` |
| Guessing passwords | Try many passwords on one email | 5 failures in 15 minutes locks that email | `test_accounts.py` |
| Guessing at scale | Try one password on many emails | **New:** 10 sign-ins or sign-ups a minute per address (`BI_AGENT_AUTH_PER_MINUTE`) | `test_security.py` |
| Finding accounts | Time the sign-in to learn which emails exist | Unknown emails still run a full scrypt check | `test_accounts.py` |
| Other businesses' data | Ask with someone else's workspace id or key | Membership checked on every request; keys belong to one workspace; suspended workspaces refused | `test_workspaces_api.py` |
| File paths | Workspace ids or dataset names like `../../etc` | Ids must match `ws_` + 16 hex characters before they touch a path; dataset names are cleaned to letters, digits and `_` | `test_security.py` |
| SQL | Get the AI or a crafted question to write, attach files or read other tables | SQL guard allows one read-only SELECT on that workspace's tables only; SQLite opened read-only; time budget per query; cap on any one value's size | `test_sql_guard.py`, `test_security.py` |
| Big or poisoned files | 1 GB uploads, zip bombs inside .xlsx, millions of columns | 20 MB per file, 200 MB unpacked, 200 columns, 1M rows, 50 tables | `test_datasets_api.py` |
| Reaching inside the server (SSRF) | Make the Google Sheets import fetch an internal address | Only `docs.google.com/spreadsheets` links; the server builds the export address; redirects only to Google hosts; 20 MB and 20 second caps | `test_sheets.py` |
| Flooding | Ask thousands of questions to run up costs or slow everyone down | **New:** 120 questions a minute per address and 60 per workspace; 60 uploads or imports an hour per workspace | `test_security.py` |
| Huge requests | Send a 1 GB JSON body | **New:** 1 MB cap on every request body except dataset uploads, counted even without a Content-Length header | `test_security.py` |
| Browser attacks (XSS, clickjacking) | Inject script through a dataset or a question | Content-Security-Policy with no inline scripts or styles; the page never uses `innerHTML`; framing refused | `test_web_app.py`, browser test |
| CSRF | Trick a signed-in browser into calling the API | Sign-in travels in the `Authorization` header, not a cookie, so other sites can't send it | design |
| Transport | Downgrade to plain http | **New:** `Strict-Transport-Security` and `Cross-Origin-Opener-Policy` headers | `test_security.py` |
| Password reset links | Guess, reuse or keep old links | 32 random bytes, stored hashed, one hour, one use, only the newest works; a reset signs out every device | `test_email_flows.py` |
| Admins reading links | A platform admin opens someone's reset email | The admin page shows recipients and status only; bodies are cleared once sent | `test_email_flows.py` |
| Error pages | Learn file paths or code from errors | Errors return short messages, not tracebacks | `test_security.py` |
| Supply chain | Swap a dependency or a CI action | Exact versions in `constraints.txt`; CI actions pinned by commit; CI can only read the repo | CI file |

## Open points

These are known and accepted for now. Each has a stage or a setting that closes it.

1. **Sign-up says when an email already has an account.** This lets someone check whether an
   address is registered. The per-address limit slows that down. "Forgot password" answers the
   same either way (stage 7a).
2. **Email confirmation is offered but not required.** Stage 7a sends a confirmation link and
   shows the status; billing (stage 7b) can require it.
3. **Limits are counted inside one API process.** Run one process (it handles the load check below
   comfortably), or move the counters to Redis before running several behind a load balancer.
4. **Behind a reverse proxy**, set `BI_AGENT_TRUST_PROXY=1` so limits count the real visitor's
   address. Leave it off otherwise: the header is easy to fake when there is no proxy.
5. **The sign-in token sits in the browser's session storage.** The strict CSP is what keeps
   scripts from reading it. Moving to an http-only cookie would also need CSRF protection.
6. **Platform admins come from `BI_AGENT_ADMIN_EMAILS`.** Whoever controls the server's settings
   controls who is an admin.
7. **No exports yet.** When results can be downloaded as CSV, cells starting with `=`, `+`, `-` or
   `@` must be escaped so spreadsheets don't run them as formulas.

## Speed

`python -m src.bi_agent.load_check` starts the real server, signs up a business and asks questions
over real HTTP: 40 one after another, then 200 from 8 callers at once. CI runs it on every pull
request and fails if any request fails or the slowest 5% of answers take longer than 2 seconds
(`BI_AGENT_LOAD_P95_MS`). The numbers are in the CI run's notices and `reports/load_check.json`.
They come from a shared CI machine, so read them as a trend.

First run (Dec 21 2026, CI): one at a time, median 13.5 ms and slowest 5% 35.6 ms. With 8 callers at
once, median 107 ms, slowest 5% 227 ms, about 70 answers a second, no errors. Answers come from the
built-in compiler; questions that fall back to the AI model add that service's own time.

## Settings added in stage 6

| Setting | Default | What it does |
|---|---|---|
| `BI_AGENT_AUTH_PER_MINUTE` | 10 | Sign-ins and sign-ups per address per minute |
| `BI_AGENT_ASK_PER_MINUTE_PER_IP` | 120 | Questions per address per minute |
| `BI_AGENT_ASK_PER_MINUTE_PER_WORKSPACE` | 60 | Questions per workspace per minute |
| `BI_AGENT_UPLOADS_PER_HOUR` | 60 | Uploads, Google Sheets imports and refreshes per workspace per hour |
| `BI_AGENT_TRUST_PROXY` | 0 | Use the address a reverse proxy reports |
| `BI_AGENT_LOAD_P95_MS` | 2000 | Load check budget for the slowest 5% of answers |
