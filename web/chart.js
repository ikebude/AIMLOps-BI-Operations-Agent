// Draws an answer as a bar or line chart with plain SVG (no chart library, no external files).
import { svg, fmt, plainName, plainValue } from "./dom.js";

const W = 720;
const H = 260;
const PAD = { top: 12, right: 12, bottom: 48, left: 72 };

function niceMax(v) {
  if (v <= 0) return 1;
  const p = Math.pow(10, Math.floor(Math.log10(v)));
  const n = v / p;
  return [1, 1.2, 1.6, 2, 2.4, 3, 4, 5, 6, 8, 10].find((s) => n <= s) * p;
}

function shortNum(v) {
  const a = Math.abs(v);
  const short = (n) => String(Number(n.toFixed(2)));
  if (a >= 1e9) return `${short(v / 1e9)}bn`;
  if (a >= 1e6) return `${short(v / 1e6)}m`;
  if (a >= 1e3) return `${short(v / 1e3)}k`;
  return fmt(v);
}

function truncate(label, n) {
  const s = String(label ?? "");
  return s.length > n ? `${s.slice(0, n - 1)}…` : s;
}

export function chartFor(spec, rows) {
  if (!spec || !["bar", "line"].includes(spec.type) || !spec.x || !spec.y || !rows?.length) return null;
  const points = rows
    .map((r) => ({ x: r[spec.x], y: Number(r[spec.y]) }))
    .filter((p) => Number.isFinite(p.y))
    .slice(0, 40);
  if (points.length < 2) return null;

  const innerW = W - PAD.left - PAD.right;
  const innerH = H - PAD.top - PAD.bottom;
  const minY = Math.min(0, ...points.map((p) => p.y));
  const maxY = niceMax(Math.max(...points.map((p) => p.y)));
  const yScale = (v) => PAD.top + innerH - ((v - minY) / (maxY - minY || 1)) * innerH;

  const parts = [];
  for (let i = 0; i <= 4; i++) {
    const v = minY + ((maxY - minY) * i) / 4;
    const y = yScale(v);
    parts.push(svg("line", { class: "grid", x1: PAD.left, x2: W - PAD.right, y1: y, y2: y }));
    parts.push(svg("text", { x: PAD.left - 8, y: y + 4, "text-anchor": "end" }, shortNum(v)));
  }
  parts.push(svg("line", { class: "axis", x1: PAD.left, x2: W - PAD.right, y1: yScale(0), y2: yScale(0) }));

  const step = innerW / points.length;
  const labelEvery = Math.ceil(points.length / 8);
  points.forEach((p, i) => {
    const cx = PAD.left + step * i + step / 2;
    if (i % labelEvery === 0) {
      parts.push(svg("text", { x: cx, y: H - PAD.bottom + 16, "text-anchor": "middle" }, truncate(plainValue(spec.x, p.x), 14)));
    }
  });

  if (spec.type === "bar") {
    const bw = Math.max(2, step * 0.62);
    points.forEach((p, i) => {
      const x = PAD.left + step * i + (step - bw) / 2;
      const y0 = yScale(0);
      const y1 = yScale(p.y);
      parts.push(svg("rect", { class: "bar", x, y: Math.min(y0, y1), width: bw, height: Math.max(1, Math.abs(y0 - y1)), rx: 2 },
        svg("title", {}, `${plainValue(spec.x, p.x)}: ${fmt(p.y)}`)));
    });
  } else {
    const d = points.map((p, i) => `${i ? "L" : "M"}${PAD.left + step * i + step / 2},${yScale(p.y)}`).join(" ");
    parts.push(svg("path", { class: "line", d }));
    points.forEach((p, i) => {
      parts.push(svg("circle", { class: "dot", cx: PAD.left + step * i + step / 2, cy: yScale(p.y), r: 3 },
        svg("title", {}, `${plainValue(spec.x, p.x)}: ${fmt(p.y)}`)));
    });
  }

  return svg("svg", {
    class: "chart", viewBox: `0 0 ${W} ${H}`, role: "img",
    "aria-label": `${spec.type === "bar" ? "Bar" : "Line"} chart of ${plainName(spec.y)} by ${plainName(spec.x).toLowerCase()}`,
  }, ...parts);
}
