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

let offline = false;  // true while the message on screen came from the live timer

function fail(message) {
  offline = false;
  $("error").textContent = message || "";
  $("error").hidden = !message;
}

/* ---------- shared pieces ---------- */

const badges = new Map();  // one loaded element per app, so live lists do not flicker

function appIcon(name) {
  if (!badges.has(name)) {
    const tint = [...name].reduce((n, c) => n + c.charCodeAt(0), 0) % 4;  // stable per app
    const img = el("img", { alt: "", src: "/api/icon?app=" + encodeURIComponent(name) });
    const box = el("span", { class: "badge t" + tint, "aria-hidden": "true" }, img,
      el("span", {}, name.slice(0, 1).toUpperCase()));
    img.onload = () => box.classList.add("loaded");
    badges.set(name, box);
  }
  const box = badges.get(name);
  return box.isConnected ? box.cloneNode(true) : box;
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

/* A size with its unit set smaller, for the large figures. */
function figure(node, n, suffix = "") {
  const [value, unit] = size(n).split(" ");
  node.replaceChildren(value, el("span", { class: "unit" }, unit + suffix));
}

function svg(tag, attrs, ...children) {
  const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, v);
  node.append(...children);
  return node;
}

/* parts: [[fraction, class]] drawn clockwise from the top */
function ring(parts, big, small, name) {
  const r = 75, round = 2 * Math.PI * r;
  const art = svg("svg", { width: 170, height: 170, role: "img", "aria-label": name },
    svg("circle", { class: "base", cx: 85, cy: 85, r }));
  let at = 0;
  for (const [fraction, cls] of parts) {
    const length = Math.max(0, Math.min(1, fraction) * round - (parts.length > 1 ? 3 : 0));
    if (length) art.append(svg("circle", { class: "part " + cls, cx: 85, cy: 85, r,
      "stroke-dasharray": `${length} ${round}`, "stroke-dashoffset": -at, transform: "rotate(-90 85 85)" }));
    at += fraction * round;
  }
  return el("div", { class: "ring" }, art, el("div", {}, el("strong", {}, big), el("span", {}, small)));
}

function networkRing(target, data) {
  const named = data.networks.filter((n) => n.name !== EARLIER);
  const earlier = data.networks.find((n) => n.name === EARLIER);
  const top = named.slice(0, 4);
  const rest = named.slice(4).reduce((n, r) => n + sum(r), 0);
  const rows = [...top.map((n) => [n.name, sum(n)]), ...(rest ? [["Other networks", rest]] : [])];
  const all = rows.reduce((n, [, v]) => n + v, 0);
  const [value, unit] = size(all).split(" ");
  target.replaceChildren(
    ring(rows.map(([, v], i) => [all ? v / all : 0, "s" + (i + 1)]), value, unit, "Share of data by network"),
    el("ul", { class: "keys" }, ...rows.map(([name, v], i) =>
      el("li", {}, el("i", { class: "s" + (i + 1) }), name, el("strong", {}, size(v))))),
    ...(earlier ? [el("p", { class: "muted" }, `Plus ${size(sum(earlier))} from before networks were recorded.`)] : []));
}

/* ---------- chart ---------- */

function tick(label, group) {
  if (group === "hour") return label.slice(11);
  if (group === "year") return label;
  if (group === "month") return parse(label + "-01").toLocaleDateString(undefined, { month: "short" });
  return nice(parse(label));
}

/* Level tangents at every point, so a curve never dips below zero between values. */
function curve(points) {
  return points.reduce((d, [x, y], i) => {
    if (!i) return `M${x} ${y}`;
    const [px, py] = points[i - 1], mid = (px + x) / 2;
    return `${d}C${mid} ${py} ${mid} ${y} ${x} ${y}`;
  }, "");
}

const charts = new Map();  // element -> [series, group], kept for resizing

