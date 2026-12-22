"use strict";
// Network names are chosen by strangers, so only textContent is used to show them.
const $ = (id) => document.getElementById(id);
const MB = 1024 ** 2, GB = 1024 ** 3;
const size = (n) => n >= GB ? (n / GB).toFixed(2) + " GB"
  : (n / MB).toFixed(n >= 100 * MB ? 0 : n >= 10 * MB ? 1 : 2) + " MB";
const sum = (r) => r.rx + r.tx;
const split = (r) => `↓ ${size(r.rx)}   ↑ ${size(r.tx)}`;
const EARLIER = "Earlier (network unknown)";

function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, v);
  node.append(...children.filter((c) => c !== null && c !== undefined));
  return node;
}

async function api(path, body) {
  const options = body && { method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body) };
  const response = await fetch(path, options);
  const data = await response.json();
  if (!response.ok) throw new Error(data.error);
  return data;
}

function fail(message) {
  $("error").textContent = message || "";
  $("error").hidden = !message;
}

/* ---------- shared pieces ---------- */

const icons = new Map();  // one loaded element per app, so live lists do not flicker

function appIcon(name) {
  if (!icons.has(name)) {
    const img = el("img", { alt: "", class: "icon", src: "/api/icon?app=" + encodeURIComponent(name) });
    const box = el("span", { class: "letter", "aria-hidden": "true" }, img,
      el("span", {}, name.slice(0, 1).toUpperCase()));
    img.onload = () => box.classList.add("loaded");
    icons.set(name, box);
  }
  return icons.get(name).isConnected ? icons.get(name).cloneNode(true) : icons.get(name);
}

function bar(fraction) {
  const fill = el("i");
  fill.style.width = Math.min(100, fraction * 100) + "%";
  return el("span", { class: "bar", "aria-hidden": "true" }, fill);
}

function title(name, sub) {
  return el("span", { class: "name" }, name, sub ? el("span", { class: "sub" }, sub) : null);
}

function fill(list, rows, empty) {
  list.replaceChildren(...(rows.length ? rows : [el("li", { class: "empty" }, empty)]));
}

/* ---------- overview ---------- */

const PERIOD_NAME = { day: "Daily", week: "Weekly", month: "Monthly" };

function limitRow(limit, button) {
  const used = limit.used / limit.bytes;
  const state = used >= 1 ? "over" : used >= 0.8 ? "near" : "ok";
  const words = used >= 1 ? "Over limit" : used >= 0.8 ? "Nearly used" : `${size(limit.bytes - limit.used)} left`;
  return el("li", { class: "row plain " + state },
    title(`${PERIOD_NAME[limit.period]}, ${limit.target || "all networks"}`,
      `${size(limit.used)} of ${size(limit.bytes)} (${Math.round(used * 100)}%)`),
    el("span", { class: "value" }, el("span", { class: "state" }, words), button ? " " : null, button),
    bar(used));
}

async function refreshOverview() {
  const [live, summary, config] = await Promise.all([api("/api/live"), api("/api/summary"), api("/api/config")]);
  const today = summary.day;
  $("today-total").textContent = size(sum(today));
  $("today-split").textContent = `${size(today.rx)} downloaded, ${size(today.tx)} uploaded`;
  $("connection").textContent = live.networks.length
    ? `On ${live.networks.join(", ")}  ·  ↓ ${size(live.rx_rate)}/s  ↑ ${size(live.tx_rate)}/s`
    : "Not connected";
  $("meters").replaceChildren(...(config.limits.length ? config.limits.map((l) => limitRow(l))
    : [el("div", { class: "empty" }, "No limits yet. ",
      el("a", { href: "#settings" }, "Add a data limit"), " to see how close you are.")]));
  fill($("now"), (live.apps || []).map((a) => el("li", { class: "row" }, appIcon(a.name), title(a.name),
    el("span", { class: "value" }, `↓ ${size(a.rx_rate)}/s  ↑ ${size(a.tx_rate)}/s`))),
    "No app is moving data right now. This list needs per-app tracking.");
  $("periods").replaceChildren(...[["week", "This week"], ["month", "This billing month"]].map(([key, name]) => {
    const p = summary[key];
    return el("div", {}, el("dt", {}, name), el("dd", {}, size(sum(p)),
      el("span", {}, split(p)),
      p.forecast ? el("span", {}, `On track for ${size(p.forecast)}`) : null));
  }));
}

/* ---------- period picker ---------- */

const iso = (d) => new Date(d - d.getTimezoneOffset() * 60000).toISOString().slice(0, 10);
const parse = (text) => new Date(text + "T00:00:00");
const nice = (d, extra = {}) => d.toLocaleDateString(undefined, { day: "numeric", month: "short", ...extra });
const state = { period: "month", offset: 0, billingDay: 1 };

