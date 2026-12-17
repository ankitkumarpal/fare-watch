# Fare Watch

Compare flight prices and get the lowest fare every day, by email and on your phone, until you stop it.
It runs entirely on GitHub: a web page (GitHub Pages) and a daily job (GitHub Actions). There is no server to pay for.

## Set it up once

1. **Get a flight-price key.** Create a free account at [serpapi.com](https://serpapi.com/users/sign_up) and copy the API key. The free plan covers 250 searches a month.
2. **Add the key.** In this repository open **Settings → Secrets and variables → Actions → New repository secret**. Name it `SERPAPI_KEY` and paste the key.
3. **Turn on the page.** Open **Settings → Pages**, choose **Deploy from a branch**, then branch `main` and folder `/docs`. The address appears there after a minute.
4. **Phone alerts (optional).** Install the [ntfy app](https://ntfy.sh), subscribe to a topic with a long, hard-to-guess name, and add that name as a second secret called `NTFY_TOPIC`. Anyone who knows the topic name can read the alerts.

Emails need no setup. GitHub sends them to the address in your [notification settings](https://github.com/settings/notifications), as long as email is on for "Participating".

## Use it

- **Connect once:** the first time you search on a device, the page asks for a GitHub access token. Follow the three steps it shows. Choose only this repository; the one permission it needs, Issues (read and write), is already filled in. The token stays in that browser. To connect another browser, press **Copy token for another browser** at the bottom of the page and paste it there.
- **Search:** fill in the trip and press **Compare prices**. The fares appear on the page in about a minute.
- **Stop:** press **Stop alerts** on the page, or reply `stop` to any alert email. **Restart alerts** turns them on again.
- **Check now:** comment `check` on the trip's issue.

Behind the scenes, each trip is one GitHub issue. Open means daily alerts are on, closed means they are off. Alerts also stop by themselves once the departure date has passed.

## Good to know

- **This repository is public, so anyone can see the routes, dates and prices you track.** Your email address, price key and phone topic are not shown.
- Only the repository owner can start or stop trips. To allow others, add a repository variable `FLIGHT_USERS` with their GitHub names, separated by commas. The page lists only the owner's trips.
- The daily check is set for 02:37 UTC (08:07 in India), with a second run at 06:37 UTC for anything the first one missed. GitHub can start scheduled jobs late. Change the times in `.github/workflows/daily.yml`.
- A daily alert uses about 35 searches a month: one a day, plus one or two to compare sellers on the first check and whenever the price reaches a new low.
- GitHub switches schedules off after 60 days without activity in the repository. Daily alerts count as activity, and starting a new trip switches the schedule back on.
- Fares come from Google Flights through SerpApi and can change before you book.

## How it fits together

| Path | What it does |
|---|---|
| `docs/` | The web page |
| `tracker/flights.py` | Checks prices, compares sellers, sends alerts |
| `.github/workflows/request.yml` | Runs when a trip is created, reopened, closed or replied to |
| `.github/workflows/daily.yml` | Runs every day |
| `data/watches.json` | Saved trips and price history |
| `tests/` | `python3 -m unittest discover -s tests` |

To preview the page with sample data: `python3 -m http.server --directory docs`.
