"""The page's server, end to end, against stand-ins for Google, GitHub and Gmail."""

import base64
import hashlib
import json
import os
import re
import sys
import threading
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "api")]
from server import core, mail  # noqa: E402
import notify, session, stop, trips  # noqa: E402,E401

flights = core.flights
PUBLIC, PRIVATE = "Owner/fares", "Owner/fare-watch-accounts"
NOW = lambda: datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")  # noqa: E731
later = lambda: (datetime.now(timezone.utc) + timedelta(seconds=5)).strftime("%Y-%m-%dT%H:%M:%SZ")  # noqa: E731


class World:
    def __init__(self):
        self.issues, self.watches, self.private, self.status = [], {}, {}, 200
        self.people = {}            # Google credential -> what Google says about it
        self.emails, self.smtp_fails = [], False
        self.private["secret.json"] = ({"key": "k" * 64}, "v0")


class Services(BaseHTTPRequestHandler):
    """GitHub's API and Google's token check."""
    world = None

    def reply(self, body, status=200):
        raw = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def body(self):
        return json.loads(self.rfile.read(int(self.headers["Content-Length"])))

    def file(self):
        match = re.match(r"/repos/(.+?/.+?)/contents/([^?]+)", self.path)
        return match and (match[1], match[2])

    def do_GET(self):
        w, url = self.world, urllib.parse.urlparse(self.path)
        if w.status != 200:
            return self.reply({}, w.status)
        if url.path == "/tokeninfo":
            info = w.people.get(urllib.parse.parse_qs(url.query)["id_token"][0])
            return self.reply(info or {"error": "invalid_token"}, 200 if info else 400)
        if self.file():
            repo, path = self.file()
            if repo == PUBLIC:
                return self.reply({"watches": w.watches})
            if path not in w.private:
                return self.reply({"message": "Not Found"}, 404)
            data, sha = w.private[path]
            return self.reply({"content": base64.b64encode(json.dumps(data).encode()).decode(), "sha": sha})
        number = re.search(r"/issues/(\d+)$", url.path)
        if number:
            return self.reply(next(i for i in w.issues if i["number"] == int(number[1])))
        state = urllib.parse.parse_qs(url.query).get("state", ["open"])[0]
        page = int(urllib.parse.parse_qs(url.query).get("page", ["1"])[0])
        found = [i for i in reversed(w.issues) if state == "all" or i["state"] == state]
        self.reply(found[(page - 1) * 100:page * 100])

    def do_PUT(self):
        repo, path = self.file()
        sent, current = self.body(), self.world.private.get(path)
        if current and sent.get("sha") != current[1] or not current and sent.get("sha"):
            return self.reply({"message": "conflict"}, 409)
        data = json.loads(base64.b64decode(sent["content"]))
        self.world.private[path] = (data, hashlib.sha1(json.dumps(data).encode()).hexdigest())
        self.reply({}, 201)

    def do_POST(self):
        sent = self.body()
        issue = {"number": len(self.world.issues) + 1, "state": "open", "user": {"login": "Owner"},
                 "created_at": NOW(), "updated_at": NOW(), **sent}
        self.world.issues.append(issue)
        self.reply(issue, 201)

    def do_PATCH(self):
        issue = next(i for i in self.world.issues if i["number"] == int(self.path.rsplit("/", 1)[1]))
        issue.update(self.body(), updated_at=NOW())
        self.reply(issue)

    def log_message(self, *args):
        pass


class FakeSMTP:
    world = None

    def __init__(self, host, port, **options):
        if self.world.smtp_fails:
            raise OSError("connection refused")

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def login(self, user, password):
        self.world.login = (user, password)

    def send_message(self, message):
        self.world.emails.append(message)


def quiet(module):
    return type("Quiet", (module.handler,), {"log_message": lambda *a: None})


