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
