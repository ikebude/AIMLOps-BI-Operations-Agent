# Going live

This guide puts the app on one server with HTTPS, email, payments and backups. Choosing the host,
the domain, the email provider and the payment account are the owner's decisions; nothing here
signs up for anything.

## 1. What you need

- A Linux server (Ubuntu 24.04 is fine) with 2 GB of memory or more and Docker installed. One small
  server comfortably handles the load check numbers in `docs/SECURITY.md`. If customers' data must
  stay in Nigeria, pick a host with a Nigerian data centre.
- A domain or subdomain, such as `bi.yourdomain.com`, with an A record pointing at the server.
- Ports 80 and 443 open. Close everything else except SSH.
- Optional: an SMTP account (`docs/EMAIL.md`) and a Paystack account (`docs/BILLING.md`).

## 2. Start it

```bash
git clone https://github.com/ikebude/AIMLOps-BI-Operations-Agent.git
cd AIMLOps-BI-Operations-Agent
cp deploy/.env.example deploy/.env
nano deploy/.env            # domain, admin email, SMTP, Paystack
docker compose -f deploy/docker-compose.yml --env-file deploy/.env up -d --build
```

Caddy gets the HTTPS certificate by itself within a minute. Open `https://<your domain>/app/`, sign
up with the admin email, and check the Admin page.

The app container runs as a non-root user on a read-only file system with no extra Linux
privileges. Everything it keeps (accounts, each workspace's data, backups) is in the `app-data`
volume.

## 3. Settings to check before real customers

| Setting | Why |
|---|---|
| `BI_AGENT_PUBLIC_URL` | Links in emails and Paystack's return address use it. |
| `BI_AGENT_ADMIN_EMAILS` | Only these people see the Admin page. |
| `BI_AGENT_ALLOW_SIGNUP` | `0` while you only want invited pilots. |
| `BI_AGENT_SMTP_*` | Without them, password resets and invitations never arrive. |
| `BI_AGENT_PAYSTACK_SECRET_KEY` | Test key first; live key only after a full test payment. |
| `BI_AGENT_PAYSTACK_WEBHOOK_SECRET` | The webhook signing secret (`whsec_...`). Make one payment with the test keys and check the Plan and billing page shows it as paid before you take live payments. |
| `BI_AGENT_BILLING_ENFORCE` | `1` when you start charging. |
| `BI_AGENT_PROVIDER`, `ANTHROPIC_API_KEY` | Only if you want an AI model to answer what the built-in compiler can't. Questions and column names are then sent to that service, so say so in your privacy policy. |
| `BI_AGENT_ENV` | `production` hides the developer API pages (`/docs`). |
| `BI_AGENT_LEGAL_*`, `BI_AGENT_SUPPORT_EMAIL`, `BI_AGENT_DATA_LOCATION` | Fill in the Terms, Privacy and Refunds pages (`/legal/terms` and so on) and `/.well-known/security.txt`. Paystack's go-live review looks for these pages. They say "Draft" until `BI_AGENT_LEGAL_REVIEWED=1`, which you set after a lawyer has read them. The refund window (`BI_AGENT_REFUND_DAYS`, 7 by default) is your decision. |

Keep `deploy/.env` readable only by you (`chmod 600 deploy/.env`). It is in `.gitignore`.

## 4. Backups, reminders and weekly emails

The `jobs` container does the regular work by itself, with no crontab:

- every 5 minutes it sends waiting emails, and reminds owners 7, 3 and 1 days before a paid plan
  ends (plans are paid ahead and don't renew by themselves), and once when it has stopped;
- every night at 02:00 Lagos time it backs up accounts and every workspace, keeps the newest 14,
  then opens the new archive and checks each database in it is whole (`PRAGMA integrity_check`);
- every Monday at 07:00 it sends the weekly summary to owners who want it.

Check it is running with `docker compose -f deploy/docker-compose.yml logs jobs`. A backup by hand:

```bash
docker compose -f deploy/docker-compose.yml exec app python -m src.bi_agent.backup
```

Copy the newest archive somewhere else every day (another server, or object storage), because a
backup on the same disk is lost with the disk. The archives are in `backups/` inside the `app-data`
volume.

To restore: stop the app, unpack an archive, and copy `control.db` and the `workspaces` folder
into the `app-data` volume (`/var/lib/bi-agent`), then start the app again. Practise this once
before you need it.

## 5. Updates

```bash
git pull
docker compose -f deploy/docker-compose.yml --env-file deploy/.env up -d --build
```

New database columns and tables are added automatically on start. Take a backup first.

## 6. Keep an eye on it

- `https://<your domain>/health` answers `{"status": "ok", ...}`. Point a free uptime checker at it.
- `docker compose -f deploy/docker-compose.yml logs -f app` shows the server log.
- The Admin page shows workspaces, people, plans, emails and recent activity.

## 7. Before charging money

- Terms of service, a privacy policy and a refund policy on your website.
- Real prices in `deploy/.env`.
- One full payment with Paystack's test key, then switch to the live key.
- A third-party security test (see `docs/SECURITY.md`).

## Running more than one server

This setup is one server and one app process, which is the simplest thing that works. Before
running several, move the request-limit counters to Redis and the databases to Postgres; both are
noted in `docs/SECURITY.md`.
