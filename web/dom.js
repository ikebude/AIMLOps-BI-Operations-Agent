// Small DOM helpers. Every piece of data goes in as text, never as HTML.

export function h(tag, attrs, ...children) {
  const el = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs || {})) {
    if (value === null || value === undefined || value === false) continue;
    if (key.startsWith("on") && typeof value === "function") {
      el.addEventListener(key.slice(2).toLowerCase(), value);
    } else if (key === "class") {
      el.className = value;
    } else if (key === "value") {
      el.value = value;
    } else if (value === true) {
      el.setAttribute(key, "");
    } else {
      el.setAttribute(key, String(value));
    }
  }
  append(el, children);
  return el;
}

function append(el, children) {
  for (const child of children.flat(Infinity)) {
    if (child === null || child === undefined || child === false) continue;
    el.appendChild(child instanceof Node ? child : document.createTextNode(String(child)));
  }
}

export function svg(tag, attrs, ...children) {
  const el = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const [key, value] of Object.entries(attrs || {})) {
    if (value !== null && value !== undefined) el.setAttribute(key, String(value));
  }
  append(el, children);
  return el;
}

export function clear(el) {
  while (el.firstChild) el.removeChild(el.firstChild);
  return el;
}

let toastTimer = null;
export function toast(message) {
  document.querySelectorAll(".toast").forEach((t) => t.remove());
  const el = h("div", { class: "toast", role: "status" }, message);
  document.body.appendChild(el);
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => el.remove(), 4000);
}

export function notice(kind, message) {
  return h("div", { class: `notice ${kind}`, role: kind === "bad" ? "alert" : "status" }, message);
}

const nf = new Intl.NumberFormat("en-NG", { maximumFractionDigits: 2 });
export function fmt(value) {
  if (value === null || value === undefined) return "";
  if (typeof value === "number") return nf.format(value);
  return String(value);
}

// Column names from the server (total_sales_naira) as a person would say them.
export function plainName(col) {
  const naira = /(^|_)(ngn|naira)$/.test(col);
  let name = col.replace(/_(ngn|naira|usd)$/, "").replace(/^avg_/, "average_").replace(/^min_/, "smallest_").replace(/^max_/, "largest_");
  name = { row_count: "entries", share_pct: "share", week_starting: "week starting" }[name] || name.replace(/_pct$/, "_%");
  name = name.replaceAll("_", " ");
  return `${name[0].toUpperCase()}${name.slice(1)}${naira ? " (₦)" : ""}`;
}

const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
export function plainValue(col, value) {
  const text = String(value ?? "");
  const m = text.match(/^(\d{4})-(\d{2})(?:-(\d{2}))?$/);
  if (m && MONTHS[m[2] - 1]) return m[3] ? `${Number(m[3])} ${MONTHS[m[2] - 1]} ${m[1]}` : `${MONTHS[m[2] - 1]} ${m[1]}`;
  if (typeof value === "number" && /(_pct|_rate)$/.test(col)) return `${fmt(value)}%`;
  return typeof value === "number" && /^(sale_)?year$/.test(col) ? text : fmt(value);
}

// "₦6,715,700" for a naira column, "179" for anything else. Labels lose their "ngn".
export const isNaira = (col) => /(^|_)(ngn|naira)$/.test(col || "");
export const amount = (col, value) => `${value < 0 ? "−" : ""}${isNaira(col) ? "₦" : ""}${fmt(Math.abs(value))}`;
export const plainLabel = (label) => {
  const text = String(label || "").replace(/\s*\(?(naira|ngn|usd)\)?$/i, "").replace(/^qty$/i, "quantity");
  return `${text[0]?.toUpperCase() || ""}${text.slice(1)}`;
};

// Adds what is there and skips what isn't, so an empty part never prints the word "null".
export function add(el, ...children) {
  append(el, children);
  return el;
}

export function when(epochSeconds) {
  if (!epochSeconds) return "";
  return new Date(epochSeconds * 1000).toLocaleString("en-GB", {
    day: "numeric", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit",
  });
}

export function logo() {
  return h("div", { class: "brand" },
    h("span", { class: "brand-mark", "aria-hidden": "true" },
      svg("svg", { viewBox: "0 0 16 16" },
        svg("rect", { x: 2, y: 9, width: 3, height: 5, rx: 0.5, fill: "currentColor", class: "mark" }),
        svg("rect", { x: 6.5, y: 6, width: 3, height: 8, rx: 0.5, fill: "currentColor", class: "mark" }),
        svg("rect", { x: 11, y: 3, width: 3, height: 11, rx: 0.5, fill: "currentColor", class: "mark" }),
      )),
    "BI Operations Agent");
}

// "Chrome on Windows" from the long text a browser sends about itself.
export function deviceName(ua) {
  const first = (list) => (list.find(([re]) => re.test(ua || "")) || [])[1];
  const browser = first([[/Edg(e|A|iOS)?\//, "Edge"], [/OPR\/|Opera/, "Opera"], [/SamsungBrowser/, "Samsung Internet"], [/Firefox\/|FxiOS/, "Firefox"], [/Chrome\/|CriOS/, "Chrome"], [/Safari\//, "Safari"]]);
  const system = first([[/Android/, "Android"], [/iPhone/, "iPhone"], [/iPad/, "iPad"], [/Windows/, "Windows"], [/Mac OS X/, "Mac"], [/CrOS/, "Chromebook"], [/Linux/, "Linux"]]);
  if (browser && system) return `${browser} on ${system}`;
  return browser || system || "Another program";
}

/** "2027-01-01" as "1 Jan 2027". */
export const plainDay = (iso) => new Date(`${iso}T12:00:00`).toLocaleDateString("en-GB", { day: "numeric", month: "short", year: "numeric" });
