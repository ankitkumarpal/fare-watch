"""Runs the tracker end to end against stand-ins for SerpApi, GitHub and ntfy."""

import json
import os
import sys
import tempfile
import threading
import unittest
from datetime import date, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

sys.path.insert(0, str(Path(__file__).parents[1] / "tracker"))
import flights  # noqa: E402

KEY = "test-key"


def itinerary(price, airline="Air One", stops=0, minutes=400, **extra):
    legs = [{"departure_airport": {"id": "DEL", "time": "2030-02-10 01:10"},
             "arrival_airport": {"id": "SIN", "time": "2030-02-10 05:00"},
             "airline": airline, "flight_number": f"A1 {n}"} for n in range(stops + 1)]
    return {"price": price, "flights": legs, "total_duration": minutes,
            "layovers": [{"id": "DXB", "duration": 60}] * stops, **extra}


class World:
    """What the outside services currently say, and what they were sent."""

    def __init__(self):
        self.prices, self.searches, self.comments, self.closed, self.pushes = [500, 420, 610], [], [], [], []
        self.issues, self.error, self.sellers, self.status = [], None, True, 200
        self.calendar, self.by_day = {}, {}  # date -> price in the calendar, and in a search for that day
        self.empty = 0  # how many searches still come back with nothing

    def search(self, q):
        self.searches.append(q)
        if self.error:
            return {"error": self.error}
        if self.empty:
            self.empty -= 1
            return {"error": "Google Flights hasn't returned any results for this query."} if self.empty % 2 else {"best_flights": []}
        if q["engine"] == "google_flights_calendar":
            return {"prices": [{"outbound_date": d, "price": p} for d, p in self.calendar.items()]}
        if "booking_token" in q:
            return {"booking_options": [
                {"together": {"book_with": "Trip Shop", "price": 415}},
                {"together": {"book_with": "Air One", "airline": True, "price": 420, "option_title": "Basic"}},
                {"together": {"book_with": "Air One", "airline": True, "price": 480, "option_title": "Flex"}},
                {"separate_tickets": True, "departing": {"book_with": "Split", "price": 1}}]}
        if "departure_token" in q:
            return {"other_flights": [itinerary(450, booking_token="B2"), itinerary(420, booking_token="B1")]}
        token = {"departure_token": "D"} if q["type"] == "1" else {"booking_token": "B"}
        prices = self.by_day.get(q["outbound_date"], self.prices)
        return {"best_flights": [itinerary(p, **token) for p in prices],
                "other_flights": [itinerary(None), {"price": 5}],
                "price_insights": {"price_level": "low", "typical_price_range": [550, 700]},
                "search_metadata": {"google_flights_url": "https://www.google.com/travel/flights?tfs=abc"}}


class Handler(BaseHTTPRequestHandler):
    world = None

    def reply(self, body, status=200):
        raw = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def body(self):
        return json.loads(self.rfile.read(int(self.headers["Content-Length"])))

    def do_GET(self):
        url = urlparse(self.path)
        if url.path == "/search":
            q = {k: v[0] for k, v in parse_qs(url.query).items()}
            return self.reply(self.world.search(q), self.world.status)
        self.reply([i for i in self.world.issues if i["state"] == "open"])

    def do_POST(self):
        (self.world.pushes if self.path == "/ntfy" else self.world.comments).append(self.body())
        self.reply({})

    def do_PATCH(self):
        number = int(self.path.rsplit("/", 1)[1])
        self.world.closed.append(number)
        for issue in self.world.issues:
            if issue["number"] == number:
                issue["state"] = self.body()["state"]
        self.reply({})

    def log_message(self, *args):
        pass


