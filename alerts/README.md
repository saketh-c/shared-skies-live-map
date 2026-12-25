# Shared Skies Alerts

Shared Skies Alerts watches the public outdoor PurpleAir sensors in and around Dallas County every hour and
emails people, in English and Spanish, when the air near their Dallas County ZIP code may turn unhealthy
or a nearby sensor already shows it, and again when it improves. It is a new tool, built after August 1, 2026, in
this `alerts/` package, a GitHub Actions job, a few light API endpoints, and an Alerts tab in the existing map.
It does not use the map's model (`models/`, `pipeline/`) or its training data.

The numbers for the written report are in [`eval/REPORT_NUMBERS.md`](eval/REPORT_NUMBERS.md); every one is
written by a script from a JSON file. Anything that differs from the build spec is listed in
[`DIFFERENCES_FROM_SPEC.md`](DIFFERENCES_FROM_SPEC.md).

## How it works

1. **Data (offline, once).** Hourly PurpleAir history (`pm2.5_cf_1_a`, `pm2.5_cf_1_b`, `humidity`,
   `average=60`) for the outdoor sensors of eight North Texas counties, 2024-01-01 to 2026-11-30, and hourly
   Open-Meteo archive weather for each 0.1 degree cell that holds a sensor.
2. **Cleaning and correction.** An hour is dropped if either channel is missing, or if the channels differ by
   more than 5 µg/m³ and more than 61%, or (a rule the spec does not have, for sensors stuck at thousands of
   µg/m³) if either channel is above 1,000 µg/m³, the sensor's documented maximum range.
   PM2.5 = 0.524 × mean(A, B) − 0.0862 × RH + 5.75 (EPA's U.S.-wide
   correction, Barkjohn et al. 2021), with the sensor's humidity or, if it is missing, Open-Meteo's. Then EPA's
   NowCast and the 2024 AQI breakpoints (`aqi.py`, `features.py`).
3. **Forecast.** A LightGBM classifier gives the chance that the NowCast reaches orange (35.5 µg/m³) at some
   hour in the next 3 hours, from the sensor's last 12 hours, its neighbors within 2 and 10 km, upwind sensors,
   weather and time of day (`features.py`, shared by training and the hourly job). Isotonic regression
   calibrates it; the alert threshold maximises F2 on the validation months (`train.py`).
4. **Testing.** Train 2024-01-01 to 2025-12-31, validate 2026-01-01 to 2026-06-30, test 2026-07-01 to
   2026-11-30, with 20% of sensors held out. Methods are simulated hour by hour with the report's event,
   hit, lead-time and false-alarm definitions (`events.py`, `evaluate.py`), and `report.py` writes
   `eval/REPORT_NUMBERS.md`.
