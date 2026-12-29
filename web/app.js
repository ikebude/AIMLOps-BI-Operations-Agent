// BI Operations Agent web app: sign-in, ask, data, meanings, team, API keys, activity, account, admin.
import { h, clear, toast, notice, fmt, when, logo } from "./dom.js";
import { api, download, session, ApiError } from "./api.js";
import { chartFor } from "./chart.js";

const root = document.getElementById("root");
const state = { user: null, workspaces: [], history: [], uploadNotes: [] };

const currentWorkspace = () => state.workspaces.find((w) => w.id === session.workspace) || state.workspaces[0] || null;
const isOwner = () => currentWorkspace()?.role === "owner";

function errorText(err) {
  return err instanceof ApiError ? err.message : "Something went wrong. Try again.";
}

// A button that disables itself while its request runs and shows errors in place.
function action(label, fn, cls = "") {
  const btn = h("button", { class: cls, type: "button" }, label);
  btn.addEventListener("click", async () => {
    btn.disabled = true;
    try { await fn(); } catch (err) { toast(errorText(err)); } finally { btn.disabled = false; }
  });
  return btn;
}

// ---- routing ---------------------------------------------------------------------------
const routes = {
  "/signin": signInPage,
  "/signup": signUpPage,
  "/forgot": forgotPage,
  "/reset": resetPage,
  "/verify": verifyPage,
  "/invite": invitePage,
  "/account": accountPage,
  "/billing": billingPage,
  "/week": weekPage,
  "/ask": askPage,
  "/data": dataPage,
  "/definitions": definitionsPage,
  "/team": teamPage,
  "/keys": keysPage,
  "/activity": activityPage,
  "/admin": adminPage,
};

async function loadMe() {
  const me = await api("GET", "/v1/me");
  state.user = me.user;
  state.workspaces = me.workspaces;
  if (!state.workspaces.some((w) => w.id === session.workspace)) {
    session.workspace = state.workspaces[0]?.id || null;
  }
}

// Links in emails look like /app/#reset=TOKEN. The token is moved out of the address bar
// (and browser history) into this tab's storage before the page is drawn.
const LINK_KEY = "bia.link";
const PUBLIC_PAGES = new Set([signInPage, signUpPage, forgotPage, resetPage, verifyPage, invitePage]);

