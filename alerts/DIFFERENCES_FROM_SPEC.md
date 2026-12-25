# Differences from the build spec

Everything below is a place where the build differs from `SHARED_SKIES_ALERTS_SPEC.md`, or where the spec
left a choice open and we had to pick. Update the written report to match.

## Data

1. **Hourly fetch: one request per sensor, not one multi-sensor request.** The spec prefers one multi-sensor
   request per hour and asks which fields give hourly cf_1 A and B values. PurpleAir's API reference says the
   multi-sensor running averages (`pm2.5_60minute_a`, `pm2.5_60minute_b`) "are calculated using CF=1 data variant
   for indoor and ATM variant for outdoor": for outdoor sensors they are ATM, not cf_1, so they would not match
   the model's inputs or the EPA correction. No multi-sensor field gives hourly cf_1 A and B. The job therefore
   calls Get Sensor History (`average=60`, `pm2.5_cf_1_a`, `pm2.5_cf_1_b`, `humidity`) once per sensor, asking
   only for the hours it has not stored yet. An hour counts as complete 6 minutes after it ends: a run that
   GitHub's own schedule started 15 seconds after 9 PM Central on December 24, 2026 got the hour for 24 of the 40
   sensors, and the regular run 8 minutes later, asking again for the other 16, still got nothing. So a run that
   comes too early repeats the hour before. Each request waits at most 30 seconds for an answer and is not
   repeated after a timeout (no answer, or a body that stops arriving); a 429 or 5xx answer, or another network
   error, is retried at most twice (after 2 and 4 seconds), and any other error answer is not retried. The fetch
   starts no sensor once it has run for 5 minutes, so it ends within about 7, and a slow or failing PurpleAir
   cannot hold the job past its 20-minute limit. The sensors take turns, the ones the ZIP codes use before their
   neighbors: within each group the one tried longest ago comes first (the table `sensor_fetch_tries` keeps the
   order), so when the limit cuts the fetch short, the sensors skipped one hour come first in their group the
   next, and a sensor whose requests fail every hour (one that answers 503 after nearly 30 seconds takes about 96
   seconds each hour: three tries and the waits between them) takes only its turn instead of going first every
   hour. The neighbors only feed the forecast, so they get only the time the ZIP codes' sensors leave: while those
   alone fill the 5 minutes (PurpleAir slow, or a few of them failing slowly every hour), no neighbor is read, and
   every such hour counts as a failed run. In that case, one turn over all the sensors together would keep the
   neighbors read as long as PurpleAir is fast enough for that turn to reach every sensor at least every other
   hour, but it would read each of the ZIP codes' sensors less often, so once PurpleAir is slower than that, or in
   the hour after GitHub skips a scheduled run, more of them would go out of date or miss 2 of the last 3 hours
   (leaving them without a NowCast), and more ZIP codes would usually show "No current data". One sensor's failed
   or unreadable answer, or a value in it that is not a number, does not stop the others. If no sensor can be read
   at all (a revoked key, or an account out of points), or the limit cut the fetch short, the hour still runs on
   the readings already stored, and the run then exits with an error so the GitHub Actions run shows as failed. So
   does an hour in which no sensor the ZIP codes use is current, so that every ZIP code shows "No current data"
   (as when PurpleAir answers with no readings). The neighbors within 10 km of the ZIP codes' sensors are read
   too, but only as inputs: forecasts are made and stored only for the sensors the ZIP codes use, because the
   neighbors' own neighbors are not read.
2. **Sensor humidity outside (0, 100] %** counts as missing, so the Open-Meteo RH is used for that hour.
3. **A cleaning rule the spec does not have: the range rule.** After the spec's two rules, an hour is also
   dropped if either channel's hourly cf_1 value is above 1,000 µg/m³ (`config.PA_CF1_MAX`). Plantower's
   manual for the PMS5003, the particle sensor in the PA-II, gives its maximum PM2.5 range as at least 1,000
   µg/m³ (and its effective range as 0 to 500). In the history, a few sensors were stuck at thousands of
   µg/m³ for months with both channels agreeing, so the spec's A/B rule kept those hours as real readings.
   With the spec's rules alone, most sensor-hours at or above 55.5 µg/m³ in the whole history came from
   these sensors, they would have decided the level-2 question in item 16, and the hourly job would have sent
   red and purple alerts around the clock to the ZIPs that use them. The rule is in the shared cleaning
   code, so training, testing and the hourly job all apply it. The counts (by sensor) and what the spec's
   rules alone would have given are in `eval/dataset_summary.json` (`dropped_above_range`,
   `without_range_rule`) and in `REPORT_NUMBERS.md`. For comparison, the AirSensor R package (South Coast
   AQMD) treats PurpleAir PM2.5 above 2,000 µg/m³ as never valid; on this history, a limit of 2,000 instead
   of 1,000 would have kept only a handful more hours. **The report's cleaning paragraph needs this rule.**