5. **Every hour** (`run_hourly.py`, run by `.github/workflows/alerts_hourly.yml`, which `timer.py` starts again
   about an hour after each run; see *Keeping it hourly* below): fetch the new hourly values (an hour counts
   as complete 6 minutes after it ends, when PurpleAir has it for every sensor) of the sensors the ZIP codes use, in and around Dallas County (the counts by county are in
   `eval/REPORT_NUMBERS.md`), and of their neighbors within 10 km, forecast for the sensors the ZIP codes use,
   and for each ZIP code decide:
   * **orange** if any of the ZIP's sensors has a chance at or above the threshold, or already reads orange
     (the sensor-first rule); **red** (or **purple**) if any already reads red (or purple);
   * the ZIP's sensors are those inside it or within 1.5 km; with none, the nearest sensor, plus a distance
     note when it is more than 2 km away (`static/zip_index.json`, built by `zips.py`; a sensor whose hours
     late in November 2026 failed the cleaning rules, all of them or most of those when the air was not clean,
     is left out);
   * a sensor more than 2 hours out of date is ignored; a ZIP with no current sensor shows "No current data";
   * after an alert, a pause: the ZIP's next one waits 6 hours, unless the air is worse than that alert said
     (orange now after only a chance of it, then red, purple, Hazardous) or a sensor shows bad air after the note
     that the alert is over. During the pause, someone whose emails so far said less than that (one failed, or went
     out in a milder hour, or they confirmed after it) still gets the air now;
   * one note that the alert is over (the "improving" note in the code), to those who were sent it, once every
     sensor of the ZIP has stayed below orange for 2 straight hours; for someone whose note failed, the runs of
     the next 6 hours try again, as long as no new alert has come;
   * the ZIP codes with the worst air come first, in case the hour's time or emails run out;
   * the key (zip, level, hour) makes reruns harmless: an email that went out is never sent again, and a rerun
     sends only what is missing;
   * time limits keep a slow PurpleAir, Open-Meteo, Claude or Resend from holding the job past its 20 minutes: the
     PurpleAir fetch starts no sensor after 5 minutes and does not repeat a request that timed out (after 30
     seconds), so it ends within about 7 minutes; its sensors take turns, the ZIP codes' own before their
     neighbors, so the ZIP codes' sensors that a fetch cut short skipped come first the next hour, and a sensor
     that fails every hour takes only its turn; the neighbors, which only feed the forecast, get only the time the
     ZIP codes' sensors leave, so while those fill the 5 minutes (PurpleAir slow, or a few of them failing slowly
     every hour) no neighbor is read; the hour's calls to Claude, and its emails, each stop after 5 minutes in
     all, and none starts once the run has taken 11 minutes (later messages use the fixed templates, later emails
     count as failed), so the run ends within about 13 minutes;
   * a run whose fetch failed or was cut short, in which no sensor the ZIP codes use is current, or whose model
     could not be used still handles every ZIP code with the readings already stored (without forecast alerts if
     the model failed), then exits with an error so GitHub marks it failed; a run in which an email could not be
     sent does the same, and its log says why in Resend's own words (its error code, never an address).
6. **Messages** (`messages.py`). Claude (`ALERTS_LLM_MODEL`, default `claude-haiku-5-5`) gets only the place
   label, the level and a trend phrase, and is asked for two short, calm sentences in English and Spanish
   with placeholders instead of numbers. Code checks the reply (valid JSON, no digits or numbers in words,
   allowed placeholders only, 45 words or fewer, English Flesch-Kincaid grade 8 or lower, no banned words, the
   right level and language, usted in Spanish, no dashes or markup; the full list is in
   `DIFFERENCES_FROM_SPEC.md`); any failure uses the fixed template (`templates.py`). Every attempt is logged to
   `alert_messages`. Two cases never ask Claude and have a fixed sentence: a forecast that ended without orange
   air ("The air in West Dallas did not reach orange."), and Hazardous air.