class TrackerTest(unittest.TestCase):
    def setUp(self):
        self.world = Handler.world = World()
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{self.server.server_port}"
        self.dir = tempfile.TemporaryDirectory()
        flights.SERPAPI, flights.GITHUB, flights.NTFY = f"{base}/search", base, f"{base}/ntfy"
        flights.DATA_FILE = Path(self.dir.name) / "watches.json"
        flights.today = lambda: self.day
        flights.RETRY_SECONDS = 0
        self.day = date(2030, 1, 1)
        os.environ.update(GITHUB_REPOSITORY="Owner/fares", GITHUB_REPOSITORY_OWNER="Owner", GITHUB_TOKEN="t",
                          SERPAPI_KEY=KEY, NTFY_TOPIC="topic", FLIGHT_USERS="",
                          GITHUB_EVENT_PATH=str(Path(self.dir.name) / "event.json"))

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.dir.cleanup()

    def issue(self, number=1, user="Owner", **changes):
        fields = {"From": "DEL", "To": "SIN", "Depart": "2030-02-10", "Return": "one way", "Adults": "1",
                  "Cabin": "economy", "Stops": "any", "Currency": "USD", "Daily alerts": "yes", **changes}
        body = "\n".join(f"{k}: {v}" for k, v in fields.items()) + "\n" + flights.MARKER
        issue = {"number": number, "state": "open", "user": {"login": user}, "body": body}
        self.world.issues.append(issue)
        return issue

    def send(self, issue, action="opened", sender="Owner", comment=None):
        payload = {"action": action, "issue": issue, "sender": {"login": sender}}
        if comment is not None:
            payload["comment"] = {"body": comment}
        Path(os.environ["GITHUB_EVENT_PATH"]).write_text(json.dumps(payload))
        return flights.event()

    def saved(self, number=1):
        return json.loads(flights.DATA_FILE.read_text())["watches"][str(number)]

    def test_new_trip_reports_the_lowest_price(self):
        self.send(self.issue())
        text = self.world.comments[0]["body"]
        self.assertIn("**Lowest price today: USD 420**", text)
        self.assertIn("first check", text)
        self.assertIn("reply **stop**", text)
        self.assertLess(text.index("| USD 420"), text.index("| USD 500"))
        self.assertIn("| Trip Shop | USD 415 |", text)
        self.assertIn("Trip Shop sells it for USD 415.", text)
        self.assertNotIn("Split", text)
        self.assertEqual(self.world.pushes[0]["title"], "DEL to SIN: USD 420")
        self.assertEqual(self.world.closed, [])
        self.assertEqual([o["price"] for o in self.saved()["sellers"]["offers"]], [415, 420])
        self.assertEqual(len(self.world.searches), 2)

    def test_daily_alert_every_day_until_stopped(self):
        issue = self.issue()
        self.send(issue)
        self.day += timedelta(days=1)
        self.world.prices = [450]
        flights.daily()
        self.assertIn("Up USD 30 since 1 Jan", self.world.comments[-1]["body"])
        self.assertIn("Lowest seen so far: USD 420 on 1 Jan", self.world.comments[-1]["body"])
        self.assertEqual(len(self.world.searches), 3, "no seller check without a new low")
        flights.daily()
        self.assertEqual(len(self.world.comments), 2, "the safety-net run stays quiet")
        self.day += timedelta(days=1)
        self.world.prices = [400]
        flights.daily()
        self.assertIn("Down USD 50", self.world.comments[-1]["body"])
        self.assertEqual(len(self.world.searches), 5, "a new low compares sellers again")

        self.send(issue, "created", comment="Stop\n\n> On Tue, Owner/fares wrote:\n> check")
        self.assertEqual(self.world.closed, [1])
        count = len(self.world.comments)
        self.day += timedelta(days=1)
        flights.daily()
        self.assertEqual(len(self.world.comments), count)
        self.assertEqual([h["price"] for h in self.saved()["history"]], [420, 450, 400])
        self.assertFalse(self.saved()["open"])

    def test_return_trip_follows_the_cheapest_return(self):
        self.send(self.issue(Return="2030-02-20"))
        self.assertEqual([s.get("departure_token", s.get("booking_token")) for s in self.world.searches], [None, "D", "B1"])
        self.assertEqual(self.world.searches[0]["return_date"], "2030-02-20")
        self.assertEqual(self.saved()["sellers"]["return_flight"]["price"], 420)

    def test_one_time_search_closes_and_reopening_makes_it_daily(self):
        issue = self.issue(**{"Daily alerts": "no"})
        self.send(issue)
        self.assertEqual(self.world.closed, [1])
        self.assertFalse(self.saved()["trip"]["daily"])
        issue["state"] = "open"
        self.send(issue, "reopened")
        self.assertTrue(self.saved()["trip"]["daily"])
        self.day += timedelta(days=1)
        flights.daily()
        self.assertEqual(self.world.closed, [1], "stays open after a daily check")

    def test_the_page_can_tell_open_trips_without_github(self):
        first, second = self.issue(1), self.issue(2)
        self.send(first)
        self.assertTrue(self.saved(1)["open"])
        first["state"] = "closed"
        self.send(first, "closed")
        self.assertFalse(self.saved(1)["open"])
        second["state"] = "closed"  # closed, but the run for it was dropped
        flights.daily()
        self.assertFalse(self.saved(2)["open"])
        first["state"] = "open"
        self.send(first, "reopened")
        self.assertTrue(self.saved(1)["open"])

    def test_strangers_are_ignored(self):
        self.send(self.issue(user="someone"), sender="someone")
        self.send(self.issue(2), "created", sender="someone", comment="stop")
        flights.daily()
        self.assertEqual(len(self.world.searches), 2, "only the owner's trip is searched")
        self.assertEqual(self.world.closed, [])
        self.assertNotIn("1", json.loads(flights.DATA_FILE.read_text())["watches"])

    def test_problems_are_reported_once_and_recover(self):
        self.world.error = f"Invalid API key {KEY}."
        self.world.status = 401
        self.send(self.issue())
        flights.daily()
        self.assertEqual(len(self.world.comments), 1)
        self.assertNotIn(KEY, self.world.comments[0]["body"] + flights.DATA_FILE.read_text())
        self.assertIn("Invalid API key", self.saved()["problem"]["text"])
        self.world.error, self.world.status = None, 200
        flights.daily()
        self.assertIsNone(self.saved()["problem"])
        self.assertIn("USD 420", self.world.comments[-1]["body"])

    def test_an_empty_answer_is_tried_again(self):
        self.world.empty = 2
        self.send(self.issue())
        self.assertIn("USD 420", self.world.comments[0]["body"])
        self.assertEqual(len(self.world.comments), 1, "no false alarm")
        searches = [q for q in self.world.searches if "booking_token" not in q]
        self.assertEqual([("deep_search" in q, "no_cache" in q) for q in searches], [(True, False), (True, True), (False, True)])

    def test_empty_after_three_tries_is_reported_and_checked_later(self):
        self.world.empty = 3
        self.send(self.issue())
        self.assertEqual(len(self.world.searches), 3)
        self.assertIn("even after three tries", self.world.comments[0]["body"])
        flights.daily()
        self.assertIn("USD 420", self.world.comments[-1]["body"])
        self.assertIsNone(self.saved()["problem"])

    def start_range(self, calendar, by_day, **changes):
        self.world.calendar, self.world.by_day = calendar, by_day
        issue = self.issue(**{"Depart until": "2030-02-13", **changes})
        self.send(issue)
        return issue

    def test_date_range_finds_the_cheapest_day(self):
        issue = self.start_range({"2030-02-10": 500, "2030-02-11": 430, "2030-02-12": None, "2030-02-13": 610, "2030-03-01": 1},
                                 {"2030-02-11": [440, 425]})
        calendar, flights_search, _ = self.world.searches
        self.assertEqual((calendar["engine"], calendar["type"], calendar["date_range_start"], calendar["date_range_end"]),
                         ("google_flights_calendar", "2", "2030-02-10", "2030-02-13"))
        self.assertNotIn("outbound_date", calendar)
        self.assertEqual(flights_search["outbound_date"], "2030-02-11")
        text = self.world.comments[0]["body"]
        self.assertIn("**Lowest price today: USD 425** · fly on Mon 11 Feb", text)
        self.assertLess(text.index("| Mon 11 Feb | USD 425 |"), text.index("| Sun 10 Feb | USD 500 |"))
        self.assertIn("Fly on Mon 11 Feb.", self.world.pushes[0]["message"])
        saved = self.saved()
        self.assertEqual(saved["latest"]["days"], [{"date": "2030-02-10", "price": 500}, {"date": "2030-02-11", "price": 425},
                                                   {"date": "2030-02-13", "price": 610}])
        self.assertEqual((saved["latest"]["fly"], saved["history"][0]["fly"]), ("2030-02-11", "2030-02-11"))

        self.day = date(2030, 2, 12)          # the first days of the range are over
        self.world.calendar, self.world.by_day = {"2030-02-10": 1, "2030-02-12": 700, "2030-02-13": 650}, {"2030-02-13": [650]}
        flights.daily()
        self.assertEqual(self.saved()["latest"]["fly"], "2030-02-13")
        self.assertIn("Up USD 225", self.world.comments[-1]["body"])
        self.day = date(2030, 2, 14)
        flights.daily()
        self.assertEqual(self.world.closed, [issue["number"]], "alerts end when the whole range is over")

    def test_a_stale_calendar_price_does_not_win(self):
        self.start_range({"2030-02-10": 500, "2030-02-11": 300}, {"2030-02-11": [900], "2030-02-10": [510]})
        saved = self.saved()["latest"]
        self.assertEqual((saved["fly"], saved["price"]), ("2030-02-10", 510))
        self.assertEqual([d["price"] for d in saved["days"]], [510, 900], "the list shows what the searches found")

    def test_a_calendar_without_prices_is_tried_again(self):
        self.start_range({}, {})
        self.assertEqual(len(self.world.searches), 3)
        self.assertIn("no prices for these dates", self.saved()["problem"]["text"])

    def test_date_range_mistakes_are_explained(self):
        for changes, words in [({"Depart until": "2030-02-09"}, "before the start"), ({"Depart until": "2030-04-30"}, "up to 60 days"),
                               ({"Depart until": "soon"}, "YYYY-MM-DD"), ({"Return": "2030-02-20"}, "one-way trips only")]:
            with self.subTest(changes):
                with self.assertRaisesRegex(flights.CheckFailed, words):
                    flights.parse_request(self.issue(**{"Depart until": "2030-02-13", **changes})["body"])

    def test_trips_saved_before_date_ranges_keep_their_history(self):
        issue = self.issue()
        self.send(issue)
        data = json.loads(flights.DATA_FILE.read_text())
        del data["watches"]["1"]["trip"]["until"]
        flights.DATA_FILE.write_text(json.dumps(data))
        self.day += timedelta(days=1)
        flights.daily()
        self.assertEqual(len(self.saved()["history"]), 2)

    def test_missing_key_explains_what_to_do(self):
        os.environ["SERPAPI_KEY"] = ""
        self.send(self.issue())
        self.assertIn("SERPAPI_KEY", self.world.comments[0]["body"])
        self.assertEqual(self.world.searches, [])

    def test_bad_requests(self):
        for field, value, words in [("From", "Delhi", "three-letter"), ("To", "DEL", "same"), ("Depart", "soon", "YYYY-MM-DD"),
                                    ("Return", "2030-02-01", "before"), ("Adults", "0", "1 to 9"), ("Cabin", "roof", "one of")]:
            with self.subTest(field), self.assertRaisesRegex(flights.CheckFailed, words):
                flights.parse_request(self.issue(**{field: value})["body"])

    def test_airport_codes_stay_in_capitals(self):
        self.world.search = lambda q: {"best_flights": [itinerary(9, stops=1)]}
        self.send(self.issue())
        self.assertIn("1 stop (DXB), 6h 40m", self.world.comments[0]["body"])
        self.assertIn("1 stop (DXB).", self.world.pushes[0]["message"])

    def test_past_trip_is_switched_off(self):
        self.day = date(2030, 2, 11)
        self.send(self.issue())
        self.assertEqual(self.world.closed, [1])
        self.assertEqual(self.world.searches, [])

    def test_a_dropped_run_is_picked_up_by_the_next_one(self):
        self.issue(1)
        self.send(self.issue(2))
        self.assertEqual(len(self.world.comments), 2)
        self.assertTrue(self.saved(1)["latest"])

    def test_outside_text_cannot_break_the_message(self):
        self.world.search = lambda q: {"best_flights": [itinerary(9, airline="Evil | [x](http://bad) @someone <img>")]}
        self.send(self.issue())
        text = self.world.comments[0]["body"]
        self.assertNotIn("@someone", text)
        self.assertNotIn("[x]", text)
        self.assertNotIn("<img", text)


if __name__ == "__main__":
    unittest.main()
