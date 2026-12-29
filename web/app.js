// BI Operations Agent web app: sign-in, ask, data, meanings, team, API keys, activity, account, admin.
import { h, add, clear, toast, notice, fmt, when, logo, plainName, plainValue, plainLabel, amount } from "./dom.js";
import { api, session, ApiError } from "./api.js";
import { chartFor } from "./chart.js";

const root = document.getElementById("root");
const state = { user: null, workspaces: [], history: [] };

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
  "/privacy": privacyPage,
  "/feedback": feedbackPage,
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
const PUBLIC_PAGES = new Set([signInPage, signUpPage, forgotPage, resetPage, verifyPage, invitePage, privacyPage]);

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
  if (path !== "/feedback") state.lastPage = path;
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
      h("div", { class: "bar-top" }, logo(), h("button", { class: "menu", type: "button", "aria-expanded": "false", onclick: (e) => {
        const open = e.currentTarget.closest(".sidebar").classList.toggle("open");
        e.currentTarget.setAttribute("aria-expanded", String(open));
      } }, "Menu")),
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
        link("/feedback", "Tell us what's wrong"),
      ),
      h("div", {}, action("New workspace", newWorkspace)),
      h("div", { class: "foot" },
        h("div", { class: "who" }, state.user?.email),
        state.user && !state.user.email_verified ? h("div", {}, h("a", { href: "#/account" }, "Confirm your email")) : null,
        h("div", { class: "row mt-10" },
          h("button", { class: "link", type: "button", onclick: signOut }, "Sign out"),
          h("a", { href: "#/privacy" }, "Privacy"))),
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
  return h("div", { class: "auth" }, h("div", { class: "auth-card" }, logo(), h("div", { class: "card" }, h("h1", {}, title), form), footer));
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
    h("p", { class: "muted small mt-12" }, "Your files stay in your own workspace. ", h("a", { href: "#/privacy" }, "What we keep and how to delete it"), "."),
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
    h("div", { class: "row check" }, digestBox, h("label", { for: "digest" }, "Send me the weekly summary for workspaces I own")));
  const confirmPw = h("input", { type: "password", id: "delpw", autocomplete: "current-password", required: true });
  const deleteForm = busyForm([h("label", { for: "delpw" }, "Your password, to confirm"), confirmPw], "Delete my account", async () => {
    if (!window.confirm("Delete your account and every workspace only you use? This can't be undone.")) return;
    await api("DELETE", "/v1/me", { json: { password: confirmPw.value } });
    session.clear();
    state.user = null; state.workspaces = []; state.history = [];
    window.location.hash = "#/signup";
    toast("Your account and its data are deleted.");
  });
  main.append(pageHead("Your account"), emailCard, digestCard, h("div", { class: "card" }, h("h2", {}, "Password"), pwForm),
    h("div", { class: "card" }, h("h2", {}, "Delete your account"),
      h("p", { class: "muted small" }, "This removes you, your files and every workspace that only you use. Workspaces you share with other people stay with them."),
      deleteForm));
}

// ---- feedback --------------------------------------------------------------------------
function feedbackPage(main, ws) {
  const kinds = [["broken", "Something is broken"], ["confusing", "Something confused me"], ["idea", "I wish it could do something"], ["other", "Something else"]];
  const kind = h("select", { id: "fkind" }, kinds.map(([v, l]) => h("option", { value: v }, l)));
  const text = h("textarea", { id: "ftext", rows: 6, maxlength: 4000, required: true, placeholder: "What did you try to do, and what happened instead?" });
  const form = busyForm([
    h("label", { for: "fkind" }, "What is it about?"), kind,
    h("label", { for: "ftext" }, "Tell us in your own words"), text,
  ], "Send", async (msg) => {
    const res = await api("POST", "/v1/feedback", { json: { kind: kind.value, message: text.value, page: state.lastPage || "", workspace_id: ws?.id || null } });
    text.value = "";
    msg.appendChild(notice("ok", res.detail));
  });
  main.append(pageHead("Tell us what's wrong", "This product is still being tested. Anything that broke, confused you or gave a wrong answer is worth sending, however small."),
    h("div", { class: "card" }, form));
}