7. **Email** (`email_render.py`, sent by `emailer.py` through Resend), HTML and plain text, short enough to read
   at a glance. From top to bottom:
   * what it is and for where ("Air alert for West Dallas (Home)"), then the news as a headline: "25% chance the air
     becomes unhealthy for sensitive groups by 5 PM" over a bar as long as the chance, with the air now and the
     possible color below it; "The air is unhealthy now" inside a frame in the level's AQI color; or "The air alert
     is over";
   * one button, to the Alerts tab (bad air now: under what to do);
   * what to do, one line per reader ("Asthma: follow your action plan, ..."), shortened from EPA's guide, and
     "Trouble breathing? Call 911.";
   * a box with the checked sentences, how far away the closest sensor is and whether AI wrote them (alert over:
     straight under the headline, because there these sentences are the news);
   * links to EPA's full advice and to unsubscribe.

   Someone who chose both languages gets the whole English email and below it, under a band that says "Español",
   the whole email again in Spanish, with its own bar, button and links. Every unsubscribe address, the visible link and the `List-Unsubscribe` header,
   opens a page with one button, and only the `POST` that this button (or a mail program's own button) sends
   deletes the subscription. The Spanish button opens the site in Spanish; the English one opens it in
   the language that browser used last (English the first time). Dry run by default.
8. **Sign-up and status** (`api.py`, mounted in `backend/main.py`): database and email only, no model.
   * `POST /api/alerts/subscribe`: email, 1 to 3 Dallas County ZIP codes with labels, language, level, 18+; a
     honeypot field; at most 5 sign-ups per IP per hour, 30 an hour in all, and 50 in any 24 hours; a confirmation
     email, and nothing else until confirmed. Someone who lost that email can sign up again an hour later for a new
     one, then once a day. A sign-up with an address that is already confirmed changes nothing and sends an
     "already signed up" email instead (the first an hour after confirming, then at most one a day), so nobody
     else can change someone's alerts. An email that could not be sent does not count for these waits. Spellings that reach one inbox (a `+tag`, and at Gmail dots) count as one
     address. Sign-up is open only when its email would really go out (dry run off, Resend set up, and either
     email going to every subscriber from our own domain or the address being the test inbox); otherwise the API
     answers 503 and the tab says "Sign-up is not open yet". While email goes only to a test inbox that is set,
     that answer shows that an address is not the test inbox, so it comes only after the sign-up limits, and the
     try counts toward them.
   * `GET` and `POST /api/alerts/confirm?token=`: the `GET` (the link in the email) confirms nothing by itself; its
     page sends the `POST` that does, at once in a browser and with a button where JavaScript is off.
   * `GET` and `POST /api/alerts/unsubscribe/one-click?token=` (the address in every email: `GET` shows one button
     and deletes nothing, `POST` deletes the row at once); `GET` and `POST /api/alerts/unsubscribe?token=` (the
     link of alert emails sent before December 25, 2026: deletes the row at once). A link whose subscription is
     already gone says "This link is no longer in use".
   * `GET /api/alerts/status` (cached 5 minutes), `GET /api/alerts/replay/{event_id}`.
   * `GET /api/alerts/admin/summary` and `/admin/messages` with `Authorization: Bearer <ADMIN_TOKEN>`.
9. **Alerts tab** (`frontend/src/components/alerts/`): status per ZIP, the sign-up form, and replay mode
   (`?replay=<event_id>`) for the video. Replay times are the end of each hour, when its reading was complete
   (as with the live tab's "Since" time); the replay files keep each hour's start in `time_local` and
   `time_utc`. The Spanish tab says ICA (Índice de Calidad del Aire) where the English says AQI. Status and
   replay requests give up after 90 seconds, show "not available right now" with a Try again button, and
   keep retrying in the background; a status already on screen stays there when a later request runs out
   of time.

### Privacy

We keep an email address (encrypted with Fernet) and its peppered SHA-256 hash (to find duplicates), the ZIP
codes and their labels, the language and level, the 18+ answer, two random tokens and timestamps, and for each
alert email which alert it was, when it was sent, whether it went out and Resend's id for it, so that nobody gets
one twice or misses one. Unsubscribing cuts that record's link to the person. No names, street addresses,
coordinates or health information. IP addresses are kept only as peppered hashes for the
sign-up limit, blanked after about an hour (at the next sign-up the limits count after the hour, and by the
hourly job); the time of each sign-up, with no IP or address, is kept for a day for the daily limit. The web
server's access log has the confirm and unsubscribe tokens blanked out, and the hourly job's GitHub Actions
logs, which are public, never show an email address. Unsubscribing deletes the row immediately; sign-ups
never confirmed are deleted 7 days after their last confirmation email (by the next accepted sign-up or the
hourly job).

## Running it

Python 3.12. From the repository root:

```bash
python -m venv .venv-alerts && . .venv-alerts/bin/activate
pip install -r alerts/requirements.txt
python -m nltk.downloader cmudict       # the readability check's dictionary (textstat)
cp alerts/.env.example alerts/.env      # fill in what you need; never commit it
set -a; . alerts/.env; set +a
```

Without the CMU Pronouncing Dictionary the readability check cannot run, so every message Claude writes
fails it and the fixed template is used; the hourly workflow installs it on every run. If the download fails
with a certificate error on a Mac, run it as
`SSL_CERT_FILE=$(python -c "import certifi; print(certifi.where())") python -m nltk.downloader cmudict`.

Phase 1 (offline; each step caches what it downloads in `alerts/data/`, which git ignores):

```bash
python -m alerts.sensors          # sensor list (one PurpleAir call) and the history quote
python -m alerts.download         # prints the quote; spends nothing
python -m alerts.download --approved   # approval gate 1: the history download (resumes if stopped)
python -m alerts.weather          # Open-Meteo archive for the training cells
python -m alerts.dataset          # panel, training table, eval/dataset_summary.json
python -m alerts.zips             # static/zip_index.json and its frontend copy (needs the panel)
python -m alerts.map_area         # the area the Alerts tab outlines on the map (frontend/src/data/alerts_area.json)
python -m alerts.train            # models/forecast_v1*, eval/training.json, eval/training_curve.png
python -m alerts.evaluate         # eval/evaluation.json, charts, replay/*.json, eval/message_cases.json
python -m alerts.message_test     # needs ANTHROPIC_API_KEY: the 200-message test
python -m alerts.report           # eval/REPORT_NUMBERS.md
```

The hourly engine and the demo alert:

```bash
python -m alerts.run_hourly
python -m alerts.run_hourly --force-test-alert 75212     # one sample alert to ALERTS_TEST_INBOX only
```

The web API and the scripts use a local SQLite file, `alerts/data/alerts.db`, when `DATABASE_URL` is unset. A
normal hourly run needs `DATABASE_URL` set (in GitHub Actions nothing else would persist between runs); to try it
locally, set `DATABASE_URL=sqlite:///alerts/data/alerts.db`. When the model in `alerts/models/` is missing or
cannot be used, the hourly run still alerts from current readings, logs that forecast alerts are off, and exits
with an error. Without `PURPLEAIR_API_KEY` (but with `DATABASE_URL`) it does only its housekeeping: old rows
deleted and old IP hashes blanked.

Tests (offline: no keys, no email, no PurpleAir or Anthropic calls):

```bash
python -m pytest alerts/tests -q
TEST_DATABASE_URL=postgresql://localhost/postgres python -m pytest alerts/tests -q   # also on Postgres
python -m pytest -q               # the backend's own tests, with the alerts router mounted
cd frontend && npm test && npm run build
```

With `TEST_DATABASE_URL`, the storage and hourly-engine tests run a second time on that Postgres, each
in a fresh schema that is dropped afterwards. The GitHub Actions test workflow does this with a
throwaway Postgres 16 service.

## Environment variables

| Variable | Used by | What it is |
|---|---|---|
| `PURPLEAIR_API_KEY` | Actions, offline | PurpleAir READ key (history download, hourly fetch); without it the hourly job only does its housekeeping |
| `ANTHROPIC_API_KEY` | Actions, offline | Claude API key for the message sentences; without it every message uses the template |
| `ALERTS_LLM_MODEL` | Actions | model name, default `claude-haiku-5-5` |
| `RESEND_API_KEY` | Render, Actions | Resend API key |
| `ALERTS_FROM_EMAIL` | Render, Actions | sender, `Shared Skies Alerts <alerts@sharedskiesinitiative.org>` once the domain is verified; until then Resend's test sender, `Shared Skies Alerts <onboarding@resend.dev>`, which delivers only to the address the Resend account was made with (so that address must be `ALERTS_TEST_INBOX`) |
| `DATABASE_URL` | Render, Actions | Postgres connection string (Supabase); unset means local SQLite |
| `EMAIL_ENCRYPTION_KEY` | Render, Actions | Fernet key: `python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"` |
| `EMAIL_HASH_PEPPER` | Render, Actions | a long random secret for the email and IP hashes; must be the same in both places |
| `ADMIN_TOKEN` | Render | bearer token for the two admin endpoints |
| `PUBLIC_BASE_URL` | Render, Actions | the map app's own address, for links in emails (`https://shared-skies-initiative.vercel.app`). The links add `?tab=alerts&zip=...`, which only the app itself reads, so not `https://sharedskiesinitiative.org`, whose map page embeds the app without them |
| `ALERTS_API_BASE_URL` | Render, Actions | the backend, for confirm and unsubscribe links (`https://shared-skies-backend.onrender.com`); defaults to `PUBLIC_BASE_URL` |
| `ALERTS_DRY_RUN` | Render, Actions | `true` (default): print emails instead of sending; sign-up stays closed |
| `ALERTS_TEST_INBOX` | Render, Actions | with dry run off, the only address that gets email, and the only one that can sign up (with none set, nobody can) |
| `ALERTS_SEND_TO_SUBSCRIBERS` | Render, Actions | `false` (default); `true` only after the authors approve sending to subscribers (they did on December 24, 2026), which also opens sign-up to everyone |

`EMAIL_ENCRYPTION_KEY` and `EMAIL_HASH_PEPPER` must be identical on Render and in GitHub Actions, or the job
cannot read the addresses the API stored. Losing either makes the stored addresses unusable.

## Deploying

Nothing runs until the `si-alerts` branch is merged into `main`: Render and Vercel deploy from `main`, and
GitHub runs scheduled workflows only from the default branch.

1. **Database (Supabase, free).** Create a project. In *Project Settings, Database*, copy the connection string
   (the session pooler URI works from both Render and GitHub Actions; the direct connection is IPv6 only on
   the free plan, and neither can reach it) with the database password filled in. In the password, `@`, `/`
   and `%` must be percent-encoded (for example `@` as `%40`).
   Open the *SQL editor* and run `alerts/sql/schema_postgres.sql` (the code also creates missing tables on
   first use). It turns on row-level security for every table with no policies and revokes the `anon` and
   `authenticated` roles, so the public Supabase API cannot read anything; the backend and the job connect as
   the database owner through `DATABASE_URL`.
2. **Resend.** Create an account and an API key. Add the domain `sharedskiesinitiative.org` and create the DNS
   records Resend lists (SPF and DKIM, and the optional DMARC record) at the domain's DNS host; wait until
   Resend shows it verified. Until then use dry run, or Resend's test sender for the test inbox only.
3. **Render (backend).** In the service's *Environment* tab add `DATABASE_URL`, `EMAIL_ENCRYPTION_KEY`,
   `EMAIL_HASH_PEPPER`, `ADMIN_TOKEN`, `RESEND_API_KEY`, `ALERTS_FROM_EMAIL`, `PUBLIC_BASE_URL`,
   `ALERTS_API_BASE_URL`, `ALERTS_DRY_RUN=true`, `ALERTS_TEST_INBOX`. While dry run is on, the Alerts tab's
   sign-up says "Sign-up is not open yet": the API takes a sign-up only when its email would really be sent.
   Add them before the merge with *Save only* (the current backend reads none of them), and start a manual
   deploy (*Deploy latest commit*) right after the merge: this service does not deploy on its own, and until
   the new backend is live the Alerts tab reaches the old one, which has no alerts endpoints (the tab then
   says the air status is not available, and replays are not found).
   `backend/requirements.txt` gains only `cryptography` and `psycopg[binary]`; the alerts endpoints load no
   model. In *Settings*, check that the start command runs one process, as `render.yaml` does
   (`uvicorn backend.main:app --host 0.0.0.0 --port $PORT`, no `--workers`), and that `WEB_CONCURRENCY` is
   unset or `1`: the sign-up limits are exact only in one process.
4. **Vercel (frontend).** Nothing to set: the existing `/api` rewrite reaches the new endpoints. The merge
   deploys the Alerts tab.
5. **GitHub Actions.** In *Settings, Secrets and variables, Actions* add the secrets `PURPLEAIR_API_KEY`,
   `ANTHROPIC_API_KEY`, `RESEND_API_KEY`, `DATABASE_URL`, `EMAIL_ENCRYPTION_KEY`, `EMAIL_HASH_PEPPER`,
   `ALERTS_TEST_INBOX`, and the variables `ALERTS_FROM_EMAIL`, `PUBLIC_BASE_URL`, `ALERTS_API_BASE_URL`,
   `ALERTS_DRY_RUN` (`true` at first), `ALERTS_SEND_TO_SUBSCRIBERS` (`false`), optionally `ALERTS_LLM_MODEL`.
   In *Settings, Environments* create the environment `alerts-timer` with a wait timer of 55 minutes (or, with
   the `gh` tool: `gh api -X PUT repos/OWNER/REPO/environments/alerts-timer -F wait_timer=55`). Then run the
   *Alerts hourly* workflow once by hand; from then on it runs at about 7 minutes past every hour. It can also
   be started by hand at any time, with an optional ZIP for a test alert.
6. **Turning on email, in this order, on Render and in the GitHub Actions variables alike:** dry run first:
   run the *Alerts hourly* workflow by hand with a ZIP code in `force_test_alert` and read the sample email it
   prints in the job log (sign-up is closed in dry run, so the hourly runs have nobody to email); then
   `ALERTS_DRY_RUN=false` with `ALERTS_TEST_INBOX` set (only that inbox gets email, and only that address can
   sign up); then, only after the authors approve and with `ALERTS_FROM_EMAIL` at the verified domain,
   `ALERTS_SEND_TO_SUBSCRIBERS=true` (sign-up opens to everyone): GitHub first, then Render, so that nobody can
   sign up while the hourly job still holds their alerts back. With Resend's test sender (`@resend.dev`),
   which reaches only the Resend account's own address, sign-up stays closed to everyone else.
7. **Later changes.** A push to `main` updates the Alerts tab (Vercel) and the alert emails (the next hourly run)
   by itself. The sign-up emails and limits, the confirm and unsubscribe pages and the replays come from Render,
   so after a change to `api.py`, `config.py`, `email_render.py`, `emailer.py`, `crypto.py`, `db.py`,
   `static/zip_index.json` or `replay/` start *Manual Deploy, Deploy latest commit* there too. *Restart service*
   is not enough: it picks up neither new code nor new settings. (Render can also do this after every push:
   *Settings*, *Auto-Deploy*, *On Commit*.)
8. **Stopping email.** Set `ALERTS_DRY_RUN=true` on Render first (it closes sign-up), then in the GitHub Actions
   variables (it stops the alert emails).

### Keeping it hourly

GitHub starts this repository's scheduled workflows only a few times a day, whatever their cron says (1 to 6
times a day in December 2026), and the Alerts tab shows no status once the last run is more than 3 hours old. So
each normal run ends by starting the *Alerts timer* workflow (`.github/workflows/alerts_timer.yml`), which waits
55 minutes on the `alerts-timer` environment, using no runner, and then starts the next run at 7 minutes past the
hour. The cron schedule stays as the backup that starts the chain again if a link is lost.

It cannot run away (`timer.py`): only one timer waits at a time; a timer that did not really wait (a deleted
environment, say) starts nothing and shows as a failed run; and no timer starts a run when 36 have started in the
last 24 hours. An hour costs 195 to 234 PurpleAir points by PurpleAir's published prices (39 sensors, one new hour
each), about 142,000 to 171,000 a month, and a second run in the same hour asks only for what is still missing.

