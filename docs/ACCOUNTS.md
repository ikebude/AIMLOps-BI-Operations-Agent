# Accounts, workspaces and API keys

Stage 2 of the SaaS rebuild. Every customer signs up, gets a workspace with its own
database, and can invite colleagues and create API keys. A platform admin can see and
suspend workspaces.

## How data is kept apart

- **Control plane** (`BI_AGENT_CONTROL_DB`, default `data/control.db`): users, workspaces,
  memberships, sessions, API keys and an audit log. No business data.
- **Workspace data** (`BI_AGENT_WORKSPACE_DIR/<workspace id>/retail_ops.db`): one SQLite file
  per workspace, opened read-only with the same time and size limits as before. A request
  can only reach the file of the workspace it is allowed to read.
- Until customers can bring their own data (stage 3), a new workspace starts with a copy of
  the synthetic Nigerian retail database.

## Roles

| Role | Ask questions, see KPIs and digest | See members | Add or remove members, API keys, audit log |
|---|---|---|---|
| owner | yes | yes | yes |
| analyst | yes | yes | no (can leave the workspace) |

A workspace always keeps at least one owner.

## Signing in

| Call | What it does |
|---|---|
| `POST /v1/auth/signup` `{email, password, workspace_name}` | Creates the account and its first workspace; returns a session token |
| `POST /v1/auth/login` `{email, password}` | Returns a session token and the person's workspaces |
| `POST /v1/auth/logout` | Ends the session |
| `GET /v1/me` | The signed-in person and their workspaces |
| `DELETE /v1/me` `{password}` | Deletes the person and every workspace only they use, with its data. Refused while other people use a workspace they alone own |

Send the token as `Authorization: Bearer <token>`. Passwords are 10 to 256 characters and
are stored with scrypt. Five wrong passwords for one email in 15 minutes block sign-in for
that email for the rest of the window. Close public sign-up with `BI_AGENT_ALLOW_SIGNUP=0`.

## Asking questions

Either:

- a session plus `X-Workspace-Id: <workspace id>`, or
- a workspace API key: `X-API-Key: bia_...`

on `POST /v1/ask`, `GET /v1/kpis/anomalies` and `GET /v1/digest/weekly`. A workspace the
person doesn't belong to answers 404, the same as one that doesn't exist. A suspended
workspace answers 403.

The old single key (`BI_AGENT_API_KEY`) still works and reads the shared demo data.

## Workspace management

| Call | Who |
|---|---|
| `POST /v1/workspaces` `{name}` | any signed-in person (becomes owner) |
| `GET /v1/workspaces/{id}/members` | members |
| `POST /v1/workspaces/{id}/members` `{email, role}` | owners; the person must already have an account (email invitations come later) |
| `DELETE /v1/workspaces/{id}/members/{user_id}` | owners, or the member themselves |
| `GET/POST /v1/workspaces/{id}/api-keys`, `DELETE .../api-keys/{key_id}` | owners; a new key is shown once and stored only as a hash |
| `GET /v1/workspaces/{id}/audit` | owners |

## Platform admin

People whose email is in `BI_AGENT_ADMIN_EMAILS` can call `GET /v1/admin/workspaces`,
`GET /v1/admin/users`, `GET /v1/admin/audit` and
`POST /v1/admin/workspaces/{id}/suspend` `{suspended: true|false}`.

## Not in this stage

- Email invitations, password reset and email verification (need an email service).
- A web interface for all of this (stage 5); the Streamlit page still uses the demo data.
- Shared rate limiting across several API processes (stage 6).

## Feedback from testers

Every answer has "Is this right?" with Yes and No, and the menu has a "Tell us what's wrong" page.
Both go to `POST /v1/feedback`. A platform admin reads them on the Admin page, newest first, and
marks each one done (`GET /v1/admin/feedback`, `POST /v1/admin/feedback/{id}`). An answer marked
wrong keeps the question that was asked, so it can be repeated and fixed.
