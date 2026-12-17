import AIRPORTS from "./airports.js";

const MARKER = "<!-- fare-watch -->";
const CURRENCIES = ["INR", "USD", "EUR", "GBP", "ILS", "AED", "AUD", "BRL", "CAD", "CHF", "HKD",
  "JPY", "MYR", "NZD", "QAR", "SAR", "SGD", "THB", "ZAR"];
const ZONE_CURRENCY = { "Asia/Kolkata": "INR", "Asia/Calcutta": "INR", "Asia/Jerusalem": "ILS", "Asia/Dubai": "AED",
  "Asia/Singapore": "SGD", "Europe/London": "GBP", "Asia/Tokyo": "JPY", "Australia/Sydney": "AUD" };
const FREE_SEARCHES = 250;          // SerpApi free plan, per month
const SEARCHES_PER_ALERT = 35;      // one a day, plus seller checks when a new low appears
const WAIT_MS = 6 * 60 * 1000;      // a first check normally finishes well within this

const TOKEN_KEY = "fare-watch-token";
const $ = (id) => document.getElementById(id);
const repo = findRepo();
const owner = repo?.split("/")[0];
let token = readToken(), afterConnect = null;
let fresh = new Map();               // issues this page just changed, newer than GitHub's list may be
let rechecking = new Map();          // trip number -> when its alerts were restarted here
let pollTimer = null, pollUntil = 0, lastRefresh = 0, drawn = "", opened = new Set(), views = {};

/* ---------- Where this page lives ---------- */

function findRepo() {
  const host = location.hostname.match(/^([a-z0-9-]+)\.github\.io$/i);
  if (host) return `${host[1]}/${location.pathname.split("/")[1] || location.hostname}`;
  const asked = new URLSearchParams(location.search).get("repo") || "";
  return /^[\w-]+\/[\w.-]+$/.test(asked) ? asked : null;   // local preview against a real repository
}

function readToken() {
  try { return localStorage.getItem(TOKEN_KEY); } catch { return null; }
}
function keepToken(value) {
  token = value;
  try { value ? localStorage.setItem(TOKEN_KEY, value) : localStorage.removeItem(TOKEN_KEY); } catch { /* kept for this visit only */ }
  $("connection").hidden = !value;
}

class NeedsToken extends Error {}

async function api(path, { accept = "application/vnd.github+json", method = "GET", body } = {}) {
  const headers = { Accept: accept };
  if (token) headers.Authorization = `Bearer ${token}`;
  const res = await fetch(`https://api.github.com/repos/${repo}${path}`,
    { method, headers, cache: "no-store", body: body && JSON.stringify(body) });
  if (res.ok) return res.json();
  if (token && res.status === 401) {
    keepToken(null);
    throw new NeedsToken("Your GitHub token has expired or was removed. Create a new one to keep searching from this page.");
  }
  if (method !== "GET" && (res.status === 403 || res.status === 404)) {
    keepToken(null);
    throw new NeedsToken(`GitHub did not accept this token for ${repo.split("/")[1]}. Create a new one and check that this repository is selected.`);
  }
  throw new Error(method === "GET" ? `Your trips could not be loaded from GitHub (error ${res.status}).` : `GitHub could not save that (error ${res.status}). Try again in a minute.`);
}

async function loadTrips() {
  if (!repo) return (await fetch("sample.json")).json();
  const [issues, saved] = await Promise.allSettled([
    api(`/issues?state=all&per_page=100&creator=${encodeURIComponent(owner)}`),
    api("/contents/data/watches.json?ref=main", { accept: "application/vnd.github.raw+json" })]);
  const watches = saved.status === "fulfilled" ? saved.value.watches : await loadSavedCopy(saved.reason);
  if (issues.status === "fulfilled") {
    const found = new Map(issues.value.filter((i) => !i.pull_request && (i.body || "").includes(MARKER)).map((i) => [i.number, i]));
    for (const [number, issue] of fresh) {
      if (!found.has(number) || found.get(number).updated_at < issue.updated_at) found.set(number, issue);
    }
    return { issues: [...found.values()], watches };
  }
  // GitHub allows about 60 of these requests an hour per network, so fall back to what the last check saved.
  return { limited: true, watches, issues: Object.values(watches).map((w) => ({ number: w.issue, state: w.open === false ? "closed" : "open",
    html_url: `https://github.com/${repo}/issues/${w.issue}`, title: `Trip ${w.issue}`, created_at: w.latest?.checked })) };
}