To stop it, set the repository variable `ALERTS_TIMER` to `off`. To start it again, delete that variable and run
*Alerts hourly* by hand.

### When a sensor breaks

A PurpleAir sensor has two channels, and often only one of them breaks. In clean air nobody notices. When the air
gets worse the channels disagree, the cleaning rules drop the sensor's hours, and a ZIP code with no other sensor
shows "No current data" just when it matters. So the ZIP index leaves such sensors out (item 4 of
`DIFFERENCES_FROM_SPEC.md`), and each hourly run's log names the ones it still uses that did this in the last 7
days, in a line that starts with `broken sensors:`.

To leave those out too, the ZIP index needs a newer history (with the old one in `alerts/data`, or all of it is
downloaded again):

1. Set `HISTORY_END` in `config.py` to yesterday. The rules judge the last 14 and 30 days before that date, so with
   a date after the last downloaded hour there is nothing to judge, and every broken sensor comes back.
2. Run `python -m alerts.sensors --refresh`, then `python -m alerts.download --from <the first day not downloaded
   yet>`. That prints the price; add `--approved` once it is approved. (Without `--from` it asks for up to 180 days
   per sensor again.)
3. Run `python -m alerts.dataset` and `python -m alerts.zips`, and check that the printed lists have the sensors the
   log named.
