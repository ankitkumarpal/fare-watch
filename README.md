# Fare Watch

Compare flight prices and get the lowest fare every day, by email and on your phone, until you stop it.
The code and the daily price check run on GitHub. The page and its small server run on Vercel's free plan, so nobody has to sign in to use the page.

**Open it: [fare-watch-one.vercel.app](https://fare-watch-one.vercel.app)**

## Set it up once

1. **Get a flight-price key.** Create a free account at [serpapi.com](https://serpapi.com/users/sign_up) and copy the API key. The free plan covers 250 searches a month.
2. **Add the key.** In this repository open **Settings → Secrets and variables → Actions → New repository secret**. Name it `SERPAPI_KEY` and paste the key.
3. **Turn on the page.** Sign in to [Vercel](https://vercel.com/new) with GitHub and import this repository. Before you press **Deploy**, add an environment variable named `FARE_WATCH_TOKEN`. Its value is a [GitHub token](https://github.com/settings/personal-access-tokens/new?name=Fare+Watch+server&expires_in=365&issues=write) that can reach only this repository, with Issues set to read and write. It is stored on the server once; browsers never need it. Replace it when it expires, after a year.
4. **Phone alerts (optional).** Install the [ntfy app](https://ntfy.sh), subscribe to a topic with a long, hard-to-guess name, and add that name as a second secret called `NTFY_TOPIC`. Anyone who knows the topic name can read the alerts.

Emails need no setup. GitHub sends them to the address in your [notification settings](https://github.com/settings/notifications), as long as email is on for "Participating".

## Use it

- **Search:** fill in the trip and press **Compare prices**. The fares appear on the page in about a minute.
- **Find the cheapest day:** choose **Date range** and give a start and end date, up to 60 days. The page shows the lowest price for each day, and the flights on the cheapest one. Date ranges are for one-way trips.
- **Stop:** press **Stop alerts** on the page, or reply `stop` to any alert email. **Restart alerts** turns them on again.
- **Check now:** comment `check` on the trip's issue.

Behind the scenes, each trip is one GitHub issue. Open means daily alerts are on, closed means they are off. Alerts also stop by themselves once the departure date has passed.

## Good to know

- **This repository is public, so anyone can see the routes, dates and prices you track.** Your email address, price key and phone topic are not shown.
- **The page has no login, so anyone with its address can start searches and stop alerts.** To protect the monthly search allowance, it runs at most 5 daily alerts at once (a date range counts as two) and starts at most 10 searches a day. Change the limits at the top of `api/trips.py`.
- The daily check is set for 02:37 UTC (08:07 in India), with a second run at 06:37 UTC for anything the first one missed. GitHub can start scheduled jobs late. Change the times in `.github/workflows/daily.yml`.
- A daily alert uses about 45 searches a month: one a day, plus repeats when Google sends an empty answer (up to two a day), and one or two to compare sellers on the first check and at each new low. A date range uses about twice as many: one search for all the days, and one for the flights on the cheapest day.
- GitHub switches schedules off after 60 days without activity in the repository. Daily alerts count as activity, and starting a new trip switches the schedule back on.
- Fares come from Google Flights through SerpApi and can change before you book.

## How it fits together

| Path | What it does |
|---|---|
| `site/` | The web page |
| `api/trips.py` | The small server that starts, lists and stops trips |
| `docs/` | Forwards the earlier GitHub Pages address to the new one |
| `tracker/flights.py` | Checks prices, compares sellers, sends alerts |
| `.github/workflows/request.yml` | Runs when a trip is created, reopened, closed or replied to |
| `.github/workflows/daily.yml` | Runs every day |
| `data/watches.json` | Saved trips and price history |
| `tests/` | `python3 -m unittest discover -s tests` |

To preview the page with sample data: `python3 -m http.server --directory site`.
