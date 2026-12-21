"""Shared code for the page's server (Vercel functions): settings, the private store, sign-in and replies.

Names and email addresses never go in the public repository. They live in a private one
(ACCOUNTS_REPO, by default <owner>/fare-watch-accounts), which also holds the server's own secret key.
Trips refer to people only by an account code made from that key.
"""

import base64
import hashlib
import hmac
import html
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
from http.server import BaseHTTPRequestHandler
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1] / "tracker"))
import flights  # noqa: E402

COOKIE = "fare_watch_session"
SESSION_DAYS = 30
TOKENINFO = os.environ.get("GOOGLE_TOKENINFO_URL", "https://oauth2.googleapis.com/tokeninfo")
ACCOUNT_LINE = re.compile(r"^Account: ([0-9a-f]{24})\s*$", re.M)
_key = None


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
    os.environ.setdefault("ACCOUNTS_REPO", f"{owner}/fare-watch-accounts")


def page_url():
    return flights.page_url()


def gh(path, method="GET", body=None, accept="application/vnd.github+json"):
    return flights.http_json(f"{flights.GITHUB}{path}", method=method, body=body,
                             headers={"Authorization": f"Bearer {os.environ['GITHUB_TOKEN']}", "Accept": accept})


# ---------------------------------------------------------------- Stored data

def public_watches():
    return gh(f"/repos/{os.environ['GITHUB_REPOSITORY']}/contents/data/watches.json?ref=main",
              accept="application/vnd.github.raw+json")["watches"]


def all_trips():
    found, page = [], 1
    while True:
        batch = flights.github(f"/issues?state=all&per_page=100&page={page}")
        found += [i for i in batch if flights.is_request(i)]
        if len(batch) < 100:
            return found
        page += 1


def read_private(path):
    """A JSON file from the private repository, and its version (None for both if it does not exist)."""
    try:
        meta = gh(f"/repos/{os.environ['ACCOUNTS_REPO']}/contents/{path}?ref=main")
    except urllib.error.HTTPError as err:
        if err.code == 404:
            return None, None
        raise
    return json.loads(base64.b64decode(meta["content"])), meta["sha"]


def write_private(path, data, version, message):
    raw = base64.b64encode((json.dumps(data, indent=1, ensure_ascii=False) + "\n").encode()).decode()
    gh(f"/repos/{os.environ['ACCOUNTS_REPO']}/contents/{path}", "PUT",
       {"message": message, "content": raw, **({"sha": version} if version else {})})


def update_private(path, change, message):
    """Read, change and save a private file, trying again if someone else saved it in between."""
    for attempt in range(3):
        data, version = read_private(path)
        data = data or {}
        if not change(data):
            return data
        try:
            write_private(path, data, version, message)
            return data
        except urllib.error.HTTPError as err:
            if err.code not in (409, 422) or attempt == 2:
                raise


def key():
    global _key
    if _key is None:
        data, _ = read_private("secret.json")
        if not data or len(data.get("key", "")) < 32:
            raise Refused(503, "The server is not finished yet: its private store is missing.")
        _key = data["key"].encode()
    return _key


def sign(kind, value, length=32):
    return hmac.new(key(), f"{kind}:{value}".encode(), hashlib.sha256).hexdigest()[:length]


def account_id(google_sub):
    return sign("account", google_sub, 24)


def google_client_id():
    """The page's Google client ID, which is public. Anything else (such as the client secret) is never handed out."""
    found = re.search(r"[0-9]+-[0-9a-z]+\.apps\.googleusercontent\.com", os.environ.get("GOOGLE_CLIENT_ID", ""))
    return found.group(0) if found else None


def client_id_problem():
    """What is wrong with the saved GOOGLE_CLIENT_ID, in words that never repeat the value."""
    if google_client_id():
        return None
    value = os.environ.get("GOOGLE_CLIENT_ID", "").strip()
    if not value:
        return "GOOGLE_CLIENT_ID is missing or empty."
    if "GOCSPX" in value:
        return "GOOGLE_CLIENT_ID holds the client secret, not the Client ID."
    if "googleusercontent" in value:
        return "GOOGLE_CLIENT_ID is incomplete: the Client ID starts with digits and a dash."
    return f"GOOGLE_CLIENT_ID is not a Client ID ({len(value)} characters, none ending in .apps.googleusercontent.com)."


def owner_email():
    return os.environ.get("GMAIL_ADDRESS", "").strip().lower()


def is_owner(person):
    return bool(owner_email()) and person["email"].lower() == owner_email()


def account_of(issue):
    """The account that started a trip; trips from before sign-in existed belong to the owner."""
    match = ACCOUNT_LINE.search(issue.get("body") or "")
    return match[1] if match else None


def belongs_to(issue, person):
    owner = account_of(issue)
    return owner == person["account"] or (owner is None and is_owner(person))


# ---------------------------------------------------------------- Sign-in

