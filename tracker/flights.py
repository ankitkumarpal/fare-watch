"""Daily flight price tracker. Runs inside GitHub Actions, standard library only.

  python tracker/flights.py event   handle the issue event that started the run
  python tracker/flights.py daily   check every open alert that has no price today

One GitHub issue is one trip. Open issue = daily alerts on, closed issue = off.
"""

import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timezone
from pathlib import Path

MARKER = "<!-- fare-watch -->"
DATA_FILE = Path(os.environ.get("DATA_FILE", "data/watches.json"))
SERPAPI = os.environ.get("SERPAPI_URL", "https://serpapi.com/search.json")
GITHUB = os.environ.get("GITHUB_API_URL", "https://api.github.com")
NTFY = os.environ.get("NTFY_URL", "https://ntfy.sh/")

CABINS = {"economy": 1, "premium economy": 2, "business": 3, "first": 4}
STOPS = {"any": 0, "nonstop": 1, "1 or fewer": 2, "2 or fewer": 3}
# Country Google should price from, so that e.g. INR searches see Indian fares.
MARKETS = {"INR": "in", "USD": "us", "GBP": "uk", "ILS": "il", "AED": "ae", "SGD": "sg",
           "AUD": "au", "CAD": "ca", "JPY": "jp", "CHF": "ch", "SAR": "sa", "QAR": "qa",
           "THB": "th", "MYR": "my", "ZAR": "za", "BRL": "br", "NZD": "nz", "HKD": "hk"}

KEEP_FLIGHTS = 15
KEEP_SELLERS = 10
RETRY_SECONDS = 10
MAX_RANGE_DAYS = 60
MAX_CONFIRM = 3


class CheckFailed(Exception):
    """A check that could not finish, with a message that is safe to publish."""


class NothingFound(CheckFailed):
    """The search worked but came back empty, which is often a passing hiccup."""


def today():
    return datetime.now(timezone.utc).date()


def now_iso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# ---------------------------------------------------------------- HTTP

def http_json(url, *, method="GET", body=None, headers=None, timeout=60):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers={
        "User-Agent": "fare-watch", "Accept": "application/json",
        **({"Content-Type": "application/json"} if data else {}), **(headers or {})})
    with urllib.request.urlopen(req, timeout=timeout) as res:
        raw = res.read()
    return json.loads(raw) if raw else None


def github(path, method="GET", body=None):
    return http_json(f"{GITHUB}/repos/{os.environ['GITHUB_REPOSITORY']}{path}", method=method,
                     body=body, headers={"Authorization": f"Bearer {os.environ['GITHUB_TOKEN']}",
                                         "Accept": "application/vnd.github+json"})


def serpapi(params):
    key = os.environ.get("SERPAPI_KEY", "").strip()
    if not key:
        raise CheckFailed("The flight-price key is missing. Add a repository secret named "
                          "SERPAPI_KEY, then comment **check** here.")
    query = urllib.parse.urlencode({"engine": "google_flights", "hl": "en", **params, "api_key": key})
    try:
        result = http_json(f"{SERPAPI}?{query}", timeout=180)
    except urllib.error.HTTPError as err:
        try:
            reason = json.loads(err.read()).get("error", "")
        except (ValueError, AttributeError):
            reason = ""
        reason = reason or f"the price service answered with error {err.code}"
        raise CheckFailed(clean(str(reason).replace(key, "[key]"), 200)) from None
    except (OSError, ValueError):
        raise CheckFailed("The price service could not be reached.") from None
    if not isinstance(result, dict):
        raise CheckFailed("The price service sent an unexpected answer.")
    if "any results" in str(result.get("error")):
        raise NothingFound("Google Flights showed no flights for this search.")
    if result.get("error"):
        raise CheckFailed(clean(str(result["error"]).replace(key, "[key]"), 200))
    return result


# ---------------------------------------------------------------- Reading a request

