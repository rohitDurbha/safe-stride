# SafeStride

Live site: https://safe-stride-seven.vercel.app (the React app and, under `/api`, the Flask backend)

SafeStride suggests safer walking routes around Oakland, San Francisco and San Jose by weighting streets with crime data and community reports. The frontend is a Vite and React app, and the backend is a Flask server that talks to MongoDB and Gemini.

## What it does

- Finds a walking route between two addresses in one city that passes less reported crime than the plain shortest path, while never asking you to walk more than one and a half times as far.
- Scores the walk for the time of day, so a night route leans harder on night time incidents and on streets OpenStreetMap marks as lit.
- Shows a heatmap of where crime clusters in each city, counted over every record in the dataset in block sized cells, together with the newest reports people file in the app.
- Lets a signed in user speak or type an incident report, which is classified into an Oakland crime category, added to the map right away and emailed to the emergency contact saved on their account.

## Project layout

| Path | What lives there |
| --- | --- |
| `src/` | The React app, with the map screen in `src/components/MapScreen.tsx`, API calls in `src/api` and small tested helpers in `src/lib` |
| `backend/app.py` | The Flask app, which loads the street graph, replays crimes and reports from MongoDB and serves `/safe_path` and `/heatmap_data` |
| `backend/accounts.py`, `backend/reports.py` | Sign up, log in, profile and incident report routes |
| `backend/cities.py`, `backend/city_runtime.py` | The covered cities, and loading one when someone first needs it |
| `backend/city_crimes.py`, `backend/sj_addresses.py` | The daily San Francisco and San Jose police data import, and placing San Jose's block addresses |
| `backend/report_feed.py` | Brings newly saved reports into the street scores of every running copy of the backend |
| `backend/routing.py`, `backend/street_graph.py` | Street scoring, the safer route search and the packed Oakland walking graph |
| `backend/report_classifier.py`, `backend/keyword_classifier.py` | Gemini classification of spoken reports with an offline keyword fallback |
| `backend/seed_crimes.py` | Loads `backend/crime_rate.csv` into a local MongoDB for the end to end tests |
| `backend/tests` | Pytest suites, with the end to end tests in `backend/tests/e2e` |
| `api/index.py` | The Vercel entry point that serves the backend under `/api` |
| `.github/workflows` | CI, the Vercel deploy, the daily live check and the log reader |
| `.github/scripts` | The live site probe and the read only Atlas check |

## Local setup

You will need Node.js 20.19 or newer (Vite 8 needs it) for the frontend and Python 3.10 or newer for the backend.

### Frontend

```sh
npm install
cp .env.example .env   # optional, set VITE_API_URL to use a backend other than 127.0.0.1:5000
npm run dev
```

Run the frontend tests with `npm test`. They use Vitest and need no backend settings.

### Backend

```sh
cd backend
python -m venv .venv
source .venv/bin/activate
pip install -r requirements-dev.txt
cp .env.example .env   # then fill in the values described below
python app.py
```

The backend reads its settings from `backend/.env`, which git ignores so your credentials stay on your machine. The table below lists every setting and whether the server needs it to start.

| Variable | Required | Purpose |
| --- | --- | --- |
| `MONGO_URI` | Yes | MongoDB Atlas connection string, including the database name |
| `SECRET_KEY` | Yes | Long random string used to sign login tokens |
| `JWT_EXPIRATION` | No | Login token lifetime in seconds, which defaults to 2592000 (30 days). `/api/me` hands out a fresh token on every visit, so only a device left unused that long has to sign in again |
| `GOOGLE_API_KEY` | No | Google AI Studio key for the incident classifier, and reports are classified with keyword rules when it is empty |
| `GEMINI_MODEL` | No | Gemini model for the incident classifier, which defaults to the free tier `gemini-3.1-flash-lite` |
| `GEMINI_DAILY_REQUESTS`, `GEMINI_MINUTE_REQUESTS`, `GEMINI_DAILY_TOKENS` | No | How much of the Gemini free tier the app may spend, which defaults to 200 requests a day, 10 a minute and 300,000 tokens a day |
| `REPORTS_PER_HOUR`, `REPORTS_PER_DAY`, `EMAILS_PER_ADDRESS_PER_HOUR`, `EMAILS_PER_ADDRESS_PER_DAY`, `SIGNUPS_PER_IP_PER_HOUR`, `SIGNUPS_PER_IP_PER_DAY`, `LOGIN_FAILURES_PER_15_MIN`, `LOGIN_FAILURES_PER_DAY`, `LOGIN_FAILURES_PER_IP_PER_15_MIN`, `LOGIN_FAILURES_PER_IP_PER_DAY` | No | Abuse limits shared by every running copy of the backend, which default to 5 reports an hour and 20 a day per account, 3 emails an hour and 10 a day per address, 5 accounts an hour and 20 a day per network address, 10 failed logins in 15 minutes and 50 a day per email, and 30 in 15 minutes and 200 a day per network address (see Limits on reports and email) |
| `SMTP_HOST`, `SMTP_PORT` | No | Outgoing mail server, which defaults to Gmail on port 587 |
| `SMTP_USER`, `SMTP_PASSWORD` | No | Mail account and app password for emergency contact alerts, and alerts are skipped when either one is empty |
| `SMTP_SENDER` | No | Display address for alerts, which falls back to `SMTP_USER` |
| `STREET_GRAPH_PATH` | No | Where the cached Oakland walking graph is stored, which defaults to `backend/cache/oakland_walk.npz` |
| `CRIME_INDEX_PATH` | No | Where the crimes matched to streets are stored, which defaults to `backend/cache/oakland_crime_index.pkl.gz`. Without the file the server reads every crime from MongoDB on start |