/* A copy without the hourly limit. It can be up to five minutes old. */
async function loadSavedCopy(reason) {
  const res = await fetch(`https://raw.githubusercontent.com/${repo}/main/data/watches.json`, { cache: "no-cache" });
  if (!res.ok) throw reason;
  return (await res.json()).watches;
}

/* ---------- Small helpers ---------- */

function el(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(props)) {
    if (key in node) node[key] = value; else node.setAttribute(key, value);
  }
  node.append(...children.flat().filter((c) => c !== null && c !== undefined && c !== false));
  return node;
}
function svg(tag, attrs = {}, text) {
  const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const [key, value] of Object.entries(attrs)) node.setAttribute(key, value);
  if (text !== undefined) node.textContent = text;
  return node;
}
const localISO = (d) => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
const asDay = (iso) => new Date(`${iso}T00:00:00`);
const niceDay = (iso, opts = { day: "numeric", month: "short" }) => asDay(iso).toLocaleDateString("en-GB", opts);
const longDay = (iso) => niceDay(iso, { weekday: "short", day: "numeric", month: "short", year: "numeric" });
const niceLength = (min) => `${Math.floor(min / 60)}h ${String(min % 60).padStart(2, "0")}m`;
function money(amount, currency) {
  const digits = Number.isInteger(amount) ? 0 : 2;
  return new Intl.NumberFormat(currency === "INR" ? "en-IN" : "en", { style: "currency", currency,
    minimumFractionDigits: digits, maximumFractionDigits: digits }).format(amount);
}
const cityOf = (code) => AIRPORTS.find((a) => a[0] === code)?.[1] || code;
const stopsText = (f) => f.stops === 0 ? "Nonstop" : `${f.stops} stop${f.stops > 1 ? "s" : ""}`;
function showNotice(text) { $("notice").textContent = text; $("notice").hidden = !text; }

/* ---------- Search form ---------- */

const airportName = ([code, city]) => `${city} (${code})`;
const plain = (text) => text.normalize("NFD").replace(/[̀-ͯ]/g, "").toLowerCase().trim();

/* Airports matching what was typed, best match first. Each result says which other name matched, if any. */
function findAirports(text) {
  const typed = plain(text);
  const score = ([code, city, , also]) => {
    const name = plain(city), others = also ? also.split(", ") : [];
    if (name === typed || code.toLowerCase() === typed) return [0];
    if (name.startsWith(typed)) return [1];
    const other = others.find((o) => ` ${plain(o)}`.includes(` ${typed}`));
    if (other) return [2, other];
    if (name.includes(` ${typed}`)) return [3];
    return typed.length > 1 && code.toLowerCase().startsWith(typed) ? [4] : null;
  };
  return AIRPORTS.map((airport) => ({ airport, match: score(airport) })).filter((r) => r.match)
    .sort((a, b) => a.match[0] - b.match[0] || a.airport[1].localeCompare(b.airport[1]))
    .map(({ airport, match }) => ({ airport, also: match[1] }));
}

function readAirport(input) {
  const text = input.value.trim();
  if (!text) return { error: "Choose both airports." };
  const inBrackets = text.match(/\(([A-Za-z]{3})\)\s*$/);
  if (inBrackets) return { code: inBrackets[1].toUpperCase() };
  const exact = AIRPORTS.find((a) => a[0] === text.toUpperCase())
    || AIRPORTS.find((a) => [a[1], ...(a[3] || "").split(", ")].some((name) => plain(name) === plain(text)));
  if (exact) return { code: exact[0] };
  const matches = findAirports(text);
  if (matches.length === 1) return { code: matches[0].airport[0] };
  if (matches.length > 1) {
    const list = matches.slice(0, 5).map((m) => airportName(m.airport)).join(", ");
    return { error: `“${text}” matches more than one airport. Pick one: ${list}.` };
  }
  if (/^[A-Za-z]{3}$/.test(text)) return { code: text.toUpperCase() };
  return { error: `“${text}” is not in the airport list. Pick a city from the suggestions, or enter a three-letter airport code.` };
}