// ---- privacy ---------------------------------------------------------------------------
function privacyPage() {
  const part = (title, ...lines) => h("section", { class: "mt-20" }, h("h2", {}, title), ...lines.map((l) => h("p", {}, l)));
  return h("div", { class: "auth wide" }, h("div", { class: "auth-card" }, logo(), h("div", { class: "card" },
    h("h1", {}, "What we keep, and how to delete it"),
    part("What we keep",
      "Your email address, a scrambled copy of your password that can't be turned back into it, the name of your workspace, the files you upload and the meanings you give their columns.",
      "How many questions you ask each month, and a short record of changes to people, keys and data. If you send feedback or mark an answer as wrong, we keep that and the question it was about."),
    part("Who can see it",
      "Only people you add to your workspace can open your data. The person who runs this server can reach its files to keep it working, and reads the feedback you send.",
      "Your data is never sold, and never used to answer anyone else's questions. If this server is set up to use an outside AI model, your question and your column names and a few of their values go to it when the agent can't read a question by itself. Your rows are not sent."),
    part("Before you upload",
      "Leave out anything the agent doesn't need, such as customers' names, phone numbers or account numbers. Sales by date, branch and product is enough."),
    part("How to delete it",
      "Delete one file on the Data page. Delete everything from Your account: that removes you, your files and every workspace only you use, straight away. Copies in backups go when those backups are replaced."),
    part("Your rights",
      "Under the Nigeria Data Protection Act you can ask what we hold about you, have it corrected, or have it deleted. Use Tell us what's wrong in the app, or write to the person who invited you."),
    h("p", { class: "mt-20" }, h("a", { href: session.token ? "#/ask" : "#/signup" }, session.token ? "Back to the app" : "Back to sign up")))));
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
    main.append(h("p", { class: "muted small mt-16" }, `From your ${t.table} file, ${plainValue("day", t.period.from)} to ${plainValue("day", t.period.to)}`));
    main.append(h("div", { class: "grid-3" }, ...t.measures.map((m) => h("div", { class: "card" },
      h("h2", {}, plainLabel(m.measure)),
      h("div", { class: "price" }, amount(m.column, m.this_week)),
      h("p", { class: "small muted" }, m.change_pct === null ? "Nothing the week before" : m.change_pct === 0 ? "Same as the week before" : `${m.change_pct > 0 ? "Up" : "Down"} ${Math.abs(m.change_pct)}% from ${amount(m.column, m.last_week)}`),
      m.top_movers.length ? h("p", { class: "small moved" }, "What moved most") : null,
      m.top_movers.length ? h("ul", {}, m.top_movers.slice(0, 3).map((mv) =>
        h("li", { class: "small" }, `${mv.value}: ${mv.change >= 0 ? "up" : "down"} ${amount(m.column, Math.abs(mv.change))}`))) : null))));
  }
  main.append(h("div", { class: "card mt-16" }, h("h2", {}, "Unusual days"),
    digest.alerts.length
      ? h("ul", {}, digest.alerts.map((a) => h("li", {}, a.note)))
      : h("div", { class: "empty" }, "Nothing unusual in the last 7 days.")));
}