If `MONGO_URI` or `SECRET_KEY` is missing, the server stops right away with a message that names each missing variable, so you never wait for the Oakland street graph to download only to hit a configuration error. It also refuses placeholder secrets such as `dev_key`, and you can generate a proper one with this command.

```sh
python -c "import secrets; print(secrets.token_urlsafe(48))"
```

The first start downloads the Oakland walking graph from OpenStreetMap, which takes a few minutes, and saves a packed copy to `backend/cache/oakland_walk.npz`. The file holds only plain numpy arrays (no pickle), so every later start reads it in a few milliseconds, and routes are found with a small Dijkstra search over those arrays, so the server does not need networkx. Building it needs the packages in `backend/requirements-build.txt` (osmnx and geopandas), which `requirements-dev.txt` already includes, and you can build it ahead of time with `python street_graph.py` from the `backend` folder. The server itself only needs `backend/requirements.txt`. After the graph exists, `python crime_index.py` matches every crime in `crime_rate.csv` to its nearby streets and saves `backend/cache/oakland_crime_index.pkl.gz`, so later starts skip reading the crimes from MongoDB and the spatial query. The deploy builds it on every run. `python startup_profile.py` prints how long each part of a start takes, and a running server reports its own startup phases at `/health` (`/api/health` on the live site).

## Tests

There are four layers of tests, and CI runs all of them on every push and pull request through `.github/workflows/ci.yml`.

### Frontend

`npm test` runs the Vitest suites next to the code they cover, such as `src/lib/mapSetup.test.ts` for the route query, `places.test.ts` for paced address search and `routes.test.tsx`, which renders every page. CI also runs `npm audit --audit-level=high`, `npm run lint`, both TypeScript projects and `npm run build`.

### Backend unit tests

```sh
cd backend
python -m pytest
```

These tests cover routing, the street graph cache, the classifier, the account and report routes and the deploy scripts. They use fake Gemini clients and in memory collections, so they never touch the network or a real database.

### End to end tests on a throwaway MongoDB

The `backend-e2e` CI job starts a `mongo:7` service that lives only as long as the job, seeds it from `backend/crime_rate.csv` and runs `python -m pytest -m e2e`. The tests import the app through `api/index.py` exactly as Vercel does, but with a small downtown street grid instead of the full Oakland graph so the run stays fast and offline. They replay every API probe from the live check, ask for a night route, read the heatmap, sign up, log in, update the profile and file a report that has to come back classified, saved and visible on the heatmap. Gemini and email are switched off, so the keyword rules classify the report and no mail leaves the runner. To run them locally, start any MongoDB on your own machine and point the tests at it.

```sh
docker run --rm -d -p 27017:27017 mongo:7
cd backend
python seed_crimes.py mongodb://localhost:27017/safestride_e2e
E2E_MONGO_URI=mongodb://localhost:27017/safestride_e2e python -m pytest -m e2e
```

`seed_crimes.py` replaces the crimes collection it is given, so it refuses every address that is not on your own machine, including any `mongodb+srv` or Atlas address.

### Live services