def parse_request(body):
    """Turn the issue text into a validated trip. Raises CheckFailed with the reason."""
    fields = {}
    for line in (body or "").splitlines():
        match = re.match(r"^\s*([A-Za-z ]{2,20}):\s*(.*?)\s*$", line)
        if match:
            fields.setdefault(match[1].strip().lower(), match[2])

    def airport(name):
        code = fields.get(name, "").upper()
        if not re.fullmatch(r"[A-Z]{3}", code):
            raise CheckFailed(f"“{name.title()}” needs a three-letter airport code, such as DEL.")
        return code

    def day(name):
        try:
            return date.fromisoformat(fields.get(name, ""))
        except ValueError:
            raise CheckFailed(f"“{name.title()}” needs a date written as YYYY-MM-DD.") from None

    def choice(name, options, default):
        value = fields.get(name, default).lower() or default
        if value not in options:
            raise CheckFailed(f"“{name.title()}” must be one of: {', '.join(options)}.")
        return value

    origin, target = airport("from"), airport("to")
    if origin == target:
        raise CheckFailed("The two airports are the same.")
    depart = day("depart")
    back = None
    if fields.get("return", "").lower() not in ("", "-", "none", "one way"):
        back = day("return")
        if back < depart:
            raise CheckFailed("The return date is before the departure date.")
    until = None
    if fields.get("depart until", "").lower() not in ("", "-", "none"):
        until = day("depart until")
        if back:
            raise CheckFailed("A date range works for one-way trips only.")
        if until < depart:
            raise CheckFailed("The end date is before the start date.")
        if (until - depart).days >= MAX_RANGE_DAYS:
            raise CheckFailed(f"A date range can cover up to {MAX_RANGE_DAYS} days.")
        until = until if until > depart else None
    adults = fields.get("adults", "1")
    if not re.fullmatch(r"[1-9]", adults):
        raise CheckFailed("“Adults” must be a number from 1 to 9.")
    currency = fields.get("currency", "USD").upper()
    if not re.fullmatch(r"[A-Z]{3}", currency):
        raise CheckFailed("“Currency” needs a three-letter code, such as INR.")
    # Who started the trip on the page: an opaque code, never a name or email address (this file is public).
    account = fields.get("account", "").lower()
    return {"account": account if re.fullmatch(r"[0-9a-f]{24}", account) else None,
            "from": origin, "to": target, "depart": depart.isoformat(), "until": until.isoformat() if until else None,
            "return": back.isoformat() if back else None, "adults": int(adults),
            "cabin": choice("cabin", CABINS, "economy"), "stops": choice("stops", STOPS, "any"),
            "currency": currency, "daily": choice("daily alerts", ("yes", "no"), "yes") == "yes"}


# ---------------------------------------------------------------- Prices

def trip_params(trip):
    params = {"departure_id": trip["from"], "arrival_id": trip["to"],
              "outbound_date": trip["depart"], "type": 1 if trip["return"] else 2,
              "travel_class": CABINS[trip["cabin"]], "stops": STOPS[trip["stops"]],
              "adults": trip["adults"], "currency": trip["currency"]}
    if trip["return"]:
        params["return_date"] = trip["return"]
    if trip["currency"] in MARKETS:
        params["gl"] = MARKETS[trip["currency"]]
    return params