4. Put `config.py` and `eval/dataset_summary.json` back, because they describe the data the model was trained and
   tested on, and run `python -m alerts.report`.
5. Commit `static/zip_index.json`, its copy in `frontend/src/data/`, `static/sensors.json`,
   `eval/sensor_rule_check.json` and `eval/REPORT_NUMBERS.md` together, at a time when no ZIP code that gets another
   sensor has an open alert: a clean new sensor would close it with a note that the alert is over. The hourly job
   uses the new index from its next run, the Alerts tab once Vercel has built it.

## 10-minute test plan

Before you start: steps 1 to 5 of *Deploying* are done (step 5 only for the workflow route of step 3 below),
Render has `ALERTS_DRY_RUN=false` and `ALERTS_TEST_INBOX` set to an inbox you can read, and
`ALERTS_SEND_TO_SUBSCRIBERS` is `false`, so only the test inbox can sign up.

1. **Subscribe (2 min).** Open the site, *Alerts* tab, *Get air alerts*. Enter the test inbox, ZIP 75212 with the
   label Home, language Both, level Sensitive groups, tick the 18+ box, submit. Expect "Check your email" (any
   other address gets "Sign-up is not open yet", because email goes only to the test inbox). Do this soon after
   turning dry run off: other people's tries count toward the limits for all IPs together, so when many people
   have tried, the answer can be "Too many sign-ups right now" while they keep trying and for up to a day after.