function range() {
  const now = new Date();
  const y = now.getFullYear(), m = now.getMonth(), d = now.getDate();
  const k = state.offset;
  if (state.period === "day") {
    const day = new Date(y, m, d + k);
    return { from: day, to: day, group: "hour",
      title: k === 0 ? "Today" : k === -1 ? "Yesterday" : nice(day, { weekday: "short", year: "numeric" }) };
  }
  if (state.period === "week") {
    const from = new Date(y, m, d - (now.getDay() + 6) % 7 + 7 * k);
    const to = new Date(from.getFullYear(), from.getMonth(), from.getDate() + 6);
    return { from, to, group: "day", title: k === 0 ? "This week" : `${nice(from)} to ${nice(to, { year: "numeric" })}` };
  }
  if (state.period === "month") {
    const start = state.billingDay;
    const from = new Date(y, m - (d < start ? 1 : 0) + k, start);
    const to = new Date(from.getFullYear(), from.getMonth() + 1, start - 1);
    return { from, to, group: "day", title: start === 1
      ? from.toLocaleDateString(undefined, { month: "long", year: "numeric" })
      : `${nice(from)} to ${nice(to, { year: "numeric" })}` };
  }
  if (state.period === "year") {
    return { from: new Date(y + k, 0, 1), to: new Date(y + k, 11, 31), group: "month", title: String(y + k) };
  }
  const from = parse($("from").value), to = parse($("to").value);
  const days = (to - from) / 864e5 + 1;
  const group = $("group").value || (days <= 2 ? "hour" : days <= 92 ? "day" : days <= 1100 ? "month" : "year");
  return { from, to, group, title: `${nice(from, { year: "numeric" })} to ${nice(to, { year: "numeric" })}` };
}

function query(r, extra = {}) {
  return new URLSearchParams({ from: iso(r.from), to: iso(r.to), group: r.group, ...extra });
}

function choose(period) {
  if (period === "custom" && !$("from").value) {
    const now = new Date();
    $("to").value = iso(now);
    $("from").value = iso(new Date(now.getFullYear(), now.getMonth(), now.getDate() - 29));
  }
  state.period = period;
  state.offset = 0;
  render();
}

function syncPicker(r) {
  for (const b of document.querySelectorAll("[data-period]"))
    b.setAttribute("aria-pressed", String(b.dataset.period === state.period));
  const custom = state.period === "custom";
  $("custom").hidden = !custom;
  $("stepper").hidden = custom;
  $("range-title").textContent = r.title;
  $("next").disabled = state.offset >= 0;
}

/* ---------- history ---------- */

function svg(tag, attrs, text) {
  const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, v);
  if (text) node.textContent = text;
  return node;
}

function tick(label, group) {
  if (group === "hour") return label.slice(11);
  if (group === "year") return label;
  if (group === "month") return parse(label + "-01").toLocaleDateString(undefined, { month: "short" });
  return nice(parse(label));
}

let series = [], seriesGroup = "day";

function chart() {
  const box = $("chart");
  const W = Math.max(box.clientWidth, 280), H = 280, left = 60, bottom = 24, top = 8;
  const root = svg("svg", { viewBox: `0 0 ${W} ${H}`, role: "img", "aria-label": "Download and upload over time" });
  const tip = el("div", { id: "tip" });
  tip.hidden = true;
  const peak = Math.max(MB, ...series.map(sum));
  const unit = peak >= GB ? GB : MB;
  const raw = peak / unit / 4, mag = 10 ** Math.floor(Math.log10(raw));
  const step = [1, 2, 5, 10].find((m) => m * mag >= raw) * mag * unit;
  const max = Math.ceil(peak / step) * step;
  const y = (v) => top + (H - top - bottom) * (1 - v / max);
  for (let v = 0; v <= max + step / 2; v += step) {
    root.append(svg("line", { x1: left, x2: W, y1: y(v), y2: y(v) }),
      svg("text", { x: left - 8, y: y(v) + 4, "text-anchor": "end" },
        `${+(v / unit).toFixed(2)} ${unit === GB ? "GB" : "MB"}`));
  }
  const slot = (W - left) / series.length;
  const width = Math.max(1, Math.min(24, slot - 3));
  const every = Math.ceil(series.length / Math.max(1, Math.floor((W - left) / 64)));
  series.forEach((p, i) => {
    const x = left + i * slot + (slot - width) / 2;
    const mid = y(p.rx), high = y(sum(p));
    if (p.rx) root.append(svg("rect", { class: "rx", x, y: mid, width, height: y(0) - mid, rx: 2 }));
    if (p.tx) root.append(svg("rect", { class: "tx", x, y: high, width, rx: 2,
      height: Math.max(0.5, mid - high - (p.rx ? 2 : 0)) }));
    if (i % every === 0) root.append(svg("text", { x: x + width / 2, y: H - 6, "text-anchor": "middle" },
      tick(p.label, seriesGroup)));
    const hit = svg("rect", { class: "hit", x: left + i * slot, y: top, width: slot, height: H - top - bottom });
    hit.addEventListener("pointerenter", () => {
      tip.textContent = `${tick(p.label, seriesGroup)}\nDownload ${size(p.rx)}\nUpload ${size(p.tx)}\nTotal ${size(sum(p))}`;
      tip.hidden = false;
      tip.style.left = Math.max(0, Math.min(x + 16, W - 170)) + "px";
    });
    hit.addEventListener("pointerleave", () => { tip.hidden = true; });
    root.append(hit);
  });
  box.replaceChildren(root, tip);
}