def verify_google(credential):
    """Check a Google sign-in with Google itself. Returns the person, or raises Refused."""
    client = google_client_id()
    if not client:
        raise Refused(503, "Google sign-in is not set up yet: GOOGLE_CLIENT_ID in Vercel must be the Client ID, "
                           "which ends in .apps.googleusercontent.com.")
    if not isinstance(credential, str) or not re.fullmatch(r"[\w.-]{20,4096}", credential):
        raise Refused(400, "That sign-in could not be read. Try again.")
    try:
        info = flights.http_json(f"{TOKENINFO}?{urllib.parse.urlencode({'id_token': credential})}", timeout=20)
    except urllib.error.HTTPError:
        raise Refused(401, "Google did not confirm this sign-in. Try again.") from None
    good = (isinstance(info, dict) and info.get("aud") == client
            and info.get("iss") in ("accounts.google.com", "https://accounts.google.com")
            and str(info.get("email_verified")).lower() == "true" and int(info.get("exp", 0)) > time.time()
            and info.get("sub") and info.get("email"))
    if not good:
        raise Refused(401, "Google did not confirm this sign-in. Try again.")
    return {"account": account_id(info["sub"]), "email": info["email"].strip()[:200],
            "name": re.sub(r"\s+", " ", info.get("given_name") or info.get("name") or info["email"].split("@")[0]).strip()[:60]}


def b64(raw):
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def unb64(text):
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def session_cookie(person):
    payload = b64(json.dumps({"a": person["account"], "e": person["email"], "n": person["name"],
                              "x": int(time.time()) + SESSION_DAYS * 86400}).encode())
    return (f"{COOKIE}={payload}.{sign('session', payload, 64)}; Path=/; Max-Age={SESSION_DAYS * 86400}; "
            "HttpOnly; Secure; SameSite=Lax")


def ended_cookie():
    return f"{COOKIE}=; Path=/; Max-Age=0; HttpOnly; Secure; SameSite=Lax"


def signed_in(headers):
    """The person a request comes from, or None."""
    # Read the header by hand: Python's SimpleCookie stops at the first cookie it dislikes, such as
    # Google's g_state={"i_l":0}, and would then miss ours.
    value = ""
    for part in (headers.get("Cookie") or "").split(";"):
        name, _, content = part.strip().partition("=")
        if name == COOKIE:
            value = content.strip().strip('"')
    payload, _, signature = value.partition(".")
    if not payload or not hmac.compare_digest(signature, sign("session", payload, 64)):
        return None
    try:
        data = json.loads(unb64(payload))
    except ValueError:
        return None
    if data.get("x", 0) < time.time():
        return None
    return {"account": data["a"], "email": data["e"], "name": data["n"]}


# ---------------------------------------------------------------- Replies

class Handler(BaseHTTPRequestHandler):
    """Runs an action and turns its result, or its failure, into a reply."""

    def read_json(self):
        size = int(self.headers.get("Content-Length") or 0)
        asked = json.loads(self.rfile.read(size)) if 0 < size < 10000 else None
        if not isinstance(asked, dict):
            raise Refused(400, "The request was empty or not readable.")
        return asked

    def person(self):
        found = signed_in(self.headers)
        if not found:
            raise Refused(401, "Sign in with Google to continue.")
        return found

    def answer(self, action):
        headers = []
        try:
            set_up()
            result = action(headers)
            status = 200
        except Refused as err:
            status, result = err.status, {"error": str(err)}
        except urllib.error.HTTPError as err:
            print(f"GitHub answered {err.code}")
            reason = ("GitHub did not accept the server's token. Check FARE_WATCH_TOKEN in Vercel and the repositories it can reach."
                      if err.code in (401, 403, 404) else "GitHub is not answering right now. Try again in a minute.")
            status, result = 502, {"error": reason}
        except (OSError, ValueError, KeyError, TypeError) as err:
            print(f"Request failed: {type(err).__name__}: {err}"[:300])
            status, result = 502, {"error": "Something went wrong. Try again in a minute."}
        if isinstance(result, str):
            raw, kind = result.encode(), "text/html; charset=utf-8"
            headers.append(("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; base-uri 'none'"))
        else:
            raw, kind = json.dumps(result).encode(), "application/json"
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(raw)))
        for name, value in headers:
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(raw)


def plain_page(title, *paragraphs, form=None):
    """A small stand-alone page, for links in emails."""
    body = "".join(f"<p>{p}</p>" for p in paragraphs)
    if form:
        body += f'<form method="post"><button type="submit">{html.escape(form)}</button></form>'
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>{html.escape(title)} · Fare Watch</title>
<style>body{{font:17px/1.5 "Helvetica Neue",Helvetica,Arial,sans-serif;max-width:560px;margin:48px auto;padding:0 20px;color:#16181d}}
h1{{font-size:1.5rem}}a{{color:inherit}}button{{font:inherit;font-weight:600;min-height:44px;padding:0 20px;border-radius:4px;
border:1px solid #ffc916;background:#ffc916;cursor:pointer}}</style></head>
<body><h1>{html.escape(title)}</h1>{body}<p><a href="{html.escape(page_url())}">Open Fare Watch</a></p></body></html>"""