4. **Sensors that only send bad data are left out of the ZIP index.** A sensor that reported in the last 30
   days of the history (November 2026) but whose every hour then failed the cleaning rules (stuck above the
   range rule, or one channel broken so that the A/B rule drops every hour) is treated as gone, like a sensor
   that stopped reporting. Otherwise its ZIPs would show "No current data" for good, while a working sensor
   farther away can serve them with the distance note. Two such sensors, both stuck, were the only sensors
   for many central and southern Dallas ZIPs.
   Since December 25, 2026 the same goes for a sensor whose hours mostly failed when the air was not clean: in
   the last 14 days of the history, fewer than half of at least 24 hours in which either channel read 10 µg/m³
   (cf_1) or more passed the cleaning rules. One of its channels is usually dead or drifting. The A/B rule does
   not see a dead one in clean air, where the channels are less than 5 µg/m³ apart anyway, so the sensor looked
   fine and its ZIPs lost their reading just when the air got worse. `eval/sensor_rule_check.json` tries the rule on
   the history, judging by the days before each date only, and `REPORT_NUMBERS.md` has the result.
   Both lists are in `static/zip_index.json` (`counts.excluded_failed_cleaning` and
   `counts.excluded_failed_when_not_clean`). The sensors left out may still be read as neighbors for the
   forecast, as in training. A sensor that breaks later is handled only by the 2-hour stale rule, and the
   hourly log names it (*When a sensor breaks* in the README).
5. **Weather timing and source.** Features for hour t (the PurpleAir average from t to t+1 h) use the weather
   stamped t+1 h, the end of that hour, when the forecast is made; the correction's RH fallback uses the same
   stamp. Training uses the Open-Meteo historical archive (ERA5 reanalysis) as the spec says; the hourly job
   can only use the Open-Meteo forecast API, so live weather comes from a different source than the training
   weather. The archive's `boundary_layer_height` is missing before 2024-07-01, so the first six months of
   training have it missing (LightGBM handles missing values). The hourly weather request is tried at most
   twice, with a 30-second timeout; if it fails, that hour's weather inputs are missing.
6. **Sensors.** Single-channel PA-I sensors would fail the A/B rule every hour, so they are skipped (none were
   found). A sensor's requests cover its own lifetime inside the date range (from its creation to its last
   report), so no points are spent on hours before it existed.
7. **Fairness income.** The Census Data API now requires a key, so tract median household income (ACS
   2020-2024 5-year estimates, table B19013, the latest published) comes from the Census Bureau's
   table-based summary file for B19013. Tracts are the 2020 Census tracts from TIGERweb.

## Features, labels and splits

8. **Definitions the spec left open:** slope over the last 3 hours = least-squares slope of the hourly values
   at t-3..t (t-6..t for 6 hours), from at least 2 valid hours; standard deviation over t-5..t (population,
   at least 2 valid hours); the neighbors' 1-hour change = the mean of each neighbor's own change from t-1 to
   t; "how many there are" counts neighbors with a valid value at hour t.
9. **Fireworks flag:** 18:00 to 23:59 local on July 3, 4 and 5, December 31 and January 1, and 00:00 to
   05:59 on the morning after each of those evenings.
10. **Freshness in training and testing.** A row exists only where the sensor is fresh (its latest valid
    hour is at most 2 hours old), the same stale rule the hourly job uses, so the test simulates what the live
    system could have done.