/* City suggestions: every Indian city when the box is opened, matches from all countries while typing. */
function setUpSuggestions(input) {
  const list = $(`${input.id}-list`);
  let options = [], active = -1;

  const highlight = (index) => {
    options[active]?.node.setAttribute("aria-selected", "false");
    active = index;
    const node = options[active]?.node;
    if (!node) return input.removeAttribute("aria-activedescendant");
    node.setAttribute("aria-selected", "true");
    input.setAttribute("aria-activedescendant", node.id);
    node.scrollIntoView({ block: "nearest" });
  };
  const close = () => { list.hidden = true; input.setAttribute("aria-expanded", "false"); highlight(-1); };
  const pick = (airport) => { input.value = airportName(airport); close(); };

  const group = (title, found) => {
    const heading = `${input.id}-group-${title.length}`;
    return el("div", { role: "group", "aria-labelledby": heading }, el("div", { className: "options-title", id: heading }, title),
      found.map(({ airport, also }) => {
        const [code, city, country] = airport, note = [also, country !== "India" && country].filter(Boolean).join(", ");
        const node = el("div", { className: "option", role: "option", id: `${input.id}-${code}`, "aria-selected": "false" },
          el("span", {}, city, note && el("small", {}, note)), el("span", { className: "code" }, code));
        node.addEventListener("click", () => pick(airport));
        options.push({ node, airport });
        return node;
      }));
  };
  const open = (text) => {
    const found = text ? findAirports(text) : AIRPORTS.filter((a) => a[2] === "India").map((airport) => ({ airport }));
    const india = found.filter((f) => f.airport[2] === "India"), abroad = found.filter((f) => f.airport[2] !== "India").slice(0, 30);
    options = [];
    list.replaceChildren(...[
      india.length && group("Indian cities", india), abroad.length && group("Other countries", abroad),
      !found.length && el("div", { className: "options-note" }, "No matching city. Check the spelling, or enter a three-letter airport code."),
    ].filter(Boolean));
    list.hidden = false;
    list.scrollTop = 0;
    input.setAttribute("aria-expanded", "true");
    active = -1;
    highlight(text && found.length ? 0 : -1);
  };

  input.addEventListener("focus", () => { input.select(); open(readAirport(input).code ? "" : input.value.trim()); });
  input.addEventListener("click", () => { if (list.hidden) open(""); });
  input.addEventListener("input", () => open(input.value.trim()));
  input.addEventListener("blur", () => {
    close();
    const known = AIRPORTS.find((a) => a[0] === readAirport(input).code);
    if (known) input.value = airportName(known);
  });
  input.addEventListener("keydown", (e) => {
    const step = { ArrowDown: 1, ArrowUp: -1 }[e.key];
    if (step) {
      e.preventDefault();
      if (list.hidden) open("");
      if (options.length) highlight(active < 0 && step < 0 ? options.length - 1 : (active + step + options.length) % options.length);
    } else if (e.key === "Enter" && !list.hidden && options[active]) {
      e.preventDefault();
      pick(options[active].airport);
    } else if (e.key === "Escape" && !list.hidden) {
      e.preventDefault();
      close();
    } else if (e.key === "Tab" && !list.hidden && options[active]) {
      pick(options[active].airport);
    }
  });
  list.addEventListener("mousedown", (e) => e.preventDefault());   // keep the cursor in the box while picking or scrolling
}

function setUpForm() {
  setUpSuggestions($("from"));
  setUpSuggestions($("to"));
  $("adults").append(...Array.from({ length: 9 }, (_, i) => el("option", { value: String(i + 1) }, String(i + 1))));
  $("currency").append(...CURRENCIES.map((c) => el("option", { value: c }, c)));
  const zone = Intl.DateTimeFormat().resolvedOptions().timeZone;
  $("currency").value = ZONE_CURRENCY[zone] || (zone.startsWith("Europe/") ? "EUR" : "USD");
  try {
    const last = JSON.parse(localStorage.getItem("fare-watch-form") || "{}");
    for (const id of ["from", "adults", "cabin", "stops", "currency"]) if (last[id]) $(id).value = last[id];
  } catch { /* storage is off or holds something else: start with an empty form */ }

  const today = localISO(new Date());
  $("depart").min = $("return").min = today;
  $("depart").addEventListener("change", () => { $("return").min = $("depart").value || today; });
  $("swap").addEventListener("click", () => { [$("from").value, $("to").value] = [$("to").value, $("from").value]; });
  $("trip-form").addEventListener("submit", submitTrip);
}

