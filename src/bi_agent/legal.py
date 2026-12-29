"""Terms, privacy notice, refund policy and security.txt, filled in from the server's settings.

Customers (and Paystack's go-live review) look for these pages before paying. The wording is a
plain-English starting point written for a small Nigerian software business under the Nigeria
Data Protection Act 2023; it is marked as a draft until the owner sets <PREFIX>_LEGAL_REVIEWED=1
after a lawyer has read it. Every business detail comes from settings, so nothing here names a
real company.

Settings (all optional; a missing one shows as "[not set]" so it is easy to spot):
  <PREFIX>_LEGAL_NAME        registered business name, e.g. "Example Ventures"
  <PREFIX>_LEGAL_NUMBER      CAC registration number (BN or RC)
  <PREFIX>_LEGAL_ADDRESS     postal address
  <PREFIX>_SUPPORT_EMAIL     where customers write
  <PREFIX>_PRIVACY_EMAIL     for data requests (defaults to the support email)
  <PREFIX>_SECURITY_EMAIL    for security reports (defaults to the support email)
  <PREFIX>_DATA_LOCATION     where the server and backups are, e.g. "Lagos, Nigeria"
  <PREFIX>_REFUND_DAYS       days after a first payment in which it is refunded on request (default 7)
  <PREFIX>_LEGAL_REVIEWED    1 once a lawyer has reviewed these pages
"""

from __future__ import annotations

import html
import os
from datetime import datetime, timedelta, timezone
from typing import Dict, List

NOT_SET = "[not set]"