// ---- plan and billing ------------------------------------------------------------------
const naira = (n) => `₦${fmt(n)}`;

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
  add(main, pageHead("Plan and billing", `${ws.name} is on the ${plan.name} plan.`),
    b.lapsed ? notice("warn", "The paid plan ended, so this workspace is back on Free. Pay again to restore it.") : null,
    h("div", { class: "card" }, h("h2", {}, plainValue("month", b.usage.month)),
      meter("Questions asked", b.usage.questions, plan.questions_per_month),
      meter("People, invitations included", b.usage.members, plan.members),
      h("p", { class: "small muted mt-12" }, ends, b.enforced ? "" : " · Limits are shown but not enforced on this server.")));

  const cards = b.plans.map((p) => h("div", { class: `card plan${p.code === plan.code ? " current" : ""}` },
    h("h2", {}, p.name), h("div", { class: "price" }, naira(p.price_ngn), p.price_ngn ? h("span", { class: "small muted" }, " a month") : null),
    h("ul", {},
      h("li", {}, `${fmt(p.questions_per_month)} questions a month`),
      h("li", {}, `${p.members} people`),
      h("li", {}, `${p.datasets} files, up to ${p.max_upload_mb} MB each`)),
    p.code === plan.code && p.code !== "free" && owner && b.payments_enabled
      ? action("Pay for 30 more days", () => checkout(ws, p.code), "")
      : p.code === plan.code ? h("span", { class: "badge" }, "Current plan")
      : p.price_ngn && owner && b.payments_enabled ? action(`Choose ${p.name}`, () => checkout(ws, p.code), "primary")
      : null));
  main.append(h("div", { class: "grid-3" }, ...cards));
  if (owner && !b.payments_enabled) main.append(notice("warn", "Online payments aren't set up on this server yet. Contact the provider to change plans."));
  if (!owner) main.append(h("p", { class: "small muted" }, "Only owners can change the plan."));

  if (owner && b.payments?.length) {
    main.append(h("div", { class: "card" }, h("h2", {}, "Payments"), h("div", { class: "table-wrap" }, h("table", {},
      h("thead", {}, h("tr", {}, h("th", {}, "Started"), h("th", {}, "Plan"), h("th", { class: "num" }, "Amount"), h("th", {}, "Status"), h("th", {}, "Reference"))),
      h("tbody", {}, b.payments.map((p) => h("tr", {},
        h("td", { class: "small muted" }, when(p.created_at)), h("td", {}, p.plan), h("td", { class: "num" }, naira(p.amount_kobo / 100)),
        h("td", {}, h("span", { class: `badge ${p.status === "paid" ? "ok" : p.status === "failed" ? "bad" : ""}` }, p.status)),
        h("td", { class: "mono small" }, p.reference))))))));
  }
}