2. **Confirm (1 min).** The confirmation email arrives in the test inbox (both languages). Click the button: "Your
   air alerts are on", with the ZIP codes.
3. **Send the alert (2 min).** Either run the *Alerts hourly* workflow by hand with `force_test_alert` = 75212
   and the repository variable `ALERTS_DRY_RUN` set to `false`, or locally, with the same `DATABASE_URL`,
   `EMAIL_ENCRYPTION_KEY`, `EMAIL_HASH_PEPPER`, `RESEND_API_KEY`, `ALERTS_FROM_EMAIL`, `ALERTS_TEST_INBOX`,
   `PUBLIC_BASE_URL` and `ALERTS_API_BASE_URL` as on Render (without the last two the email's links point at
   `localhost`): `ALERTS_DRY_RUN=false python -m alerts.run_hourly --force-test-alert 75212`.
4. **Receive (1 min).** The alert email arrives: subject "[Test] / [Prueba] West Dallas: 60% chance of orange air
   by ..." with a time about 3 hours ahead, the whole email in English and below it, under "Español", the
   same in Spanish, each with its bar and button, what to do, the sentences and the distance (75212's nearest
   sensor is about 5 miles away). The button opens the Alerts tab on 75212.
5. **Unsubscribe (1 min).** Click *Unsubscribe* in that email, then the button on the page: it says you are
   unsubscribed.