class Legal:
    def __init__(self, prefix: str, product: str, what_it_does: str, data_kept: List[str],
                 processors: List[str], public_url_env: str) -> None:
        self.prefix = prefix
        self.product = product
        self.what_it_does = what_it_does
        self.data_kept = data_kept
        self.processors = processors
        self.public_url_env = public_url_env

    def _get(self, name: str, default: str = NOT_SET) -> str:
        return os.getenv(f"{self.prefix}_{name}", "").strip() or default

    def settings(self) -> Dict[str, str]:
        support = self._get("SUPPORT_EMAIL")
        return {
            "name": self._get("LEGAL_NAME"),
            "number": self._get("LEGAL_NUMBER"),
            "address": self._get("LEGAL_ADDRESS"),
            "support": support,
            "privacy": self._get("PRIVACY_EMAIL", support),
            "security": self._get("SECURITY_EMAIL", support),
            "location": self._get("DATA_LOCATION"),
            "refund_days": self._get("REFUND_DAYS", "7"),
            "reviewed": self._get("LEGAL_REVIEWED", "0"),
            "url": os.getenv(self.public_url_env, "").rstrip("/"),
        }

    def missing(self) -> List[str]:
        s = self.settings()
        names = {"name": "LEGAL_NAME", "address": "LEGAL_ADDRESS", "support": "SUPPORT_EMAIL", "location": "DATA_LOCATION"}
        return [f"{self.prefix}_{env}" for key, env in names.items() if s[key] == NOT_SET]

    # ---- pages -------------------------------------------------------------------------
    def _page(self, title: str, sections: List[tuple]) -> str:
        s = self.settings()
        e = html.escape
        draft = "" if s["reviewed"] == "1" else (
            '<p class="draft">Draft: these terms have not yet been reviewed by a lawyer.</p>')
        body = "".join(f"<h2>{e(h)}</h2>" + "".join(f"<p>{e(p)}</p>" for p in paras) for h, paras in sections)
        return (
            "<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\">"
            "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">"
            f"<title>{e(title)} | {e(self.product)}</title>"
            "<style>body{font:16px/1.6 system-ui,sans-serif;max-width:720px;margin:40px auto;padding:0 20px;color:#1d2430}"
            "h1{font-size:28px}h2{font-size:18px;margin-top:28px}.draft{background:#fff4d6;padding:10px 14px;border-radius:6px}"
            "nav a{margin-right:14px}</style></head><body>"
            f"<nav><a href=\"/app/\">{e(self.product)}</a><a href=\"/legal/terms\">Terms</a>"
            "<a href=\"/legal/privacy\">Privacy</a><a href=\"/legal/refunds\">Refunds</a></nav>"
            f"<h1>{e(title)}</h1>{draft}{body}"
            f"<p><small>{e(s['name'])} · {e(s['number'])} · {e(s['address'])} · {e(s['support'])}</small></p>"
            "</body></html>"
        )

    def terms(self) -> str:
        s = self.settings()
        return self._page("Terms of service", [
            ("Who we are", [f"{self.product} is run by {s['name']} (registration {s['number']}), {s['address']}. "
                            f"Write to {s['support']} with any question."]),
            ("What the service does", [self.what_it_does]),
            ("Your account", [
                "Keep your password to yourself and tell us at once if you think someone else has used your account.",
                "The owner of a workspace decides who else can see its data and can remove people at any time."]),
            ("Your data stays yours", [
                "You keep all rights to the data you upload. We use it only to run the service for you, as the "
                "privacy notice explains. You can download it or delete it from the app at any time."]),
            ("Fair use", [
                "Don't upload data you have no right to use, try to get into other workspaces, overload the service "
                "or use it for anything unlawful. We may suspend a workspace that does, and will tell the owner why."]),
            ("Plans and payment", [
                "Paid plans are paid ahead for 1, 3 or 12 months through Paystack and do not renew by themselves. "
                "Owners get an email before a paid period ends. When it ends the workspace moves to the free plan; "
                "nothing is deleted. Prices are shown on the Plan and billing page before you pay.",
                "Refunds follow the refund policy."]),
            ("Results are a guide", [
                "Answers, alerts and summaries are worked out from your data and can be wrong when the data is wrong "
                "or incomplete. Check figures before you rely on them for money decisions."]),
            ("Availability and liability", [
                "We work to keep the service running and backed up daily, but can't promise it never stops. As far as "
                "the law allows, our liability for any claim is limited to what you paid us in the 12 months before it."]),
            ("Ending", [
                "You can close a workspace or delete your account in the app whenever you like. We may end the service "
                "with 30 days' notice by email, and you can download your data in that time."]),
            ("Law", ["These terms are governed by the laws of the Federal Republic of Nigeria."]),
        ])

    def privacy(self) -> str:
        s = self.settings()
        return self._page("Privacy notice", [
            ("Who is responsible", [
                f"{s['name']}, {s['address']}, is the data controller for account details and acts for you (as data "
                f"processor) for the business data you upload. Contact: {s['privacy']}."]),
            ("What we keep", self.data_kept),
            ("Why, and on what basis", [
                "To provide the service you signed up for (contract), to keep it secure and prevent abuse "
                "(legitimate interest), and to keep payment records (legal obligation). We don't sell data or use "
                "it for advertising."]),
            ("Who else handles it", self.processors),
            ("Where it is kept", [
                f"On our server in {s['location']}, with daily backups. If data is ever moved outside Nigeria, it will "
                "be under the safeguards the Nigeria Data Protection Act 2023 requires."]),
            ("How long", [
                "Your business data stays until you delete it, close the workspace or delete your account; it leaves "
                "the backups within 14 days after that. Sign-in records and the activity log are kept for up to "
                "12 months. Payment records are kept for 6 years for tax law."]),
            ("Your rights", [
                "You can see, download, correct and delete your data in the app, and object to or ask us to limit how "
                f"we use it by writing to {s['privacy']}. We answer within 30 days. You can also complain to the "
                "Nigeria Data Protection Commission (ndpc.gov.ng)."]),
            ("Security", [
                "Passwords are stored as slow one-way hashes, every connection is encrypted, and each workspace's data "
                f"is kept apart from the others. Report a security problem to {s['security']}."]),
        ])

    def refunds(self) -> str:
        s = self.settings()
        return self._page("Refund policy", [
            ("First payment", [
                f"If the service isn't right for you, write to {s['support']} within {s['refund_days']} days of your "
                "first payment for a workspace and we refund it in full through Paystack."]),
            ("Later payments", [
                "Later payments are not refunded for time already used. If you paid for 3 or 12 months and close the "
                "workspace early, write to us and we refund the whole months left, less any discount you received."]),
            ("Our mistakes", [
                "If you were charged twice or the service was down for more than a day in a paid period, we refund "
                "or add the lost days, whichever you prefer."]),
            ("How refunds arrive", [
                "Refunds go back to the card or account you paid with, usually within 5 to 10 working days of our "
                "approval, depending on your bank."]),
        ])

    def security_txt(self) -> str:
        s = self.settings()
        expires = (datetime.now(timezone.utc) + timedelta(days=180)).strftime("%Y-%m-%dT00:00:00Z")
        lines = [f"Contact: mailto:{s['security']}", f"Expires: {expires}", "Preferred-Languages: en"]
        if s["url"]:
            lines += [f"Canonical: {s['url']}/.well-known/security.txt", f"Policy: {s['url']}/legal/privacy"]
        return "\n".join(lines) + "\n"