function submitTrip(event) {
  event.preventDefault();
  const fail = (text, id) => { $("form-error").textContent = text; $("form-error").hidden = false; $(id).focus(); };
  const from = readAirport($("from")), to = readAirport($("to"));
  if (from.error) return fail(from.error, "from");
  if (to.error) return fail(to.error, "to");
  if (from.code === to.code) return fail("Choose two different airports.", "to");
  const depart = $("depart").value, back = $("return").value;
  if (!depart) return fail("Choose a departure date.", "depart");
  if (depart < localISO(new Date())) return fail("The departure date has passed.", "depart");
  if (back && back < depart) return fail("The return date is before the departure date.", "return");
  $("form-error").hidden = true;
  for (const [id, { code }] of [["from", from], ["to", to]]) {
    const known = AIRPORTS.find((a) => a[0] === code);
    $(id).value = known ? airportName(known) : code;
  }

  const form = Object.fromEntries(["from", "adults", "cabin", "stops", "currency"].map((id) => [id, $(id).value]));
  try { localStorage.setItem("fare-watch-form", JSON.stringify(form)); } catch { /* not essential */ }
  if (!repo) return showNotice("This is a preview with sample data, so it cannot send a search. It works once the page is hosted on GitHub.");

  const title = `✈ ${from.code} → ${to.code}, ${niceDay(depart)}${back ? ` to ${niceDay(back)}` : ""} ${depart.slice(0, 4)}`;
  const body = [`From: ${from.code}`, `To: ${to.code}`, `Depart: ${depart}`, `Return: ${back || "one way"}`,
    `Adults: ${form.adults}`, `Cabin: ${form.cabin}`, `Stops: ${form.stops}`, `Currency: ${form.currency}`,
    `Daily alerts: ${$("daily").checked ? "yes" : "no"}`, "",
    "Started from the Fare Watch page. Close this issue at any time to stop the alerts.", MARKER].join("\n");
  connected(() => startTrip(title, body));
}

/* ---------- Connecting to GitHub, and changing trips ---------- */

/* Runs the action now, or as soon as the page is connected. */
async function connected(action) {
  if (!token) { afterConnect = action; return showConnect(); }
  try {
    await action();
  } catch (err) {
    if (err instanceof NeedsToken) { afterConnect = action; return showConnect(err.message); }
    showNotice(err instanceof TypeError ? "GitHub could not be reached. Check your connection and try again." : err.message);
  }
}

function showConnect(problem = "") {
  $("token-error").textContent = problem;
  $("token-error").hidden = !problem;
  $("connect").hidden = false;
  $("connect").scrollIntoView({ block: "center" });
  $("connect-title").focus({ preventScroll: true });
}

function setUpConnect() {
  const details = { name: "Fare Watch page", description: "Lets the Fare Watch page start and stop trips.", target_name: owner, expires_in: 366, issues: "write" };
  $("token-link").href = `https://github.com/settings/personal-access-tokens/new?${new URLSearchParams(details)}`;
  $("repo-name").textContent = repo.split("/")[1];
  $("connection").hidden = !token;
  $("copy-token").addEventListener("click", async () => {
    try {
      await navigator.clipboard.writeText(token);
      showNotice("Token copied. In the other browser, open Fare Watch, press Compare prices and paste it in the yellow box. Treat it like a password.");
    } catch {
      showNotice("This browser did not allow copying. Create a second token for the other browser instead.");
    }
    $("notice").scrollIntoView({ block: "center" });
  });
  $("disconnect").addEventListener("click", () => { keepToken(null); showNotice("This browser is disconnected. Your daily alerts keep running."); });
  $("token-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const value = $("token").value.trim(), button = event.submitter || $("token-form").querySelector("button");
    const fail = (text) => { $("token-error").textContent = text; $("token-error").hidden = false; };
    if (!value) return fail("The box is empty. Follow steps 1 to 3 above, then paste the token here.");
    if (/^[0-9a-f]{64}$/i.test(value)) return fail("That looks like your SerpApi key. This box needs the token from GitHub, which starts with github_pat_.");
    if (!/^github_pat_\w{20,}$/.test(value)) return fail("That is not the right kind of token. It should start with github_pat_.");
    button.disabled = true;
    try {
      const res = await fetch("https://api.github.com/user", { headers: { Authorization: `Bearer ${value}` }, cache: "no-store" });
      if (!res.ok) return fail("GitHub does not recognise this token. Copy it again, in full.");
      const { login } = await res.json();
      if (login.toLowerCase() !== owner.toLowerCase()) return fail(`This token belongs to ${login}. Only ${owner} can start trips here.`);
    } catch {
      return fail("GitHub could not be reached. Check your connection and try again.");
    } finally {
      button.disabled = false;
    }
    keepToken(value);
    $("token").value = "";
    $("token-error").hidden = $("connect").hidden = true;
    const action = afterConnect;
    afterConnect = null;
    if (action) connected(action); else refresh();
  });
}