def is_price(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0


def read_flights(result):
    """Every priced itinerary in a search result, cheapest first."""
    flights = []
    for item in (result.get("best_flights") or []) + (result.get("other_flights") or []):
        legs = item.get("flights") or []
        if not legs or not is_price(item.get("price")):
            continue
        first, last = legs[0]["departure_airport"], legs[-1]["arrival_airport"]
        flights.append({
            "price": item["price"],
            "airlines": list(dict.fromkeys(clean(leg.get("airline", "")) for leg in legs)),
            "numbers": [clean(leg.get("flight_number", "")) for leg in legs],
            "from": clean(first.get("id", "")), "departs": clean(first.get("time", "")),
            "to": clean(last.get("id", "")), "arrives": clean(last.get("time", "")),
            "minutes": item.get("total_duration") or 0, "stops": len(legs) - 1,
            "via": [clean(stop.get("id", "")) for stop in item.get("layovers") or []],
            "_next": item.get("departure_token"), "_book": item.get("booking_token")})
    return sorted(flights, key=lambda f: (f["price"], f["minutes"]))


def public(flight):
    return {key: value for key, value in flight.items() if not key.startswith("_")}


def compare_sellers(trip, cheapest):
    """Who sells the cheapest itinerary, and for how much. Costs 1 search (2 for a return trip)."""
    params, back = trip_params(trip), None
    if trip["return"]:
        if not cheapest["_next"]:
            return None
        returns = read_flights(serpapi({**params, "departure_token": cheapest["_next"]}))
        if not returns:
            return None
        back = returns[0]
    token = (back or cheapest)["_book"]
    if not token:
        return None
    offers = {}
    for option in serpapi({**params, "booking_token": token}).get("booking_options") or []:
        # "together" is one ticket for the whole trip; split tickets are left out.
        offer = option.get("together") or {}
        name, price = clean(offer.get("book_with", "")), offer.get("price")
        if name and is_price(price) and price < offers.get(name, {"price": float("inf")})["price"]:
            offers[name] = {"name": name, "price": price, "airline": bool(offer.get("airline")),
                            "fare": clean(offer.get("option_title", ""))}
    if not offers:
        return None
    return {"date": today().isoformat(), "return_flight": public(back) if back else None,
            "offers": sorted(offers.values(), key=lambda o: o["price"])[:KEEP_SELLERS]}


def google_link(trip, result):
    link = (result.get("search_metadata") or {}).get("google_flights_url", "")
    if re.fullmatch(r"https://www\.google\.com/travel/flights[^\s<>\"'()\[\]]*", link):
        return link
    words = f"Flights from {trip['from']} to {trip['to']} on {trip['depart']}"
    words += f" through {trip['return']}" if trip["return"] else " one way"
    return "https://www.google.com/travel/flights?" + urllib.parse.urlencode({"q": words})


def ask_again_if_empty(searches, read):
    """Run the searches in order until one gives something to read; empty answers are often a passing hiccup."""
    for number, params in enumerate(searches):
        if number:
            print(f"Empty answer, trying again ({number} of {len(searches) - 1})")
            time.sleep(RETRY_SECONDS)
        try:
            result = serpapi(params)
        except NothingFound:
            continue
        found = read(result)
        if found:
            return result, found
    raise NothingFound("Google Flights showed no priced flights for this date, even after three tries. "
                       "It will be checked again at the next daily check.")


def search_flights(trip):
    """Every flight on one date: first a deep search, then the same afresh, then the simpler search."""
    params = {**trip_params(trip), "sort_by": 2}
    return ask_again_if_empty([{**params, "deep_search": "true"}, {**params, "deep_search": "true", "no_cache": "true"},
                               {**params, "no_cache": "true"}], read_flights)


def search_calendar(trip):
    """The lowest price for each date in the range. One search, however long the range is."""
    start, end = max(trip["depart"], today().isoformat()), trip["until"]
    params = {key: value for key, value in trip_params(trip).items() if key != "outbound_date"}
    params.update(engine="google_flights_calendar", date_range_start=start, date_range_end=end)

    def read(result):
        days = {p.get("outbound_date"): p.get("price") for p in result.get("prices") or []}
        return [{"date": day, "price": days[day]} for day in sorted(filter(None, days))
                if start <= day <= end and is_price(days[day])]

    try:
        return ask_again_if_empty([params, {**params, "no_cache": "true"}, {**params, "no_cache": "true"}], read)[1]
    except NothingFound:
        raise NothingFound("Google Flights showed no prices for these dates, even after three tries. "
                           "They will be checked again at the next daily check.") from None


def search_range(trip):
    """The cheapest day in the range and its flights.

    The calendar can be slightly out of date, so the cheapest day is confirmed with a real search. If that
    turns out dearer than another day, the other day is searched as well, up to MAX_CONFIRM days.
    """
    days, confirmed, best = search_calendar(trip), {}, None
    for _ in range(MAX_CONFIRM):
        left = [d for d in days if d["date"] not in confirmed]
        if not left:
            break
        candidate = min(left, key=lambda d: d["price"])
        if best and best[2][0]["price"] <= candidate["price"]:
            break
        one_day = {**trip, "depart": candidate["date"]}
        try:
            result, flights = search_flights(one_day)
        except NothingFound:
            confirmed[candidate["date"]] = None
            continue
        confirmed[candidate["date"]] = flights[0]["price"]
        if not best or flights[0]["price"] < best[2][0]["price"]:
            best = one_day, result, flights
    if not best:
        raise NothingFound("Google Flights listed prices for these dates but no flights to go with them. "
                           "They will be checked again at the next daily check.")
    days = [{**d, "price": confirmed.get(d["date"], d["price"])} for d in days]
    return (*best, [d for d in days if d["price"]])


def check_price(watch):
    """Search, record today's lowest fare and compare sellers when it is a new low."""
    trip, days = watch["trip"], None
    if trip["until"]:
        trip, result, flights, days = search_range(trip)   # from here on, the trip is the cheapest day
    else:
        result, flights = search_flights(trip)
    cheapest, day = flights[0], today().isoformat()
    before = [h for h in watch["history"] if h["date"] != day]
    same_day = [h for h in watch["history"] if h["date"] == day]
    earlier_low = min((h["price"] for h in watch["history"]), default=None)

    entry = {"date": day, "price": cheapest["price"], "airline": ", ".join(cheapest["airlines"])}
    if days:
        entry["fly"] = trip["depart"]
    if same_day and same_day[0]["price"] < entry["price"]:
        entry = same_day[0]
    watch["history"] = before + [entry]

    insights = result.get("price_insights") or {}
    usual = insights.get("typical_price_range") or []
    watch["latest"] = {
        "checked": now_iso(), "price": cheapest["price"],
        "flights": [public(f) for f in flights[:KEEP_FLIGHTS]],
        "level": insights.get("price_level") if insights.get("price_level") in ("low", "typical", "high") else None,
        "usual": usual if len(usual) == 2 and all(map(is_price, usual)) else None,
        "link": google_link(trip, result)}
    if days:
        watch["latest"].update(fly=trip["depart"], days=days)
    if earlier_low is None or cheapest["price"] < earlier_low or not watch.get("sellers"):
        try:
            watch["sellers"] = compare_sellers(trip, cheapest) or watch.get("sellers")
        except (CheckFailed, KeyError, TypeError) as err:
            reason = err if isinstance(err, CheckFailed) else type(err).__name__
            print(f"Seller comparison skipped: {reason}")
    watch["problem"] = None
    return before[-1] if before else None


# ---------------------------------------------------------------- Messages

def clean(text, limit=80):
    """Text from outside, made safe to put in a Markdown table or a notification."""
    return re.sub(r"\s+", " ", re.sub(r"[|<>\[\]`*_#@\\]", " ", str(text))).strip()[:limit]


def money(amount, currency):
    return f"{currency} {amount:,.0f}" if float(amount).is_integer() else f"{currency} {amount:,.2f}"


def nice_day(text, year=True):
    day = date.fromisoformat(text)
    return f"{day.day} {day:%b %Y}" if year else f"{day.day} {day:%b}"


def week_day(text):
    return f"{date.fromisoformat(text):%a} {nice_day(text, year=False)}"


def nice_stops(flight):
    if not flight["stops"]:
        return "Nonstop"
    via = f" ({', '.join(filter(None, flight['via']))})" if any(flight["via"]) else ""
    return f"{flight['stops']} stop{'s' if flight['stops'] > 1 else ''}{via}"


def in_sentence(text):
    return text[:1].lower() + text[1:]  # keeps airport codes such as BOM in capitals


def nice_length(minutes):
    return f"{minutes // 60}h {minutes % 60:02d}m"


def change_line(watch, previous):
    price, currency = watch["latest"]["price"], watch["trip"]["currency"]
    if not previous:
        return "This is the first check, so there is no earlier price to compare with."
    gap = price - previous["price"]
    when = nice_day(previous["date"], year=False)
    if not gap:
        return f"No change since {when}."
    return f"{'Up' if gap > 0 else 'Down'} {money(abs(gap), currency)} since {when}."


def page_url():
    return os.environ.get("PAGE_URL") or "https://fare-watch-one.vercel.app/"


def price_message(watch, previous):
    trip, latest = watch["trip"], watch["latest"]
    currency, best = trip["currency"], latest["flights"][0]
    low = min(watch["history"], key=lambda h: h["price"])
    fly = f"fly on {week_day(latest['fly'])} · " if latest.get("fly") else ""
    lines = [f"**Lowest price today: {money(latest['price'], currency)}** · {fly}{', '.join(best['airlines'])}, "
             f"{in_sentence(nice_stops(best))}, {nice_length(best['minutes'])}", "", change_line(watch, previous)]
    sellers = watch.get("sellers")
    sellers = sellers if sellers and sellers["date"] == today().isoformat() else None
    if sellers and sellers["offers"][0]["price"] < latest["price"]:
        lines.append(f"{sellers['offers'][0]['name']} sells it for {money(sellers['offers'][0]['price'], currency)}.")
    if previous:
        lines.append(f"Lowest seen so far: {money(low['price'], currency)} on {nice_day(low['date'], year=False)}.")
    if latest["level"]:
        usual = latest["usual"]
        spread = f" (usually {money(usual[0], currency)} to {money(usual[1], currency)})" if usual else ""
        lines.append(f"Google rates this price as {latest['level']}{spread}.")
    if latest.get("days"):
        lines += ["", f"Cheapest days from {nice_day(trip['depart'])} to {nice_day(trip['until'])}:", "",
                  "| Day | Lowest price |", "|---|---|"]
        lines += [f"| {week_day(d['date'])} | {money(d['price'], currency)} |"
                  for d in sorted(latest["days"], key=lambda d: (d["price"], d["date"] != latest["fly"], d["date"]))[:7]]
        lines += ["", f"Flights on {week_day(latest['fly'])}:"]
    lines += ["", "| Price | Airline | Departs | Arrives | Duration | Stops |", "|---|---|---|---|---|---|"]
    for f in latest["flights"][:6]:
        lines.append(f"| {money(f['price'], currency)} | {', '.join(f['airlines'])} {', '.join(f['numbers'])} "
                     f"| {f['departs']} | {f['arrives']} | {nice_length(f['minutes'])} | {nice_stops(f)} |")
    if sellers:
        lines += ["", "Where to buy the cheapest one:", "", "| Seller | Price | Fare |", "|---|---|---|"]
        lines += [f"| {o['name']} | {money(o['price'], currency)} | {o['fare'] or '–'} |" for o in sellers["offers"][:6]]
    people = f"{trip['adults']} adults" if trip["adults"] > 1 else "1 adult"
    lines += ["", f"Prices are the total for {people}, {'return trip' if trip['return'] else 'one way'}.", "",
              f"[Open in Google Flights]({latest['link']}) · [Price history]({page_url()})"]
    return "\n".join(lines)


STOP_HINT = "\n\nTo stop these alerts, reply **stop** or close this issue."


def push_phone(watch, title, message):
    """Phone alerts go to the repository owner's topic, so only for trips without an account (those are the owner's)."""
    topic = os.environ.get("NTFY_TOPIC", "").strip()
    if not topic or (watch.get("trip") or {}).get("account"):
        return
    issue = f"https://github.com/{os.environ['GITHUB_REPOSITORY']}/issues/{watch['issue']}"
    body = {"topic": topic, "title": title, "message": message, "tags": ["airplane"], "click": page_url(),
            "actions": [{"action": "view", "label": "Stop alerts", "url": issue}]}
    try:
        http_json(NTFY, method="POST", body=body, timeout=20)
    except (OSError, ValueError) as err:
        print(f"Phone notification failed: {type(err).__name__}")


# ---------------------------------------------------------------- Flow

def load():
    if DATA_FILE.exists():
        return json.loads(DATA_FILE.read_text(encoding="utf-8"))
    return {"watches": {}}


def save(data):
    data["updated"] = now_iso()
    DATA_FILE.parent.mkdir(parents=True, exist_ok=True)
    DATA_FILE.write_text(json.dumps(data, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")


def allowed(login):
    extra = os.environ.get("FLIGHT_USERS", "").split(",")
    people = {os.environ["GITHUB_REPOSITORY_OWNER"], *(name.strip() for name in extra)}
    return bool(login) and login.lower() in {name.lower() for name in people if name}


def is_request(issue):
    return (MARKER in (issue.get("body") or "") and "pull_request" not in issue
            and allowed((issue.get("user") or {}).get("login")))


def say(number, text):
    github(f"/issues/{number}/comments", "POST", {"body": text})


def close(data, number):
    github(f"/issues/{number}", "PATCH", {"state": "closed", "state_reason": "completed"})
    mark_closed(data, number)


def mark_closed(data, number):
    """The page reads this when GitHub will not tell it which trips are open."""
    if str(number) in data["watches"]:
        data["watches"][str(number)]["open"] = False
        save(data)


def run_check(data, issue, *, restart=False):
    """Check one trip, record it, then tell its owner.

    Trips started by a signed-in person on the page are emailed by the page's server, which reads the saved
    result. Only older trips, with no account, are told here, as a comment on their issue.
    """
    number, day = issue["number"], today().isoformat()
    watch = data["watches"].setdefault(str(number), {"issue": number, "trip": None, "history": [],
                                                     "latest": None, "sellers": None, "problem": None})
    watch["open"] = True
    try:
        trip = parse_request(issue.get("body"))
        # Reopening a one-off search turns it into a daily alert.
        trip["daily"] = trip["daily"] or restart or bool((watch["trip"] or {}).get("daily"))
        if watch["trip"] and any(watch["trip"].get(k) != trip[k] for k in trip if k != "daily"):
            watch.update(history=[], latest=None, sellers=None)  # the trip was edited
        watch["trip"] = trip
        if date.fromisoformat(trip["until"] or trip["depart"]) < today():
            if not trip["account"]:
                say(number, "The departure date has passed, so alerts for this trip are off.")
            close(data, number)
            return
        previous = check_price(watch)
    except CheckFailed as err:
        report_problem(watch, number, str(err), day)
        return
    except (KeyError, TypeError, AttributeError, IndexError) as err:
        print(f"Issue {number}: unexpected data, {type(err).__name__}")
        report_problem(watch, number, "The price service sent an answer this app could not read.", day)
        return

    message = price_message(watch, previous)
    if not trip["account"]:
        say(number, message + (STOP_HINT if trip["daily"] else "\n\nReopen this issue to get this price every day."))
    best = watch["latest"]["flights"][0]
    push_phone(watch, f"{trip['from']} to {trip['to']}: {money(best['price'], trip['currency'])}",
               f"{'Fly on ' + week_day(watch['latest']['fly']) + '. ' if trip['until'] else ''}{', '.join(best['airlines'])}, {in_sentence(nice_stops(best))}. {change_line(watch, previous)}")
    if not trip["daily"]:
        close(data, number)


def report_problem(watch, number, reason, day):
    already_told = (watch["problem"] or {}).get("date") == day and watch["problem"]["text"] == reason
    watch["problem"] = {"date": day, "at": now_iso(), "text": reason}
    if not already_told:
        if not (watch["trip"] or {}).get("account"):
            say(number, f"**Today's price check did not work.** {reason}{STOP_HINT}")
        push_phone(watch, "Flight price check did not work", re.sub(r"\*", "", reason))


def checked_today(data, issue):
    history = data["watches"].get(str(issue["number"]), {}).get("history") or []
    return bool(history) and history[-1]["date"] == today().isoformat()


def open_requests():
    found, page = [], 1
    while True:
        batch = github(f"/issues?state=open&per_page=100&page={page}")
        found += [issue for issue in batch if is_request(issue)]
        if len(batch) < 100:
            return found
        page += 1


def run_all(data, issues, **options):
    """One trip failing must not stop the others; saves after each one."""
    failed = False
    for issue in issues:
        try:
            run_check(data, issue, **options)
        except OSError as err:  # GitHub itself was unreachable or refused
            print(f"Issue {issue['number']}: {type(err).__name__} {getattr(err, 'code', '')}")
            failed = True
        save(data)
    return failed


def daily():
    data, issues = load(), open_requests()
    still_open = {str(issue["number"]) for issue in issues}
    for number, watch in data["watches"].items():
        if watch.get("open", True) and number not in still_open:
            mark_closed(data, number)
    return run_all(data, [i for i in issues if not checked_today(data, i)])


def event():
    payload = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text(encoding="utf-8"))
    issue, data, failed = payload["issue"], load(), False
    if not is_request(issue) or not allowed(payload["sender"]["login"]):
        print("Not a flight request from the owner; nothing to do.")
        return False
    if "comment" in payload:
        # An email reply carries the quoted alert below it, so only the first line counts.
        words = (payload["comment"]["body"].strip().splitlines() or [""])[0].strip(" .!*").lower()
        if words == "stop":
            if issue["state"] == "open":
                say(issue["number"], "Alerts for this trip are off. Reopen this issue to start them again.")
                close(data, issue["number"])
        elif words == "check" and issue["state"] == "open":
            failed = run_all(data, [issue])
    elif payload["action"] == "closed":
        mark_closed(data, issue["number"])
    else:
        failed = run_all(data, [issue], restart=payload["action"] == "reopened")
    # GitHub can drop a queued run when several start together, so pick up any missed trip.
    missed = [i for i in open_requests()
              if str(i["number"]) not in data["watches"] and i["number"] != issue["number"]]
    return run_all(data, missed) or failed


if __name__ == "__main__":
    commands = {"event": event, "daily": daily}
    if len(sys.argv) != 2 or sys.argv[1] not in commands:
        sys.exit(__doc__)
    sys.exit(1 if commands[sys.argv[1]]() else 0)