function chart(box, series, group) {
  charts.set(box, [series, group]);
  const W = Math.max(box.clientWidth, 260), H = 260, left = 56, right = 8, bottom = 22, top = 26;
  const peak = Math.max(MB, ...series.map((p) => Math.max(p.rx, p.tx)));
  const unit = peak >= GB ? GB : MB;
  const raw = peak / unit / 3, mag = 10 ** Math.floor(Math.log10(raw));
  const step = [1, 2, 5, 10].find((m) => m * mag >= raw) * mag * unit;
  const max = Math.ceil(peak / step) * step;
  const many = series.length > 1;
  const x = (i) => many ? left + i * (W - left - right) / (series.length - 1) : (left + W) / 2;
  const y = (v) => top + (H - top - bottom) * (1 - v / max);
  const gradient = "fade-" + box.id;
  const root = svg("svg", { viewBox: `0 0 ${W} ${H}`, role: "img", "aria-label": "Download and upload over time" },
    svg("defs", {}, svg("linearGradient", { id: gradient, x1: 0, y1: 0, x2: 0, y2: 1 },
      svg("stop", { class: "from", offset: 0 }), svg("stop", { class: "to", offset: 1 }))));
  for (let v = 0; v <= max + step / 2; v += step) {
    root.append(svg("line", { class: "grid", x1: left, x2: W, y1: y(v), y2: y(v) }),
      svg("text", { x: left - 8, y: y(v) + 4, "text-anchor": "end" },
        `${+(v / unit).toFixed(2)} ${unit === GB ? "GB" : "MB"}`));
  }
  // The axis covers the whole period, but the lines stop at the present.
  const now = new Date();
  const present = `${iso(now)} ${String(now.getHours()).padStart(2, "0")}:00`;
  const past = series.filter((p) => p.label <= present.slice(0, p.label.length));
  const rx = past.map((p, i) => [x(i), y(p.rx)]), tx = past.map((p, i) => [x(i), y(p.tx)]);
  if (past.length > 1) {
    root.append(svg("path", { class: "area", fill: `url(#${gradient})`,
      d: `${curve(rx)}L${x(past.length - 1)} ${y(0)}L${x(0)} ${y(0)}Z` }),
    svg("path", { class: "line rx", d: curve(rx) }), svg("path", { class: "line tx", d: curve(tx) }));
  }
  const every = Math.ceil(series.length / Math.max(1, Math.floor((W - left) / 70)));
  series.forEach((p, i) => {
    if (i % every === 0) root.append(svg("text", { x: x(i), y: H - 4,
      "text-anchor": i === 0 && many ? "start" : "middle" }, tick(p.label, group)));
  });
  const top1 = series.reduce((best, p, i) => p.rx > series[best].rx ? i : best, 0);
  const guide = svg("line", { class: "guide", y1: top, y2: y(0), visibility: "hidden" });
  const dot = svg("circle", { class: "dot", r: 6 });
  const tip = el("div", { class: "tip" });
  const point = (i, hover) => {
    const p = series[i];
    dot.setAttribute("cx", x(i));
    dot.setAttribute("cy", y(p.rx));
    guide.setAttribute("x1", x(i));
    guide.setAttribute("x2", x(i));
    guide.setAttribute("visibility", hover ? "visible" : "hidden");
    tip.textContent = hover ? `${tick(p.label, group)}\nDownload ${size(p.rx)}\nUpload ${size(p.tx)}`
      : `${tick(p.label, group)}   ${size(p.rx)}`;
    tip.style.left = Math.max(70, Math.min(x(i) / W * box.clientWidth, box.clientWidth - 70)) + "px";
    tip.style.top = Math.max(0, y(p.rx) - (hover ? 72 : 44)) + "px";
    tip.hidden = !hover && !sum(p);
    dot.setAttribute("visibility", !hover && !sum(p) ? "hidden" : "visible");
  };
  root.append(guide, dot);
  const slot = (W - left) / series.length;
  series.forEach((_, i) => {
    const hit = svg("rect", { class: "hit", y: top, width: slot, height: H - top - bottom,
      x: many ? x(i) - slot / 2 : left });
    hit.addEventListener("pointerenter", () => point(i, true));
    hit.addEventListener("pointerleave", () => point(top1, false));
    root.append(hit);
  });
  box.replaceChildren(root, tip);
  point(top1, false);
}