async function startTrip(title, body) {
  const button = $("trip-form").querySelector(".primary");
  button.disabled = true;
  try {
    const issue = await api("/issues", { method: "POST", body: { title, body } });
    fresh.set(issue.number, issue);
    opened.add(`f${issue.number}`);      // show the fares without another click
    showNotice("");
    $("live").textContent = "Looking up fares.";
    await refresh();
    document.querySelector(`[data-trip="${issue.number}"]`)?.scrollIntoView({ block: "start", behavior: "smooth" });
    startPolling();
  } finally {
    button.disabled = false;
  }
}

async function switchAlerts(issue, on) {
  const changed = await api(`/issues/${issue.number}`, { method: "PATCH", body: { state: on ? "open" : "closed" } });
  fresh.set(issue.number, changed);
  if (on) rechecking.set(issue.number, changed.updated_at);
  $("live").textContent = on ? "Alerts are on." : "Alerts are stopped.";
  await refresh();
  if (on) startPolling();
}

/* ---------- Price history chart ---------- */

function niceTicks(low, high) {
  const raw = (high - low || high * 0.1 || 1) / 3, power = 10 ** Math.floor(Math.log10(raw));
  const step = [1, 2, 5, 10].map((m) => m * power).find((s) => s >= raw);
  const ticks = [];
  for (let t = Math.floor(low / step) * step; t < high + step; t += step) ticks.push(t);
  return ticks;
}

function historyChart(history, currency, width) {
  const height = 190, left = 64, right = 20, top = 22, bottom = 26;
  const times = history.map((h) => asDay(h.date).getTime()), prices = history.map((h) => h.price);
  const ticks = niceTicks(Math.min(...prices), Math.max(...prices));
  const [t0, t1] = [times[0], times.at(-1)], [p0, p1] = [ticks[0], ticks.at(-1)];
  const x = (t) => left + ((t - t0) / (t1 - t0)) * (width - left - right);
  const y = (p) => top + (1 - (p - p0) / (p1 - p0)) * (height - top - bottom);
  const last = history.at(-1);

  const root = svg("svg", { viewBox: `0 0 ${width} ${height}`, role: "img", tabindex: "0",
    "aria-label": `Lowest price per day from ${niceDay(history[0].date)} to ${niceDay(last.date)}. Now ${money(last.price, currency)}. Use the arrow keys to read each day.` });
  for (const t of ticks) {
    root.append(svg("line", { class: "rule", x1: left, x2: width - right, y1: y(t), y2: y(t) }),
      svg("text", { x: left - 8, y: y(t) + 4, "text-anchor": "end" }, t.toLocaleString(currency === "INR" ? "en-IN" : "en")));
  }
  root.append(svg("text", { x: left, y: height - 6 }, niceDay(history[0].date)),
    svg("text", { x: width - right, y: height - 6, "text-anchor": "end" }, niceDay(last.date)),
    svg("path", { class: "line", d: history.map((h, i) => `${i ? "L" : "M"}${x(times[i]).toFixed(1)} ${y(h.price).toFixed(1)}`).join("") }),
    // The label sits on the side of the last point that the line does not come from.
    svg("text", { class: "end", x: width - right, y: y(last.price) + (prices.at(-2) > last.price ? 20 : -10), "text-anchor": "end" }, money(last.price, currency)));
  const cross = svg("line", { class: "cross", y1: top, y2: height - bottom, visibility: "hidden" });
  const dot = svg("circle", { class: "dot", r: 5, cx: x(t1), cy: y(last.price) });
  root.append(cross, dot);

  const tip = el("div", { className: "tip", hidden: true });
  const box = el("div", { className: "chart" }, root, tip);
  let at = history.length - 1;
  const show = (i) => {
    at = Math.max(0, Math.min(history.length - 1, i));
    const px = x(times[at]);
    cross.setAttribute("x1", px); cross.setAttribute("x2", px); cross.setAttribute("visibility", "visible");
    dot.setAttribute("cx", px); dot.setAttribute("cy", y(history[at].price));
    tip.replaceChildren(el("b", {}, money(history[at].price, currency)), `${niceDay(history[at].date)} · ${history[at].airline}`);
    tip.hidden = false;
    const scale = root.clientWidth / width, half = tip.offsetWidth / 2;
    tip.style.left = `${Math.max(half, Math.min(root.clientWidth - half, px * scale))}px`;
  };
  const hide = () => {
    tip.hidden = true; cross.setAttribute("visibility", "hidden"); at = history.length - 1;
    dot.setAttribute("cx", x(t1)); dot.setAttribute("cy", y(last.price));
  };
  root.addEventListener("pointermove", (e) => {
    const area = root.getBoundingClientRect(), px = (e.clientX - area.left) * (width / area.width);
    show(times.reduce((best, t, i) => Math.abs(x(t) - px) < Math.abs(x(times[best]) - px) ? i : best, 0));
  });
  root.addEventListener("pointerleave", hide);
  root.addEventListener("blur", hide);
  root.addEventListener("focus", () => { if (root.matches(":focus-visible")) show(at); });
  root.addEventListener("keydown", (e) => {
    const move = { ArrowLeft: -1, ArrowRight: 1 }[e.key];
    if (move) { e.preventDefault(); show(at + move); }
  });
  return box;
}

