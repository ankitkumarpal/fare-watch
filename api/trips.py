"""The signed-in person's trips.

  GET    their trips with saved prices
  POST   start a trip
  PATCH  stop or restart one of theirs

Price searches are shared by everyone (SerpApi's free plan), so the limits below keep one
person, or a stuck browser, from using them all up.
"""

import re
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1]))
from server import core  # noqa: E402
from server.core import Refused, flights  # noqa: E402

MAX_OPEN = 5          # daily alerts running at once for everyone together; about what the free plan can feed.
                      # A date range counts as two, because it needs two searches a day.
MAX_EACH = 2          # the same, per person (the owner is limited only by MAX_OPEN)
MAX_NEW_PER_DAY = 10  # searches started in a day, for everyone together
MAX_NEW_EACH = 3      # the same, per person
FIELDS = {"From": "from", "To": "to", "Depart": "depart", "Depart until": "until", "Return": "return",
          "Adults": "adults", "Cabin": "cabin", "Stops": "stops", "Currency": "currency"}


def slim(issue):
    return {key: issue.get(key) for key in ("number", "state", "title", "created_at", "updated_at")}


def list_trips(person):
    mine = [i for i in core.all_trips() if core.belongs_to(i, person)]
    watches = core.public_watches()
    return {"issues": [slim(i) for i in mine],
            "watches": {str(i["number"]): watches[str(i["number"])] for i in mine if str(i["number"]) in watches}}


def weight(body):
    return 2 if re.search(r"^Depart until: \d", body or "", re.M) else 1


def check_room(trips, body, person, adding_new):
    running = [t for t in trips if t["state"] == "open"]
    if sum(weight(t["body"]) for t in running) + weight(body) > MAX_OPEN:
        raise Refused(429, "All the free price searches are in use. Stop one of your alerts, or try again another day.")
    owner = core.is_owner(person)
    if not owner and sum(weight(t["body"]) for t in running if core.belongs_to(t, person)) + weight(body) > MAX_EACH:
        raise Refused(429, "You already have as many daily alerts as one person can run. Stop one first.")
    if adding_new:
        day = datetime.now(timezone.utc).date().isoformat()
        today = [t for t in trips if t["created_at"].startswith(day)]
        if len(today) >= MAX_NEW_PER_DAY or (not owner and sum(core.belongs_to(t, person) for t in today) >= MAX_NEW_EACH):
            raise Refused(429, "That is enough searches for today. Try again tomorrow.")


def start_trip(person, asked):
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
    body += [f"Daily alerts: {'yes' if trip['daily'] else 'no'}", f"Account: {person['account']}", "",
             "Started from the Fare Watch page.", flights.MARKER]
    body = "\n".join(body)
    check_room(core.all_trips(), body, person, adding_new=True)
    dates = flights.nice_day(trip["depart"]) + (f" to {flights.nice_day(trip['return'])}" if trip["return"] else "")
    if trip["until"]:
        dates = f"cheapest day {flights.nice_day(trip['depart'])} to {flights.nice_day(trip['until'])}"
    return slim(flights.github("/issues", "POST", {"title": f"✈ {trip['from']} → {trip['to']}, {dates}", "body": body}))


def switch_trip(person, asked):
    number, turn_on = asked.get("number"), asked.get("open")
    if not isinstance(number, int) or isinstance(number, bool) or not isinstance(turn_on, bool):
        raise Refused(400, "That trip could not be changed.")
    trips = core.all_trips()
    trip = next((t for t in trips if t["number"] == number and core.belongs_to(t, person)), None)
    if not trip:
        raise Refused(404, "That trip no longer exists.")
    if turn_on and trip["state"] != "open":
        check_room(trips, trip["body"], person, adding_new=False)
    return slim(flights.github(f"/issues/{number}", "PATCH", {"state": "open" if turn_on else "closed"}))


class handler(core.Handler):
    def do_GET(self):
        self.answer(lambda headers: list_trips(self.person()))

    def do_POST(self):
        self.answer(lambda headers: start_trip(self.person(), self.read_json()))

    def do_PATCH(self):
        self.answer(lambda headers: switch_trip(self.person(), self.read_json()))