class ServerTest(unittest.TestCase):
    def setUp(self):
        self.world = Services.world = FakeSMTP.world = World()
        modules = {"services": Services, "trips": quiet(trips), "session": quiet(session),
                   "notify": quiet(notify), "stop": quiet(stop)}
        self.servers = {name: ThreadingHTTPServer(("127.0.0.1", 0), h) for name, h in modules.items()}
        for server in self.servers.values():
            threading.Thread(target=server.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{self.servers['services'].server_port}"
        flights.GITHUB, core.TOKENINFO = base, f"{base}/tokeninfo"
        self.saved = (flights.today, mail.smtplib.SMTP_SSL, core._key)
        flights.today = lambda: datetime(2030, 1, 1).date()
        mail.smtplib.SMTP_SSL, core._key = FakeSMTP, None
        os.environ.update(FARE_WATCH_TOKEN="secret-token", VERCEL_GIT_REPO_OWNER="Owner", VERCEL_GIT_REPO_SLUG="fares",
                          FLIGHT_USERS="", GOOGLE_CLIENT_ID="123-abc.apps.googleusercontent.com", GMAIL_ADDRESS="owner@gmail.com",
                          GMAIL_APP_PASSWORD="abcd efgh ijkl mnop", PAGE_URL="https://fares.example/", SMTP_PORT="465")
        os.environ.pop("ACCOUNTS_REPO", None)
        self.cookies = {}

    def tearDown(self):
        flights.today, mail.smtplib.SMTP_SSL, core._key = self.saved
        for server in self.servers.values():
            server.shutdown()
            server.server_close()

    def ask(self, module, method="GET", body=None, who=None, query="", raw=None):
        url = f"http://127.0.0.1:{self.servers[module].server_port}/api/{module}{query}"
        data = raw if raw is not None else None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(url, method=method, data=data)
        if who and who in self.cookies:
            req.add_header("Cookie", self.cookies[who])
        try:
            with urllib.request.urlopen(req) as res:
                status, text, cookie = res.status, res.read().decode(), res.headers.get("Set-Cookie")
        except urllib.error.HTTPError as err:
            with err:
                status, text, cookie = err.code, err.read().decode(), err.headers.get("Set-Cookie")
        self.set_cookie = cookie
        if who and cookie:
            self.cookies[who] = cookie.split(";")[0]
        try:
            return status, json.loads(text)
        except ValueError:
            return status, text

    def google(self, who, email=None, **changes):
        """Sign `who` in, as Google would confirm it."""
        credential = f"credential-{who}-" + "x" * 30
        self.world.people[credential] = {"aud": "123-abc.apps.googleusercontent.com", "iss": "https://accounts.google.com", "sub": f"sub-{who}",
                                         "email": email or f"{who}@gmail.com", "email_verified": "true",
                                         "exp": str(int(time.time()) + 3600), "given_name": who.title(), **changes}
        return self.ask("session", "POST", {"credential": credential}, who=who)

    trip = {"from": "BLR", "to": "LKO", "depart": "2030-02-10", "return": None, "adults": "2", "cabin": "economy",
            "stops": "any", "currency": "INR", "daily": True}

    def record(self, number, price=5769, at=None, **trip):
        """What the price check saves for a trip."""
        at = at or NOW()
        self.world.watches[str(number)] = {
            "issue": number, "trip": {**flights.parse_request(next(i for i in self.world.issues if i["number"] == number)["body"]), **trip},
            "history": [{"date": at[:10], "price": price, "airline": "IndiGo"}], "problem": None, "sellers": None,
            "latest": {"checked": at, "price": price, "level": "low", "usual": [6000, 8000], "link": "https://www.google.com/travel/flights?q=x",
                       "flights": [{"price": price, "airlines": ["IndiGo"], "numbers": ["6E 1"], "from": "BLR", "departs": "2030-02-10 12:05",
                                    "to": "LKO", "arrives": "2030-02-10 14:30", "minutes": 145, "stops": 0, "via": []}]}}

    # ------------------------------------------------------------ sign-in

    def test_sign_in_and_out(self):
        self.assertEqual(self.ask("session"), (200, {"client_id": "123-abc.apps.googleusercontent.com", "setup_problem": None, "person": None}))
        status, answer = self.google("asha")
        self.assertEqual((status, answer["person"]), (200, {"name": "Asha", "email": "asha@gmail.com"}))
        for flag in ("HttpOnly", "Secure", "SameSite=Lax", "Max-Age=2592000"):
            self.assertIn(flag, self.set_cookie)
        self.assertEqual(self.ask("session", who="asha")[1]["person"]["email"], "asha@gmail.com")
        accounts = self.world.private["accounts.json"][0]
        self.assertEqual([a["email"] for a in accounts.values()], ["asha@gmail.com"])
        self.assertEqual(self.ask("session", "DELETE", who="asha")[1], {"person": None})
        self.assertEqual(self.ask("trips", who="asha")[0], 401)

    def test_other_cookies_on_the_page_do_not_sign_you_out(self):
        self.google("asha")
        ours = self.cookies["asha"]
        for jar in ('g_state={"i_l":0,"i_ll":1797860000000}; ' + ours,
                    ours + '; g_state={"i_l":0}', 'a=b; c="d e"; ' + ours + "; x=[1,2]"):
            with self.subTest(jar):
                self.cookies["asha"] = jar
                self.assertEqual(self.ask("trips", who="asha")[0], 200)

    def test_a_client_secret_is_never_handed_out(self):
        os.environ["GOOGLE_CLIENT_ID"] = "GOCSPX-" + "s" * 28
        self.assertEqual(self.ask("session")[1]["client_id"], None)
        self.assertIn("ends in .apps.googleusercontent.com", self.google("asha")[1]["error"])
        self.assertNotIn("GOCSPX", json.dumps(self.google("asha")[1]))
        self.assertNotIn("GOCSPX-sss", json.dumps(self.ask("session")[1]))
        self.assertIn("client secret", self.ask("session")[1]["setup_problem"])

    def test_extra_text_around_the_client_id_is_ignored(self):
        os.environ["GOOGLE_CLIENT_ID"] = ' "Client ID: 123-abc.apps.googleusercontent.com"\n'
        self.assertEqual(self.ask("session")[1]["client_id"], "123-abc.apps.googleusercontent.com")
        self.assertEqual(self.ask("session")[1]["setup_problem"], None)

    def test_google_must_confirm_the_sign_in(self):
        for changes in ({"aud": "someone-else"}, {"email_verified": "false"}, {"exp": "1"}, {"iss": "evil.example"}):
            with self.subTest(changes):
                self.assertEqual(self.google("asha", **changes)[0], 401)
        self.assertEqual(self.ask("session", "POST", {"credential": "made-up-" + "y" * 30})[0], 401)
        self.assertEqual(self.ask("session", "POST", {"credential": 5})[0], 400)
        self.assertNotIn("accounts.json", self.world.private)

    def test_a_forged_or_old_session_is_refused(self):
        self.google("asha")
        payload, signature = self.cookies["asha"].split("=", 1)[1].split(".")
        data = json.loads(core.unb64(payload))
        self.cookies["mallory"] = f"{core.COOKIE}={core.b64(json.dumps({**data, 'a': 'f' * 24}).encode())}.{signature}"
        self.assertEqual(self.ask("trips", who="mallory")[0], 401)
        self.cookies["late"] = f"{core.COOKIE}={(old := core.b64(json.dumps({**data, 'x': 5}).encode()))}.{core.sign('session', old, 64)}"
        self.assertEqual(self.ask("trips", who="late")[0], 401)

    def test_setup_problems_say_what_to_fix(self):
        os.environ["GOOGLE_CLIENT_ID"] = ""
        self.assertIn("GOOGLE_CLIENT_ID", self.google("asha")[1]["error"])
        os.environ["GOOGLE_CLIENT_ID"] = "123-abc.apps.googleusercontent.com"
        del self.world.private["secret.json"]
        self.assertIn("private store", self.google("asha")[1]["error"])
        os.environ["FARE_WATCH_TOKEN"] = ""
        self.assertEqual(self.ask("session")[0], 503)

    # ------------------------------------------------------------ trips

    def test_people_see_and_change_only_their_own_trips(self):
        self.google("asha"), self.google("ravi")
        status, made = self.ask("trips", "POST", self.trip, who="asha")
        self.assertEqual((status, made["number"]), (200, 1))
        body = self.world.issues[0]["body"]
        self.assertNotIn("asha", body.lower())
        self.assertEqual(flights.parse_request(body)["account"], core.account_id("sub-asha"))
        self.record(1)
        self.assertEqual([i["number"] for i in self.ask("trips", who="asha")[1]["issues"]], [1])
        self.assertEqual(self.ask("trips", who="ravi")[1], {"issues": [], "watches": {}})
        self.assertEqual(self.ask("trips", "PATCH", {"number": 1, "open": False}, who="ravi")[0], 404)
        self.assertEqual(self.ask("trips", "PATCH", {"number": 1, "open": False}, who="asha")[1]["state"], "closed")
        self.assertEqual(self.ask("trips", "POST", self.trip)[0], 401, "nobody signed in")

    def test_trips_from_before_sign_in_belong_to_the_owner(self):
        self.world.issues.append({"number": 1, "state": "closed", "user": {"login": "Owner"}, "created_at": NOW(),
                                  "body": "From: BLR\nTo: LKO\nDepart: 2030-02-10\n" + flights.MARKER})
        self.google("owner"), self.google("asha")
        self.assertEqual(len(self.ask("trips", who="owner")[1]["issues"]), 1)
        self.assertEqual(len(self.ask("trips", who="asha")[1]["issues"]), 0)

    def test_sent_text_cannot_claim_another_account(self):
        self.google("asha")
        for change in ({"cabin": "economy\nAccount: " + "f" * 24}, {"account": "f" * 24}):
            self.ask("trips", "POST", {**self.trip, **change}, who="asha")
        self.assertTrue(all(flights.parse_request(i["body"])["account"] == core.account_id("sub-asha") for i in self.world.issues))

    def test_limits(self):
        self.google("asha"), self.google("ravi"), self.google("owner")
        ranged = {**self.trip, "until": "2030-02-20"}
        self.assertEqual(self.ask("trips", "POST", ranged, who="asha")[0], 200)
        status, answer = self.ask("trips", "POST", self.trip, who="asha")
        self.assertEqual(status, 429, "a date range counts as two, and one person may run two")
        self.assertIn("one person", answer["error"])
        for _ in range(3):
            self.assertEqual(self.ask("trips", "POST", self.trip, who="owner")[0], 200, "the owner is limited only by the total")
        self.assertIn("free price searches", self.ask("trips", "POST", self.trip, who="ravi")[1]["error"], "all five in use")
        self.assertEqual(self.ask("trips", "PATCH", {"number": 1, "open": False}, who="asha")[0], 200)
        self.assertEqual(self.ask("trips", "PATCH", {"number": 1, "open": True}, who="ravi")[0], 404)
        for _ in range(2):
            self.assertEqual(self.ask("trips", "POST", self.trip, who="ravi")[0], 200)
        for issue in self.world.issues:
            issue["state"] = "closed"
        self.assertEqual(self.ask("trips", "POST", self.trip, who="ravi")[0], 200)
        self.world.issues[-1]["state"] = "closed"
        self.assertIn("tomorrow", self.ask("trips", "POST", self.trip, who="ravi")[1]["error"], "three new a day each")

    def test_bad_requests_are_refused(self):
        self.google("asha")
        for change, words in [({"from": "Delhi"}, "three-letter"), ({"to": "BLR"}, "same"), ({"depart": "2029-12-31"}, "passed"),
                              ({"until": "2030-01-05"}, "before"), ({"adults": 12}, "1 to 9")]:
            with self.subTest(change):
                status, answer = self.ask("trips", "POST", {**self.trip, **change}, who="asha")
                self.assertEqual(status, 400)
                self.assertIn(words, answer["error"])
        self.assertEqual(self.ask("trips", "POST", raw=b"[]", who="asha")[0], 400)
        self.assertEqual(self.world.issues, [])

    # ------------------------------------------------------------ emails

    def started(self, who, **trip):
        self.google(who)
        number = self.ask("trips", "POST", {**self.trip, **trip}, who=who)[1]["number"]
        return number

    def test_each_person_gets_their_own_results_once(self):
        self.ask("notify")                        # the first run only remembers what exists
        one, two = self.started("asha"), self.started("ravi", to="DEL")
        self.record(one, 5769), self.record(two, 7000)
        self.assertEqual(self.ask("notify", "POST")[1], {"sent": 2, "failed": 0})
        to = {m["To"]: m for m in self.world.emails}
        self.assertEqual(set(to), {"asha@gmail.com", "ravi@gmail.com"})
        asha = to["asha@gmail.com"]
        self.assertEqual(asha["Subject"], "BLR → LKO: INR 5,769")
        text = asha.get_body(("plain",)).get_content()
        self.assertIn("Lowest price today: INR 5,769", text)
        self.assertIn("IndiGo 6E 1", text)
        self.assertIn("Stop these alerts: https://fares.example/api/stop?trip=1&sig=", text)
        self.assertIn("<table", asha.get_body(("html",)).get_content())
        self.assertTrue(asha["List-Unsubscribe"].startswith("<https://fares.example/api/stop?trip=1"))
        self.assertEqual(self.world.login, ("owner@gmail.com", "abcdefghijklmnop"))
        self.assertEqual(self.ask("notify")[1]["sent"], 0, "nothing twice")

        self.world.watches[str(one)]["history"].insert(0, {"date": "2029-12-31", "price": 6200, "airline": "IndiGo"})
        self.world.watches[str(one)]["latest"]["checked"] = later()
        self.ask("notify")
        self.assertEqual(self.world.emails[-1]["Subject"], "BLR → LKO: INR 5,769 (down INR 431)")

    def test_failed_checks_old_results_and_unknown_trips(self):
        self.ask("notify")
        one, two = self.started("asha"), self.started("asha", to="DEL")
        self.record(one, at=(datetime.now(timezone.utc) - timedelta(days=3)).strftime("%Y-%m-%dT%H:%M:%SZ"))
        self.record(two)
        self.world.watches[str(two)]["problem"] = {"date": NOW()[:10], "at": later(), "text": "Google Flights showed **nothing**."}
        self.world.issues.append({"number": 3, "state": "open", "user": {"login": "Owner"}, "created_at": NOW(), "body": "x\n" + flights.MARKER})
        self.ask("notify")
        self.assertEqual([m["Subject"] for m in self.world.emails], ["BLR → DEL: today's price check did not work"])
        self.assertIn("Google Flights showed nothing.", self.world.emails[0].get_body(("plain",)).get_content())

    def test_a_failed_email_is_sent_on_the_next_run(self):
        self.ask("notify")
        self.record(self.started("asha"))
        self.world.smtp_fails = True
        self.assertEqual(self.ask("notify")[1], {"sent": 0, "failed": 1})
        self.world.smtp_fails = False
        self.assertEqual(self.ask("notify")[1]["sent"], 1)

    def test_one_time_searches_have_no_stop_link(self):
        self.ask("notify")
        number = self.started("asha", daily=False)
        self.record(number)
        self.world.issues[0]["state"] = "closed"
        self.ask("notify")
        self.assertNotIn("Stop these alerts", self.world.emails[0].get_body(("plain",)).get_content())
        self.assertIsNone(self.world.emails[0]["List-Unsubscribe"])

    def test_no_gmail_password_is_explained(self):
        self.ask("notify")
        self.record(self.started("asha"))
        os.environ["GMAIL_APP_PASSWORD"] = ""
        self.assertIn("GMAIL_APP_PASSWORD", self.ask("notify")[1]["error"])

    # ------------------------------------------------------------ stop link

    def test_the_stop_link_asks_then_stops(self):
        number = self.started("asha")
        link = urllib.parse.urlparse(mail.stop_link(number))
        status, page = self.ask("stop", query="?" + link.query)
        self.assertEqual(status, 200)
        self.assertIn("Stop these alerts?", page)
        self.assertEqual(self.world.issues[0]["state"], "open", "opening the link changes nothing")
        self.assertIn("Alerts stopped", self.ask("stop", "POST", query="?" + link.query, raw=b"List-Unsubscribe=One-Click")[1])
        self.assertEqual(self.world.issues[0]["state"], "closed")
        self.assertIn("not valid", self.ask("stop", query=f"?trip={number}&sig=0000")[1])
        self.assertIn("not valid", self.ask("stop", "POST", query=f"?trip={number}&sig=0000", raw=b"")[1])


if __name__ == "__main__":
    unittest.main()
