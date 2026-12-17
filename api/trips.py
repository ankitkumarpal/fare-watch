"""The small server behind the page (a Vercel function). It holds the GitHub token, so browsers never need one.

  GET    every trip with its saved prices
  POST   start a trip
  PATCH  stop or restart one

There is deliberately no login: anyone with the address can use it. The limits below keep a
stranger, or a stuck browser, from using up the month's price searches.
"""

import json
import os
import re
import sys
import urllib.error
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1] / "tracker"))
import flights  # noqa: E402

MAX_OPEN = 5          # daily alerts running at once; about what SerpApi's free plan can feed.
                      # A date range counts as two, because it needs two searches a day.
MAX_NEW_PER_DAY = 10
FIELDS = {"From": "from", "To": "to", "Depart": "depart", "Depart until": "until", "Return": "return", "Adults": "adults",
          "Cabin": "cabin", "Stops": "stops", "Currency": "currency"}


class Refused(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def set_up():
    """Give the shared tracker code the names it knows from GitHub Actions."""
    token = os.environ.get("FARE_WATCH_TOKEN", "").strip()
    if not token:
        raise Refused(503, "The server is not finished yet: FARE_WATCH_TOKEN is missing in Vercel.")
    owner = os.environ.get("VERCEL_GIT_REPO_OWNER") or "ankitkumarpal"
    name = os.environ.get("VERCEL_GIT_REPO_SLUG") or "fare-watch"
    os.environ.update(GITHUB_TOKEN=token, GITHUB_REPOSITORY=f"{owner}/{name}", GITHUB_REPOSITORY_OWNER=owner)


def slim(issue):
    return {key: issue.get(key) for key in ("number", "state", "title", "created_at", "updated_at")}


def all_trips():
    return [i for i in flights.github("/issues?state=all&per_page=100") if flights.is_request(i)]


def list_trips():
    saved = flights.http_json(
        f"{flights.GITHUB}/repos/{os.environ['GITHUB_REPOSITORY']}/contents/data/watches.json?ref=main",
        headers={"Authorization": f"Bearer {os.environ['GITHUB_TOKEN']}", "Accept": "application/vnd.github.raw+json"})
    return {"repo": os.environ["GITHUB_REPOSITORY"], "issues": [slim(i) for i in all_trips()], "watches": saved["watches"]}


def weight(body):
    return 2 if re.search(r"^Depart until: \d", body or "", re.M) else 1


def check_room(trips, body, adding_new):
    if sum(weight(t["body"]) for t in trips if t["state"] == "open") + weight(body) > MAX_OPEN:
        raise Refused(429, "Your daily alerts already use up the free searches. Stop one first.")
    day = datetime.now(timezone.utc).date().isoformat()
    if adding_new and sum(t["created_at"].startswith(day) for t in trips) >= MAX_NEW_PER_DAY:
        raise Refused(429, f"{MAX_NEW_PER_DAY} searches were already started today. Try again tomorrow.")


def start_trip(asked):
    def sent(key):
        return " ".join(str(asked.get(key) or ("one way" if key == "return" else "")).split())

    lines = [f"{label}: {sent(key)}" for label, key in FIELDS.items()]
    lines.append(f"Daily alerts: {'no' if asked.get('daily') is False else 'yes'}")
    try:
        trip = flights.parse_request("\n".join(lines))
    except flights.CheckFailed as err:
        raise Refused(400, str(err)) from None
    if trip["depart"] < flights.today().isoformat():
        raise Refused(400, "The departure date has passed.")
    # Written from the checked values only, never from what was sent.
    body = [f"{label}: {trip[key] or 'one way'}" for label, key in FIELDS.items() if trip[key] or key == "return"]
    body += [f"Daily alerts: {'yes' if trip['daily'] else 'no'}", "",
             "Started from the Fare Watch page. Close this issue at any time to stop the alerts.", flights.MARKER]
    body = "\n".join(body)
    check_room(all_trips(), body, adding_new=True)
    dates = flights.nice_day(trip["depart"]) + (f" to {flights.nice_day(trip['return'])}" if trip["return"] else "")
    if trip["until"]:
        dates = f"cheapest day {flights.nice_day(trip['depart'])} to {flights.nice_day(trip['until'])}"
    return slim(flights.github("/issues", "POST", {"title": f"✈ {trip['from']} → {trip['to']}, {dates}", "body": body}))


def switch_trip(asked):
    number, turn_on = asked.get("number"), asked.get("open")
    if not isinstance(number, int) or isinstance(number, bool) or not isinstance(turn_on, bool):
        raise Refused(400, "That trip could not be changed.")
    trips = all_trips()
    trip = next((t for t in trips if t["number"] == number), None)
    if not trip:
        raise Refused(404, "That trip no longer exists.")
    if turn_on and trip["state"] != "open":
        check_room(trips, trip["body"], adding_new=False)
    return slim(flights.github(f"/issues/{number}", "PATCH", {"state": "open" if turn_on else "closed"}))


class handler(BaseHTTPRequestHandler):
    def answer(self, action, *, reads=False):
        try:
            set_up()
            asked = None
            if reads:
                size = int(self.headers.get("Content-Length") or 0)
                asked = json.loads(self.rfile.read(size)) if 0 < size < 5000 else None
                if not isinstance(asked, dict):
                    raise Refused(400, "The request was empty or not readable.")
            status, result = 200, action(asked) if reads else action()
        except Refused as err:
            status, result = err.status, {"error": str(err)}
        except urllib.error.HTTPError as err:
            print(f"GitHub answered {err.code}")
            reason = ("GitHub did not accept the server's token. Create a new one and update FARE_WATCH_TOKEN in Vercel."
                      if err.code in (401, 403, 404) else "GitHub is not answering right now. Try again in a minute.")
            status, result = 502, {"error": reason}
        except (OSError, ValueError, KeyError, TypeError) as err:
            print(f"Request failed: {type(err).__name__}")
            status, result = 502, {"error": "Something went wrong. Try again in a minute."}
        raw = json.dumps(result).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        self.answer(list_trips)

    def do_POST(self):
        self.answer(start_trip, reads=True)

    def do_PATCH(self):
        self.answer(switch_trip, reads=True)