The `atlas-check` CI job uses the `MONGO_URI` secret only to ping the cluster, list its collections and read estimated counts of `crimes`, `users` and `incident_reports`. It never writes, never prints the connection string, and fails when Atlas cannot be reached or the crimes collection is empty, so an expired password or a removed network rule shows up before the next deploy.

The Gemini smoke test sends one sample report to the real Gemini API. It only runs when you ask for it with `python -m pytest -m live` and `GOOGLE_API_KEY` is set, and CI runs it with the repository secret after the unit tests pass. It calls Gemini without the keyword fallback, so a bad key, a retired model name or an exhausted quota shows up as a failure instead of a silent switch to keywords. Both live jobs are skipped when the secrets are not available to the run, such as on pull requests from forks.

### Browser check of the live site

`.github/scripts/browser_check.py` opens the live site in headless Chromium the way a visitor would. On a phone sized screen it waits for the map and its tiles, checks that nothing is wider than the screen, picks Oakland City Hall and Lake Merritt in the directions card, asks the real backend for a daytime route and waits for the route card and the drawn line, then turns on the heatmap and waits for its hotspots. On a desktop sized screen it opens the sign in page, the profile page without an account (which should send you to sign in) and an unknown path. An uncaught error, a console error, a failed request to the site or a map with no working tiles fails the run. The two address suggestions are answered by the check itself, so it never sends searches to the public Nominatim server, and nothing it does writes to the database. The deploy workflow runs it after every deploy and the Live check workflow runs it every morning. To run it yourself:

```sh
pip install -r .github/scripts/requirements-browser.txt
python -m playwright install chromium
python .github/scripts/browser_check.py https://safe-stride-seven.vercel.app
```

## Hosting

Everything runs on one free Vercel project with no payment method attached. The React app is served as static files, and the Flask backend runs as a Python function at `/api` (`api/index.py`), so the browser calls the same site and only the backend ever sees a secret. Every push to `main` runs `.github/workflows/deploy.yml`, which tests the backend and the frontend, downloads and packs the Oakland street graph (cached between runs), matches the crimes to its streets, prints a cold start profile, deploys with `vercel deploy --prod`, checks that the page loads, and asks the live backend for a walking route in downtown Oakland, then runs `.github/scripts/live_check.py` against every endpoint and walks through the site in a browser with `.github/scripts/browser_check.py`. The Live check workflow runs both every morning and from the Actions tab. Every request it sends is read only or must be refused, so it never writes to the database.

| Repository secret | Purpose |
| --- | --- |
| `VERCEL_TOKEN` | Vercel token for the deploy |
| `MONGO_URI`, `SECRET_KEY` | Required by the backend, so the deploy stops when either is missing |
| `GOOGLE_API_KEY`, `SMTP_USER`, `SMTP_PASSWORD` | Optional, passed to the function when present |
| `VITE_CARTO_API_KEY` | Optional CARTO basemaps key for the Minimal map style. It is built into the page, so restrict it to the site's host in the CARTO dashboard. Free for non-commercial use up to 5 million tile requests a month |

These values are handed to the function as runtime settings, so none of them is ever built into the browser code. The `VITE_` settings are `VITE_API_URL`, which is the public path `/api`, and the CARTO key, which every tile request shows anyway. `.vercelignore` keeps every `.env` file out of the upload.

MongoDB Atlas has to accept connections from anywhere (`0.0.0.0/0` under Network Access), because Vercel functions have no fixed IP address. Each request to `/api` shows up in the Runtime Logs of the Vercel project. The Site logs workflow in the Actions tab prints recent backend errors and any requests probing for files such as `/.env`, without opening the dashboard.

## How routes are chosen

The routing code lives in `backend/routing.py`. Each crime in the dataset, and each report people send through the app, adds risk to the streets around it. The risk fades smoothly over about 120 m, so streets right next to a hotspot score highest and the next block over scores a little. Each crime's weight depends on how dangerous it is for someone on foot (a robbery counts far more than a car break-in), how recent it is (older incidents fade with a 90 day half-life but never disappear), and whether it happened in the same part of the day as the walk.

The cost of walking a street is its length plus 300 m for each unit of risk, and at night streets that OpenStreetMap marks as unlit cost more. A route may be at most 1.5 times as long as the plain shortest path. If the safest route is longer than that, the safety weight is halved until the route fits, so you always get the safest route that is still a sensible walk. The `/safe_path` response includes a `summary` with the distance, the detour compared with the shortest path, and how much less crime the route passes. Add `period=day` or `period=night` to override the time of day. The start is the typed starting point (`source`, or `start_lat` and `start_lon` when a suggestion is picked), and your current location is used only when the starting point is left empty.