/* ---------- Trip cards ---------- */

function clock(text, base) {
  const [day, time] = text.split(" ");
  const later = base ? Math.round((asDay(day) - asDay(base.split(" ")[0])) / 864e5) : 0;
  return `${time || text}${later > 0 ? ` +${later}d` : later < 0 ? ` ${later}d` : ""}`;
}

function flightsTable(watch, view, redraw) {
  const { flights } = watch.latest, { currency } = watch.trip, cheapest = flights[0].price;
  const order = { price: (a, b) => a.price - b.price, minutes: (a, b) => a.minutes - b.minutes,
    departs: (a, b) => a.departs.localeCompare(b.departs) };
  const shown = flights.filter((f) => !view.nonstop || f.stops === 0).sort(order[view.sort]);
  const sort = el("select", {}, [["price", "Price"], ["minutes", "Duration"], ["departs", "Departure time"]]
    .map(([value, label]) => el("option", { value }, label)));
  sort.value = view.sort;
  sort.addEventListener("change", () => { view.sort = sort.value; redraw("select"); });
  const nonstop = el("input", { type: "checkbox", checked: view.nonstop });
  nonstop.addEventListener("change", () => { view.nonstop = nonstop.checked; redraw("input"); });

  const rows = shown.map((f) => el("tr", { className: f.price === cheapest ? "best" : "" },
    el("td", {}, f.airlines.join(", "), el("small", {}, f.numbers.join(", "))),
    el("td", {}, clock(f.departs), el("small", {}, f.from)),
    el("td", {}, clock(f.arrives, f.departs), el("small", {}, f.to)),
    el("td", {}, niceLength(f.minutes)),
    el("td", {}, stopsText(f), f.via.length ? el("small", {}, f.via.join(", ")) : null),
    el("td", { className: "num" }, el("b", {}, money(f.price, currency)),
      el("small", {}, f.price === cheapest ? "Lowest" : `+${money(f.price - cheapest, currency)}`))));
  return el("div", {},
    el("div", { className: "table-tools" }, el("label", {}, "Sort by", sort),
      el("label", { className: "check" }, nonstop, "Nonstop only")),
    rows.length ? el("div", { className: "scroll" }, el("table", {},
      el("thead", {}, el("tr", {}, ["Airline", "Departs", "Arrives", "Duration", "Stops"].map((h) => el("th", { scope: "col" }, h)),
        el("th", { scope: "col", className: "num" }, "Total price"))),
      el("tbody", {}, rows)))
      : el("p", { className: "empty" }, "None of the cheapest flights are nonstop."));
}

function sellersTable(watch) {
  const { offers, date, return_flight: back } = watch.sellers, { currency } = watch.trip;
  return el("div", {},
    el("p", { className: "hint", style: "padding: 0 20px 12px" }, `Compared on ${niceDay(date)} for the cheapest itinerary that day`,
      back ? `, returning ${clock(back.departs)} with ${back.airlines.join(", ")} (${back.numbers.join(", ")}).` : "."),
    el("div", { className: "scroll" }, el("table", {},
      el("thead", {}, el("tr", {}, el("th", { scope: "col" }, "Seller"), el("th", { scope: "col" }, "Fare"),
        el("th", { scope: "col", className: "num" }, "Total price"))),
      el("tbody", {}, offers.map((o) => el("tr", { className: o.price === offers[0].price ? "best" : "" },
        el("td", {}, o.name, el("small", {}, o.airline ? "Airline" : "Travel site")),
        el("td", {}, o.fare || "–"),
        el("td", { className: "num" }, el("b", {}, money(o.price, currency)))))))));
}

