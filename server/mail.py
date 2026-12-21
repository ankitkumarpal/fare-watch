"""Alert emails: written from a trip's saved result, sent through the owner's Gmail account."""

import html
import os
import smtplib
import ssl
import urllib.parse
from email.message import EmailMessage
from email.utils import formataddr

from server import core
from server.core import flights

SMTP_HOST = os.environ.get("SMTP_HOST", "smtp.gmail.com")


def stop_link(number):
    return f"{core.page_url()}api/stop?{urllib.parse.urlencode({'trip': number, 'sig': core.sign('stop', number)})}"


def compose(number, watch, still_on):
    """Subject, plain text and HTML for a trip's latest result."""
    trip, latest, problem = watch["trip"], watch.get("latest"), watch.get("problem")
    route = f"{flights.clean(trip['from'])} → {flights.clean(trip['to'])}"
    lines = []                       # (kind, content) pairs, turned into text and HTML below
    failed = problem and (not latest or problem["at"] > latest["checked"])
    if failed:
        subject = f"{route}: today's price check did not work"
        lines.append(("p", f"Today's price check did not work. {problem['text'].replace('*', '')}"))
    else:
        currency, best, history = trip["currency"], latest["flights"][0], watch["history"]
        previous = history[-2] if len(history) > 1 else None
        change = flights.change_line(watch, previous)
        subject = f"{route}: {flights.money(latest['price'], currency)}"
        if previous and previous["price"] != latest["price"]:
            subject += f" ({flights.in_sentence(change.split(' since')[0])})"
        lines.append(("big", f"Lowest price today: {flights.money(latest['price'], currency)}"))
        if latest.get("fly"):
            lines.append(("p", f"Cheapest day to fly: {flights.week_day(latest['fly'])}"))
        lines.append(("p", f"{', '.join(best['airlines'])}, {flights.in_sentence(flights.nice_stops(best))}, "
                           f"{flights.nice_length(best['minutes'])}"))
        lines.append(("p", change))
        sellers = watch.get("sellers")
        if sellers and sellers["date"] == latest["checked"][:10] and sellers["offers"][0]["price"] < latest["price"]:
            lines.append(("p", f"{sellers['offers'][0]['name']} sells it for {flights.money(sellers['offers'][0]['price'], currency)}."))
        if previous:
            low = min(history, key=lambda h: h["price"])
            lines.append(("p", f"Lowest seen so far: {flights.money(low['price'], currency)} on {flights.nice_day(low['date'], year=False)}."))
        if latest.get("level"):
            usual = latest.get("usual")
            spread = f" (usually {flights.money(usual[0], currency)} to {flights.money(usual[1], currency)})" if usual else ""
            lines.append(("p", f"Google rates this price as {latest['level']}{spread}."))
        if latest.get("days"):
            cheap = sorted(latest["days"], key=lambda d: (d["price"], d["date"]))[:7]
            lines.append(("h", "Cheapest days"))
            lines.append(("table", [["Day", "Price"]] + [[flights.week_day(d["date"]), flights.money(d["price"], currency)] for d in cheap]))
        lines.append(("h", f"Flights on {flights.week_day(latest['fly'])}" if latest.get("fly") else "Flights"))
        lines.append(("table", [["Price", "Airline", "Departs", "Arrives", "Stops"]] + [
            [flights.money(f["price"], currency), f"{', '.join(f['airlines'])} {', '.join(f['numbers'])}".strip(),
             f["departs"][-5:], f["arrives"][-5:], flights.nice_stops(f)] for f in latest["flights"][:6]]))
        people = f"{trip['adults']} adults" if trip["adults"] > 1 else "1 adult"
        lines.append(("small", f"Prices are the total for {people}, {'return trip' if trip['return'] else 'one way'}. "
                               "Fares can change before you book."))
        lines.append(("link", ("Open in Google Flights", latest["link"])))
    lines.append(("link", ("See all your trips", core.page_url())))
    if still_on:
        lines.append(("link", ("Stop these alerts", stop_link(number))))
    return subject, as_text(lines), as_html(lines)


def as_text(lines):
    out = []
    for kind, content in lines:
        if kind == "table":
            widths = [max(len(row[i]) for row in content) for i in range(len(content[0]))]
            out += ["  ".join(cell.ljust(w) for cell, w in zip(row, widths)).rstrip() for row in content] + [""]
        elif kind == "link":
            out.append(f"{content[0]}: {content[1]}")
        elif kind == "h":
            out += ["", content]
        else:
            out.append(content)
    return "\n".join(out).strip() + "\n"


def as_html(lines):
    e, out = html.escape, []
    cell = "padding:6px 12px 6px 0;border-top:1px solid #d3d7dd;text-align:left;white-space:nowrap"
    for kind, content in lines:
        if kind == "big":
            out.append(f'<p style="font-size:24px;font-weight:700;margin:0 0 8px">{e(content)}</p>')
        elif kind == "h":
            out.append(f'<h3 style="font-size:16px;margin:20px 0 6px">{e(content)}</h3>')
        elif kind == "table":
            head = "".join(f'<th style="{cell};color:#555c68;font-size:13px">{e(c)}</th>' for c in content[0])
            rows = "".join("<tr>" + "".join(f'<td style="{cell}">{e(c)}</td>' for c in row) + "</tr>" for row in content[1:])
            out.append(f'<table style="border-collapse:collapse;font-size:14px"><tr>{head}</tr>{rows}</table>')
        elif kind == "link":
            out.append(f'<p style="margin:12px 0 0"><a href="{e(content[1])}" style="color:#1f5fbf">{e(content[0])}</a></p>')
        elif kind == "small":
            out.append(f'<p style="color:#555c68;font-size:13px;margin:12px 0 0">{e(content)}</p>')
        else:
            out.append(f'<p style="margin:0 0 4px">{e(content)}</p>')
    return ('<div style="font:15px/1.5 Helvetica,Arial,sans-serif;color:#16181d;max-width:640px">'
            + "".join(out) + "</div>")


def send(to, subject, text, page, stop=None):
    sender, password = os.environ.get("GMAIL_ADDRESS", "").strip(), os.environ.get("GMAIL_APP_PASSWORD", "").replace(" ", "")
    if not sender or not password:
        raise core.Refused(503, "Emails are not set up yet: GMAIL_ADDRESS or GMAIL_APP_PASSWORD is missing in Vercel.")
    message = EmailMessage()
    message["From"] = formataddr(("Fare Watch", sender))
    message["To"] = to
    message["Subject"] = subject
    if stop:
        message["List-Unsubscribe"] = f"<{stop}>"
        message["List-Unsubscribe-Post"] = "List-Unsubscribe=One-Click"
    message.set_content(text)
    message.add_alternative(page, subtype="html")
    port = int(os.environ.get("SMTP_PORT", "465"))
    if port == 465:
        with smtplib.SMTP_SSL(SMTP_HOST, port, context=ssl.create_default_context(), timeout=30) as smtp:
            smtp.login(sender, password)
            smtp.send_message(message)
    else:                            # only the tests use a plain connection
        with smtplib.SMTP(SMTP_HOST, port, timeout=30) as smtp:
            smtp.send_message(message)
