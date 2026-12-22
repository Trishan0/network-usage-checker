"use strict";
// Network names are chosen by strangers, so only textContent is used to show them.
const $ = (id) => document.getElementById(id);
const MB = 1024 ** 2, GB = 1024 ** 3;
const size = (n) => n >= GB ? (n / GB).toFixed(2) + " GB" : (n / MB).toFixed(n >= 100 * MB ? 0 : 2) + " MB";

function el(tag, text, attrs = {}) {
  const node = document.createElement(tag);
  if (text !== undefined && text !== null) node.textContent = text;
  for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, v);
  return node;
}

function table(target, head, rows, empty) {
  target.replaceChildren();
  if (!rows.length) {
    target.append(el("tr")); target.firstChild.append(el("td", empty));
    return;
  }
  const tr = el("tr");
  head.forEach((h, i) => tr.append(el("th", h, i ? { class: "n" } : {})));
  target.append(tr);
  for (const cells of rows) {
    const row = el("tr");
    cells.forEach((c, i) => {
      const td = el("td", c instanceof Node ? null : c, i ? { class: "n" } : {});
      if (c instanceof Node) td.append(c);
      row.append(td);
    });
    target.append(row);
  }
}

async function api(path, body) {
  const options = body && { method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body) };
  const response = await fetch(path, options);
  const data = await response.json();
  if (!response.ok) throw new Error(data.error);
  return data;
}

function appName(name) {
  const icon = el("img", null, { alt: "", width: 18, height: 18, class: "icon",
    src: "/api/icon?app=" + encodeURIComponent(name) });
  icon.onload = () => icon.classList.add("loaded");  // no broken-image mark
  const wrap = el("span");
  wrap.append(icon, el("span", name));
  return wrap;
}

const usageRows = (rows) => rows.map((r) =>
  [r.name ?? r.label, size(r.rx), size(r.tx), size(r.rx + r.tx)]);
const HEAD = (first) => [first, "Download", "Upload", "Total"];

function svg(tag, attrs, text) {
  const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, v);
  if (text) node.textContent = text;
  return node;
}

function chart(series) {
  const box = $("chart");
  const W = Math.max(box.clientWidth, 300), H = 260, left = 64, bottom = 22, top = 8;
  const root = svg("svg", { viewBox: `0 0 ${W} ${H}`, role: "img",
    "aria-label": "Download and upload over time" });
  const tip = el("div", "", { id: "tip", hidden: "" });
  const peak = Math.max(MB, ...series.map((p) => p.rx + p.tx));
  const unit = peak >= GB ? GB : MB;
  const raw = peak / unit / 4, mag = 10 ** Math.floor(Math.log10(raw));
  const step = [1, 2, 5, 10].find((m) => m * mag >= raw) * mag * unit;
  const max = Math.ceil(peak / step) * step;
  const y = (v) => top + (H - top - bottom) * (1 - v / max);
  for (let v = 0; v <= max + step / 2; v += step) {
    root.append(svg("line", { x1: left, x2: W, y1: y(v), y2: y(v) }));
    root.append(svg("text", { x: left - 6, y: y(v) + 4, "text-anchor": "end" },
      `${+(v / unit).toFixed(2)} ${unit === GB ? "GB" : "MB"}`));
  }
  const slot = (W - left) / series.length;
  const width = Math.max(1, Math.min(24, slot - 2));
  const every = Math.ceil(series.length / Math.max(1, Math.floor((W - left) / 90)));
  series.forEach((p, i) => {
    const x = left + i * slot + (slot - width) / 2;
    const mid = y(p.rx), high = y(p.rx + p.tx);
    if (p.rx) root.append(svg("rect", { class: "rx", x, y: mid, width, height: y(0) - mid }));
    if (p.tx) root.append(svg("rect", { class: "tx", x, y: high, width,
      height: Math.max(0.5, mid - high - (p.rx ? 2 : 0)) }));
    const short = p.label.includes(" ") ? p.label.slice(5) : p.label;
    if (i % every === 0) root.append(svg("text", { x: x + width / 2, y: H - 6,
      "text-anchor": i ? "middle" : "start" }, short));
    const hit = svg("rect", { class: "hit", x: left + i * slot, y: top, width: slot,
      height: H - top - bottom });
    hit.addEventListener("pointerenter", () => {
      tip.textContent = `${p.label}\nDownload ${size(p.rx)}\nUpload ${size(p.tx)}\nTotal ${size(p.rx + p.tx)}`;
      tip.hidden = false;
      tip.style.left = Math.min(x + 12, W - 160) + "px";
      tip.style.top = "8px";
    });
    hit.addEventListener("pointerleave", () => { tip.hidden = true; });
    root.append(hit);
  });
  box.replaceChildren(root, tip);
}

let lastSeries = [];
const params = () => new URLSearchParams({ from: $("from").value, to: $("to").value,
  group: $("group").value, network: $("network").value });