Routes cover Oakland, San Francisco and San Jose, and both ends must be in the same city. Each end must be within 500 m of a street in that city (`MAX_ROUTE_SNAP_M`), and `/safe_path` answers 422 with an `outside_area` of `start` or `end` and a message the map can show when it is not. It also answers 422 when both ends land on the same corner or no walking path joins them. The map shows that message, and when the browser reports a location outside the covered cities it keeps the pin on the map as the start and says why. Before this, a start in another city was quietly moved to the nearest Oakland street and the app drew a route nobody asked for.

Reports are saved in MongoDB and replayed into the graph when the server starts, so they keep counting after a restart. Vercel can run several copies of the backend at once, each with its own street scores, so before a route is answered `backend/report_feed.py` reads the reports saved since the last look (at most every 5 seconds) and adds each one once. A report therefore counts toward everyone's routes within seconds, whichever copy received it. If MongoDB cannot be reached, routes and the crime hotspots keep working from memory, and the reports are picked up when it answers again. Deleting an account deletes its reports, and every copy takes them back off the streets by exactly the amounts they added. The copy that did the deleting does this before its next route, and the others do it within about 30 seconds, because each one checks every half minute which of its counted reports still exist. `/api/health` says whether the reports are loaded and how many count.

A report carries the position the device gives, and sending waits up to 5 seconds for one that is still coming. When there is none, only the map pin is known, so the report is saved without being drawn or scored, and the email tells the contact that the location is unknown and to call. Reports from outside Oakland are also saved and emailed but kept off the map.

## Where the crime data comes from