function note(node, data) {
  const rest = sum(data.unplotted);
  node.textContent = rest
    ? `${size(rest)} of this total is older imported data known only per day or month, so it is not drawn. The Year view shows it.` : "";
}

/* ---------- heatmap ---------- */

const WEEKDAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];

function heatmap(data) {
  const values = data.cells.flat().filter((v) => v !== null);
  const most = Math.max(0, ...values);
  $("heat-card").hidden = !most;
  if (!most) return;
  // The square root keeps quiet hours visible beside one very busy hour.
  const level = (v) => v ? Math.ceil(4 * Math.sqrt(v / most)) : 0;
  const hours = [...Array(24).keys()];
  $("heat").replaceChildren(
    el("tr", {}, el("th", {}), ...hours.map((h) =>
      el("th", { scope: "col" }, h % 3 ? el("span", { class: "hidden-text" }, h + ":00") : String(h)))),
    ...data.cells.map((row, day) => el("tr", {}, el("th", { scope: "row" }, WEEKDAYS[day]),
      ...row.map((v, hour) => {
        const text = `${WEEKDAYS[day]} ${hour}:00, ${v === null ? "no records" : "average " + size(v)}`;
        return el("td", { class: v === null ? "none" : "q" + level(v), title: text },
          el("span", { class: "hidden-text" }, text));
      }))));
  $("heat-key").replaceChildren("Less", ...[0, 1, 2, 3, 4].map((q) => el("i", { class: "q" + q })),
    `More, up to ${size(most)}`);
  $("heat-note").textContent =
    `Average for each hour of the week, from ${nice(parse(data.from), { year: "numeric" })}. Point at a square for its value.`;
}

/* ---------- limits ---------- */

const PERIOD_NAME = { day: "Daily", week: "Weekly", month: "Monthly" };
const used = (l) => l.used / l.bytes;

function limitRow(limit, button) {
  const share = used(limit);
  const status = share >= 1 ? "over" : share >= 0.8 ? "near" : "ok";
  const words = share >= 1 ? "Over limit" : share >= 0.8 ? "Nearly used" : `${size(limit.bytes - limit.used)} left`;
  return el("li", { class: "row plain boxed " + status },
    title(`${PERIOD_NAME[limit.period]}, ${limit.target || "all networks"}`,
      `${size(limit.used)} of ${size(limit.bytes)} (${Math.round(share * 100)}%)`),
    el("span", { class: "value" }, el("span", { class: "state" }, words), button ? " " : null, button),
    bar(share));
}

const when = (seconds) => new Date(seconds * 1000).toLocaleString(undefined,
  { day: "numeric", month: "short", hour: "numeric", minute: "2-digit" });
const packageName = (p) => [p.network, p.name].filter(Boolean).join(", ");

function forecast(p) {
  if (p.state === "upcoming") return "Starts " + when(p.starts);
  if (p.state === "ended") return `Ended ${when(p.ends)} with ${size(Math.max(0, p.left))} unused`;
  if (p.left <= 0) return "Used up. Expires " + when(p.ends);
  if (p.short) return `At this rate it runs out ${when(p.runs_out)}, before it expires ${when(p.ends)}`;
  return `Expires ${when(p.ends)}` + (p.runs_out ? ", and should last until then" : "");
}

function packageRow(p, ...buttons) {
  const share = p.used / p.bytes;
  const status = p.state !== "active" ? "" : share >= 1 ? "over" : share >= 0.8 || p.short ? "near" : "";
  const night = p.night_bytes ? ` Night: ${size(p.night_left)} of ${size(p.night_bytes)} left, ${p.night_from}:00 to ${p.night_to}:00.` : "";
  return el("li", { class: "row plain boxed " + status },
    title(packageName(p), forecast(p) + "." + night),
    el("span", { class: "value" }, el("span", { class: "state" },
      p.left < 0 ? `${size(-p.left)} over` : `${size(p.left)} left`),
      el("span", { class: "sub" }, `of ${size(p.bytes)}`)),
    bar(share),
    buttons.length ? el("span", { class: "actions" }, ...buttons) : null);
}