function showHistory(data) {
  series = data.series;
  seriesGroup = data.group;
  $("history-total").textContent = size(sum(data.total));
  chart();
  const rest = sum(data.unplotted);
  $("unplotted").textContent = rest
    ? `${size(rest)} of this total is older imported data known only per day or month, so it is not drawn. The Year view shows it.` : "";
  const rows = data.series.filter(sum).reverse().map((p) => el("tr", {},
    ...[tick(p.label, data.group), size(p.rx), size(p.tx), size(sum(p))].map((c) => el("td", {}, c))));
  $("table").replaceChildren(el("tr", {}, ...["Period", "Download", "Upload", "Total"].map((h) => el("th", {}, h))),
    ...(rows.length ? rows : [el("tr", {}, el("td", { colspan: 4 }, "No usage recorded in this period."))]));
}

/* ---------- apps and networks ---------- */

let open = null;  // "app:Name" or "network:Name"

function breakdown(heading, rows) {
  return [el("h3", {}, heading), el("ul", {}, ...(rows.length ? rows.map((r) =>
    el("li", {}, el("span", {}, r.name), el("span", {}, size(sum(r))))) : [el("li", {}, "Nothing recorded.")]))];
}

async function detail(kind, name, r) {
  const box = el("div", { class: "detail" }, "Loading…");
  try {
    if (kind === "app") {
      const data = await api("/api/app?" + query(r, { name }));
      box.replaceChildren(...breakdown("By network", data?.networks || []),
        ...breakdown("Latest days", (data?.days || []).slice(0, 14).map((d) => ({ ...d, name: nice(parse(d.name)) }))));
    } else {
      const data = await api("/api/usage?" + query(r, { network: name }));
      box.replaceChildren(...breakdown("Apps on this network", (data.apps || []).slice(0, 8)),
        ...breakdown("Latest in this period", data.series.filter(sum).reverse().slice(0, 14)
          .map((p) => ({ ...p, name: tick(p.label, data.group) }))));
    }
  } catch (error) {
    box.textContent = "Could not load the detail: " + error.message;
  }
  return box;
}

function ranked(list, kind, rows, r, empty) {
  const most = Math.max(1, ...rows.map(sum));
  fill(list, rows.map((row) => {
    const key = `${kind}:${row.name}`;
    const local = row.local ? `  ·  ${size(row.local)} local` : "";
    const button = el("button", { type: "button", class: kind === "app" ? "row" : "row plain",
      "aria-expanded": String(open === key) },
      kind === "app" ? appIcon(row.name) : null,
      title(row.name, split(row) + local),
      el("span", { class: "value" }, size(sum(row))), bar(sum(row) / most));
    const item = el("li", {}, button);
    button.onclick = async () => {
      const was = open === key;
      for (const other of document.querySelectorAll("#usage [aria-expanded=true]")) {
        other.setAttribute("aria-expanded", "false");
        other.parentElement.querySelector(".detail")?.remove();
      }
      open = was ? null : key;
      if (was) return;
      button.setAttribute("aria-expanded", "true");
      const box = await detail(kind, row.name, r);
      if (open === key && !item.querySelector(".detail")) item.append(box);
    };
    if (open === key) detail(kind, row.name, r).then((box) => item.append(box));
    return item;
  }), empty);
}

function showUsage(data, r) {
  ranked($("apps"), "app", data.apps || [], r, data.apps === null
    ? "Per-app tracking is not installed. See the README." : "No app usage recorded in this period.");
  ranked($("networks"), "network", data.networks.filter((n) => n.name !== EARLIER), r,
    "No named network has usage in this period.");
  const gap = sum(data.total) - (data.apps || []).reduce((n, a) => n + sum(a), 0);
  $("unrecorded").textContent = data.apps && gap > MB
    ? `About ${size(gap)} more is not recorded per app: system traffic, or usage from before per-app tracking began.` : "";
  const earlier = data.networks.find((n) => n.name === EARLIER);
  $("earlier").replaceChildren(...(earlier ? [el("li", { class: "row plain" },
    title("Before the network was recorded",
      "Imported from before this tracker was installed. The computer counted the data but not which network carried it."),
    el("span", { class: "value" }, size(sum(earlier))))] : []));
}

