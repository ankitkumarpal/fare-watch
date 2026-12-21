import AIRPORTS from "./airports.js";

const CURRENCIES = ["INR", "USD", "EUR", "GBP", "ILS", "AED", "AUD", "BRL", "CAD", "CHF", "HKD",
  "JPY", "MYR", "NZD", "QAR", "SAR", "SGD", "THB", "ZAR"];
const ZONE_CURRENCY = { "Asia/Kolkata": "INR", "Asia/Calcutta": "INR", "Asia/Jerusalem": "ILS", "Asia/Dubai": "AED",
  "Asia/Singapore": "SGD", "Europe/London": "GBP", "Asia/Tokyo": "JPY", "Australia/Sydney": "AUD" };
const FREE_SEARCHES = 250;          // SerpApi free plan, per month
const SEARCHES_PER_ALERT = 45;      // one a day, plus repeats after empty answers and seller checks; a date range needs twice that
const MAX_RANGE_DAYS = 60;
const WAIT_MS = 6 * 60 * 1000;      // a first check normally finishes well within this

const $ = (id) => document.getElementById(id);
let preview = false;                 // opened without the server, showing sample data
let fresh = new Map();               // trips this page just changed, newer than the list may be
let rechecking = new Map();          // trip number -> when its alerts were restarted here
let pollTimer = null, pollUntil = 0, lastRefresh = 0, drawn = "", opened = new Set(), views = {};

/* ---------- Talking to the server ---------- */

async function api(path, method = "GET", body) {
  const res = await fetch(path, { method, cache: "no-store", body: body && JSON.stringify(body),
    headers: body ? { "Content-Type": "application/json" } : {} });
  const answer = await res.json().catch(() => null);
  if (res.ok && answer) return answer;
  throw Object.assign(new Error(answer?.error || "The server is not answering right now. Try again in a minute."),
    { status: res.status, fromServer: Boolean(answer) });
}

async function loadTrips() {
  if (preview) return (await fetch("sample.json")).json();
  const data = await api("/api/trips");
  const found = new Map(data.issues.map((i) => [i.number, i]));
  for (const [number, issue] of fresh) {
    if (!found.has(number) || found.get(number).updated_at < issue.updated_at) found.set(number, issue);
  }
  return { issues: [...found.values()], watches: data.watches };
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
    $("date-range").checked = last.range === true;
  } catch { /* storage is off or holds something else: start with an empty form */ }

  const today = localISO(new Date());
  const limitDates = () => {
    const first = $("depart").value || today, last = asDay(first);
    last.setDate(last.getDate() + MAX_RANGE_DAYS - 1);
    $("return").min = $("until").min = first;
    $("until").max = localISO(last);
  };
  const showDates = () => {
    const range = $("date-range").checked;
    $("depart-label").textContent = range ? "Start date" : "Departs";
    $("return-field").hidden = range;
    $("until-field").hidden = !range;
  };
  $("depart").min = today;
  $("depart").addEventListener("change", limitDates);
  for (const id of ["exact-dates", "date-range"]) $(id).addEventListener("change", showDates);
  limitDates();
  showDates();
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
  const range = $("date-range").checked, depart = $("depart").value;
  const back = range ? "" : $("return").value, until = range ? $("until").value : "";
  if (!depart) return fail(range ? "Choose a start date." : "Choose a departure date.", "depart");
  if (depart < localISO(new Date())) return fail(range ? "The start date has passed." : "The departure date has passed.", "depart");
  if (back && back < depart) return fail("The return date is before the departure date.", "return");
  if (range && !until) return fail("Choose an end date.", "until");
  if (range && until <= depart) return fail("The end date must be after the start date.", "until");
  if (range && Math.round((asDay(until) - asDay(depart)) / 864e5) >= MAX_RANGE_DAYS) return fail(`A date range can cover up to ${MAX_RANGE_DAYS} days.`, "until");
  $("form-error").hidden = true;
  for (const [id, { code }] of [["from", from], ["to", to]]) {
    const known = AIRPORTS.find((a) => a[0] === code);
    $(id).value = known ? airportName(known) : code;
  }

  const form = Object.fromEntries(["from", "adults", "cabin", "stops", "currency"].map((id) => [id, $(id).value]));
  try { localStorage.setItem("fare-watch-form", JSON.stringify({ ...form, range })); } catch { /* not essential */ }
  if (preview) return showNotice("This is a preview with sample data, so it cannot search.");
  attempt(() => startTrip({ from: from.code, to: to.code, depart, until: until || null, return: back || null, adults: form.adults, cabin: form.cabin,
    stops: form.stops, currency: form.currency, daily: $("daily").checked }));
}

/* ---------- Starting and stopping trips ---------- */

async function attempt(action) {
  try {
    await action();
  } catch (err) {
    showNotice(err instanceof TypeError ? "The server could not be reached. Check your connection and try again." : err.message);
    $("notice").scrollIntoView({ block: "center" });
  }
}