function panel(key, title, content) {
  const box = el("details", { open: opened.has(key) }, el("summary", {}, title), content);
  box.addEventListener("toggle", () => opened[box.open ? "add" : "delete"](key));
  return box;
}

function priceFacts(watch) {
  const { latest, history, trip } = watch, best = latest.flights[0], before = history.at(-2);
  const low = history.reduce((a, b) => (b.price < a.price ? b : a)), gap = before ? latest.price - before.price : 0;
  const offer = watch.sellers?.offers[0];   // only worth a line when it beats the listed price, on the same day
  const seller = offer && watch.sellers.date === latest.checked.slice(0, 10) && offer.price < latest.price ? offer : null;
  return el("div", { className: "facts" },
    el("p", { className: "hint" }, `Lowest price on ${niceDay(latest.checked.slice(0, 10))}`),
    el("p", { className: "price" }, money(latest.price, trip.currency)),
    el("p", {}, `${best.airlines.join(", ")}, ${stopsText(best).toLowerCase()}, ${niceLength(best.minutes)}`),
    seller && el("p", {}, `${seller.name} sells it for `, el("b", {}, money(seller.price, trip.currency))),
    before && el("p", { className: gap < 0 ? "down" : gap > 0 ? "up" : "" },
      gap ? `${gap < 0 ? "▼ Down" : "▲ Up"} ${money(Math.abs(gap), trip.currency)} since ${niceDay(before.date)}` : `No change since ${niceDay(before.date)}`),
    before && el("p", {}, `Lowest so far: ${money(low.price, trip.currency)} on ${niceDay(low.date)}`),
    latest.level && el("p", {}, `Google rates this price as ${latest.level}`,
      latest.usual ? ` (usually ${money(latest.usual[0], trip.currency)} to ${money(latest.usual[1], trip.currency)})` : ""),
    el("p", {}, el("a", { href: latest.link, target: "_blank", rel: "noopener" }, "Open in Google Flights")));
}

const isRechecking = (issue, watch) => rechecking.has(issue.number)
  && ![watch?.latest?.checked, watch?.problem?.at].some((time) => time > rechecking.get(issue.number));
const progress = (text) => el("div", {}, el("p", { className: "waiting" }, text), el("div", { className: "progress" }));

function switchButton(issue, trip, on) {
  const button = el("button", { type: "button" }, on ? "Stop alerts" : trip?.daily ? "Restart alerts" : "Get daily alerts");
  button.addEventListener("click", async () => {
    if (!repo) return showNotice("This is a preview with sample data, so there are no alerts to change.");
    button.disabled = true;
    await connected(() => switchAlerts(issue, !on));
    button.disabled = false;
  });
  return button;
}

function tripCard(issue, watch) {
  const on = issue.state === "open", trip = watch?.trip;
  const card = el("article", { className: "panel trip", "data-trip": issue.number });
  const again = on && isRechecking(issue, watch);
  const details = trip && [trip.return ? `${longDay(trip.depart)} to ${longDay(trip.return)}` : `${longDay(trip.depart)}, one way`,
    `${trip.adults} adult${trip.adults > 1 ? "s" : ""}`, trip.cabin, trip.stops === "any" ? null : trip.stops === "nonstop" ? "nonstop" : `${trip.stops} stops`]
    .filter(Boolean).join(" · ");
  const state = !on ? (trip?.daily ? "Alerts stopped" : "One-time search") : watch?.latest || watch?.problem ? "Daily alerts on" : "Checking prices";
  card.append(el("div", { className: "trip-head" },
    el("div", {}, el("h3", {}, trip ? `${cityOf(trip.from)} (${trip.from}) to ${cityOf(trip.to)} (${trip.to})` : issue.title),
      details && el("p", {}, details)),
    el("div", { className: "actions" }, el("span", { className: `state ${on ? "on" : ""}` }, state),
      switchButton(issue, trip, on))));

  if (again) card.append(progress("Checking the price again."));
  else if (watch?.problem && on) card.append(el("p", { className: "waiting error" }, `The last check did not work. ${watch.problem.text.replace(/\*/g, "")}`));
  if (!watch?.latest) {
    if (!watch?.problem) {
      const late = Date.now() - new Date(issue.updated_at || issue.created_at) > WAIT_MS;
      card.append(el("p", { className: "waiting" }, late
        ? ["This is taking longer than usual. ", el("a", { href: `https://github.com/${repo}/actions`, target: "_blank", rel: "noopener" }, "See what happened on GitHub"), "."]
        : "Looking up fares. This usually takes about a minute."));
      if (!late) card.append(el("div", { className: "progress" }));
    }
    return card;
  }

  const chartSlot = el("div");
  card.append(el("div", { className: "trip-body" }, priceFacts(watch), chartSlot));
  if (watch.history.length > 1) {
    chartSlot.append(el("p", { className: "hint" }, `Lowest price each day (${trip.currency})`));
    const holder = el("div"); chartSlot.append(holder);
    let drawn = 0;
    new ResizeObserver(([entry]) => {
      const width = Math.round(entry.contentRect.width);
      if (width && width !== drawn) { drawn = width; holder.replaceChildren(historyChart(watch.history, trip.currency, width)); }
    }).observe(holder);
  } else {
    chartSlot.append(el("p", { className: "hint" }, on ? "A price chart appears here after tomorrow’s check." : "There is only one price for this trip."));
  }

  const view = views[issue.number] ||= { sort: "price", nonstop: false }, flightsSlot = el("div");
  const redraw = (focus) => { flightsSlot.replaceChildren(flightsTable(watch, view, redraw)); if (focus) flightsSlot.querySelector(focus)?.focus(); };
  redraw();
  card.append(panel(`f${issue.number}`, `Compare ${watch.latest.flights.length} flights`, flightsSlot));
  if (watch.sellers) card.append(panel(`s${issue.number}`, `Compare ${watch.sellers.offers.length} seller${watch.sellers.offers.length > 1 ? "s" : ""}`, sellersTable(watch)));
  return card;
}