/* ---------- settings ---------- */

let config = { connections: [], limits: [] };

function targets() {
  const scope = $("limit").elements.scope.value;
  const values = scope === "tag" ? config.connections.map((c) => c.tag)
    : config.connections.filter((c) => c.id !== "earlier").map((c) => c.alias || c.name);
  const unique = [...new Set(values.filter(Boolean))];
  $("target-field").hidden = scope === "all";
  $("limit").elements.target.replaceChildren(...(unique.length
    ? unique.map((v) => el("option", { value: v }, v))
    : [el("option", { value: "" }, scope === "tag" ? "No tags yet" : "No networks yet")]));
}

async function showSettings() {
  config = await api("/api/config");
  fill($("limits"), config.limits.map((l) => {
    const remove = el("button", { type: "button" }, "Remove");
    remove.onclick = () => save("/api/limit/delete", { id: l.id });
    return limitRow(l, remove);
  }), "No limits yet. Add one below.");
  $("billing-day").value = config.billing_day;
  targets();
  fill($("connections"), config.connections.filter((c) => c.id !== "earlier").map((c) => {
    const alias = el("input", { name: "alias", placeholder: c.name, maxlength: 64 });
    const tag = el("input", { name: "tag", maxlength: 32 });
    alias.value = c.alias;
    tag.value = c.tag;
    const form = el("form", { class: "connection" }, el("strong", {}, c.name),
      el("label", {}, "Shown as", alias), el("label", {}, "Tag", tag),
      el("button", { type: "submit" }, "Save"));
    form.onsubmit = (e) => {
      e.preventDefault();
      save("/api/connection", { id: c.id, alias: alias.value, tag: tag.value });
    };
    return el("li", {}, form);
  }), "Networks appear here once you have used them.");
}

async function save(path, body) {
  try {
    await api(path, body);
    fail("");
    state.billingDay = (await api("/api/config")).billing_day;
    await showSettings();
  } catch (error) {
    fail("Not saved: " + error.message);
    window.scrollTo(0, 0);
  }
}

/* ---------- navigation ---------- */

const VIEWS = ["overview", "history", "usage", "settings"];
const view = () => VIEWS.includes(location.hash.slice(1)) ? location.hash.slice(1) : "overview";
let request = 0;

async function render() {
  const current = view(), mine = ++request;
  for (const id of VIEWS) $(id).hidden = id !== current;
  for (const a of document.querySelectorAll("nav a"))
    a.hash === "#" + current ? a.setAttribute("aria-current", "page") : a.removeAttribute("aria-current");
  $("period").hidden = !["history", "usage"].includes(current);
  try {
    if (current === "overview") await refreshOverview();
    else if (current === "settings") await showSettings();
    else {
      const r = range();
      syncPicker(r);
      let only = {};
      if (current === "history") {
        const names = [...new Set((await api("/api/config")).connections.map((c) => c.alias || c.name))];
        const chosen = names.includes($("network").value) ? $("network").value : "";
        $("network").replaceChildren(el("option", { value: "" }, "All networks"),
          ...names.map((n) => el("option", { value: n }, n)));
        $("network").value = chosen;
        if (chosen) only = { network: chosen };
      }
      const data = await api("/api/usage?" + query(r, only));
      if (mine !== request) return;  // a newer choice is already loading
      $("export").href = "/api/export.csv?" + query(r, only);
      current === "history" ? showHistory(data) : showUsage(data, r);
    }
    fail("");
  } catch (error) {
    // fetch() throws a TypeError only when the tracker cannot be reached.
    if (mine === request) fail("Could not load: " + error.message + (error instanceof TypeError
      ? ". Check that the tracker is running: systemctl --user status netusage" : ""));
  }
}

document.querySelector(".segmented").onclick = (e) => { if (e.target.dataset.period) choose(e.target.dataset.period); };
$("previous").onclick = () => { state.offset -= 1; render(); };
$("next").onclick = () => { state.offset += 1; render(); };
$("custom").onchange = () => { if ($("from").value && $("to").value) render(); };
$("network").onchange = render;
$("custom").onsubmit = (e) => e.preventDefault();
$("limit").elements.scope.onchange = targets;
$("limit").onsubmit = (e) => { e.preventDefault(); save("/api/limit", Object.fromEntries(new FormData(e.target))); };
$("billing").onsubmit = (e) => { e.preventDefault(); save("/api/billing", { day: $("billing-day").value }); };
window.onhashchange = render;
window.onresize = () => { if (view() === "history") chart(); };
setInterval(() => { if (view() === "overview" && !document.hidden) render(); }, 3000);

api("/api/config").then((c) => { state.billingDay = c.billing_day; }).finally(render);