| City | Source | Covers | Position |
| --- | --- | --- | --- |
| Oakland | [CrimeWatch Maps Past 90-Days](https://data.oaklandca.gov/Public-Safety/CrimeWatch-Maps-Past-90-Days/ym6k-rx7a) | The last 90 days, refreshed daily | The block |
| San Francisco | [Police Department Incident Reports](https://data.sf.gov/d/wg3w-h783) (PDDL) | The last 90 days, refreshed daily | The nearest street corner, which is how the city protects privacy |
| San Jose | [Police Calls for Service](https://data.sanjoseca.gov/dataset/police-calls-for-service) (CC0) | The last 90 days, refreshed daily | The middle of the block, or the corner |

The three cities record crime in different ways, so `backend/city_crimes.py` turns every record into one format with Oakland's crime types. From there the scoring, the routes and the heatmap are the same code for every city.

Oakland files unexplained deaths under its homicide type, about nine in ten of those rows, so they are left out, as are recovered cars, warrants and other paperwork, and a case with several offences counts once. Oakland says a month can take up to 90 days to be complete, so its newest weeks are a little low. `backend/crime_rate.csv` is an older copy of the same data that tests and a first local start use.

San Francisco's follow-up and unfounded reports are left out, and an incident with several offences counts once, as the most serious one. San Jose publishes calls instead of crime reports, so only calls about a crime that ended in a report, an arrest or a citation count. Its addresses come without coordinates and are placed with the city's own [address ranges](https://data.sanjoseca.gov/dataset/address-range) and [street corners](https://data.sanjoseca.gov/dataset/street-intersections) (CC BY, City of San Jose). Because the sources differ, compare streets within a city and not one city with another.

The deploy workflow also runs every day to refresh every city. When a portal is down it keeps the last good data, and the live check fails when any city's newest record is more than 14 days old. San Jose starts a new file every January, which the import finds by itself in the city's catalog.

To run a city locally, build its files once from `backend` (Oakland builds itself on the first start).

```
python street_graph.py san-francisco
python city_crimes.py san-francisco
python crime_index.py san-francisco
```

## How reports are classified

When someone sends a spoken report, `backend/report_classifier.py` asks Gemini to match the transcript against the Oakland crime categories and keeps the answer with the highest confidence. If `GOOGLE_API_KEY` is not set, or the Gemini call fails, or the reply is not valid JSON, the backend falls back to the keyword rules in `backend/keyword_classifier.py`. Those rules check the most specific and serious categories first, so a report about someone pulling a gun to take a phone is filed as a robbery and a stolen car is not filed as petty theft. A report that matches no rule is saved as `UNKNOWN`, which means the app keeps working offline and in tests without any API key.

### Staying inside the Gemini free tier

The Gemini key is on the free tier, and `gemini-3.1-flash-lite` is free of charge there. Google publishes each model's free tier requests per minute, tokens per minute and requests per day only in the AI Studio dashboard, so the app keeps to conservative limits of its own until those numbers are confirmed. Every report is one request of at most about 600 input tokens (the route caps transcripts at 2,000 characters, and the sample report in the smoke test used 72 prompt and 91 output tokens), the reply is capped at 300 output tokens and thinking stays at the minimal level. Before each call `backend/gemini_budget.py` reserves a slot in the `api_usage` collection with one atomic MongoDB update, so every running copy of the Vercel function shares one allowance of 200 requests a day (reset at midnight Pacific, like Google's quota), 10 a minute and 300,000 tokens a day. A report that arrives once the allowance is spent is classified with the keyword rules instead of meeting a 429 error. Each call prints a line such as `Gemini tokens prompt=72 output=91 thinking=0 total=163 today=815/300000 tokens 5/200 requests` to the function log, and the Gemini smoke test prints the same counts in the CI log.

## Interface

The app is one full screen map in the style of Google Maps, built mobile first. Search sits in a floating bar at the top, and route details, the heatmap and voice reports live in a bottom sheet that can be dragged to a peek on phones and becomes a side panel on wider screens. Everything is monochrome, the map defaults to the detailed OpenStreetMap map (with business and building names) turned grey by a CSS filter, with CARTO's minimal Positron and Dark Matter styles as an option when the `VITE_CARTO_API_KEY` secret is set, and the whole interface follows the system light or dark setting. The design tokens live in `src/index.css` and the map screen in `src/components/MapScreen.tsx`.

## Limits on reports and email

Every report emails the contact saved on the reporting account, and anyone can type any address there, so without limits the app could be used to send a stream of messages to a stranger through its own mail account, or to flood the heatmap with fake reports. `backend/rate_limit.py` keeps counters in the same `api_usage` collection as the Gemini budget, one atomic MongoDB update per hourly or daily window, so every running copy of the Vercel function shares them and MongoDB deletes each window once it is over. An account may file 5 reports an hour and 20 a day, and the next one gets a 429 reply that says when to try again and to call 911 in danger. One address receives at most 3 emails an hour and 10 a day from the app, counting sign up notices and alerts from every account that names it, and a report past that limit is still saved but answers `contact_status: "limited"`, so the panel tells the reporter to call their contact. One network address may create 5 accounts an hour, and 10 failed logins in 15 minutes lock that email until the window ends, even for the right password. A network address is locked after 30 failures in 15 minutes across all accounts, a higher bar because a campus or office shares one address. Each limit can be changed with the setting listed under Backend.

## Built with

The frontend uses Vite, React, TypeScript, Tailwind CSS, a few shadcn and Radix components, Leaflet with OpenStreetMap or CARTO tiles, Nominatim for address search and the Web Speech API for spoken reports. The backend uses Flask, MongoDB Atlas, numpy and shapely for routing over an OpenStreetMap walking graph built with osmnx and networkx, and Gemini for report classification. Vercel hosts both halves and GitHub Actions tests and deploys them.

## Sign in

SafeStride uses one login system, the Flask backend's email and password sign up with JWT tokens, so the frontend needs no Firebase or other third party keys. The account routes live in `backend/accounts.py`. Emails are saved trimmed and in lowercase and matched in any letter case, so a phone that capitalizes the first letter cannot split one inbox into two accounts or fail a sign in, and accounts saved before this still sign in with any case. Sign up and profile updates refuse an account or contact email without one @, no spaces and a dot in the domain, and a new password needs at least 8 characters (older passwords still work). The sign in page shows the server's own message for a lockout or a refused form, and only says the email and password do not match when the server answered 401. Incident reports (`/report_audio` in `backend/reports.py`) need a login token, and the alert email goes to the emergency contact saved on that account rather than to any address the browser sends. Each report reply carries a `contact_status` of `notified`, `no_contact`, `alerts_off`, `limited` or `failed`, and `/api/alerts` says whether the server can send email at all, so the report panel warns people before they count on an alert that cannot leave. The live check prints that setting after every deploy and every morning.

A login token lasts 30 days, and `/api/me` sends back a fresh one every time the map or profile page opens or the tab comes back into view, so anyone who keeps using the app stays signed in. Only a 401 from the server signs someone out, never a failed or unreachable server. If a report is turned away because the sign in ran out, the panel keeps the text in session storage, asks them to sign in again and opens the report panel with that text once they are back.
