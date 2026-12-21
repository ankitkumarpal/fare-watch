# Fare Watch

Compare flight prices and get the lowest fare every day by email, until you stop it.
Anyone can sign in with Google and keep their own trips. The code and the daily price check run on GitHub; the page and its small server run on Vercel's free plan.

**Open it: [fare-watch-one.vercel.app](https://fare-watch-one.vercel.app)**

## Set it up once

1. **Get a flight-price key.** Create a free account at [serpapi.com](https://serpapi.com/users/sign_up) and copy the API key. The free plan covers 250 searches a month.
2. **Add the key.** In this repository open **Settings → Secrets and variables → Actions → New repository secret**. Name it `SERPAPI_KEY` and paste the key.
3. **A private store.** Create a private repository named `fare-watch-accounts` with a file `secret.json` holding `{"key": "<64 random hex characters>"}`. The server keeps people's names and email addresses there, never in this public repository.
4. **The server's GitHub token.** Create a [fine-grained token](https://github.com/settings/personal-access-tokens/new?name=Fare+Watch+server&expires_in=365&issues=write&contents=write) for both repositories, with Issues and Contents set to read and write. Replace it when it expires, after a year.
5. **Google sign-in.** In [Google Cloud](https://console.cloud.google.com/auth/clients), create an OAuth client of type *Web application*, with the page's address (for example `https://fare-watch-one.vercel.app`) as an authorised JavaScript origin, and publish the app. Only the client ID is needed.
6. **Sending emails.** Turn on 2-Step Verification for a Gmail account and create an [app password](https://myaccount.google.com/apppasswords). Alerts are sent from that address. Whoever signs in with it is the owner: they also see trips from before sign-in existed, and only the overall limits apply to them.
7. **Turn on the page.** Import this repository in [Vercel](https://vercel.com/new) and add these environment variables: `FARE_WATCH_TOKEN` (step 4), `GOOGLE_CLIENT_ID` (step 5), `GMAIL_ADDRESS` and `GMAIL_APP_PASSWORD` (step 6). If the page is not at fare-watch-one.vercel.app, also add a repository variable `PAGE_URL` here and in Vercel, ending in `/`.
8. **Phone alerts (optional).** Install the [ntfy app](https://ntfy.sh), subscribe to a topic with a long, hard-to-guess name, and add that name as a secret called `NTFY_TOPIC`. This covers only trips from before sign-in existed.

## Use it

- **Sign in** with Google. Everyone sees only their own trips.
- **Search:** fill in the trip and press **Compare prices**. The fares appear on the page in about a minute.
- **Find the cheapest day:** choose **Date range** and give a start and end date, up to 60 days. The page shows the lowest price for each day, and the flights on the cheapest one. Date ranges are for one-way trips.
- **Stop:** press **Stop alerts** on the page, or **Stop these alerts** in any alert email. **Restart alerts** turns them on again.

Behind the scenes, each trip is one GitHub issue. Open means daily alerts are on, closed means they are off. The issue names the person only by an account code. After each check, GitHub Actions asks the page's server to email the result; the server also does this once a day at 09:20 UTC in case a request was missed. Alerts also stop by themselves once the departure date has passed.

## Good to know

- **This repository is public, so anyone can see the routes, dates and prices people track.** Names, email addresses, the price key and the Gmail password are not stored here.
- **Everyone shares the 250 free searches a month.** To protect them, the server runs at most 5 daily alerts at once for everyone together (a date range counts as two), 2 per person, and starts at most 10 searches a day, 3 per person. Change the limits at the top of `api/trips.py`.
- The daily check is set for 02:37 UTC (08:07 in India), with a second run at 06:37 UTC for anything the first one missed. GitHub can start scheduled jobs late. Change the times in `.github/workflows/daily.yml`.
- A daily alert uses about 45 searches a month: one a day, plus repeats when Google sends an empty answer (up to two a day), and one or two to compare sellers on the first check and at each new low. A date range uses about twice as many: one search for all the days, and one for the flights on the cheapest day.
- GitHub switches schedules off after 60 days without activity in the repository. Daily alerts count as activity, and starting a new trip switches the schedule back on.
- Fares come from Google Flights through SerpApi and can change before you book.

## How it fits together

| Path | What it does |
|---|---|
| `site/` | The web page |
| `api/session.py` | Sign-in with Google |
| `api/trips.py` | Starts, lists and stops a person's trips |
| `api/notify.py`, `server/mail.py` | Email each person their results |
| `api/stop.py` | The stop link in emails |
| `server/core.py` | Shared server code: sign-in sessions and the private store |
| `docs/` | Forwards the earlier GitHub Pages address to the new one |
| `tracker/flights.py` | Checks prices, compares sellers, sends alerts |
| `.github/workflows/request.yml` | Runs when a trip is created, reopened, closed or replied to |
| `.github/workflows/daily.yml` | Runs every day |
| `data/watches.json` | Saved trips and price history |
| `tests/` | `python3 -m unittest discover -s tests` |

To preview the page with sample data: `python3 -m http.server --directory site`.