/* The yellow tile: the connected network's package, else the closest limit. */
function gauge(limits, week, packages, networks) {
  const current = packages.find((p) => p.state === "active" && networks.includes(p.network));
  if (current) {
    const share = current.used / current.bytes;
    $("gauge-title").textContent = packageName(current);
    $("gauge").replaceChildren(ring([[share, ""]], Math.round(share * 100) + "%", "used", "Share of the package used"));
    $("gauge-note").replaceChildren(el("strong", {}, size(Math.abs(current.left))),
      current.left < 0 ? " over the package" : " left",
      el("br"), current.short ? `runs out ${when(current.runs_out)}` : `expires ${when(current.ends)}`);
    return;
  }
  const limit = [...limits].sort((a, b) => used(b) - used(a))[0];
  if (!limit) {
    $("gauge-title").textContent = "This week";
    const [value, unit] = size(sum(week)).split(" ");
    $("gauge").replaceChildren(ring([], value, unit, "Data used this week"));
    $("gauge-note").replaceChildren(el("a", { href: "#limits" }, "Set a limit"), " to see what is left.");
    return;
  }
  const share = used(limit), left = limit.bytes - limit.used;
  $("gauge-title").textContent = `${PERIOD_NAME[limit.period]} limit, ${limit.target || "all networks"}`;
  $("gauge").replaceChildren(ring([[share, ""]], Math.round(share * 100) + "%", "used", "Share of the limit used"));
  $("gauge-note").replaceChildren(el("strong", {}, size(Math.abs(left))),
    ` ${left < 0 ? "over" : "left of"} ${left < 0 ? "the limit" : size(limit.bytes)}`);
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

/* ---------- live figures: overview tiles and sidebar ---------- */

async function refreshLive() {
  const [live, summary, settings] = await Promise.all([api("/api/live"), api("/api/summary"), api("/api/config")]);
  const today = summary.day, month = summary.month;
  $("month-total").textContent = size(sum(month));
  const cap = settings.limits.find((l) => l.period === "month" && l.scope === "all");
  $("month-bar").replaceChildren(...(cap ? [bar(used(cap))] : []));
  $("month-note").textContent = [month.forecast ? `On track for ${size(month.forecast)}` : "",
    cap ? `limit ${size(cap.bytes)}` : ""].filter(Boolean).join(", ");
  figure($("today-total"), sum(today));
  $("today-down").textContent = "Down " + size(today.rx);
  $("today-up").textContent = "Up " + size(today.tx);
  $("connection").replaceChildren(...(live.networks.length
    ? [el("span", { class: "live" }), live.networks.join(", ")] : ["Not connected"]));
  figure($("rx-rate"), live.rx_rate, "/s");
  $("tx-rate").textContent = size(live.tx_rate) + "/s";
  gauge(settings.limits, summary.week, settings.packages, live.networks);
  fill($("overview-limits"), [...settings.packages.filter((p) => p.state === "active").map((p) => packageRow(p)),
    ...settings.limits.map((l) => limitRow(l))], "No packages or limits yet.");
  return live;
}

let liveApps = [];

function topApps(apps) {
  const rows = (apps || []).slice(0, 5), most = Math.max(1, ...rows.map(sum));
  const now = new Map(liveApps.map((a) => [a.name, a.rx_rate + a.tx_rate]));
  fill($("top-apps"), rows.map((a) => el("li", { class: "row" }, appIcon(a.name),
    title(a.name, now.has(a.name) ? `using ${size(now.get(a.name))}/s now` : split(a)),
    el("span", { class: "value" }, size(sum(a))), bar(sum(a) / most))),
    apps === null ? "Per-app tracking is not installed. See the README." : "No app usage recorded today.");
}

/* ---------- views ---------- */

async function showWeekly() {
  const data = await api("/api/weekly");
  $("weekly").hidden = !data;
  if (!data) return;
  $("weekly-range").textContent = `${nice(parse(data.from))} to ${nice(parse(data.to))}`;
  figure($("weekly-total"), data.total);
  $("weekly-note").textContent = [
    data.change === null ? "" : `${Math.abs(data.change)}% ${data.change < 0 ? "less" : "more"} than the week before.`,
    data.apps.length ? `Most used: ${data.apps.map((a) => `${a.name} ${size(a.bytes)}`).join(", ")}.` : "",
    data.network ? `Mostly on ${data.network}.` : "",
    data.partial ? "Records for that week are incomplete." : ""].filter(Boolean).join(" ");
}

async function showOverview(mine) {
  showWeekly().catch(explain);
  const r = range(), now = new Date();
  const day = { from: now, to: now, group: "hour" };
  const back = new Date(now.getFullYear(), now.getMonth(), now.getDate() - 13);
  const live = await refreshLive();
  const [data, today, recent] = await Promise.all([api("/api/usage?" + query(r)),
    api("/api/usage?" + query(day)), api("/api/usage?" + query({ from: back, to: now, group: "day" }))]);
  if (mine !== request) return;
  liveApps = live.apps || [];
  const most = Math.max(1, ...recent.series.map(sum));
  $("spark").replaceChildren(...recent.series.map((p) => {
    const column = el("i", { title: `${tick(p.label, "day")}: ${size(sum(p))}` });
    column.style.height = sum(p) / most * 100 + "%";
    return column;
  }));
  chart($("overview-chart"), data.series, data.group);
  note($("overview-unplotted"), data);
  networkRing($("overview-ring"), data);
  topApps(today.apps);
}

async function showHistory(mine) {
  const r = range();
  const names = [...new Set((await api("/api/config")).connections.map((c) => c.alias || c.name))];
  const chosen = names.includes($("network").value) ? $("network").value : "";
  $("network").replaceChildren(el("option", { value: "" }, "All networks"),
    ...names.map((n) => el("option", { value: n }, n)));
  $("network").value = chosen;
  const only = chosen ? { network: chosen } : {};
  const data = await api("/api/usage?" + query(r, only));
  const week = (parse(iso(r.to)) - parse(iso(r.from))) / 86400000 >= 6;
  const map = week ? await api("/api/heatmap?" + query(r, only)) : null;
  if (mine !== request) return;  // a newer choice is already loading
  if (map) heatmap(map); else $("heat-card").hidden = true;
  $("export").href = "/api/export.csv?" + query(r, only);
  figure($("history-total"), sum(data.total));
  figure($("history-rx"), data.total.rx);
  figure($("history-tx"), data.total.tx);
  chart($("chart"), data.series, data.group);
  note($("unplotted"), data);
  const rows = data.series.filter(sum).reverse().map((p) => el("tr", {},
    ...[tick(p.label, data.group), size(p.rx), size(p.tx), size(sum(p))].map((c) => el("td", {}, c))));
  $("table").replaceChildren(el("tr", {}, ...["Period", "Download", "Upload", "Total"].map((h) => el("th", {}, h))),
    ...(rows.length ? rows : [el("tr", {}, el("td", { colspan: 4 }, "No usage recorded in this period."))]));
}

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
      for (const other of list.querySelectorAll("[aria-expanded=true]")) {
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

async function showApps(mine) {
  const r = range(), data = await api("/api/usage?" + query(r));
  if (mine !== request) return;
  ranked($("app-list"), "app", data.apps || [], r, data.apps === null
    ? "Per-app tracking is not installed. See the README." : "No app usage recorded in this period.");
  const gap = sum(data.total) - (data.apps || []).reduce((n, a) => n + sum(a), 0);
  $("unrecorded").textContent = data.apps && gap > MB
    ? `About ${size(gap)} more is not recorded per app: system traffic, or usage from before per-app tracking began.` : "";
}

async function showNetworks(mine) {
  const r = range(), data = await api("/api/usage?" + query(r));
  if (mine !== request) return;
  ranked($("network-list"), "network", data.networks.filter((n) => n.name !== EARLIER), r,
    "No named network has usage in this period.");
  networkRing($("network-ring"), data);
  const earlier = data.networks.find((n) => n.name === EARLIER);
  $("earlier").replaceChildren(...(earlier ? [el("li", { class: "row plain" },
    title("Before the network was recorded",
      "Imported from before this tracker was installed. The computer counted the data but not which network carried it."),
    el("span", { class: "value" }, size(sum(earlier))))] : []));
}

/* ---------- quality ---------- */

const duration = (s) => s < 90 ? `${s} s` : s < 5400 ? `${Math.round(s / 60)} min` : `${(s / 3600).toFixed(1)} h`;

function qualityNow(data) {
  const now = data.now || {};
  $("quality-now").textContent = !data.on ? "Switched off." : now.failing ? "The internet is not answering now."
    : now.last_ms ? `Last check answered in ${now.last_ms} ms.` : "Waiting for the next check.";
}

const mbps = (bytes) => (bytes * 8 / 1e6).toFixed(1) + " Mbps";

async function showSpeed() {
  const data = await api("/api/speedtest");
  $("speed-run").disabled = data.running;
  $("speed-cost").textContent = `Uses up to ${data.max_mb} MB of your data each time, and sends it to speed.cloudflare.com. ` +
    "It runs only when you press the button, and measures through your VPN if one is on.";
  $("speed-state").textContent = data.running ? (data.phase || "Starting") + "…" : data.error;
  $("speed-table").replaceChildren(
    el("tr", {}, ...["When", "Network", "Download", "Upload", "Delay", "Data used"].map((h) => el("th", {}, h))),
    ...(data.results.length ? data.results.map((r) => el("tr", {}, ...[when(r.ts), r.network, mbps(r.down), mbps(r.up),
      r.ms + " ms", size(r.used)].map((c) => el("td", {}, c))))
      : [el("tr", {}, el("td", { colspan: 6 }, "No tests yet."))]));
  if (data.running) setTimeout(() => { if (view() === "quality") showSpeed().catch(explain); }, 1000);
}

async function showQuality(mine) {
  await showSpeed();
  const data = await api("/api/quality?" + query(range()));
  if (mine !== request) return;
  $("quality-on").checked = data.on;
  qualityNow(data);
  const cells = (n) => [n.name, n.sent, n.sent ? (100 * n.lost / n.sent).toFixed(1) + "%" : "none",
    n.ms === null ? "none" : n.ms + " ms", n.ms_max ? n.ms_max + " ms" : "none", n.outages,
    n.down ? duration(n.down) : "none"];
  $("quality-table").replaceChildren(
    el("tr", {}, ...["Network", "Checks", "Failed", "Average", "Slowest", "Outages", "Time down"].map((h) => el("th", {}, h))),
    ...(data.networks.length ? data.networks.map((n) => el("tr", {}, ...cells(n).map((c) => el("td", {}, String(c)))))
      : [el("tr", {}, el("td", { colspan: 7 }, "No checks in this period."))]));
  fill($("outage-list"), data.outages.map((o) => el("li", { class: "row plain boxed" },
    title(o.network, o.kind === "connection" ? "The connection dropped and came back" : "Connected, but the internet did not answer"),
    el("span", { class: "value" }, duration(o.seconds), el("span", { class: "sub" }, when(o.start))))),
    "No outages recorded in this period.");
}

/* ---------- limits and settings ---------- */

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
  fill($("limit-list"), config.limits.map((l) => {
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
  for (const box of $("notify").querySelectorAll("input")) box.checked = config.notify[box.dataset.kind];
  const spike = $("spike").elements;
  spike.on.checked = config.spike.on;
  spike.gb.value = config.spike.gb;
  $("spike-missing").hidden = config.spike.available;
  showPackages();
}

/* ---------- package form ---------- */

const local = (date) => `${iso(date)}T${String(date.getHours()).padStart(2, "0")}:${String(date.getMinutes()).padStart(2, "0")}`;
const gigabytes = (n) => +(n / GB).toFixed(2);

function night() {
  const on = $("has-night").checked;
  $("night-fields").hidden = $("night-fields").disabled = !on;
}

/* mode: "add", "edit" or "renew"; p is the package to copy from. */
function packageForm(mode, p) {
  const form = $("package"), f = form.elements;
  form.reset();
  f.id.value = mode === "edit" ? p.id : "";
  // A new package has no default dates: a running one must not look as if it began today.
  let start = null, end = null;
  if (p) {
    if (mode === "edit") [start, end] = [new Date(p.starts * 1000), new Date(p.ends * 1000)];
    else {
      start = new Date(Math.max(p.ends * 1000, Date.now()));
      end = new Date(start.getTime() + (p.ends - p.starts) * 1000);
    }
    f.network.value = p.network;
    f.name.value = p.name;
    f.gb.value = gigabytes(p.bytes);
    $("has-night").checked = p.night_bytes > 0;
    if (p.night_bytes) {
      f.night_gb.value = gigabytes(p.night_bytes);
      f.night_from.value = p.night_from;
      f.night_to.value = p.night_to;
    }
  }
  f.starts.value = start ? local(start) : "";
  f.ends.value = end ? local(end) : "";
  f.left_gb.placeholder = mode === "edit" ? "leave empty to keep" : "from your provider";
  $("package-title").textContent = mode === "edit" ? "Edit or correct the balance" : mode === "renew" ? "Renew package" : "Add a package";
  $("package-save").textContent = mode === "edit" ? "Save package" : "Add package";
  $("package-cancel").hidden = mode === "add";
  night();
}

function saverState(saver) {
  $("saver-state").textContent = [saver.marked?.length ? `Metered now: ${saver.marked.join(", ")}.` : "",
    ...(saver.notes || [])].filter(Boolean).join(" ");
}

function showPackages() {
  const saver = config.saver;
  $("saver").checked = saver.on;
  saverState(saver);
  const select = $("package").elements.network, chosen = select.value;
  const names = [...new Set(config.connections.filter((c) => c.id !== "earlier").map((c) => c.alias || c.name))];
  select.replaceChildren(...names.map((n) => el("option", { value: n }, n)));
  if (names.includes(chosen)) select.value = chosen;
  const action = (label, run) => {
    const button = el("button", { type: "button" }, label);
    button.onclick = run;
    return button;
  };
  const row = (p) => packageRow(p,
    action(p.state === "ended" ? "Renew" : "Edit", () => {
      packageForm(p.state === "ended" ? "renew" : "edit", p);
      $("package").scrollIntoView({ block: "nearest" });
    }),
    action("Remove", () => save("/api/package/delete", { id: p.id })));
  const ended = config.packages.filter((p) => p.state === "ended").reverse();
  fill($("package-list"), config.packages.filter((p) => p.state !== "ended").map(row),
    "No packages yet. Add your mobile or broadband package to see what is left.");
  $("old-packages").hidden = !ended.length;
  $("ended-list").replaceChildren(...ended.map(row));
}

async function save(path, body) {
  try {
    await api(path, body);
    fail("");
    state.billingDay = (await api("/api/config")).billing_day;
    if (path.startsWith("/api/package")) packageForm("add");
    await showSettings();
    await refreshLive();
  } catch (error) {
    fail("Not saved: " + error.message);
    window.scrollTo(0, 0);
  }
}

/* ---------- navigation ---------- */

const VIEWS = { overview: ["Overview", showOverview], history: ["History", showHistory],
  apps: ["Apps", showApps], networks: ["Networks", showNetworks], quality: ["Quality", showQuality], limits: ["Packages and limits", showSettings] };
const view = () => Object.hasOwn(VIEWS, location.hash.slice(1)) ? location.hash.slice(1) : "overview";
let request = 0;

function explain(error) {
  // fetch() throws a TypeError only when the tracker cannot be reached.
  fail("Could not load: " + error.message + (error instanceof TypeError
    ? ". Check that the tracker is running: systemctl --user status netusage" : ""));
}

async function render() {
  const current = view(), mine = ++request;
  for (const id of Object.keys(VIEWS)) $(id).hidden = id !== current;
  for (const a of document.querySelectorAll("nav a"))
    a.hash === "#" + current ? a.setAttribute("aria-current", "page") : a.removeAttribute("aria-current");
  $("title").textContent = VIEWS[current][0];
  $("subtitle").textContent = new Date().toLocaleDateString(undefined, { weekday: "long", day: "numeric", month: "long" });
  $("period").hidden = current === "limits";
  $("custom").hidden = true;
  if (current !== "limits") syncPicker(range());
  try {
    await VIEWS[current][1](mine);
    if (current !== "overview") await refreshLive();  // keeps the sidebar current
    if (mine === request) fail("");
  } catch (error) {
    if (mine === request) explain(error);
  }
}

document.querySelector(".segmented").onclick = (e) => { if (e.target.dataset.period) choose(e.target.dataset.period); };
$("previous").onclick = () => { state.offset -= 1; render(); };
$("next").onclick = () => { state.offset += 1; render(); };
$("custom").onchange = () => { if ($("from").value && $("to").value) render(); };
$("network").onchange = render;
$("custom").onsubmit = (e) => e.preventDefault();
$("limit").elements.scope.onchange = targets;
$("has-night").onchange = night;
$("spike").onsubmit = (e) => {
  e.preventDefault();
  const { on, gb } = e.target.elements;
  save("/api/spike", { on: on.checked, gb: gb.value });
};
$("speed-run").onclick = async () => {
  $("speed-run").disabled = true;
  try { await api("/api/speedtest", {}); await showSpeed(); }
  catch (error) { $("speed-run").disabled = false; $("speed-state").textContent = error.message; }
};
$("quality-on").onchange = async (e) => {
  try { await api("/api/quality", { on: e.target.checked }); render(); } catch (error) { explain(error); }
};
$("saver").onchange = (e) => save("/api/saver", { on: e.target.checked });
$("package").elements.starts.onchange = () => {
  const { starts, ends } = $("package").elements;
  if (starts.value && !ends.value) ends.value = local(new Date(new Date(starts.value).getTime() + 30 * 86400000));
};
$("package-cancel").onclick = () => packageForm("add");
$("notify").onchange = (e) => save("/api/notify", { kind: e.target.dataset.kind, on: e.target.checked });
$("restore").onsubmit = async (e) => {
  e.preventDefault();
  const form = e.target, note = $("restore-state");
  form.querySelector("button").disabled = true;
  note.textContent = "Restoring…";
  try {
    const response = await fetch("/api/restore", { method: "POST",
      headers: { "Content-Type": "application/octet-stream" }, body: form.elements.file.files[0] });
    if (!response.ok) throw new Error((await response.json()).error);
    form.reset();
    note.textContent = "Restored.";
    await showSettings();
    await refreshLive();
  } catch (error) {
    note.textContent = "Not restored: " + error.message;
  }
  form.querySelector("button").disabled = false;
};
$("package").onsubmit = (e) => { e.preventDefault(); save("/api/package", Object.fromEntries(new FormData(e.target))); };
$("limit").onsubmit = (e) => { e.preventDefault(); save("/api/limit", Object.fromEntries(new FormData(e.target))); };
$("billing").onsubmit = (e) => { e.preventDefault(); save("/api/billing", { day: $("billing-day").value }); };
window.onhashchange = render;
window.onresize = () => { for (const [box, args] of charts) if (box.clientWidth) chart(box, ...args); };

// The saver acts a moment after a change; refresh its line without touching the forms.
setInterval(async () => {
  if (view() !== "limits" || document.hidden) return;
  try { saverState((await api("/api/config")).saver); } catch (error) { /* shown on the next load */ }
}, 3000);

// The quality page's status line follows the checks.
setInterval(async () => {
  if (view() !== "quality" || document.hidden) return;
  try { qualityNow(await api("/api/quality?" + query(range()))); } catch (error) { /* shown on the next load */ }
}, 5000);

// The tiles update every 3 seconds; charts and lists once a minute, so hovering is not interrupted.
setInterval(async () => {
  if (view() !== "overview" || document.hidden) return;
  try {
    liveApps = (await refreshLive()).apps || [];
    if (offline) fail("");  // leave messages about the chosen range alone
  } catch (error) {
    explain(error);
    offline = true;
  }
}, 3000);
setInterval(() => { if (view() === "overview" && !document.hidden) render(); }, 60000);

api("/api/config").then((c) => { state.billingDay = c.billing_day; }).finally(render);
