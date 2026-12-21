"""The "Stop these alerts" link in emails. It asks first, because mail programs open links on their own."""

import html
import sys
import urllib.parse
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1]))
from server import core  # noqa: E402
from server.core import flights  # noqa: E402


class handler(core.Handler):
    def trip(self):
        asked = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
        number = (asked.get("trip") or [""])[0]
        if not number.isdigit() or (asked.get("sig") or [""])[0] != core.sign("stop", int(number)):
            raise core.Refused(404, "This link is not valid.")
        issue = flights.github(f"/issues/{int(number)}")
        if not flights.is_request(issue):
            raise core.Refused(404, "This link is not valid.")
        return issue

    def page(self, action):
        def run(headers):
            try:
                return action(self.trip())
            except core.Refused as err:
                return core.plain_page("Link not valid", html.escape(str(err)))
        self.answer(run)

    def do_GET(self):
        self.page(lambda issue: core.plain_page("Stop these alerts?", html.escape(issue["title"]),
                                                form="Stop alerts") if issue["state"] == "open"
                  else core.plain_page("Alerts are already off", html.escape(issue["title"])))

    def do_POST(self):            # the button above, or a mail program's one-click unsubscribe
        def stop(issue):
            if issue["state"] == "open":
                flights.github(f"/issues/{issue['number']}", "PATCH", {"state": "closed"})
            return core.plain_page("Alerts stopped", html.escape(issue["title"]),
                                   "You can restart them on the Fare Watch page at any time.")
        self.page(stop)