6. **Check the row is gone (2 min).** In the Supabase SQL editor run `select count(*) from subscriptions;`
   (0 if the test inbox was the only subscriber), or call
   `curl -H "Authorization: Bearer $ADMIN_TOKEN" $ALERTS_API_BASE_URL/api/alerts/admin/summary`.
7. Set `ALERTS_DRY_RUN` back to `true` until launch.

## Known limits

* **Mail filters that open links.** Some school and work mail filters open every link in an email. Opening an
  unsubscribe link deletes nothing, and opening the confirmation link confirms nothing (item 39 of
  `DIFFERENCES_FROM_SPEC.md`). But a filter that also runs the page's JavaScript, as a browser does, would send
  the confirmation: every alert email has the unsubscribe link.
* **Resend's free plan** sends at most 100 emails a day (the day starts at midnight UTC, 6 or 7 PM in Dallas) and
  3,000 a month, sign-up emails included, and then sends nothing more. Every alert and every note that one is over
  is one email per subscriber and ZIP code, so 17 subscribers with three ZIP codes each are 102 emails for one
  alert across the county, more than a day's 100. Then the hourly run is marked failed and its log says
  `daily_quota_exceeded`, and the next hours' runs try again: an alert while the air is bad, a note for 6 hours.
* **An email twice, rarely.** An email counts as sent once Resend has said so and the database has recorded it. If
  Resend's answer comes too late (after 15 seconds) or the database is cut off at that moment, that reader may get
  the news again an hour later. Two runs at the same time could also both send. On GitHub the workflow's
  `concurrency` group keeps runs apart, so do not run the job by hand against the live database.
* **Shared networks.** The spec's limit of 5 sign-ups per IP per hour also counts everyone on one network: a
  school, library or event Wi-Fi usually shares one public IP, so only 5 people there can sign up each hour.
  For a sign-up drive, raise `config.SIGNUPS_PER_IP_PER_HOUR` for the day (it needs a deploy on Render, when you
  raise it and when you set it back), or have people use mobile data.
