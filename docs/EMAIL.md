# Email: confirmations, password resets and invitations

The app sends four kinds of email. Each one is written to an outbox in `control.db` first, then
sent over SMTP by a background thread, with up to 5 tries. Once sent, the body is cleared, because
bodies hold one-time links.

| Email | Sent when | Link works for |
|---|---|---|
| Confirm your email | Someone signs up, or asks again from "Your account" | 2 days, once |
| Reset your password | Someone uses "Forgot your password?" | 1 hour, once; only the newest link works |
| Your password was changed | A reset or a change from "Your account" | no link |
| Invitation | An owner adds someone who has no account yet | 7 days, once |

Links look like `https://your-address/app/#reset=...`. The part after `#` never reaches the server
or other sites, and the app removes it from the address bar as soon as the page opens.

## What each flow does

- **Forgot password** answers the same whether or not the email has an account, so it can't be
  used to find out who uses the app. A reset signs the person out everywhere and counts as
  confirming their email.
- **Change password** (signed in) needs the current password, keeps this browser signed in and
  signs out every other device.
- **Invitations**: owners add people from the Team page. Someone with an account is added straight
  away. Anyone else gets an invitation; following it and choosing a password creates their account
  with the email already confirmed. Owners see waiting invitations and can cancel them.
- **Email confirmation** is shown on "Your account". Nothing is blocked for unconfirmed emails yet;
  billing (stage 7b) can require it.

## Settings

| Setting | Example | Notes |
|---|---|---|
| `BI_AGENT_PUBLIC_URL` | `https://bi.yourdomain.com` | The address people open. Used to build links. |
| `BI_AGENT_SMTP_HOST` | `smtp.zoho.com` | Without this, nothing leaves the server. |
| `BI_AGENT_SMTP_PORT` | `587` | |
| `BI_AGENT_SMTP_SECURITY` | `starttls` | `starttls`, `ssl` (usually port 465) or `none` |
| `BI_AGENT_SMTP_USER` / `BI_AGENT_SMTP_PASSWORD` | | Keep the password in the server's secret settings, never in the repo. |
| `BI_AGENT_SMTP_FROM` | `BI Operations Agent <no-reply@yourdomain.com>` | Use an address on a domain whose SPF and DKIM records allow this mail server, or emails land in spam. |

Any SMTP provider works: the one that hosts your domain's email, or a sending service such as
Zoho ZeptoMail, Brevo, Mailgun or Amazon SES. Choosing and signing up for one is the owner's call.

## Without a mail server

On a laptop or a test server, emails wait in the outbox. The person running the server can read
them, links included:

```bash
python -m src.bi_agent.mail pending   # show waiting emails
python -m src.bi_agent.mail send      # try sending waiting emails now
```

Platform admins see who was emailed and whether it went out on the Admin page. They never see
bodies, so an admin can't use someone else's reset link.