async function checkout(ws, plan) {
  const res = await api("POST", `/v1/workspaces/${ws.id}/billing/checkout`, { json: { plan } });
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
    "Which store sold the most last month?",
    "Compare Lagos and Abuja revenue in 2025",
    "Revenue by month in 2025",
    "Profit by category this year",
  ];
  const input = h("input", { type: "text", id: "q", placeholder: "e.g. Which branch sold the most last month?", maxlength: 2000, autocomplete: "off" });
  const result = h("div");
  const history = h("div", { class: "history" });

  const mark = (kind, question) => api("POST", "/v1/feedback", { json: { kind, question, page: "/ask", workspace_id: ws.id } });

  async function ask(question) {
    if (!question.trim()) return;
    input.value = question;
    clear(result).appendChild(h("p", { class: "muted" }, "Working it out…"));
    try {
      const res = await api("POST", "/v1/ask", { json: { question }, workspace: ws.id });
      state.history = [question, ...state.history.filter((q) => q !== question)].slice(0, 8);
      clear(result).appendChild(answerCard(res, { ask, mark }));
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
    pageHead("Ask", usesOwnData ? "Answers come from the file you uploaded." : "You're asking a made-up shop, so you can try it now. Add your own sales file on the Data page to ask about your business."),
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
  const plain = (label) => String(label || "").replace(/\s*\(?(naira|ngn|usd)\)?$/i, "");
  for (const t of Object.values(defs.tables || {})) {
    const measures = Object.values(t.measures || {});
    const m = measures.find((x) => /amount|sales|revenue|total|value|naira|ngn/i.test(x.column)) || measures[0];
    const d = Object.values(t.dimensions || {})[0];
    if (!m) continue;
    const amount = plain(m.label);
    if (d && t.date_column) out.push(`Which ${plain(d.label)} had the highest ${amount} last month?`);
    if (d) out.push(`Total ${amount} by ${plain(d.label)}`);
    if (t.date_column) out.push(`Total ${amount} by month`, `Best day of the week by ${amount}`);
    if (out.length >= 4) break;
  }
  return out.slice(0, 4);
}

function answerCard(res, { ask, mark }) {
  const card = h("div", { class: "card answer" });
  if (res.status === "not_understood") {
    return add(card, h("h3", {}, "I haven't answered that one"), h("p", {}, res.summary_text),
      res.suggestion ? h("div", { class: "row" }, h("button", { class: "primary", type: "button", onclick: () => ask(res.suggestion) }, `Ask: ${res.suggestion}`)) : null,
      verdict(res, mark, "Should I have been able to answer this?"));
  }
  if (res.status === "blocked" || res.status === "error") {
    return add(card, notice(res.status === "blocked" ? "bad" : "warn", res.summary_text), working(res));
  }
  const rows = (res.rows || []).filter((r) => Object.values(r).some((v) => v !== null));
  const cols = res.columns || [];
  add(card, h("p", { class: "summary" }, res.summary_text),
    res.reading ? h("p", { class: "reading" }, h("strong", {}, "How I read it: "), res.reading) : null);
  if (!rows.length) return add(card, verdict(res, mark), working(res));
  if (rows.length > 1 || cols.length > 1) {
    add(card, chartFor(res.chart_spec, rows), resultTable(cols, rows));
  }
  return add(card, h("div", { class: "row mt-12" },
    action("Copy answer", async () => {
      await navigator.clipboard.writeText(`${res.question}\n${res.summary_text}`);
      toast("Copied. Paste it into WhatsApp or an email.");
    }),
    rows.length > 1 ? action("Download table", async () => downloadCsv(res.question, cols, rows)) : null),
    verdict(res, mark), working(res));
}

// One tap to say whether an answer was right. Wrong answers matter most while people are testing.
function verdict(res, mark, label = "Is this right?") {
  const box = h("div", { class: "row verdict mt-16" });
  const say = (kind, text) => action(text, async () => {
    await mark(kind, res.question);
    clear(box);
    add(box, h("span", { class: "muted small", role: "status" }, "Thank you, noted. "), kind === "wrong" ? h("a", { class: "small", href: "#/feedback" }, "Tell us what it should have said") : null);
  });
  const refused = res.status === "not_understood";
  return add(box, h("span", { class: "muted small" }, label), say(refused ? "wrong" : "right", "Yes"), say(refused ? "right" : "wrong", "No"));
}

function working(res) {
  if (!res.sql) return null;
  const n = (res.rows || []).length;
  return h("details", { class: "mt-12" }, h("summary", {}, "Show the query behind this"),
    h("p", { class: "muted small mt-10" }, `${n} row${n === 1 ? "" : "s"} in ${fmt(Math.round(res.latency_ms * 10) / 10)} ms. This is the exact question the database was asked.`),
    h("pre", { class: "mono" }, res.sql));
}

function resultTable(cols, rows) {
  const numeric = new Set(cols.filter((c) => rows.every((r) => r[c] === null || typeof r[c] === "number")));
  return h("div", { class: "table-wrap" }, h("table", {},
    h("thead", {}, h("tr", {}, cols.map((c) => h("th", { class: numeric.has(c) ? "num" : "" }, plainName(c))))),
    h("tbody", {}, rows.slice(0, 200).map((r) => h("tr", {}, cols.map((c) => h("td", { class: numeric.has(c) ? "num" : "" }, plainValue(c, r[c]))))))));
}

// A cell that starts with = + - or @ would run as a formula in a spreadsheet, so text gets a leading '.
function csvCell(value) {
  let text = value === null || value === undefined ? "" : String(value);
  if (typeof value !== "number" && /^[=+\-@\t\r]/.test(text)) text = `'${text}`;
  return /[",\n\r]/.test(text) ? `"${text.replaceAll('"', '""')}"` : text;
}

function downloadCsv(question, cols, rows) {
  const lines = [cols.map((c) => csvCell(plainName(c))), ...rows.map((r) => cols.map((c) => csvCell(r[c])))].map((l) => l.join(","));
  const url = URL.createObjectURL(new Blob(["\ufeff", lines.join("\r\n")], { type: "text/csv;charset=utf-8" }));
  const name = question.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "").slice(0, 60) || "answer";
  const a = h("a", { href: url, download: `${name}.csv` });
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

// ---- data ------------------------------------------------------------------------------
async function dataPage(main, ws) {
  const list = await api("GET", `/v1/workspaces/${ws.id}/datasets`);
  const owner = isOwner();
  main.append(pageHead("Data", "Add an Excel or CSV file, or link a Google Sheet. One row for each sale works best, with a date, an amount, and a branch or product."));

  if (owner) {
    const nameInput = h("input", { type: "text", id: "dsname", placeholder: "e.g. sales", maxlength: 55 });
    const fileInput = h("input", { type: "file", id: "file", accept: ".csv,.xlsx,text/csv,application/vnd.openxmlformats-officedocument.spreadsheetml.sheet" });
    const drop = h("div", { class: "drop" }, "Drop an Excel or CSV file here, or choose one below.");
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
        h("label", { for: "dsname" }, "What should I call it? (optional)"), nameInput,
        h("div", { class: "mt-12" }, drop),
        h("label", { for: "file" }, "Or choose a file"), fileInput, status,
        h("p", { class: "muted small mt-10" }, "Up to 20 MB. Uploading again under the same name replaces it.")),
      h("div", { class: "card" }, h("h2", {}, "Import a Google Sheet"),
        h("p", { class: "muted small" }, "Share the sheet as \u201cAnyone with the link can view\u201d first."),
        h("label", { for: "sheet" }, "Sheet link"), sheetUrl,
        h("label", { for: "sheetname" }, "What should I call it?"), sheetName, sheetStatus,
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
    h("thead", {}, h("tr", {}, h("th", {}, "Name"), h("th", {}, "Source"), h("th", { class: "num" }, "Rows"), h("th", {}, "Columns"), owner ? h("th", {}, "") : null)),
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
        }, "danger"))) : owner ? h("td", {}) : null))))) : h("div", { class: "empty" }, "No files yet.");

  main.append(h("div", { class: "card" },
    h("div", { class: "page-head mb-12" }, h("h2", {}, "Your files"),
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
  main.append(pageHead("Column meanings", "Check I read your file properly: which columns are amounts and which are names. Your questions use this once you confirm it.", statusBadge));

  const tables = Object.entries(defs.tables || {});
  if (!tables.length) {
    main.append(h("div", { class: "empty" }, "Add a file on the Data page first. Its columns appear here straight after."));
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
      h("td", { class: "mono" }, m.column), h("td", { "data-label": "What to call it" }, labelInput(m)),
      h("td", { "data-label": "How to work it out" }, h("select", { disabled: !owner, "aria-label": "How to add up", onchange: (e) => { m.agg = e.target.value; } },
        [["sum", "Add up"], ["avg", "Average"], ["min", "Smallest"], ["max", "Largest"]].map(([v, l]) => h("option", { value: v, selected: m.agg === v }, l)))),
      h("td", { "data-label": "Other words people use, separated by commas" }, synonymsInput(m)),
      h("td", {}, owner ? h("button", { class: "link", type: "button", onclick: (e) => { delete et.measures[key]; e.target.closest("tr").remove(); } }, "Remove") : null)));
    const dimRows = Object.entries(et.dimensions || {}).map(([key, d]) => h("tr", {},
      h("td", { class: "mono" }, d.column), h("td", { "data-label": "What to call it" }, labelInput(d)),
      h("td", { class: "small muted", "data-label": "What I found in it" }, (d.values || []).slice(0, 6).join(", ") + ((d.values || []).length > 6 ? "…" : "")),
      h("td", { "data-label": "Other words people use, separated by commas" }, synonymsInput(d)),
      h("td", {}, owner ? h("button", { class: "link", type: "button", onclick: (e) => { delete et.dimensions[key]; e.target.closest("tr").remove(); } }, "Remove") : null)));
    main.append(h("div", { class: "card meanings" },
      h("h2", {}, name), h("p", { class: "muted small" }, `${fmt(t.rows)} rows${t.date_column ? ` · latest entry ${plainValue("day", String(t.latest_date).slice(0, 10))}` : " · no date column"}`),
      h("h3", { class: "mt-12" }, "Amounts"),
      measureRows.length ? h("div", { class: "table-wrap" }, h("table", {}, h("thead", {}, h("tr", {}, h("th", {}, "In your file"), h("th", {}, "What to call it"), h("th", {}, "How to work it out"), h("th", {}, "Other words people use, separated by commas"), h("th", {}, ""))), h("tbody", {}, measureRows))) : h("p", { class: "muted small" }, "No amount columns found."),
      h("h3", { class: "mt-16" }, "Categories"),
      dimRows.length ? h("div", { class: "table-wrap" }, h("table", {}, h("thead", {}, h("tr", {}, h("th", {}, "In your file"), h("th", {}, "What to call it"), h("th", {}, "What I found in it"), h("th", {}, "Other words people use, separated by commas"), h("th", {}, ""))), h("tbody", {}, dimRows))) : h("p", { class: "muted small" }, "No category columns found.")));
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
    h("thead", {}, h("tr", {}, h("th", {}, "When"), h("th", {}, "What"), h("th", {}, "Details"), h("th", {}, "By user"))),
    h("tbody", {}, entries.map((e) => h("tr", {},
      h("td", { class: "small muted" }, when(e.at)), h("td", { class: "mono" }, e.action), h("td", { class: "small" }, e.detail || ""), h("td", { class: "small muted" }, e.actor_user_id ?? ""))))));
}