async function startTrip(trip) {
  const button = $("trip-form").querySelector(".primary");
  button.disabled = true;
  try {
    const issue = await api("/api/trips", "POST", trip);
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
  const changed = await api("/api/trips", "PATCH", { number: issue.number, open: on });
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
    const { date, airline, fly } = history[at];
    tip.replaceChildren(el("b", {}, money(history[at].price, currency)), `${niceDay(date)} · ${airline}${fly ? `, flying ${niceDay(fly)}` : ""}`);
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

const shortDay = (iso) => niceDay(iso, { weekday: "short", day: "numeric", month: "short" });

/* The lowest price for each day of a date range, like an airline's fare calendar. */
function daysGrid(watch) {
  const { days, fly } = watch.latest, { trip } = watch, lowest = Math.min(...days.map((d) => d.price));
  const link = (date) => `https://www.google.com/travel/flights?${new URLSearchParams({ q: `Flights from ${trip.from} to ${trip.to} on ${date} one way` })}`;
  return el("section", { className: "days" }, el("h4", {}, "Fares by travel day"),
    el("p", { className: "hint" }, "Press a day to open it in Google Flights. Prices for the other days can differ slightly there."),
    el("ol", {}, days.map(({ date, price }) => el("li", { className: price === lowest ? "best" : "" },
      el("a", { href: date === fly ? watch.latest.link : link(date), target: "_blank", rel: "noopener" },
        shortDay(date), el("b", {}, money(price, trip.currency)), price === lowest ? "Cheapest" : null)))));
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
  const sameDays = latest.days?.filter((d) => d.price === latest.price && d.date !== latest.fly);
  return el("div", { className: "facts" },
    el("p", { className: "hint" }, `Lowest price on ${niceDay(latest.checked.slice(0, 10))}`),
    el("p", { className: "price" }, money(latest.price, trip.currency)),
    latest.fly && el("p", {}, "Cheapest day to fly: ", el("b", {}, longDay(latest.fly))),
    sameDays?.length > 0 && el("p", {}, `Same price on ${sameDays.slice(0, 4).map((d) => shortDay(d.date)).join(", ")}${sameDays.length > 4 ? ` and ${sameDays.length - 4} more` : ""}`),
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
    if (preview) return showNotice("This is a preview with sample data, so there are no alerts to change.");
    button.disabled = true;
    await attempt(() => switchAlerts(issue, !on));
    button.disabled = false;
  });
  return button;
}

function tripCard(issue, watch) {
  const on = issue.state === "open", trip = watch?.trip;
  const card = el("article", { className: "panel trip", "data-trip": issue.number });
  const again = on && isRechecking(issue, watch);
  const details = trip && [trip.until ? `Cheapest day from ${longDay(trip.depart)} to ${longDay(trip.until)}, one way` : trip.return ? `${longDay(trip.depart)} to ${longDay(trip.return)}` : `${longDay(trip.depart)}, one way`,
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
        ? "This is taking longer than usual. Press Refresh in a few minutes."
        : "Looking up fares. This usually takes about a minute."));
      if (!late) card.append(el("div", { className: "progress" }));
    }
    return card;
  }

  const chartSlot = el("div");
  card.append(el("div", { className: "trip-body" }, priceFacts(watch), chartSlot));
  if (watch.latest.days) chartSlot.append(daysGrid(watch));
  if (watch.history.length > 1) {
    chartSlot.append(el("p", { className: "hint" }, `How the lowest price has changed (${trip.currency})`));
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
  card.append(panel(`f${issue.number}`, `Compare ${watch.latest.flights.length} flights${watch.latest.fly ? ` on ${shortDay(watch.latest.fly)}` : ""}`, flightsSlot));
  if (watch.sellers) card.append(panel(`s${issue.number}`, `Compare ${watch.sellers.offers.length} seller${watch.sellers.offers.length > 1 ? "s" : ""}`, sellersTable(watch)));
  return card;
}

/* ---------- Loading and refreshing ---------- */

async function refresh() {
  let data;
  try { data = await loadTrips(); } catch (err) {
    if (err.status === 401) { showSignIn(); return false; }
    showNotice(err instanceof TypeError ? "Your trips could not be loaded. Check your connection and refresh." : err.message);
    return false;
  }
  lastRefresh = Date.now();
  const rank = (i) => (i.state === "open" ? (data.watches[i.number]?.latest ? 1 : 0) : 2);
  const trips = data.issues.filter((i) => i.state === "open" || data.watches[i.number]?.latest)
    .sort((a, b) => rank(a) - rank(b) || b.number - a.number);
  const isWaiting = (i) => i.state === "open" && (isRechecking(i, data.watches[i.number]) || !(data.watches[i.number]?.latest || data.watches[i.number]?.problem));
  const waiting = trips.some(isWaiting);
  // Redraw only when something changed, so a table being read does not jump while the page waits for prices.
  const picture = JSON.stringify([trips.map((i) => [i.number, i.state]), data.watches, trips.filter(isWaiting).map((i) => [i.number, Date.now() - new Date(i.updated_at) > WAIT_MS])]);
  if (picture === drawn) return waiting;
  drawn = picture;
  const on = trips.filter((i) => i.state === "open"), active = on.length;
  const searches = on.reduce((sum, i) => sum + SEARCHES_PER_ALERT * (data.watches[i.number]?.trip?.until ? 2 : 1), 0);
  $("trips").replaceChildren(...(trips.length ? trips.map((i) => tripCard(i, data.watches[i.number]))
    : [el("p", { className: "panel empty" }, el("b", {}, "No trips yet"), "Enter a route above to see fares and start a daily alert.")]));
  $("quota").textContent = `Your ${active === 1 ? "daily alert uses" : `${active} daily alerts use`} roughly ${searches} searches a month. Everyone using Fare Watch shares ${FREE_SEARCHES} free searches a month.`;
  $("quota").hidden = !active;
  return waiting;
}