/* ---------- Loading and refreshing ---------- */

async function refresh() {
  let data;
  try { data = await loadTrips(); } catch (err) {
    showNotice(err instanceof TypeError ? "Your trips could not be loaded. Check your connection and refresh." : err.message);
    return false;
  }
  lastRefresh = Date.now();
  if (data.limited) showNotice("Showing the last saved prices. New or stopped trips can take a few minutes to update here.");
  const rank = (i) => (i.state === "open" ? (data.watches[i.number]?.latest ? 1 : 0) : 2);
  const trips = data.issues.filter((i) => i.state === "open" || data.watches[i.number]?.latest)
    .sort((a, b) => rank(a) - rank(b) || b.number - a.number);
  const isWaiting = (i) => i.state === "open" && (isRechecking(i, data.watches[i.number]) || !(data.watches[i.number]?.latest || data.watches[i.number]?.problem));
  const waiting = trips.some(isWaiting);
  // Redraw only when something changed, so a table being read does not jump while the page waits for prices.
  const picture = JSON.stringify([trips.map((i) => [i.number, i.state]), data.watches, trips.filter(isWaiting).map((i) => [i.number, Date.now() - new Date(i.updated_at) > WAIT_MS])]);
  if (picture === drawn) return waiting;
  drawn = picture;
  const active = trips.filter((i) => i.state === "open").length;
  $("trips").replaceChildren(...(trips.length ? trips.map((i) => tripCard(i, data.watches[i.number]))
    : [el("p", { className: "panel empty" }, el("b", {}, "No trips yet"), "Enter a route above to see fares and start a daily alert.")]));
  $("quota").textContent = `${active} daily alert${active === 1 ? " uses" : "s use"} roughly ${active * SEARCHES_PER_ALERT} of the ${FREE_SEARCHES} searches a month on SerpApi’s free plan.`;
  $("quota").hidden = !active;
  return waiting;
}

const pollEvery = () => (token ? 5000 : 30000);   // GitHub allows far more requests once the page is connected
function startPolling() {
  pollUntil = Date.now() + WAIT_MS + pollEvery();
  clearTimeout(pollTimer);
  pollTimer = setTimeout(poll, pollEvery());
}
async function poll() {
  const waiting = await refresh();
  if (waiting && Date.now() < pollUntil) pollTimer = setTimeout(poll, pollEvery());
  else if (!waiting) $("live").textContent = "Prices are ready.";
}

setUpForm();
if (repo) {
  $("repo-link").href = `https://github.com/${repo}`;
  $("repo-link").hidden = false;
  setUpConnect();
} else {
  showNotice("Preview with sample data. These are not real fares.");
}
$("refresh").addEventListener("click", async () => {
  $("refresh").disabled = true;
  if (repo) showNotice("");
  await refresh();
  $("refresh").disabled = false;
});
document.addEventListener("visibilitychange", () => {
  if (!document.hidden && repo && Date.now() - lastRefresh > 60000) refresh();
});
if (await refresh()) startPolling();