function takeEmailLink() {
  const m = (window.location.hash || "").match(/^#(reset|verify|invite)=([A-Za-z0-9_-]{10,200})$/);
  if (!m) return false;
  sessionStorage.setItem(LINK_KEY, JSON.stringify({ kind: m[1], token: m[2] }));
  history.replaceState(null, "", `${window.location.pathname}#/${m[1]}`);
  return true;
}

function linkToken(kind) {
  try {
    const link = JSON.parse(sessionStorage.getItem(LINK_KEY) || "null");
    return link && link.kind === kind ? link.token : null;
  } catch { return null; }
}

const forgetLink = () => sessionStorage.removeItem(LINK_KEY);

async function render() {
  takeEmailLink();
  // Paystack sends people back to #/billing with ?reference=... added, so drop any query.
  const path = ((window.location.hash || "#/ask").slice(1) || "/ask").split("?")[0];
  const page = routes[path] || askPage;
  const publicPage = PUBLIC_PAGES.has(page);
  if (!session.token && !publicPage) {
    window.location.hash = "#/signin";
    return;
  }
  if (session.token && !state.user && !publicPage) {
    try { await loadMe(); } catch (err) { if (!(err instanceof ApiError) || err.status !== 401) toast(errorText(err)); return; }
  }
  if (publicPage) {
    clear(root).appendChild(page());
    return;
  }
  clear(root).appendChild(shell(path, page));
}

window.addEventListener("hashchange", render);

// ---- layout ----------------------------------------------------------------------------
function shell(path, page) {
  const ws = currentWorkspace();
  const link = (href, label) => h("a", { href: `#${href}`, class: path === href ? "active" : "" }, label);
  const switcher = h("select", {
    "aria-label": "Workspace",
    onchange: (e) => { session.workspace = e.target.value; state.history = []; render(); },
  }, state.workspaces.map((w) => h("option", { value: w.id, selected: w.id === ws?.id }, w.name)));

  const main = h("main", { class: "main" });
  const layout = h("div", { class: "layout" },
    h("aside", { class: "sidebar" },
      logo(),
      h("div", {}, h("label", { for: "ws" }, "Workspace"), switcher),
      h("nav", { "aria-label": "Main" },
        link("/ask", "Ask"),
        link("/week", "This week"),
        link("/data", "Data"),
        link("/definitions", "Column meanings"),
        link("/team", "Team"),
        link("/billing", "Plan and billing"),
        isOwner() ? link("/keys", "API keys") : null,
        isOwner() ? link("/activity", "Activity") : null,
        state.user?.is_admin ? link("/admin", "Admin") : null,
        link("/account", "Your account"),
      ),
      h("div", {}, action("New workspace", newWorkspace)),
      h("div", { class: "foot" },
        h("div", {}, state.user?.email),
        state.user && !state.user.email_verified ? h("a", { href: "#/account", class: "small" }, "Confirm your email") : null,
        h("button", { class: "link", type: "button", onclick: signOut }, "Sign out"),
        h("div", { class: "small muted mt-12" }, h("a", { href: "/legal/terms" }, "Terms"), " · ",
          h("a", { href: "/legal/privacy" }, "Privacy"), " · ", h("a", { href: "/legal/refunds" }, "Refunds"))),
    ),
    main);
  switcher.id = "ws";
  Promise.resolve(page(main, ws)).catch((err) => main.appendChild(notice("bad", errorText(err))));
  return layout;
}

async function signOut() {
  try { await api("POST", "/v1/auth/logout"); } catch { /* already signed out */ }
  session.clear();
  state.user = null;
  state.workspaces = [];
  window.location.hash = "#/signin";
}

async function newWorkspace() {
  const name = window.prompt("Name of the new workspace");
  if (!name) return;
  const ws = await api("POST", "/v1/workspaces", { json: { name } });
  await loadMe();
  session.workspace = ws.id;
  toast(`Created ${ws.name}.`);
  render();
}

function pageHead(title, subtitle, ...right) {
  return h("div", { class: "page-head" },
    h("div", {}, h("h1", {}, title), subtitle ? h("p", { class: "muted" }, subtitle) : null),
    h("div", { class: "row" }, ...right));
}

// ---- sign in / sign up -----------------------------------------------------------------
function authCard(title, form, footer) {
  return h("div", { class: "auth" }, h("div", { class: "auth-card" }, logo(), h("div", { class: "card" }, h("h1", {}, title), form), footer,
    h("p", { class: "small muted mt-12" }, h("a", { href: "/legal/terms" }, "Terms"), " · ", h("a", { href: "/legal/privacy" }, "Privacy"), " · ",
      h("a", { href: "/legal/refunds" }, "Refunds"))));
}

function signInPage() {
  const msg = h("div");
  const email = h("input", { type: "email", id: "email", autocomplete: "email", required: true });
  const password = h("input", { type: "password", id: "password", autocomplete: "current-password", required: true });
  const submit = h("button", { class: "primary", type: "submit" }, "Sign in");
  const form = h("form", {
    onsubmit: async (e) => {
      e.preventDefault();
      submit.disabled = true;
      clear(msg);
      try {
        const res = await api("POST", "/v1/auth/login", { json: { email: email.value, password: password.value } });
        session.token = res.token;
        state.user = res.user;
        state.workspaces = res.workspaces;
        session.workspace = res.workspaces[0]?.id || null;
        window.location.hash = "#/ask";
      } catch (err) {
        msg.appendChild(notice("bad", errorText(err)));
      } finally {
        submit.disabled = false;
      }
    },
  }, msg, h("label", { for: "email" }, "Email"), email, h("label", { for: "password" }, "Password"), password,
    h("div", { class: "row mt-16" }, submit));
  return authCard("Sign in", form, h("p", { class: "muted small mt-12" },
    h("a", { href: "#/forgot" }, "Forgot your password?"), " · New here? ", h("a", { href: "#/signup" }, "Create an account")));
}

function signUpPage() {
  const msg = h("div");
  const email = h("input", { type: "email", id: "email", autocomplete: "email", required: true });
  const password = h("input", { type: "password", id: "password", autocomplete: "new-password", minlength: 10, required: true });
  const company = h("input", { type: "text", id: "company", required: true, maxlength: 80, placeholder: "e.g. Ada Stores" });
  const submit = h("button", { class: "primary", type: "submit" }, "Create account");
  const form = h("form", {
    onsubmit: async (e) => {
      e.preventDefault();
      submit.disabled = true;
      clear(msg);
      try {
        const res = await api("POST", "/v1/auth/signup", {
          json: { email: email.value, password: password.value, workspace_name: company.value },
        });
        session.token = res.token;
        state.user = res.user;
        state.workspaces = [res.workspace];
        session.workspace = res.workspace.id;
        window.location.hash = "#/data";
      } catch (err) {
        msg.appendChild(notice("bad", errorText(err)));
      } finally {
        submit.disabled = false;
      }
    },
  }, msg,
    h("label", { for: "company" }, "Business or workspace name"), company,
    h("label", { for: "email" }, "Email"), email,
    h("label", { for: "password" }, "Password (10 characters or more)"), password,
    h("div", { class: "row mt-16" }, submit));
  return authCard("Create your account", form, h("p", { class: "muted small mt-12" }, "Already have one? ", h("a", { href: "#/signin" }, "Sign in")));
}

// ---- password reset, email confirmation, invitations ----------------------------------
function busyForm(fields, label, run) {
  const msg = h("div");
  const submit = h("button", { class: "primary", type: "submit" }, label);
  const form = h("form", {
    onsubmit: async (e) => {
      e.preventDefault();
      submit.disabled = true;
      clear(msg);
      try { await run(msg); } catch (err) { msg.appendChild(notice("bad", errorText(err))); } finally { submit.disabled = false; }
    },
  }, msg, ...fields, h("div", { class: "row mt-16" }, submit));
  return form;
}

const backToSignIn = () => h("p", { class: "muted small mt-12" }, h("a", { href: "#/signin" }, "Back to sign in"));

function forgotPage() {
  const email = h("input", { type: "email", id: "email", autocomplete: "email", required: true });
  const form = busyForm([h("label", { for: "email" }, "Email"), email], "Send reset link", async (msg) => {
    const res = await api("POST", "/v1/auth/password-reset", { json: { email: email.value } });
    msg.appendChild(notice("ok", res.detail));
  });
  return authCard("Reset your password", form, backToSignIn());
}

function resetPage() {
  const token = linkToken("reset");
  if (!token) return authCard("Reset your password", notice("warn", "Open the link from your email to choose a new password."), backToSignIn());
  const password = h("input", { type: "password", id: "password", autocomplete: "new-password", minlength: 10, required: true });
  const form = busyForm([h("label", { for: "password" }, "New password (10 characters or more)"), password], "Save new password", async (msg) => {
    const res = await api("POST", "/v1/auth/password-reset/confirm", { json: { token, password: password.value } });
    forgetLink();
    clear(msg).appendChild(notice("ok", res.detail));
  });
  return authCard("Choose a new password", form, backToSignIn());
}

function verifyPage() {
  const token = linkToken("verify");
  const out = h("div", {}, token ? h("p", { class: "muted" }, "Confirming…") : notice("warn", "Open the link from your email to confirm it."));
  if (token) {
    api("POST", "/v1/auth/verify-email/confirm", { json: { token } })
      .then((res) => { forgetLink(); if (state.user) state.user.email_verified = true; clear(out).appendChild(notice("ok", res.detail)); })
      .catch((err) => clear(out).appendChild(notice("bad", errorText(err))));
  }
  return authCard("Confirm your email", out, h("p", { class: "muted small mt-12" }, h("a", { href: "#/ask" }, "Go to the app")));
}

function invitePage() {
  const token = linkToken("invite");
  if (!token) return authCard("Join a workspace", notice("warn", "Open the invitation link from your email."), backToSignIn());
  const password = h("input", { type: "password", id: "password", autocomplete: "new-password", minlength: 10 });
  const form = busyForm([
    h("p", { class: "muted small" }, "New here? Choose a password to create your account. Already have an account? Leave it blank."),
    h("label", { for: "password" }, "Password (10 characters or more)"), password,
  ], "Join workspace", async (msg) => {
    const res = await api("POST", "/v1/invites/accept", { json: { token, password: password.value || null } });
    forgetLink();
    if (res.token) {
      session.token = res.token;
      session.workspace = res.workspace.id;
      state.user = null;
      window.location.hash = "#/ask";
      return;
    }
    clear(msg).appendChild(notice("ok", `${res.detail}`));
  });
  return authCard("Join a workspace", form, backToSignIn());
}

// ---- your account ----------------------------------------------------------------------
async function accountPage(main) {
  const current = h("input", { type: "password", id: "cur", autocomplete: "current-password", required: true });
  const next = h("input", { type: "password", id: "new", autocomplete: "new-password", minlength: 10, required: true });
  const pwForm = busyForm([
    h("label", { for: "cur" }, "Current password"), current,
    h("label", { for: "new" }, "New password (10 characters or more)"), next,
  ], "Change password", async (msg) => {
    const res = await api("POST", "/v1/me/password", { json: { current_password: current.value, new_password: next.value } });
    current.value = ""; next.value = "";
    msg.appendChild(notice("ok", res.detail));
  });
  const emailCard = h("div", { class: "card" }, h("h2", {}, "Email"), h("p", {}, state.user.email),
    state.user.email_verified
      ? h("span", { class: "badge ok" }, "Confirmed")
      : h("div", {}, h("p", { class: "muted small" }, "Not confirmed yet. Confirming lets you get password reset links you can trust."),
        action("Send confirmation link", async () => { const res = await api("POST", "/v1/auth/verify-email"); toast(res.detail); })));
  const digestBox = h("input", { type: "checkbox", id: "digest", checked: state.user.weekly_digest !== false });
  digestBox.addEventListener("change", async () => {
    try {
      await api("PUT", "/v1/me/preferences", { json: { weekly_digest: digestBox.checked } });
      state.user.weekly_digest = digestBox.checked;
      toast(digestBox.checked ? "You'll get the weekly summary." : "Weekly summary emails are off.");
    } catch (err) { digestBox.checked = !digestBox.checked; toast(errorText(err)); }
  });
  const digestCard = h("div", { class: "card" }, h("h2", {}, "Emails"),
    h("div", { class: "row" }, digestBox, h("label", { for: "digest" }, "Send me the weekly summary for workspaces I own")));
  main.append(pageHead("Your account"), emailCard, digestCard, h("div", { class: "card" }, h("h2", {}, "Password"), pwForm));

  // Where you're signed in, so a lost phone or a shared computer can be signed out from here.
  const signins = h("div", { class: "card" }, h("h2", {}, "Where you're signed in"),
    h("p", { class: "small muted" }, "A sign-in ends after 12 hours without use, or 7 days at most."));
  const { sessions } = await api("GET", "/v1/me/sessions");
  signins.append(h("div", { class: "table-wrap" }, h("table", {},
    h("thead", {}, h("tr", {}, h("th", {}, "Browser"), h("th", {}, "Address"), h("th", {}, "Last used"), h("th", {}, ""))),
    h("tbody", {}, sessions.map((s) => h("tr", {},
      h("td", { class: "small" }, s.user_agent || "Unknown"), h("td", { class: "mono small" }, s.ip || ""),
      h("td", { class: "small muted" }, when(s.last_seen_at || s.created_at)),
      h("td", {}, s.current ? h("span", { class: "badge ok" }, "This one")
        : action("Sign out", async () => { await api("DELETE", `/v1/me/sessions/${s.id}`); render(); }, "link"))))))));
  if (sessions.length > 1) {
    signins.append(h("div", { class: "row mt-12" }, action("Sign out everywhere else", async () => {
      const res = await api("POST", "/v1/me/sessions/end-others"); toast(`Signed out of ${res.ended} other place${res.ended === 1 ? "" : "s"}.`); render();
    })));
  }
  main.append(signins);

  const pw = h("input", { type: "password", id: "del-pw", autocomplete: "current-password" });
  const confirmIn = h("input", { type: "text", id: "del-confirm", placeholder: "DELETE", autocomplete: "off" });
  main.append(h("div", { class: "card" }, h("h2", {}, "Delete your account"),
    h("p", { class: "small muted" }, "This deletes your account and every workspace where you are the only person, with all its data. Workspaces you share stay with the others; if you are their only owner, make someone else an owner first. It can't be undone, so download anything you want to keep first."),
    h("label", { for: "del-pw" }, "Your password"), pw,
    h("label", { for: "del-confirm" }, "Type DELETE to confirm"), confirmIn,
    h("div", { class: "row mt-12" }, action("Delete my account", async () => {
      await api("POST", "/v1/me/delete", { json: { password: pw.value, confirm: confirmIn.value } });
      session.clear();
      window.location.hash = "#/signin";
      toast("Your account is deleted.");
    }, "danger"))));
}

// ---- this week: summary and unusual days ------------------------------------------------
async function weekPage(main, ws) {
  main.append(pageHead("This week", "How the last 7 days compare with the 7 before, and any unusual days."));
  let digest;
  try {
    digest = await api("GET", "/v1/digest/weekly", { workspace: ws.id });
  } catch (err) {
    if (err instanceof ApiError && err.status === 409) {
      main.append(notice("warn", err.message), h("p", {}, h("a", { href: "#/definitions" }, "Go to column meanings")));
      return;
    }
    throw err;
  }
  if (digest.source !== "your_data") {
    main.append(notice("warn", "This summary uses the demo data. Upload your own data and confirm its meanings to see yours."));
    return;
  }
  for (const t of digest.tables || []) {
    main.append(h("p", { class: "muted small" }, `${t.table}: ${t.period.from} to ${t.period.to}`));
    main.append(h("div", { class: "grid-3" }, ...t.measures.map((m) => h("div", { class: "card" },
      h("h2", {}, m.measure),
      h("div", { class: "price" }, fmt(m.this_week)),
      h("p", { class: "small muted" }, m.change_pct === null ? "No data the week before" : `${m.change_pct >= 0 ? "Up" : "Down"} ${Math.abs(m.change_pct)}% from ${fmt(m.last_week)}`),
      m.top_movers.length ? h("ul", {}, m.top_movers.slice(0, 3).map((mv) =>
        h("li", { class: "small" }, `${mv.value} (${mv.split}): ${mv.change >= 0 ? "+" : "−"}${fmt(Math.abs(mv.change))}`))) : null))));
  }
  if (digest.text) {
    // Many owners share figures on WhatsApp; this opens it with the summary filled in, nothing is sent until they press send.
    main.append(h("div", { class: "row mb-12" },
      h("a", { class: "btn", href: `https://wa.me/?text=${encodeURIComponent(`${digest.title}\n\n${digest.text}`)}`, target: "_blank", rel: "noopener noreferrer" }, "Share on WhatsApp"),
      action("Copy summary", async () => { await navigator.clipboard.writeText(`${digest.title}\n\n${digest.text}`); toast("Copied."); })));
  }
  main.append(h("div", { class: "card" }, h("h2", {}, "Unusual days"),
    digest.alerts.length
      ? h("ul", {}, digest.alerts.map((a) => h("li", {}, h("span", { class: `badge ${a.severity === "critical" ? "bad" : ""}` }, a.direction), " ", a.note)))
      : h("div", { class: "empty" }, "Nothing unusual in the last 7 days.")));
  main.append(await closedDaysCard(ws));
}

// Days alerts leave alone: public holidays, plus days the owner adds (stocktaking, a strike).
async function closedDaysCard(ws) {
  const card = h("div", { class: "card" }, h("h2", {}, "Holidays and closed days"),
    h("p", { class: "small muted" }, "Alerts compare each day with the same weekday in earlier weeks and skip public holidays and the day either side. Add any other day your business was closed or unusual."));
  let data;
  try { data = await api("GET", `/v1/workspaces/${ws.id}/holidays`); } catch (err) { card.append(notice("warn", errorText(err))); return card; }
  const list = h("ul", {});
  const draw = (days) => {
    clear(list);
    if (!days.length) list.append(h("li", { class: "small muted" }, "No days added yet."));
    for (const d of days) {
      list.append(h("li", { class: "small" }, `${d.date}: ${d.name} `,
        isOwner() ? action("Remove", async () => {
          const res = await api("PUT", `/v1/workspaces/${ws.id}/holidays`, { json: { days: data.yours.filter((x) => x.date !== d.date) } });
          data.yours = res.yours; draw(data.yours);
        }, "link") : null));
    }
  };
  draw(data.yours);
  card.append(list);
  if (isOwner()) {
    const dateIn = h("input", { type: "date", id: "closed-date", required: true });
    const nameIn = h("input", { type: "text", id: "closed-name", maxlength: "60", placeholder: "Stocktaking" });
    const form = h("form", { class: "row" },
      h("label", { for: "closed-date" }, "Date"), dateIn, h("label", { for: "closed-name" }, "Reason"), nameIn,
      h("button", { type: "submit" }, "Add day"));
    form.addEventListener("submit", async (e) => {
      e.preventDefault();
      try {
        const res = await api("PUT", `/v1/workspaces/${ws.id}/holidays`, { json: { days: [...data.yours, { date: dateIn.value, name: nameIn.value || "Closed" }] } });
        data.yours = res.yours; draw(data.yours); form.reset();
      } catch (err) { toast(errorText(err)); }
    });
    card.append(form);
  }
  const upcoming = data.national.filter((d) => d.date >= new Date().toISOString().slice(0, 10)).slice(0, 4);
  if (upcoming.length) card.append(h("p", { class: "small muted mt-12" }, `Next public holidays: ${upcoming.map((d) => `${d.name} (${d.date})`).join(", ")}. ${data.note}`));
  return card;
}

// ---- plan and billing ------------------------------------------------------------------
const naira = (n) => (n ? `₦${fmt(n)}` : "Free");

function paymentReference() {
  const pick = (q) => new URLSearchParams(q).get("reference") || new URLSearchParams(q).get("trxref");
  const hash = window.location.hash || "";
  return pick(window.location.search) || (hash.includes("?") ? pick(hash.slice(hash.indexOf("?"))) : null);
}

function meter(label, used, limit) {
  const pct = limit ? Math.min(100, Math.round((used / limit) * 100)) : 0;
  return h("div", { class: "mt-12" },
    h("div", { class: "row" }, h("div", { class: "grow small" }, label), h("div", { class: "small muted" }, `${fmt(used)} of ${fmt(limit)}`)),
    h("div", { class: "meter", role: "progressbar", "aria-label": label, "aria-valuenow": used, "aria-valuemax": limit },
      h("div", { class: `meter-fill w-${Math.round(pct / 5) * 5}${pct >= 100 ? " full" : ""}` })));
}

async function billingPage(main, ws) {
  const owner = isOwner();
  const ref = owner ? paymentReference() : null;
  let b;
  if (ref) {
    // Back from Paystack: ask it directly, in case its webhook hasn't arrived yet.
    history.replaceState(null, "", `${window.location.pathname}#/billing`);
    try {
      b = await api("POST", `/v1/workspaces/${ws.id}/billing/verify`, { json: { reference: ref } });
      main.append(notice("ok", `Thanks. ${ws.name} is on the ${b.plan.name} plan.`));
    } catch (err) {
      main.append(notice("warn", `${errorText(err)} If you paid, the plan updates as soon as Paystack confirms it.`));
    }
  }
  b = b || await api("GET", `/v1/workspaces/${ws.id}/billing`);
  const plan = b.plan;
  const ends = b.current_period_end && plan.code !== "free" ? `Paid until ${when(b.current_period_end)}` : "No end date";
  main.append(pageHead("Plan and billing", `${ws.name} is on the ${plan.name} plan.`),
    b.lapsed ? notice("warn", "The paid plan ended, so this workspace is back on Free. Pay again to restore it.") : null,
    h("div", { class: "card" }, h("h2", {}, `This month (${b.usage.month})`),
      meter("Questions asked", b.usage.questions, plan.questions_per_month),
      meter("People, invitations included", b.usage.members, plan.members),
      h("p", { class: "small muted mt-12" }, ends, b.enforced ? "" : " · Limits are shown but not enforced on this server.")));

  // How long to pay for: 1, 3 or 12 months (a year costs ten months).
  const terms = b.terms || [{ months: 1, pay_for_months: 1 }];
  let months = 1;
  const termPick = owner && b.payments_enabled && terms.length > 1 ? h("div", { class: "row mb-12" },
    h("label", { for: "term" }, "Pay for"),
    h("select", { id: "term", onchange: (e) => { months = Number(e.target.value); } },
      terms.map((t) => h("option", { value: String(t.months) },
        t.months === 1 ? "1 month" : t.pay_for_months < t.months ? `${t.months} months (${t.months - t.pay_for_months} free)` : `${t.months} months`))),
    h("span", { class: "small muted" }, "Plans don't renew by themselves. Owners get an email 7, 3 and 1 days before the end.")) : null;
  const cards = b.plans.map((p) => h("div", { class: `card plan${p.code === plan.code ? " current" : ""}` },
    h("h2", {}, p.name), h("div", { class: "price" }, naira(p.price_ngn), p.price_ngn ? h("span", { class: "small muted" }, " a month") : null),
    h("ul", {},
      h("li", {}, `${fmt(p.questions_per_month)} questions a month`),
      h("li", {}, `${p.members} people`),
      h("li", {}, `${p.datasets} datasets, files up to ${p.max_upload_mb} MB`)),
    p.code === plan.code && p.code !== "free" && owner && b.payments_enabled
      ? action("Pay to extend", () => checkout(ws, p.code, months), "")
      : p.code === plan.code ? h("span", { class: "badge" }, "Current plan")
      : p.price_ngn && owner && b.payments_enabled ? action(`Choose ${p.name}`, () => checkout(ws, p.code, months), "primary")
      : null));
  if (termPick) main.append(termPick);
  main.append(h("div", { class: "grid-3" }, ...cards));
  if (owner && !b.payments_enabled) main.append(notice("warn", "Online payments aren't set up on this server yet. Contact the provider to change plans."));
  if (!owner) main.append(h("p", { class: "small muted" }, "Only owners can change the plan."));

  if (owner && b.payments?.length) {
    main.append(h("div", { class: "card" }, h("h2", {}, "Payments"), h("div", { class: "table-wrap" }, h("table", {},
      h("thead", {}, h("tr", {}, h("th", {}, "Started"), h("th", {}, "Plan"), h("th", { class: "num" }, "Amount"), h("th", {}, "Status"), h("th", {}, "Reference"))),
      h("tbody", {}, b.payments.map((p) => h("tr", {},
        h("td", { class: "small muted" }, when(p.created_at)), h("td", {}, `${p.plan}${p.months > 1 ? ` × ${p.months} months` : ""}`), h("td", { class: "num" }, naira(p.amount_kobo / 100)),
        h("td", {}, h("span", { class: `badge ${p.status === "paid" ? "ok" : p.status === "failed" ? "bad" : ""}` }, p.status)),
        h("td", { class: "mono small" }, p.reference))))))));
  }
}

async function checkout(ws, plan, months = 1) {
  const res = await api("POST", `/v1/workspaces/${ws.id}/billing/checkout`, { json: { plan, months } });
  const url = new URL(res.authorization_url);
  // The server only returns Paystack addresses; check again before leaving the app.
  if (url.protocol !== "https:" || !url.hostname.endsWith(".paystack.com")) throw new ApiError(502, "Unexpected payment page.");
  window.location.assign(url.href);
}

// ---- ask -------------------------------------------------------------------------------
async function askPage(main, ws) {
  const defs = await api("GET", `/v1/workspaces/${ws.id}/definitions`).catch(() => ({ status: "none", tables: {} }));
  const usesOwnData = defs.status === "confirmed";
  const examples = usesOwnData ? ownExamples(defs) : [
    "What was the total revenue in Lagos in 2025?",
    "Orders by channel in Q4 2025",
    "Which store had the highest gross margin in December 2025?",
  ];
  const input = h("input", { type: "text", id: "q", placeholder: "Ask a question about your numbers", maxlength: 2000, autocomplete: "off" });
  const result = h("div");
  const history = h("div", { class: "history" });

  async function ask(question) {
    if (!question.trim()) return;
    input.value = question;
    clear(result).appendChild(h("p", { class: "muted" }, "Working it out…"));
    try {
      const res = await api("POST", "/v1/ask", { json: { question }, workspace: ws.id });
      state.history = [question, ...state.history.filter((q) => q !== question)].slice(0, 8);
      clear(result).appendChild(answerCard(res));
      drawHistory();
    } catch (err) {
      clear(result).appendChild(notice("bad", errorText(err)));
    }
  }

  function drawHistory() {
    clear(history);
    if (!state.history.length) return;
    history.appendChild(h("h3", {}, "Recent questions"));
    state.history.forEach((q) => history.appendChild(h("button", { type: "button", onclick: () => ask(q) }, q)));
  }

  main.append(
    pageHead("Ask", usesOwnData ? "Answers come from your confirmed data." : "Answers come from the demo shop data until you upload yours and confirm what the columns mean."),
    h("form", { class: "ask-box", onsubmit: (e) => { e.preventDefault(); ask(input.value); } },
      h("label", { for: "q", class: "sr-only" }, "Question"), input, h("button", { class: "primary", type: "submit" }, "Ask")),
    h("div", { class: "chips" }, examples.map((q) => h("button", { class: "chip", type: "button", onclick: () => ask(q) }, q))),
    h("div", { class: "mt-20" }, result),
    history);
  drawHistory();
  input.focus();
}

function ownExamples(defs) {
  const out = [];
  for (const t of Object.values(defs.tables || {})) {
    const m = Object.values(t.measures || {})[0];
    const d = Object.values(t.dimensions || {})[0];
    if (m && d) out.push(`Total ${m.label} by ${d.label}`);
    if (m && t.date_column) out.push(`${m.label} by month`);
    if (m && d) out.push(`Top 5 ${d.label} by ${m.label} last month`);
    if (out.length >= 3) break;
  }
  return out.slice(0, 3);
}

function answerCard(res) {
  const card = h("div", { class: "card answer" });
  if (res.status === "not_understood") {
    card.append(h("h3", {}, "I didn't understand that yet"), h("p", { class: "muted" }, res.summary_text));
    return card;
  }
  if (res.status === "blocked") {
    card.append(notice("bad", res.summary_text), sqlBlock(res.sql));
    return card;
  }
  if (res.status === "error") {
    card.append(notice("warn", res.summary_text), sqlBlock(res.sql));
    return card;
  }
  const rows = res.rows || [];
  const cols = res.columns || [];
  if (rows.length === 1 && cols.length <= 4) {
    card.append(h("div", { class: "kpis" }, cols.map((c) => h("div", { class: "kpi" }, h("div", { class: "v" }, fmt(rows[0][c])), h("div", { class: "k" }, c.replaceAll("_", " "))))));
  } else {
    card.append(h("p", { class: "summary" }, res.summary_text));
    const chart = chartFor(res.chart_spec, rows);
    if (chart) card.append(chart);
  }
  if (rows.length) card.append(resultTable(cols, rows));
  if (res.data_through) card.append(h("p", { class: "small mt-10" }, `Your data runs up to ${res.data_through}.`));
  if (res.method) card.append(h("p", { class: "muted small" }, res.method));
  card.append(h("p", { class: "muted small mt-10" }, `${rows.length} row${rows.length === 1 ? "" : "s"} · ${fmt(res.latency_ms)} ms`), sqlBlock(res.sql));
  return card;
}

function sqlBlock(sql) {
  if (!sql) return null;
  return h("details", {}, h("summary", {}, "Show the SQL"), h("pre", { class: "mono" }, sql));
}

function resultTable(cols, rows) {
  const numeric = new Set(cols.filter((c) => rows.every((r) => r[c] === null || typeof r[c] === "number")));
  return h("div", { class: "table-wrap" }, h("table", {},
    h("thead", {}, h("tr", {}, cols.map((c) => h("th", { class: numeric.has(c) ? "num" : "" }, c.replaceAll("_", " "))))),
    h("tbody", {}, rows.slice(0, 200).map((r) => h("tr", {}, cols.map((c) => h("td", { class: numeric.has(c) ? "num" : "" }, fmt(r[c]))))))));
}

// ---- data ------------------------------------------------------------------------------
async function dataPage(main, ws) {
  const list = await api("GET", `/v1/workspaces/${ws.id}/datasets`);
  const owner = isOwner();
  main.append(pageHead("Data", "Your datasets in this workspace. Upload a CSV or Excel file, or import a Google Sheet."));

  if (owner) {
    const nameInput = h("input", { type: "text", id: "dsname", placeholder: "e.g. sales", maxlength: 55 });
    const fileInput = h("input", { type: "file", id: "file", accept: ".csv,.xlsx,text/csv,application/vnd.openxmlformats-officedocument.spreadsheetml.sheet" });
    const drop = h("div", { class: "drop" }, "Drop a .csv or .xlsx file here, or choose one below.");
    const status = h("div");
    const upload = async (file) => {
      if (!file) return;
      const name = nameInput.value.trim() || file.name.replace(/\.[^.]+$/, "");
      const type = file.name.toLowerCase().endsWith(".xlsx")
        ? "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet" : "text/csv";
      clear(status).appendChild(h("p", { class: "muted" }, `Uploading ${file.name}…`));
      try {
        const res = await api("PUT", `/v1/workspaces/${ws.id}/datasets/${encodeURIComponent(name)}`, { body: file, headers: { "Content-Type": type } });
        toast(`${res.table}: ${fmt(res.rows)} rows loaded. Check the column meanings next.`);
        state.uploadNotes = res.notes || [];
        window.location.hash = "#/definitions";
      } catch (err) {
        clear(status).appendChild(notice("bad", errorText(err)));
      }
    };
    drop.addEventListener("dragover", (e) => { e.preventDefault(); drop.classList.add("over"); });
    drop.addEventListener("dragleave", () => drop.classList.remove("over"));
    drop.addEventListener("drop", (e) => { e.preventDefault(); drop.classList.remove("over"); upload(e.dataTransfer.files[0]); });
    fileInput.addEventListener("change", () => upload(fileInput.files[0]));

    const sheetUrl = h("input", { type: "url", id: "sheet", placeholder: "https://docs.google.com/spreadsheets/d/…" });
    const sheetName = h("input", { type: "text", id: "sheetname", placeholder: "e.g. sales", maxlength: 55 });
    const sheetStatus = h("div");

    main.append(h("div", { class: "grid-2" },
      h("div", { class: "card" }, h("h2", {}, "Upload a file"),
        h("label", { for: "dsname" }, "Dataset name (optional)"), nameInput,
        h("div", { class: "mt-12" }, drop),
        h("label", { for: "file" }, "Or choose a file"), fileInput, status,
        h("p", { class: "muted small mt-10" }, "Up to 20 MB. Uploading again under the same name replaces it.")),
      h("div", { class: "card" }, h("h2", {}, "Import a Google Sheet"),
        h("p", { class: "muted small" }, "Share the sheet as \u201cAnyone with the link can view\u201d first."),
        h("label", { for: "sheet" }, "Sheet link"), sheetUrl,
        h("label", { for: "sheetname" }, "Dataset name"), sheetName, sheetStatus,
        h("div", { class: "row mt-12" }, action("Import", async () => {
          clear(sheetStatus);
          const name = sheetName.value.trim() || "sheet";
          const res = await api("POST", `/v1/workspaces/${ws.id}/datasets/${encodeURIComponent(name)}/google-sheet`, { json: { url: sheetUrl.value } })
            .catch((err) => { sheetStatus.appendChild(notice("bad", errorText(err))); return null; });
          if (res) { toast(`${res.table}: ${fmt(res.rows)} rows imported.`); window.location.hash = "#/definitions"; }
        }, "primary")))));
  }

  const rows = list.datasets || [];
  const hasDemo = rows.some((d) => d.demo);
  const table = rows.length ? h("div", { class: "table-wrap" }, h("table", {},
    h("thead", {}, h("tr", {}, h("th", {}, "Dataset"), h("th", {}, "Source"), h("th", { class: "num" }, "Rows"), h("th", {}, "Columns"), owner ? h("th", {}, "") : null)),
    h("tbody", {}, rows.map((d) => h("tr", {},
      h("td", {}, h("strong", {}, d.table)),
      h("td", {}, h("span", { class: "badge" }, d.source?.type === "google_sheet" ? "Google Sheet" : d.demo ? "Demo" : "Upload")),
      h("td", { class: "num" }, fmt(d.rows)),
      h("td", { class: "small muted" }, d.columns.join(", ")),
      owner && !d.demo ? h("td", {}, h("div", { class: "row" },
        d.source?.type === "google_sheet" ? action("Refresh", async () => { await api("POST", `/v1/workspaces/${ws.id}/datasets/${d.table}/refresh`); toast(`${d.table} refreshed.`); render(); }) : null,
        action("Delete", async () => {
          if (!window.confirm(`Delete ${d.table}? This removes its rows from this workspace.`)) return;
          await api("DELETE", `/v1/workspaces/${ws.id}/datasets/${d.table}`); toast(`${d.table} deleted.`); render();
        }, "danger"))) : owner ? h("td", {}) : null))))) : h("div", { class: "empty" }, "No datasets yet.");

  main.append(h("div", { class: "card" },
    h("div", { class: "page-head mb-12" }, h("h2", {}, "Datasets"),
      owner && hasDemo ? action("Remove demo data", async () => {
        if (!window.confirm("Remove the demo shop data from this workspace? This can't be undone.")) return;
        await api("DELETE", `/v1/workspaces/${ws.id}/demo-data`); toast("Demo data removed."); render();
      }, "danger") : null),
    table));
}

// ---- column meanings -------------------------------------------------------------------
async function definitionsPage(main, ws) {
  const defs = await api("GET", `/v1/workspaces/${ws.id}/definitions`);
  const owner = isOwner();
  const statusBadge = defs.status === "confirmed" ? h("span", { class: "badge ok" }, "Confirmed")
    : defs.status === "draft" ? h("span", { class: "badge warn" }, "Draft, not used yet") : h("span", { class: "badge" }, "Nothing yet");
  main.append(pageHead("Column meanings", "Tell the agent which columns are amounts, which are categories and which is the date. Questions use these only after you confirm them.", statusBadge));
  if (state.uploadNotes.length) {
    main.append(...state.uploadNotes.map((n) => notice("warn", n)));
    state.uploadNotes = [];
  }

  const tables = Object.entries(defs.tables || {});
  if (!tables.length) {
    main.append(h("div", { class: "empty" }, "Upload a dataset first. A draft appears here straight after."));
    return;
  }
  const edits = JSON.parse(JSON.stringify(defs));
  const synonymsInput = (item) => h("input", {
    type: "text", value: (item.synonyms || []).join(", "), disabled: !owner, "aria-label": "Other words people use",
    oninput: (e) => { item.synonyms = e.target.value.split(",").map((s) => s.trim()).filter(Boolean); },
  });
  const labelInput = (item) => h("input", { type: "text", value: item.label || "", disabled: !owner, maxlength: 60, "aria-label": "Label", oninput: (e) => { item.label = e.target.value; } });

  for (const [name, t] of tables) {
    const et = edits.tables[name];
    const measureRows = Object.entries(et.measures || {}).map(([key, m]) => h("tr", {},
      h("td", { class: "mono" }, m.column), h("td", {}, labelInput(m)),
      h("td", {}, h("select", { disabled: !owner, "aria-label": "How to add up", onchange: (e) => { m.agg = e.target.value; } },
        [["sum", "Add up"], ["avg", "Average"], ["min", "Smallest"], ["max", "Largest"]].map(([v, l]) => h("option", { value: v, selected: m.agg === v }, l)))),
      h("td", {}, synonymsInput(m)),
      h("td", {}, owner ? h("button", { class: "link", type: "button", onclick: (e) => { delete et.measures[key]; e.target.closest("tr").remove(); } }, "Remove") : null)));
    const dimRows = Object.entries(et.dimensions || {}).map(([key, d]) => h("tr", {},
      h("td", { class: "mono" }, d.column), h("td", {}, labelInput(d)),
      h("td", { class: "small muted" }, (d.values || []).slice(0, 6).join(", ") + ((d.values || []).length > 6 ? "…" : "")),
      h("td", {}, synonymsInput(d)),
      h("td", {}, owner ? h("button", { class: "link", type: "button", onclick: (e) => { delete et.dimensions[key]; e.target.closest("tr").remove(); } }, "Remove") : null)));
    main.append(h("div", { class: "card" },
      h("h2", {}, name), h("p", { class: "muted small" }, `${fmt(t.rows)} rows${t.date_column ? ` · date column: ${t.date_column} · latest date ${t.latest_date}` : " · no date column"}`),
      h("h3", { class: "mt-12" }, "Amounts"),
      measureRows.length ? h("div", { class: "table-wrap" }, h("table", {}, h("thead", {}, h("tr", {}, h("th", {}, "Column"), h("th", {}, "Label"), h("th", {}, "How to add up"), h("th", {}, "Other words people use (comma separated)"), h("th", {}, ""))), h("tbody", {}, measureRows))) : h("p", { class: "muted small" }, "No amount columns found."),
      h("h3", { class: "mt-16" }, "Orders"),
      h("div", { class: "row" }, h("label", { for: `order-${name}` }, "Order or receipt number column"),
        h("select", { id: `order-${name}`, disabled: !owner, onchange: (e) => { et.order_column = e.target.value || null; } },
          h("option", { value: "", selected: !et.order_column }, "None: count each line"),
          (t.columns || [et.order_column].filter(Boolean)).map((c) => h("option", { value: c, selected: et.order_column === c }, c)))),
      h("p", { class: "muted small" }, "With one, \"how many sales\" counts receipts, so a receipt with three items is one sale."),
      h("h3", { class: "mt-16" }, "Categories"),
      dimRows.length ? h("div", { class: "table-wrap" }, h("table", {}, h("thead", {}, h("tr", {}, h("th", {}, "Column"), h("th", {}, "Label"), h("th", {}, "Values"), h("th", {}, "Other words people use (comma separated)"), h("th", {}, ""))), h("tbody", {}, dimRows))) : h("p", { class: "muted small" }, "No category columns found.")));
  }

  if (owner) {
    main.append(h("div", { class: "row mt-16" },
      action("Save changes", async () => { await api("PUT", `/v1/workspaces/${ws.id}/definitions`, { json: edits }); toast("Saved as a draft."); render(); }),
      action("Confirm and use these", async () => {
        await api("PUT", `/v1/workspaces/${ws.id}/definitions`, { json: edits });
        await api("POST", `/v1/workspaces/${ws.id}/definitions/confirm`);
        toast("Confirmed. Questions now use your data.");
        window.location.hash = "#/ask";
      }, "primary")));
  }
}

// ---- team ------------------------------------------------------------------------------
async function teamPage(main, ws) {
  const { members } = await api("GET", `/v1/workspaces/${ws.id}/members`);
  const owner = isOwner();
  main.append(pageHead("Team", "People who can use this workspace. Owners manage data, people and keys; analysts ask questions."));
  if (owner) {
    const email = h("input", { type: "email", id: "memail", placeholder: "colleague@business.com" });
    const role = h("select", { id: "mrole", "aria-label": "Role" }, h("option", { value: "analyst" }, "Analyst"), h("option", { value: "owner" }, "Owner"));
    main.append(h("div", { class: "card" }, h("h2", {}, "Add someone"),
      h("p", { class: "muted small" }, "People who already have an account are added straight away. Anyone else gets an email invitation that works for seven days."),
      h("div", { class: "row" }, h("div", { class: "grow" }, email), role,
        action("Add", async () => {
          const res = await api("POST", `/v1/workspaces/${ws.id}/members`, { json: { email: email.value, role: role.value } });
          toast(res.status === "invited" ? `Invitation sent to ${res.email}.` : "Added.");
          render();
        }, "primary"))));
    const { invites } = await api("GET", `/v1/workspaces/${ws.id}/invites`);
    if (invites.length) {
      main.append(h("div", { class: "card" }, h("h2", {}, "Waiting to join"), h("div", { class: "table-wrap" }, h("table", {},
        h("thead", {}, h("tr", {}, h("th", {}, "Email"), h("th", {}, "Role"), h("th", {}, "Link works until"), h("th", {}, ""))),
        h("tbody", {}, invites.map((i) => h("tr", {},
          h("td", {}, i.email), h("td", {}, h("span", { class: "badge" }, i.role)), h("td", { class: "small muted" }, when(i.expires_at)),
          h("td", {}, action("Cancel", async () => { await api("DELETE", `/v1/workspaces/${ws.id}/invites/${i.id}`); render(); }, "danger")))))))));
    }
  }
  main.append(h("div", { class: "card" }, h("div", { class: "table-wrap" }, h("table", {},
    h("thead", {}, h("tr", {}, h("th", {}, "Email"), h("th", {}, "Role"), h("th", {}, "Since"), h("th", {}, ""))),
    h("tbody", {}, members.map((m) => h("tr", {},
      h("td", {}, m.email), h("td", {}, h("span", { class: "badge" }, m.role)), h("td", { class: "small muted" }, when(m.created_at)),
      h("td", {}, owner || m.id === state.user.id ? action(m.id === state.user.id ? "Leave" : "Remove", async () => {
        if (!window.confirm(m.id === state.user.id ? "Leave this workspace?" : `Remove ${m.email}?`)) return;
        await api("DELETE", `/v1/workspaces/${ws.id}/members/${m.id}`);
        if (m.id === state.user.id) { await loadMe(); session.workspace = state.workspaces[0]?.id || null; }
        render();
      }, "danger") : null))))))));
  if (owner) {
    const nameIn = h("input", { type: "text", id: "close-name", autocomplete: "off", placeholder: ws.name });
    main.append(h("div", { class: "card" }, h("h2", {}, "This workspace's data"),
      h("p", { class: "small muted" }, "Download everything this workspace holds: each of your tables as a CSV file, the column meanings, the people and the activity log."),
      action("Download everything", () => download(`/v1/workspaces/${ws.id}/export`, `bi-agent-${ws.id}.zip`)),
      h("h3", { class: "mt-16" }, "Close this workspace"),
      h("p", { class: "small muted" }, "Closing deletes the workspace, its data, its people's access and its keys. It can't be undone."),
      h("label", { for: "close-name" }, `Type ${ws.name} to confirm`), nameIn,
      h("div", { class: "row mt-12" }, action("Close workspace", async () => {
        await api("POST", `/v1/workspaces/${ws.id}/close`, { json: { confirm_name: nameIn.value } });
        toast(`${ws.name} is closed.`);
        await loadMe(); session.workspace = state.workspaces[0]?.id || null; window.location.hash = "#/ask"; render();
      }, "danger"))));
  }
}

// ---- API keys --------------------------------------------------------------------------
async function keysPage(main, ws) {
  if (!isOwner()) { main.append(notice("warn", "Only owners can manage API keys.")); return; }
  const { api_keys: keys } = await api("GET", `/v1/workspaces/${ws.id}/api-keys`);
  const name = h("input", { type: "text", id: "kname", placeholder: "e.g. Reporting script", maxlength: 80 });
  const reveal = h("div");
  main.append(pageHead("API keys", "Keys let your own systems ask questions in this workspace. Send one as the X-API-Key header."),
    h("div", { class: "card" }, h("h2", {}, "Create a key"),
      h("div", { class: "row" }, h("div", { class: "grow" }, name), action("Create", async () => {
        const res = await api("POST", `/v1/workspaces/${ws.id}/api-keys`, { json: { name: name.value || "API key" } });
        clear(reveal).append(notice("warn", "Copy this key now. It won't be shown again."), h("pre", { class: "mono key-reveal" }, res.key));
      }, "primary")), reveal),
    h("div", { class: "card" }, keys.length ? h("div", { class: "table-wrap" }, h("table", {},
      h("thead", {}, h("tr", {}, h("th", {}, "Name"), h("th", {}, "Starts with"), h("th", {}, "Created"), h("th", {}, "Status"), h("th", {}, ""))),
      h("tbody", {}, keys.map((k) => h("tr", {},
        h("td", {}, k.name), h("td", { class: "mono" }, `${k.prefix}…`), h("td", { class: "small muted" }, when(k.created_at)),
        h("td", {}, k.revoked_at ? h("span", { class: "badge bad" }, "Revoked") : h("span", { class: "badge ok" }, "Active")),
        h("td", {}, k.revoked_at ? null : action("Revoke", async () => {
          if (!window.confirm(`Revoke ${k.name}? Anything using it stops working.`)) return;
          await api("DELETE", `/v1/workspaces/${ws.id}/api-keys/${k.id}`); render();
        }, "danger"))))))) : h("div", { class: "empty" }, "No keys yet.")));
}

// ---- activity and admin ----------------------------------------------------------------
function auditTable(entries) {
  if (!entries.length) return h("div", { class: "empty" }, "Nothing recorded yet.");
  return h("div", { class: "table-wrap" }, h("table", {},
    h("thead", {}, h("tr", {}, h("th", {}, "When"), h("th", {}, "What"), h("th", {}, "Details"), h("th", {}, "By user"), h("th", {}, "From"))),
    h("tbody", {}, entries.map((e) => h("tr", {},
      h("td", { class: "small muted" }, when(e.at)), h("td", { class: "mono" }, e.action), h("td", { class: "small" }, e.detail || ""), h("td", { class: "small muted" }, e.actor_user_id ?? ""),
      h("td", { class: "small muted", title: e.user_agent || "" }, e.ip || ""))))));
}

async function activityPage(main, ws) {
  if (!isOwner()) { main.append(notice("warn", "Only owners can see activity.")); return; }
  const { entries } = await api("GET", `/v1/workspaces/${ws.id}/audit`);
  main.append(pageHead("Activity", "Changes to this workspace's people, keys and data, with where each came from.",
    action("Download as CSV", () => download(`/v1/workspaces/${ws.id}/audit?format=csv`, `activity-${ws.id}.csv`))),
    h("div", { class: "card" }, auditTable(entries)));
}

async function adminPage(main) {
  if (!state.user?.is_admin) { main.append(notice("warn", "Platform admins only.")); return; }
  const [{ workspaces }, { users }, { entries }, outbox] = await Promise.all([
    api("GET", "/v1/admin/workspaces"), api("GET", "/v1/admin/users"), api("GET", "/v1/admin/audit"), api("GET", "/v1/admin/outbox"),
  ]);
  main.append(pageHead("Admin", `${workspaces.length} workspaces · ${users.length} people`),
    h("div", { class: "card" }, h("h2", {}, "Workspaces"), h("div", { class: "table-wrap" }, h("table", {},
      h("thead", {}, h("tr", {}, h("th", {}, "Name"), h("th", { class: "num" }, "Members"), h("th", { class: "num" }, "Active keys"), h("th", {}, "Plan"), h("th", {}, "Created"), h("th", {}, "Status"), h("th", {}, ""))),
      h("tbody", {}, workspaces.map((w) => h("tr", {},
        h("td", {}, w.name, h("div", { class: "mono small muted" }, w.id)), h("td", { class: "num" }, w.members), h("td", { class: "num" }, w.active_keys),
        h("td", {}, h("span", { class: "badge" }, w.plan), w.plan_ends ? h("div", { class: "small muted" }, `until ${when(w.plan_ends)}`) : null,
          action("Change", async () => {
            const plan = window.prompt("Plan: free, starter or business", w.plan);
            if (!plan) return;
            const days = plan.trim() === "free" ? 0 : Number(window.prompt("For how many days?", "30"));
            await api("POST", `/v1/admin/workspaces/${w.id}/plan`, { json: { plan: plan.trim(), days } });
            render();
          }, "link")),
        h("td", { class: "small muted" }, when(w.created_at)),
        h("td", {}, w.suspended ? h("span", { class: "badge bad" }, "Suspended") : h("span", { class: "badge ok" }, "Active")),
        h("td", {}, action(w.suspended ? "Restore" : "Suspend", async () => {
          if (!w.suspended && !window.confirm(`Suspend ${w.name}? Its people and keys lose access to its data.`)) return;
          await api("POST", `/v1/admin/workspaces/${w.id}/suspend`, { json: { suspended: !w.suspended } }); render();
        }, w.suspended ? "" : "danger")))))))),
    h("div", { class: "card" }, h("h2", {}, "People"), h("div", { class: "table-wrap" }, h("table", {},
      h("thead", {}, h("tr", {}, h("th", {}, "Email"), h("th", { class: "num" }, "Workspaces"), h("th", {}, "Joined"), h("th", {}, ""))),
      h("tbody", {}, users.map((u) => h("tr", {}, h("td", {}, u.email), h("td", { class: "num" }, u.workspaces), h("td", { class: "small muted" }, when(u.created_at)),
        h("td", {}, u.is_admin ? h("span", { class: "badge" }, "Admin") : null))))))),
    h("div", { class: "card" }, h("h2", {}, "Emails"),
      outbox.smtp_configured ? null : notice("warn", "No mail server is set, so emails wait here. Set the BI_AGENT_SMTP_ settings to send them."),
      outbox.emails.length ? h("div", { class: "table-wrap" }, h("table", {},
        h("thead", {}, h("tr", {}, h("th", {}, "To"), h("th", {}, "Subject"), h("th", {}, "Queued"), h("th", {}, "Status"))),
        h("tbody", {}, outbox.emails.map((e) => h("tr", {},
          h("td", {}, e.to_email), h("td", {}, e.subject), h("td", { class: "small muted" }, when(e.created_at)),
          h("td", {}, e.sent_at ? h("span", { class: "badge ok" }, "Sent") : h("span", { class: e.last_error ? "badge bad" : "badge" }, e.last_error ? `Failed ${e.attempts}×` : "Waiting"))))))) : h("div", { class: "empty" }, "No emails yet.")),
    h("div", { class: "card" }, h("h2", {}, "Recent activity"), auditTable(entries.slice(0, 100))));
}

render();
