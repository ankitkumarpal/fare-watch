"""Sign-in with Google.

  GET     who is signed in, and the Google client ID the page needs for its button
  POST    sign in with the credential Google gave the page
  DELETE  sign out
"""

import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1]))
from server import core  # noqa: E402


def who(person):
    return {"name": person["name"], "email": person["email"]} if person else None


class handler(core.Handler):
    def do_GET(self):
        self.answer(lambda headers: {"client_id": core.google_client_id(),
                                     "setup_problem": core.client_id_problem(),
                                     "person": who(core.signed_in(self.headers))})

    def do_POST(self):
        def sign_in(headers):
            person = core.verify_google(self.read_json().get("credential"))

            def remember(accounts):
                known = accounts.get(person["account"], {})
                if known.get("email") == person["email"] and known.get("name") == person["name"]:
                    return False
                accounts[person["account"]] = {"email": person["email"], "name": person["name"],
                                               "since": known.get("since") or datetime.now(timezone.utc).date().isoformat()}
                return True

            core.update_private("accounts.json", remember, "Remember who signed in")
            headers.append(("Set-Cookie", core.session_cookie(person)))
            return {"person": who(person)}
        self.answer(sign_in)

    def do_DELETE(self):
        def sign_out(headers):
            headers.append(("Set-Cookie", core.ended_cookie()))
            return {"person": None}
        self.answer(sign_out)
