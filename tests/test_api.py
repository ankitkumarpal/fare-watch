"""The page's server, run against the same stand-ins as the tracker tests."""

import json
import os
import sys
import threading
import unittest
import urllib.error
import urllib.request
from datetime import datetime, timezone
from http.server import ThreadingHTTPServer
from pathlib import Path

sys.path[:0] = [str(Path(__file__).parent), str(Path(__file__).parents[1] / "api")]
import test_flights  # noqa: E402
import trips  # noqa: E402

flights = trips.flights


class GitHub(test_flights.Handler):
    """Adds the GitHub calls only the server makes."""

    def do_GET(self):
        if "/contents/" in self.path:
            return self.reply({"watches": {"1": {"issue": 1}}}, self.world.status)
        self.reply(self.world.issues, self.world.status)

    def do_POST(self):
        sent, now = self.body(), datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        issue = {"number": len(self.world.issues) + 1, "state": "open", "user": {"login": "Owner"},
                 "created_at": now, "updated_at": now, **sent}
        self.world.issues.append(issue)
        self.reply(issue, 201)

    def do_PATCH(self):
        issue = next(i for i in self.world.issues if i["number"] == int(self.path.rsplit("/", 1)[1]))
        issue.update(self.body())
        self.reply(issue)


class ApiTest(unittest.TestCase):
    def setUp(self):
        self.world = test_flights.Handler.world = test_flights.World()
        self.servers = [ThreadingHTTPServer(("127.0.0.1", 0), h) for h in (GitHub, type("Quiet", (trips.handler,), {"log_message": lambda *a: None}))]
        for server in self.servers:
            threading.Thread(target=server.serve_forever, daemon=True).start()
        flights.GITHUB = f"http://127.0.0.1:{self.servers[0].server_port}"
        self.url = f"http://127.0.0.1:{self.servers[1].server_port}/api/trips"
        os.environ.update(FARE_WATCH_TOKEN="secret-token", VERCEL_GIT_REPO_OWNER="Owner", VERCEL_GIT_REPO_SLUG="fares", FLIGHT_USERS="")
        self.day = flights.today
        flights.today = lambda: datetime(2030, 1, 1).date()

    def tearDown(self):
        flights.today = self.day
        for server in self.servers:
            server.shutdown()
            server.server_close()

    def ask(self, method="GET", body=None):
        req = urllib.request.Request(self.url, method=method, data=None if body is None else json.dumps(body).encode())
        try:
            with urllib.request.urlopen(req) as res:
                return res.status, json.loads(res.read())
        except urllib.error.HTTPError as err:
            with err:
                return err.code, json.loads(err.read())

    trip = {"from": "BLR", "to": "LKO", "depart": "2030-02-10", "return": None, "adults": "2", "cabin": "economy",
            "stops": "any", "currency": "INR", "daily": True}

    def test_anyone_can_start_see_and_stop_a_trip(self):
        status, made = self.ask("POST", self.trip)
        self.assertEqual((status, made["number"], made["state"]), (200, 1, "open"))
        issue = self.world.issues[0]
        self.assertTrue(flights.is_request(issue), "the tracker accepts what the server writes")
        self.assertEqual(flights.parse_request(issue["body"])["adults"], 2)
        status, listed = self.ask()
        self.assertEqual((listed["repo"], len(listed["issues"]), listed["watches"]), ("Owner/fares", 1, {"1": {"issue": 1}}))
        self.assertNotIn("secret-token", json.dumps(listed))
        self.assertEqual(self.ask("PATCH", {"number": 1, "open": False})[1]["state"], "closed")
        self.assertEqual(self.ask("PATCH", {"number": 1, "open": True})[1]["state"], "open")

    def test_date_range(self):
        self.assertEqual(self.ask("POST", {**self.trip, "until": "2030-02-20"})[0], 200)
        issue = self.world.issues[0]
        self.assertIn("cheapest day 10 Feb 2030 to 20 Feb 2030", issue["title"])
        self.assertEqual(flights.parse_request(issue["body"])["until"], "2030-02-20")
        self.assertIn("one-way", self.ask("POST", {**self.trip, "until": "2030-02-20", "return": "2030-02-25"})[1]["error"])

    def test_bad_requests_are_refused(self):
        for change, words in [({"from": "Delhi"}, "three-letter"), ({"to": "BLR"}, "same"), ({"depart": "2029-12-31"}, "passed"),
                              ({"return": "2030-02-01"}, "before"), ({"adults": 12}, "1 to 9"), ({"currency": "rupees"}, "three-letter")]:
            with self.subTest(change):
                status, answer = self.ask("POST", {**self.trip, **change})
                self.assertEqual(status, 400)
                self.assertIn(words, answer["error"])
        for body in (None, [], "x"):
            self.assertEqual(self.ask("POST", body)[0], 400)
        self.assertEqual(self.ask("PATCH", {"number": 99, "open": False})[0], 404)
        self.assertEqual(self.world.issues, [])

    def test_sent_text_cannot_add_lines_to_the_request(self):
        status, _ = self.ask("POST", {**self.trip, "cabin": "economy\nFrom: XXX"})
        self.assertEqual((status, self.world.issues), (400, []))

    def test_only_trips_can_be_changed(self):
        self.world.issues.append({"number": 1, "state": "open", "user": {"login": "Owner"}, "body": "a bug report", "created_at": ""})
        self.assertEqual(self.ask("PATCH", {"number": 1, "open": False})[0], 404)

    def test_limits(self):
        ranged = {**self.trip, "until": "2030-02-20"}
        for _ in range(2):
            self.assertEqual(self.ask("POST", ranged)[0], 200)
        self.assertEqual(self.ask("POST", ranged)[0], 429, "a date range counts as two alerts")
        self.assertEqual(self.ask("POST", self.trip)[0], 200, "one place is left")
        self.assertEqual(self.ask("PATCH", {"number": 1, "open": False})[0], 200)
        self.assertEqual(self.ask("PATCH", {"number": 1, "open": True})[0], 200)
        self.world.issues.clear()
        for _ in range(trips.MAX_OPEN):
            self.assertEqual(self.ask("POST", self.trip)[0], 200)
        status, answer = self.ask("POST", self.trip)
        self.assertEqual(status, 429)
        self.assertIn("Stop one first", answer["error"])
        for issue in self.world.issues:
            issue["state"] = "closed"
        for _ in range(trips.MAX_NEW_PER_DAY - trips.MAX_OPEN):
            self.assertEqual(self.ask("POST", self.trip)[0], 200)
        for issue in self.world.issues:
            issue["state"] = "closed"
        self.assertIn("tomorrow", self.ask("POST", self.trip)[1]["error"])

    def test_setup_problems_say_what_to_fix(self):
        self.world.status = 401
        self.assertIn("did not accept the server's token", self.ask()[1]["error"])
        os.environ["FARE_WATCH_TOKEN"] = ""
        self.assertEqual(self.ask()[0], 503)


if __name__ == "__main__":
    unittest.main()