async function load() {
  $("error").textContent = "";
  try {
    const data = await api("/api/usage?" + params());
    lastSeries = data.series;
    chart(data.series);
    $("total").textContent = "Total " + size(data.total.rx + data.total.tx);
    const rest = data.unplotted.rx + data.unplotted.tx;
    $("unplotted").textContent = rest
      ? `${size(rest)} of the total is older imported data, known only per day or month, so it is not in this chart. Group by month to see it.`
      : "";
    $("export").href = "/api/export.csv?" + params();
    table($("history"), HEAD("Period"), usageRows(data.series.filter((p) => p.rx + p.tx).reverse()),
      "No usage recorded in this range.");
    table($("networks"), HEAD("Network"), usageRows(data.networks), "Nothing recorded yet.");
    const list = [...(data.apps || [])];
    if (list.length) {
      const gap = (k) => Math.max(0, data.total[k] - list.reduce((sum, a) => sum + a[k], 0));
      list.push({ name: "Not recorded per app (approximate)", rx: gap("rx"), tx: gap("tx"), local: null });
    }
    table($("apps"), [...HEAD("App"), "Local"], list.map((a) => [appName(a.name),
      size(a.rx), size(a.tx), size(a.rx + a.tx), a.local === null ? "" : size(a.local)]),
      data.apps === null ? "Per-app tracking is not installed. See the README."
        : "Nothing recorded in this range.");
  } catch (error) {
    $("error").textContent = "Could not load: " + error.message;
  }
}

const iso = (d) => new Date(d - d.getTimezoneOffset() * 60000).toISOString().slice(0, 10);

function preset(name) {
  const now = new Date(), start = new Date(now);
  let group = "day";
  if (name === "today") group = "hour";
  if (name === "daily") start.setDate(now.getDate() - 29);
  if (name === "weekly") { start.setDate(now.getDate() - 7 * 11); group = "week"; }
  if (name === "monthly") { start.setMonth(now.getMonth() - 11, 1); group = "month"; }
  if (name === "yearly") { start.setFullYear(now.getFullYear() - 4, 0, 1); group = "year"; }
  $("from").value = iso(start); $("to").value = iso(now); $("group").value = group;
  load();
}

async function refresh() {
  try {
    const [live, summary] = await Promise.all([api("/api/live"), api("/api/summary")]);
    $("live").textContent = `${live.networks.join(", ") || "Not connected"}  ↓ ${size(live.rx_rate)}/s  ↑ ${size(live.tx_rate)}/s`;
    table($("now"), ["App", "Download", "Upload"], (live.apps || []).map((a) =>
      [appName(a.name), size(a.rx_rate) + "/s", size(a.tx_rate) + "/s"]),
      "No app is moving data, or per-app tracking is not installed.");
    $("cards").replaceChildren(...[["day", "Today"], ["week", "This week"], ["month", "This month"]].map(([key, title]) => {
      const s = summary[key], card = el("div", null, { class: "card" });
      card.append(el("span", title), el("b", size(s.rx + s.tx)),
        el("small", `↓ ${size(s.rx)}  ↑ ${size(s.tx)}`));
      if (s.forecast) card.append(el("small", `On track for ${size(s.forecast)}`));
      return card;
    }));
  } catch {
    $("live").textContent = "Tracker is not responding.";
  }
}

async function config() {
  const data = await api("/api/config");
  const names = [...new Set(data.connections.map((c) => c.alias || c.name))];
  const chosen = $("network").value;
  $("network").replaceChildren(el("option", "All", { value: "" }),
    ...names.map((n) => el("option", n, { value: n })));
  $("network").value = names.includes(chosen) ? chosen : "";
  const tags = data.connections.map((c) => c.tag).filter(Boolean);
  $("targets").replaceChildren(...[...new Set([...names, ...tags])].map((n) => el("option", null, { value: n })));
  $("billing-day").value = data.billing_day;

  table($("limits"), ["Limit", "Applies to", ""], data.limits.map((l) => {
    const remove = el("button", "Remove", { type: "button" });
    remove.onclick = () => save("/api/limit/delete", { id: l.id });
    return [`${size(l.bytes)} per ${l.period}`, l.target || "all networks", remove];
  }), "No limits set.");

  table($("connections"), ["Network", "Shown as", "Tag", ""], data.connections.map((c) => {
    const alias = el("input", null, { "aria-label": "Shown as", placeholder: c.name });
    const tag = el("input", null, { "aria-label": "Tag" });
    alias.value = c.alias; tag.value = c.tag;
    const button = el("button", "Save", { type: "button" });
    button.onclick = () => save("/api/connection", { id: c.id, alias: alias.value, tag: tag.value });
    return [c.name, alias, tag, button];
  }), "Networks appear here once used.");
}

async function save(path, body) {
  try {
    await api(path, body);
    await config();
    await Promise.all([load(), refresh()]);
  } catch (error) {
    alert(error.message);
  }
}

$("range").onsubmit = (e) => { e.preventDefault(); load(); };
$("presets").onclick = (e) => { if (e.target.dataset.preset) preset(e.target.dataset.preset); };
$("limit").onsubmit = (e) => { e.preventDefault(); save("/api/limit", Object.fromEntries(new FormData(e.target))); };
$("billing").onsubmit = (e) => { e.preventDefault(); save("/api/billing", { day: $("billing-day").value }); };
window.onresize = () => chart(lastSeries);

config().then(() => preset("daily"));
refresh();
setInterval(refresh, 3000);