async function activityPage(main, ws) {
  if (!isOwner()) { main.append(notice("warn", "Only owners can see activity.")); return; }
  const { entries } = await api("GET", `/v1/workspaces/${ws.id}/audit`);
  main.append(pageHead("Activity", "Changes to this workspace's people, keys and data."), h("div", { class: "card" }, auditTable(entries)));
}

async function adminPage(main) {
  if (!state.user?.is_admin) { main.append(notice("warn", "Platform admins only.")); return; }
  const [{ workspaces }, { users }, { entries }, outbox, { feedback }] = await Promise.all([
    api("GET", "/v1/admin/workspaces"), api("GET", "/v1/admin/users"), api("GET", "/v1/admin/audit"), api("GET", "/v1/admin/outbox"), api("GET", "/v1/admin/feedback"),
  ]);
  const said = { broken: "Broken", confusing: "Confusing", idea: "Idea", other: "Other", right: "Answer right", wrong: "Answer wrong" };
  const open = feedback.filter((f) => !f.done_at && f.kind !== "right").length;
  main.append(pageHead("Admin", `${workspaces.length} workspace${workspaces.length === 1 ? "" : "s"} · ${users.length} ${users.length === 1 ? "person" : "people"}`),
    h("div", { class: "card" }, h("h2", {}, `Feedback (${open} to look at)`), feedback.length ? h("div", { class: "table-wrap" }, h("table", {},
      h("thead", {}, h("tr", {}, h("th", {}, "When"), h("th", {}, "Kind"), h("th", {}, "What they said"), h("th", {}, "Who"), h("th", {}, ""))),
      h("tbody", {}, feedback.map((f) => h("tr", {},
        h("td", { class: "small muted" }, when(f.at)),
        h("td", {}, h("span", { class: `badge ${f.kind === "right" ? "ok" : ["broken", "wrong"].includes(f.kind) ? "bad" : ""}` }, said[f.kind] || f.kind)),
        h("td", {}, f.message, f.question ? h("div", { class: "small muted" }, `Asked: ${f.question}`) : null),
        h("td", { class: "small" }, f.email || "Deleted account", h("div", { class: "muted" }, [f.workspace, f.page].filter(Boolean).join(" · "))),
        h("td", {}, action(f.done_at ? "Reopen" : "Done", async () => { await api("POST", `/v1/admin/feedback/${f.id}`, { json: { done: !f.done_at } }); render(); }, "link"))))))) : h("div", { class: "empty" }, "No feedback yet.")),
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