11. **Split dates and boundaries.** The final dates are the spec's suggested ones, unchanged, in Dallas local
    time: train 2024-01-01 to 2025-12-31, validation 2026-01-01 to 2026-06-30, test 2026-07-01 to 2026-11-30.
    Each part has events (the counts are in `eval/dataset_summary.json` and `REPORT_NUMBERS.md`). Rows whose
    3-hour label window crosses into the next split (the hours from 21:00 on a split's last day) are never
    used to fit, calibrate or pick the threshold. Events are found on each sensor's whole series and counted
    in the split where their onset falls, so an event running across a split boundary counts once.

## Evaluation

12. **Bootstrap.** Confidence intervals resample whole local days (2,000 resamples, percentile intervals),
    because one smoke plume or one night of fireworks reaches many sensors at once; resampling single events
    would make the intervals too narrow.
13. **Edges of the test period.** The simulation starts 12 hours before the test period so the cooldown is
    realistic; events count if their onset is inside the test period; alerts count toward false alarms if
    issued inside the test period with their next 3 hours inside the data.
14. **Method 4 (nearest official monitor) was not run** (optional in the spec).
15. **Not a difference, but read before quoting the hit rate:** with the 6-hour cooldown, an alert 4 or 5
    hours before onset blocks a second alert inside the 3-hour window, so the definition counts that event as
    a miss. The early alert also counts as a false alarm, unless it came during an earlier event at the same
    sensor (an alert during an event is never scored as a false alarm), 1 to 3 hours before another event
    began there (then it was a hit for that event), or before the test period began (then it is not scored).
    `REPORT_NUMBERS.md` gives how many misses were like this and how their early alerts were scored.
16. **Level 2: the sensor-first rule only.** As the spec says, `train.py` counts the level-2 events in the
    training data (the training period at the training sensors, not the held-out ones) and trains a second
    model only if there are at least 50. There are fewer than 50, so **no level-2 model is trained**: red
    and purple alerts come from the sensor-first rule only (NowCast 55.5 or more at a ZIP's sensor or within
    1.5 km). The count and the decision are in `eval/training.json` and `REPORT_NUMBERS.md`. With the spec's
    cleaning alone (no range rule, item 3) the stuck sensors would have pushed the count above 50.
17. **Fewer than 3 replays.** The spec asks for 3 test-period events at Dallas County sensors (West Dallas or
    southern Dallas if possible) where our method alerted at least 1 hour before onset. We apply that as: our
    method warned of the event (a hit, item 15), with its alert 1 to 3 hours before onset, so an alert 4 or 5
    hours before onset that blocked a second one does not count. Fewer than 3 events met the rule, so
    `replay/` has only those (the count is in `REPORT_NUMBERS.md`), none of them in West or
    southern Dallas, because no sensor there had a test-period event that met the rule. We did not take
    events from outside Dallas County or with a shorter lead to make up the number.

## Hourly engine and alerts

18. **Levels and cooldown.** The highest level that fires is the one sent, so nobody gets an orange and a red
    email in the same hour; a red or purple alert also starts the orange cooldown. Purple (NowCast 125.5 or
    more) is sent as a level 2 alert with the purple steps, and the model is told the level is "purple".
    Since December 24, 2026 the 6-hour cooldown has three exceptions, so that nobody is left with an email that
    says the air is better than it is:
    * air that is worse than the last alert said is sent at once: red after orange (as in the spec), and also
      purple after red, Hazardous after purple, and orange now after an email that only gave a chance of it (that
      email says the air will probably stay below orange);
    * after the note that an alert is over, a sensor that shows bad air again starts a new alert at once (the last
      thing its readers were told is that they can be active outside); a forecast still waits;
    * while an alert is open, a subscriber whose emails so far said less than the air is now still gets the air
      now: an email failed or went out in a milder hour, or they confirmed after it. (`sends.severity` keeps how
      bad each email said the air is.)
    The tests in `REPORT_NUMBERS.md` use the plain cooldown (one alert per sensor and level every 6 hours), and
    their numbers are about that rule.
19. **Improving note:** sent once per alert episode, when every fresh sensor of the ZIP has been below 35.5
    for the 2 hours after the alert hour; it goes to the subscribers who were sent an alert of the episode (the
    episode is every alert of the ZIP since its last improving note, however long ago it began) and gives
    the time the first of those two hourly readings came in (the end of that hour) as the time the air went
    below orange. While the model still expects orange in the next 3 hours, no improving note is sent. If it
    fails for someone, the runs of the next 6 hours try again under the same rules, until a new alert comes. Its
    headline is "The air alert is over". Many forecast alerts end without orange air, and then "the air has gone
    back below orange" would be untrue, so the job checks the readings since the alert: if every hour stayed
    below orange the note says "The air in West Dallas did not reach orange.", and if some hours have no reading
    it says only that the air is below orange. These two sentences are fixed; Claude is not asked.
20. **Alert records for every ZIP.** Alerts are decided and stored for every ZIP (so the Alerts tab can show
    an active alert anywhere), but messages are written and emails sent only for ZIPs with confirmed
    subscribers.
21. **ZIP index.** A Dallas County ZIP is a 2020 ZCTA overlapping Dallas County by at least 0.005 km² (about
    one block); 95 ZIPs. Active sensors are those that reported in the 30 days before the sensor list was
    fetched, less those left out under item 4. The nearest-sensor distance is measured from the ZCTA's Census
    internal point. Only 75212 has a neighborhood name ("West Dallas", from the spec); every other ZIP is "ZIP
    75xxx" (Spanish "el código postal 75xxx"). The ZIP codes are Dallas County's, but their sensors need not
    be: a ZIP's sensors are those inside it or within 1.5 km, or else the nearest one, wherever it is, and many
    of the nearest are in neighboring counties. So the hourly job reads sensors in and around Dallas County
    (the spec's Phase 2 says Dallas County sensors), and some ZIP codes use only sensors outside the county.
    The counts by county are in `REPORT_NUMBERS.md`.
22. **Chance wording.** The calibrated probability appears in messages rounded to 5% steps, between 5% and 95%.
23. **Without a database or a PurpleAir key.** Without `DATABASE_URL` the job skips (exit 0, with a log line):
    nothing would persist between GitHub Actions runs, so the cooldown and the once-only rule could not work.
    Without `PURPLEAIR_API_KEY` it does only the housekeeping of item 25, so IP hashes are still blanked and
    expired sign-ups deleted on time. When the model is missing or cannot be loaded or used, the job still sends
    alerts from current readings and logs that forecast alerts are off, then exits with an error so the GitHub
    Actions run shows as failed (otherwise forecast alerts could stay off unnoticed). `--force-test-alert` puts
    `[Test]` (`[Prueba]`) in the subject and uses a fixed sample chance of 60%, because it is not a forecast.
24. **One ZIP's error does not stop the others.** If handling one ZIP raises an error, the job logs the ZIP, the
    type of error and where in our code it happened (file, line and function names, never the error's message),
    goes on with the other ZIPs, and then exits with an error so the GitHub Actions run shows as failed. Inside
    one ZIP, one email that cannot be prepared or sent does not stop the others: it is recorded as failed and
    counted in the hour's email totals, and one whose preparing or sending raised an error is also logged by ZIP
    and error type. The run then exits with an error too, with Resend's error codes and how many emails each
    stopped in its last lines, and the next runs try again (items 18 and 19). A message log row or a send record
    that cannot be written does not stop the emails either, but the run then exits with an error. A subscription
    that cannot be read is skipped with a log line, and everyone else still gets the email. The hour's emails
    share a time limit: once sending them has taken 5 minutes in all, the later ones are not sent (each recorded
    and counted as failed, and one log line gives how many), so a slow Resend cannot hold the job past its
    20-minute limit either. The run also has a limit of its own: from 11 minutes after it starts, it makes no more
    calls to Claude (the later messages use the fixed templates) and sends no more emails (each counted as
    failed), so even when PurpleAir, Open-Meteo, Claude and Resend are all slow in the same hour, the run ends
    within about 13 minutes.
25. **Housekeeping every hour.** Besides sensor readings older than 7 days, the job deletes forecasts older
    than 90 days and sign-ups still unconfirmed 7 days after their last confirmation email, blanks the IP
    hash of sign-up records over an hour old, and deletes those records after a day. Each step runs on its
    own, and a failed one makes the run exit with an error. Housekeeping also runs when the hour fails
    before the ZIP loop, and without a PurpleAir key (item 23), so IP hashes are still blanked on time.
26. **The two safety switches fail safe.** `ALERTS_DRY_RUN` and `ALERTS_SEND_TO_SUBSCRIBERS` accept only `true`,
    `false`, `1`, `0`, `yes`, `no`, `on` or `off` (any capitalization). Anything else, such as a typo, keeps the
    default: dry run on, subscribers off.

## Messages

27. **One model call per ZIP and level** returns both languages; if any check fails, both languages use the
    fixed templates (the spec says to use the template for that case).
28. **No temperature setting.** The spec asks for a low temperature. The pinned `anthropic` SDK (2.23.0)
    sends API version 2026-10-21, which rejects `temperature`, `top_p` and `top_k` on every model, and Claude
    Haiku 5.5 rejects non-default sampling values too. The request instead sets `output_config.effort` to
    `low` and uses structured outputs (a JSON schema with exactly the `en` and `es` strings), so the format
    cannot drift; the code checks still decide whether a message is used.
29. **What the model is told, and the checks beyond the spec's five.**
    * Besides the place label, the level and the trend phrase, the model is told the kind of message
      (forecast, current reading or improving) and which placeholders it may use. It never gets subscriber
      data (no email address, and not the label a subscriber gave a ZIP), a chance or a time. The place label
      is the ZIP index's public one, so for every ZIP but 75212 ("West Dallas") it is "ZIP" and the five
      digits; the model must still write `{place}`, and any digit in its reply fails the check.
    * The prompt asks for two short sentences in each language, English sentences of about 12 words or fewer,
      and the level named by its color in both languages, never a higher level, with the official category
      name, if used, in a short sentence of its own. It also asks for no numbers or times in words, usted and
      never tú, and no article before `{place}`; an improving note must not say the air is getting worse. The
      improving note's trend phrase is "the air has gone back below orange and stayed there". Scored with
      textstat and the CMU Pronouncing Dictionary, the spec's own orange templates, which name the category
      inside a longer sentence, come out above grade 8 for every ZIP's label (the fixed templates are not
      scored).
    * Extra checks, each sending the case to the template: numbers, times and days in words (two to ninety,
      hundred, thousand, half, dozen, couple, noon, midnight, tonight, tomorrow, yesterday, morning,
      afternoon, evening, night, the days of the week and weekend, and the Spanish dos, once, veinticuatro,
      cien, doscientos, mil, un par, mediodía, mañana, ayer, noche, de la tarde, sábado, fin de semana and
      similar; one, un, una and uno are allowed); a placeholder for a value this alert does not have; a
      placeholder next to a word or sign the code adds anyway (`{chance}%`, `{since_time} PM`, `ZIP {place}`);
      `{hours}` used as a time of day (`by {hours} PM`, `a las {hours}`: its value is a number of hours); in
      Spanish, el, la, los, las, al or del, or another word that goes before a noun such as un, su or este,
      right before `{place}` (the Spanish label already starts with "el", so the email would say "el el código
      postal" or "su el código postal"); any dash (every Unicode dash except the hyphens, plus the minus sign,
      box-drawing lines, two or more hyphens in a row, and a hyphen with spaces around it, typed for a dash);
      markdown or HTML characters (`*`, `_`, backtick, `#`, `<`, `>`, `[`, `]`, `|`) outside the placeholders;
      a reply cut short or refused; and strict JSON (a repeated key, `NaN` or very deep nesting is invalid).
    * Level and language checks, also sending the case to the template: each language of an alert names its
      level's color (orange or naranja or anaranjado, red or rojo, purple or morado) and no higher color; at
      orange, "Unhealthy" ("insalubre") only as part of "Unhealthy for Sensitive Groups" ("insalubre para
      grupos sensibles"); and "Very Unhealthy" ("muy insalubre") only at purple; an improving note names no
      color above the episode's level and never says the air is getting worse (worse, rising, climbing,
      empeora, peor, sube and similar); the Spanish text is not a copy of the English, has no English function
      words and uses usted (no tú, tu, te, puedes, estás, tengas, podrías, haz, cuídate and similar), and the
      English text has no Spanish-only words. These word rules read the reply with the placeholders unfilled,
      so a place name such as Red Bird never triggers them.
    * The banned-word list also has the Spanish forms of the medical words and the plurals and verb forms in
      both languages (asthmatics, coughed, wheezing, toser, tosió, enfermarse, se enferme, enfermarlo), the
      phrases "trouble breathing", "shortness of breath", "respiratory problems", "dificultad para respirar"
      and "problemas respiratorios", and alarming words such as "death", "fatal", "muerte" and "morir". "Die"
      is not banned, so "the smoke is dying down" passes.
    * A forecast in which the model wrote "in {hours} hours" ("en {hours} horas", "dentro de {hours} horas") says
      "in the next {hours} hours" ("en las próximas {hours} horas") in the email, because the first reads as three
      hours from now. The changed text must pass the same checks, or the model's own words stay. Most of the
      forecasts of the 200-message test had such a phrase in at least one language. The message log keeps the
      model's reply as it was.
    * Hazardous air (NowCast 225.5 or more) is a purple alert, but the email shows EPA's own level, color and
      advice for it, with a fixed sentence: the model is never told about that level.
    * The reading grade is compared unrounded (8.04 fails). textstat needs NLTK's CMU Pronouncing Dictionary:
      without it the check cannot run, the message fails with `fk_unavailable` and the template is used. The
      hourly workflow installs the dictionary, and the 200-message test refuses to run without it.
    * Request settings: at most 1,024 output tokens (Claude Haiku 5.5 thinks before it answers, and thinking
      counts toward the limit), effort `low` and a 20-second timeout. The hourly job shares one guard across a
      run: its client makes no retries (the SDK would retry twice and wait as long as a retry-after header
      asks), and after the first failed call, or once the run's calls have taken 5 minutes in all (the call
      that reaches 5 minutes is still used, so a run's calls take at most 5 minutes plus one call), the run's
      other messages use the template without calling (reason `api_skipped:<error>` or
      `api_skipped:time_budget`), and so do those after the run's own 11-minute limit
      (`api_skipped:run_time_limit`, item 24), so a failing or slow API cannot hold the job past its 20-minute
      limit; the run's log says which happened. The 200-message test keeps the SDK's default 2 retries.
    * The 200-message test reports how many of the messages the model actually wrote passed; calls that failed
      with an API error are counted separately.

## Sign-up, email, storage and deployment

30. **Two extra environment variables:** `ALERTS_API_BASE_URL` (the backend URL for confirm and unsubscribe links,
    so one-click unsubscribe does not depend on the Vercel proxy; defaults to `PUBLIC_BASE_URL`) and
    `ALERTS_SEND_TO_SUBSCRIBERS` (default `false`; with dry run off, email goes only to `ALERTS_TEST_INBOX` until
    this is `true`). Sign-up follows the same switches: the API takes a sign-up only when its email would really
    be sent (dry run off, `RESEND_API_KEY` and `ALERTS_FROM_EMAIL` set, and either `ALERTS_SEND_TO_SUBSCRIBERS`
    true with a sender of our own, not Resend's test sender, or the address the test inbox); otherwise it answers 503 and the Alerts tab says "Sign-up is not open
    yet. Please try again later." Without this rule, in dry run the tab would tell people to look for a link that
    was only printed in a log. While sign-up is closed to everyone (dry run on, Resend not set up, or email going
    only to a test inbox that is not set), every valid sign-up gets that answer at once and nothing is recorded.
    While email goes only to a test inbox that is set, the answer shows whether an address is the test inbox, so
    it comes only after the sign-up limits of item 34, and such a sign-up is recorded and counts toward them: one
    IP can try at most 5 addresses an hour, and all IPs together 50 a day. Those tries also fill the limits for
    all IPs together, so when many others try to sign up, the test inbox's own sign-up can get "too many sign-ups"
    while their tries keep coming and for up to a day after.
31. **Backend.** The API runs inside the existing FastAPI app (one guarded `include_router` in
    `backend/main.py`), so `backend/requirements.txt` gains `cryptography` and `psycopg[binary]`.
32. **Database.** No Postgres database existed yet and the Supabase connector was not connected, so the storage
    code supports both SQLite and Postgres and is tested on both: SQLite, and Postgres 16 both locally and in
    the GitHub Actions test workflow (a throwaway Postgres 16 service). It ships
    `alerts/sql/schema_postgres.sql` (with row-level security) for the Supabase project the README describes.
33. **IP addresses** for the sign-up limit are stored only as peppered hashes, blanked after about an hour (at
    the next sign-up counted by the limits of item 34 after the hour, and by the hourly job). The time of each
    sign-up, with no IP and no address, is kept for a day for the daily limit below.
34. **More sign-up limits.** The spec's limit of 5 sign-ups per IP per hour relies on the first address in
    `X-Forwarded-For`, which someone calling the backend directly can make up. So there are also two limits for
    the whole service: 30 sign-ups an hour and 50 in any 24 hours, from all IPs together. Every accepted sign-up
    counts once, whatever the email address, and sends at most one email (a confirmation email, or the "already
    signed up" email of item 35), so at most 50 sign-up emails go out in a day; a sign-up refused by a limit, or
    while sign-up is closed to everyone, is not counted, but one refused because email goes only to the test inbox
    is (item 30). Past any limit, every sign-up gets the same "too many sign-ups" answer, whatever the address. A
    repeat sign-up for an unconfirmed address updates the choices, but gets a new email with a new link only from
    an hour after the first confirmation email on, and then a day after each later one (or at once, if that email
    failed to send, which does not count for these waits). It goes to the address as typed this time, which is
    then the address stored. For a confirmed address, see item 35. Spellings that reach one inbox count as one
    address: letter case and a `+tag` anywhere, and at Gmail dots. So nobody can fill another person's inbox, and
    the answer never shows whether an address is already signed up. The final check runs under a lock in the
    backend process, so sign-ups that arrive together cannot slip past a limit; that holds while the backend runs
    as one process, as `render.yaml` starts it. Resend's free plan allows 100 emails a day, shared by sign-up and
    alert emails.
35. **A repeat sign-up never changes a confirmed subscription.** The spec does not say what a second sign-up
    with the same address does. Letting it replace the choices would let anyone who knows a subscriber's
    address change or stop their alerts. So a sign-up with an address that is already confirmed changes
    nothing: not its ZIP codes, labels, language or level, nor its links or its confirmation. Instead the
    address gets an "already signed up" email, sent to the address as stored (not as typed in the repeat
    sign-up), in its stored language and listing its stored ZIP codes, which says to unsubscribe and sign up again
    to change them. The first goes out at the earliest an hour after the address was confirmed, each later one a
    day after the last (one that could not be sent does not count); before that a repeat sign-up sends nothing. It
    counts toward the same sign-up limits and gets the same answer as any sign-up, and every accepted sign-up does
    the same database work, so neither the answer nor how long it takes shows whether an address is signed up.
    Confirming waits for a sign-up of the same address that is in progress, so a sign-up
    never writes its choices over a subscription confirmed a moment before. Until an address is confirmed, a
    repeat sign-up still replaces its choices (item 34), so someone who knows the address could change them
    before the person clicks the link; the thank-you page after confirming lists exactly the ZIP codes
    confirmed (only the press that confirms shows them: a later visit to the same link shows the page without
    them, so a forwarded link does not show anyone's ZIP codes).
36. **Sign-up emails.** The confirmation email has the ZIP codes, one button, what to do if it was not you, and
    what we keep; it has no AQI colors (there is no reading in it) and no visible unsubscribe link (nothing is on
    yet, and a sign-up that is never confirmed is deleted 7 days after its last confirmation email). The "already
    signed up" email (item 35) links to the two steps that change a subscription: unsubscribe, then sign up again.
    Anyone can trigger it by typing a subscriber's address into the form, but opening its unsubscribe link deletes
    nothing (item 39).
37. **Request size.** `POST /api/alerts/subscribe` refuses bodies over 16 KiB (HTTP 413).
38. **Tokens in logs.** Confirm and unsubscribe tokens travel in the query string, as the spec's endpoints
    require, so the API blanks them out of the web server's access log, and every printed email shows
    `token=***` instead of its links' tokens.
39. **Links in emails change nothing by themselves.** The spec's `GET /api/alerts/unsubscribe?token=` deletes at
    once, but some school and work mail filters open every link in an email, which would unsubscribe the reader
    without their knowing. So every unsubscribe address in an email, the visible link and the `List-Unsubscribe`
    header (with `List-Unsubscribe-Post: List-Unsubscribe=One-Click`), is `/api/alerts/unsubscribe/one-click?token=`:
    a `GET` shows a page with one button, and only a `POST`, from that button or from a mail program's own
    unsubscribe button, deletes the row, as RFC 8058 describes. The spec's address still works, for the links in
    alert emails sent before December 25, 2026. For a link whose subscription is already gone the page says "This
    link is no longer in use", not "You are unsubscribed": the reader may have signed up again since.
    For the same reason the spec's `GET /api/alerts/confirm?token=` only shows a page, and a `POST` to the same
    address confirms. In a browser the page sends it at once, so a person still needs only the one click in the
    email; without JavaScript the page has a button. A filter that runs JavaScript would still confirm.
40. **Public logs.** This repository is public, so its GitHub Actions logs are too. There, the hourly job never
    prints an email address, not even masked, prints each distinct email once (dry run), and reports email counts
    only for the whole hour. Those totals are in the run's last line, so in an hour when only one ZIP code alerts,
    anyone can tell how many of its subscribers got the alert. Four other things can show that a ZIP has at least
    one subscriber, never who: a dry-run alert email (printed only for a ZIP with subscribers; it also shows the
    labels, from Home, School, Work or Other, and the languages they chose), where in the code a ZIP failed,
    "could not prepare or send one email", and "skipped a subscription that could not be read". There, the last
    line of a run does not count the unconfirmed sign-ups deleted: 7 days after someone signs up another person's
    address, that count would show whether the address was already confirmed. An error that stops a run (or a
    `--force-test-alert` run) is logged as one line with the error's type and where in the code it happened, never
    its message, instead of a traceback, and a cancelled job's traceback leaves out any error it interrupted. A
    `--force-test-alert` sample uses the test inbox's language and label only when its subscription is confirmed,
    so someone else's sign-up for that address never shows in the log. On Render, whose logs are private, printed
    emails show a masked address.
41. **What starts the hourly job.** The spec asks for a scheduled GitHub Actions job. The schedule is there
    (`7 * * * *`), but GitHub started it only 3 or 4 times a day in the first two days, up to 8 hours apart, so each
    run now also sets a timer that starts the next one about an hour later (`timer.py`; *Keeping it hourly* in the
    README). The report can say the job runs every hour from 2026-12-24 on; before that, "designed to run hourly" is
    accurate.
42. **Shorter alert emails.** The spec asks for EPA's protective steps and a footer word for word, a distance note
    in kilometers, and in each email an AQI color bar and links to the Alerts tab and the map. After the first
    tests the authors asked for less text and a clearer layout, so since December 24, 2026:
    * the headline says what, how likely and by when, or for bad air now what the air is in EPA's words ("The air
      is unhealthy now"). The time is a clock time in Dallas ("by 5 PM"), because "in the next 3 hours" is wrong
      for someone who opens the email later;
    * what to do comes before the sentences, which say the headline again in words (item 29's checks still hold
      for them). Only when the alert is over do they come first;
    * EPA's steps are one line per reader, each starting with who it is for (`templates.ADVICE`, checked against
      EPA's guide of February 2025, which every alert links to). Pregnant women are named among the sensitive
      groups, as EPA now does. Left out: "It's OK to be active outdoors", "Watch for symptoms such as coughing or
      shortness of breath", and that heart symptoms "may indicate a serious problem". Added: the asthma and heart
      lines also in red and purple alerts, and, from May to September, EPA's note on heat for red and worse;
    * the footer is "Not a medical service. Does not replace AirNow or your doctor."; the 911 line stands with the
      steps, and the note that AI wrote the sentences stands under them (only when it did);
    * distances are in miles, in the emails and the Alerts tab;
    * the six-color AQI bar is now a bar as long as the chance (forecast), a frame in the level's official color
      (bad air now) or small squares in the colors of the air now and of the possible level (forecast, alert over).
      No words stand on a level color, because dark mode in some mail programs changes one and not the other;
    * one button leads to the Alerts tab, which is on the map's page (from the Spanish part, in Spanish);
      there is no separate map link;
    * the subject starts with the place, the level and the chance, because a phone shows only its first 32 to 40
      characters. For both languages it is in English and the inbox preview is in Spanish; the email itself is the
      whole English version and, under a band that says "Español", the whole Spanish version;
    * every email has a random `X-Entity-Ref-ID` header, so that Gmail does not group two alerts and fold away the
      lines they share.