* **The per-IP sign-up limit** trusts the first `X-Forwarded-For` address, which someone calling the backend
  directly can make up. The limits for the whole service (30 sign-ups an hour and 50 in any 24 hours, in `api.py`)
  hold sign-up emails (confirmations and "already signed up" emails together) to 50 in any 24 hours while the
  backend runs as one process, as `render.yaml` starts it, but a flood can also turn away real people while it
  lasts and for up to a day after.
* **The test inbox.** While email goes only to a test inbox that is set, the sign-up answer shows whether an
  address is the test inbox (any other address gets "Sign-up is not open yet"). Each such try counts toward the
  sign-up limits, so there can be at most 5 an hour from one IP and 50 in any 24 hours in all, but choose a test
  inbox whose address need not stay secret. Because the public's tries count toward the limits for all IPs
  together (30 an hour, 50 in any 24 hours), they can also keep the test inbox's own sign-up out while they keep
  coming and for up to a day after.
* **Changing choices.** To change ZIP codes, language or level, a subscriber unsubscribes and signs up
  again: a sign-up with an address that is already confirmed changes nothing (item 35 of
  `DIFFERENCES_FROM_SPEC.md`) and only sends the "already signed up" email, at most once a day, which links to
  both steps.
* **Public logs.** This repository is public, so the hourly job's logs are too. The job never prints an email
  address there, but anyone can read the hour's email counts and the alert emails it prints in dry run. The counts
  are the hour's totals, so in an hour when only one ZIP code alerts, they show how many of its subscribers got
  the alert. It prints an alert email only for a ZIP code with subscribers, so a printout shows that the ZIP code
  has at least one, and the labels (Home, School, Work or Other) and languages they chose, never who. It does not
  show how many unconfirmed sign-ups it deleted, and an error that stops a run shows only its type and where in
  the code it happened.
* **Sensor coverage.** Many Dallas County ZIP codes have no PurpleAir sensor inside them. Their alerts come
  from the nearest working sensor, often one in a neighboring county, and the email says how far away it is. For
  some ZIP codes every sensor used is outside Dallas County; the counts are in `eval/REPORT_NUMBERS.md`.

## Before launch: native Spanish speaker review

A native speaker must review, word for word: every Spanish text in `templates.py` (what to do at each level,
the lines for asthma, heart disease and 911, the notes, the subjects, the fallback templates and the fixed
sentences) and in `email_render.py` (the headlines, the buttons and the two sign-up emails), the Spanish pages in
`api.py`, the Spanish strings of the Alerts tab (`frontend/src/i18n.js`), and a sample of AI-written Spanish
sentences from `eval/message_test_log.jsonl`. EPA's Spanish guide is from 2016 and lacks the changes of its
English guide of February 2025; when EPA updates it, its wording should replace ours.

## Files

| Path | What |
|---|---|
| `config.py` | constants (thresholds, radii, cooldown, splits) and environment settings |
| `aqi.py`, `features.py` | cleaning, correction, NowCast, AQI; the shared feature module |
| `sensors.py`, `download.py`, `purpleair.py` | sensor list, history quote and the gated download |
| `weather.py`, `geo.py`, `zips.py`, `income.py` | Open-Meteo, Census boundaries, the ZIP index, tract income |
| `map_area.py` | the covered area's shapes for the map in the Alerts tab |
| `dataset.py`, `train.py`, `events.py`, `evaluate.py`, `report.py` | Phase 1 |
| `run_hourly.py`, `timer.py` | the hourly engine, and the timer that starts it again each hour |
| `templates.py`, `messages.py`, `message_test.py` | fixed text, Claude messages and their checks |
| `db.py`, `sql/schema_postgres.sql`, `crypto.py`, `emailer.py`, `email_render.py`, `api.py` | storage, email, API |
| `static/` | `sensors.json`, `zip_index.json` (committed) |
| `models/` | the forecast model, calibrator, threshold and feature list (committed) |
| `eval/`, `replay/` | report numbers, charts, replays (committed) |
| `data/` | downloads, caches and the local database (gitignored) |