const POLL_MS = 5000;
function startPolling() {
  pollUntil = Date.now() + WAIT_MS + POLL_MS;
  clearTimeout(pollTimer);
  pollTimer = setTimeout(poll, POLL_MS);
}
async function poll() {
  const waiting = await refresh();
  if (waiting && Date.now() < pollUntil) pollTimer = setTimeout(poll, POLL_MS);
  else if (!waiting) $("live").textContent = "Prices are ready.";
}

/* ---------- Signing in ---------- */

let clientId = null;

function showApp(person) {
  $("signin").hidden = true;
  $("trip-form").hidden = $("trips-area").hidden = false;
  $("account").hidden = !person;
  if (person) $("who").textContent = person.name;
}

function showSignIn(problem = "") {
  clearTimeout(pollTimer);
  $("trip-form").hidden = $("trips-area").hidden = $("account").hidden = true;
  $("signin").hidden = false;
  showNotice("");
  $("signin-problem").textContent = problem || (clientId ? "" : "Sign-in is not set up yet. Try again later.");
  $("signin-problem").hidden = !$("signin-problem").textContent;
  if (clientId) drawGoogleButton();
}

let googleLoading = null;
function loadGoogle() {
  if (window.google?.accounts?.id) return Promise.resolve();
  googleLoading ??= new Promise((done, fail) => {
    const script = el("script", { src: "https://accounts.google.com/gsi/client", async: true });
    script.addEventListener("load", done);
    script.addEventListener("error", () => {
      googleLoading = null;
      fail(new Error("Google sign-in could not be loaded. Check your connection and refresh the page."));
    });
    document.head.append(script);
  });
  return googleLoading;
}

let googleReady = false;

async function drawGoogleButton() {
  try {
    await loadGoogle();
  } catch (err) {
    $("signin-problem").textContent = err.message;
    $("signin-problem").hidden = false;
    return;
  }
  if (!googleReady) {
    google.accounts.id.initialize({ client_id: clientId, callback: signIn, ux_mode: "popup", auto_select: false, context: "signin" });
    googleReady = true;
  }
  $("google-button").replaceChildren();   // draw one button, however often the sign-in screen is shown
  const dark = matchMedia("(prefers-color-scheme: dark)").matches;
  google.accounts.id.renderButton($("google-button"), { type: "standard", theme: dark ? "filled_black" : "outline",
    size: "large", text: "signin_with", shape: "rectangular", logo_alignment: "left", width: 260 });
}

async function signIn({ credential }) {
  try {
    const { person } = await api("/api/session", "POST", { credential });
    showApp(person);
    if (await refresh()) startPolling();
  } catch (err) {
    showSignIn(err instanceof TypeError ? "The server could not be reached. Check your connection and try again." : err.message);
  }
}

async function start() {
  let session;
  try {
    session = await api("/api/session");
  } catch (err) {
    if (err.status === 404 && !err.fromServer) {      // opened without the server: show the sample
      preview = true;
      showApp(null);
      showNotice("Preview with sample data. These are not real fares.");
      if (await refresh()) startPolling();
      return;
    }
    showNotice(err instanceof TypeError ? "The server could not be reached. Check your connection and refresh." : err.message);
    return;
  }
  clientId = session.client_id;
  if (!session.person) return showSignIn();
  showApp(session.person);
  if (await refresh()) startPolling();
}

$("sign-out").addEventListener("click", async () => {
  $("sign-out").disabled = true;
  try { await api("/api/session", "DELETE"); } catch { /* the page forgets the person either way */ }
  window.google?.accounts?.id?.disableAutoSelect();
  location.reload();
});

setUpForm();
$("refresh").addEventListener("click", async () => {
  $("refresh").disabled = true;
  if (!preview) showNotice("");
  await refresh();
  $("refresh").disabled = false;
});
document.addEventListener("visibilitychange", () => {
  if (!document.hidden && !preview && !$("trips-area").hidden && Date.now() - lastRefresh > 60000) refresh();
});
start();
