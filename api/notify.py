"""Emails each person the newest result of their trips.

GitHub Actions calls this after every price check, and Vercel once a day as a safety net. It needs no
password: it only ever sends a result that is saved and has not been emailed yet, so calling it again
changes nothing.
"""

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1]))
from server import core, mail  # noqa: E402

FRESH = timedelta(hours=36)   # older results are not emailed, e.g. after the server was switched off for a while


def event(watch):
    """When the trip's newest result was saved: a price, or a failed check."""
    return max((watch.get("latest") or {}).get("checked") or "", (watch.get("problem") or {}).get("at") or "")


def notify():
    watches = core.public_watches()
    trips = {i["number"]: i for i in core.all_trips() if core.account_of(i)}
    accounts, _ = core.read_private("accounts.json")
    sent, version = core.read_private("sent.json")
    if sent is None:              # first run: remember what exists, email only what comes after
        core.write_private("sent.json", {str(n): event(w) for n, w in watches.items() if event(w)}, None, "Start emailing results")
        return {"sent": 0}
    now, emailed, failed = datetime.now(timezone.utc), 0, 0
    for number, issue in sorted(trips.items()):
        watch = watches.get(str(number))
        if not watch or not watch.get("trip") or not event(watch) or sent.get(str(number)) == event(watch):
            continue
        person = (accounts or {}).get(core.account_of(issue))
        if not person or now - datetime.fromisoformat(event(watch).replace("Z", "+00:00")) > FRESH:
            sent[str(number)] = event(watch)
            continue
        still_on = issue["state"] == "open" and watch["trip"]["daily"]
        subject, text, page = mail.compose(number, watch, still_on)
        try:
            mail.send(person["email"], subject, text, page, mail.stop_link(number) if still_on else None)
        except (OSError, core.Refused) as err:   # tried again on the next call
            print(f"Trip {number}: email failed, {type(err).__name__}: {err}"[:300])
            failed += 1
            if isinstance(err, core.Refused):
                raise
            continue
        sent[str(number)] = event(watch)
        emailed += 1
    def remember(saved):
        changed = any(saved.get(n) != e for n, e in sent.items())
        saved.update(sent)
        return changed

    core.update_private("sent.json", remember, "Remember which results were emailed")
    return {"sent": emailed, "failed": failed}


class handler(core.Handler):
    def do_GET(self):
        self.answer(lambda headers: notify())

    def do_POST(self):
        self.answer(lambda headers: notify())
