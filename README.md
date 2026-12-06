# Garmin dashboard

A local dashboard for your own Garmin data: training load, running fitness and
performance, per-run breakdowns, and sleep/recovery biomarkers with insights.

Data comes from Garmin's official **Personal API** (opened October 2026), is
stored on this PC only, and is served to your browser from `127.0.0.1`. The one
exception is the optional Ask tab, which sends your question and the data needed to
answer it to Claude.

## Setup (once)

1. Sign in at <https://connect.garmin.com/app/settings/personalApiToken>,
   choose **Create Key**, accept the terms, pick an expiry (up to one year) and
   copy the key. Garmin shows it only once.
2. Save the key as the only line of this file (create the folders if needed):

   ```
   %USERPROFILE%\.config\garmin\connect-personal-api-key
   ```

   This is the same location Garmin's own client uses. It is deliberately
   outside this project, which sits in OneDrive.
3. From this folder:

   ```powershell
   .\.venv\Scripts\python.exe -m gdash probe    # checks the key, records response shapes
   .\.venv\Scripts\python.exe -m gdash sync     # first run downloads your history
   .\.venv\Scripts\python.exe -m gdash serve    # opens http://127.0.0.1:8765
   ```

To look around before syncing: `.\.venv\Scripts\python.exe -m gdash serve --demo`
(simulated athlete, clearly labelled, stored separately from real data).

## Daily sync and a desktop shortcut (optional)

```powershell
powershell -ExecutionPolicy Bypass -File scripts\setup-windows.ps1              # sync daily at 09:00
powershell -ExecutionPolicy Bypass -File scripts\setup-windows.ps1 -SyncTime 07:30
powershell -ExecutionPolicy Bypass -File scripts\setup-windows.ps1 -Uninstall
```

This adds a scheduled task that syncs and refreshes the analysis once a day
with no window (if the PC was off, it runs at the next chance; progress goes to
`autosync.log` in the data folder), and a **Garmin Dashboard** desktop shortcut
that opens the dashboard, starting the server in a minimised window if it is
not already running. Close that window to stop the server.

## Commands

| Command | What it does |
|---|---|
| `sync` | Pulls anything new. Safe to stop and re-run; it resumes. `--since 2023-01-01` limits health history, `--files runs` skips non-run files, `--analyze` re-runs the study afterwards, `--log` also writes `autosync.log`. |
| `serve` | Starts the dashboard. `--demo` for simulated data, `--port N` to change port. The **Sync now** button does the same as `sync`. |
| `probe` | Tests the key and writes the *structure* (no values) of each response to `probe.json` in the data folder. |
| `open` | Opens the dashboard, starting the server only if it is not already running (what the shortcut runs). |
| `status` | Shows what is stored locally. |
| `reprocess` | Recomputes all metrics from files already on disk, with no API calls. |
| `analyze` | Runs the training-response study that fills the **Analysis** tab. Takes about 20 seconds. Also runs automatically after **Sync now**. |

## Weekly plan, experiments and weather

- **Weekly plan** (Overview tab): set a starting week, a goal, a weekly build
  percentage and an optional easier week every few weeks. The panel shows this
  week's target, what is left and per-run distances, and warns about sharp
  ramps. A week's target never exceeds one build step above the most you ran in
  the last three weeks, so a missed week does not become a jump. Code:
  `gdash/plan.py`.
- **Experiments** (Analysis tab): name a change, a start date and a length.
  The training-response model forecasts your fitness from the distance you
  actually run, holding moderate and hard minutes at their pre-start level;
  the verdict compares the last four weeks against that forecast with a stated
  margin. Code: `gdash/experiments.py`.
- **Weather**: the study fetches hourly temperature and dew point from
  Open-Meteo's historical archive (free, no key) and adds them to the fitness
  model. Only the centres of the places you run regularly (20+ runs, rounded to
  0.1 degree, about 10 km) and date ranges are sent; the per-run lookup happens
  locally. Runs elsewhere are not weather-adjusted. Code: `gdash/weather.py`.

- **Strength** (Strength tab): log weight workouts by hand after each session.
  The form starts from the routine for that weekday (the latest workout on the
  same weekday, else the built-in Tuesday deadlift / Thursday and Saturday
  squat routine) with last session's sets filled in. The tab tracks estimated
  one-rep max (Epley, sets of 1-12 reps), records, weekly volume by body region
  and consistency, and compares run quality the day after lifting, overnight
  HRV and resting heart rate after lifting, and lift performance after big
  running days. Each comparison waits for 6 observations per group. Code:
  `gdash/strength.py`. Workouts live only in `strength.json` (they cannot be
  re-downloaded), so use **Export CSV** for backups.

- **Lift Log phone app** (`android/`): an Android app for logging workouts at
  the gym, offline. It syncs both ways with the dashboard over home Wi-Fi when
  the dashboard is running (pair once from the Strength tab). The dashboard adds
  a small sync service on port 8766 that answers only `/phone/hello`,
  `/phone/pair` and `/phone/sync` and needs the phone's key; the PC announces
  itself over mDNS (`_gdash._tcp`). `scripts\allow-phone-sync.ps1` (admin)
  marks the home network Private and opens ports 8766 and 5353 on Private
  networks only. Code: `gdash/phone.py`, merge logic in `gdash/strength.py`.
  Build: `cd android; .\gradlew assembleRelease` with JDK 17 and the Android
  SDK (`android\local.properties` points at it). The build output goes to
  `%LOCALAPPDATA%\GarminDash-build`, outside OneDrive, whose syncing locks files
  mid-build.
- **Away from home (Tailscale)**: with Tailscale signed in to the same account
  on the PC and the phone (or laptop), the dashboard is also served on the
  PC's Tailscale address (`http://<pc>.<tailnet>.ts.net:8765`) and the app syncs
  through it when the home address does not answer. Each sync tells the app
  the PC's addresses, and the app shows an **Open the full dashboard** button.
  The app's **Running & health dashboard** button opens it inside the app; the
  page has a phone layout below 700 px wide (pinned, swipeable tab strip,
  tables that scroll sideways with the first column fixed).
  Only devices on your Tailscale account can reach it; `serve --no-tailscale`
  turns it off. `scripts\allow-phone-sync.ps1` allows port 8765 from Tailscale
  addresses only, and `scripts\setup-windows.ps1 -AtBoot` (admin) starts the
  server at boot and runs both tasks without you signed in, so a restart while
  you are away does not take it down.
- **Daily log** (Strength tab and the app's home screen): tick a night out
  (late, with drinks) on the evening it happened, and log body weight. Nights
  out and the day after are kept out of the lifting comparisons and shown as
  their own group, so a late Saturday is not blamed on Saturday's lifting.
  Stored in `strength.json` under `days` and synced with the phone.
- **Per-exercise units**: weights are stored in kg, but each exercise remembers
  the unit it is entered in (lb / kg switch on the exercise in the app and the
  dashboard form). Lat pulldown and ab crunch default to kg.

- **Ask** (Ask tab): ask questions about your data in plain language and get
  answers from Claude, on your own Claude plan. It runs the installed, unmodified
  [Claude Code](https://claude.com/claude-code) program, so install it and run
  `claude` once in a terminal to sign in; usage counts against your plan and no API
  key is involved. For each question the dashboard refreshes a snapshot of your data
  in `ask\` in the data folder: a read-only SQLite database (runs, daily health,
  training load, weeks, personal bests, the study's fitness index, lifts, the daily
  log), the summaries the dashboard has already computed, and a README describing
  them. Claude can read only that folder and query the database through a read-only
  SQL tool (`gdash/ask_mcp.py`). It has no shell, no file editing and no web access,
  and none of your other Claude Code settings, plugins or hooks are loaded. Each
  answer shows the queries it ran. **Your question and the data Claude reads to
  answer it are sent to Anthropic**; the rest of the dashboard stays on this PC.
  One question runs at a time, with a 5-minute limit. `GDASH_ASK_MODEL` changes the
  model (default `claude-opus-5-5`) and `GDASH_CLAUDE` points to a specific
  `claude.exe`. Code: `gdash/ask.py`, `web/ask.js`.

The plan and experiments are stored as `plan.json` and `experiments.json`, and
the weather cache as `weather.json`, all in the data folder.

## Where things live

- Code: this folder. `gdash/` is the Python package, `web/` the front end.
- Data: `%LOCALAPPDATA%\GarminDash\` (SQLite database, downloaded activity
  files, cached token). Override with the `GDASH_DATA_DIR` environment variable.
- Tests: `.\.venv\Scripts\python.exe tests\test_pipeline.py` and `tests\test_features.py` (no account or network needed).

## What the numbers are

Garmin's Personal API does not expose Training Status, Training Load, VO2 max
or Training Readiness, so the training metrics here are computed locally from
the heart-rate and pace samples in each activity file, using published models:

- **Load / fitness / fatigue / form**: Banister TRIMP with 42-day and 7-day
  exponential averages.
- **Aerobic efficiency**: grade-adjusted speed (Minetti cost model) divided by
  heart rate, in metres per heartbeat; **decoupling** compares the two halves.
- **VDOT and race equivalents**: Daniels-Gilbert formula on the fastest
  segment found inside each run.
- **Intensity split**: below LT1, between, above LT2, using Garmin's lactate
  threshold HR when the watch has one.
- **Recovery signal and correlations**: your own biomarkers against your own
  28-day baseline. Heuristics, not medical advice.

Health charts read whichever fields Garmin returns. The **Explore** tab lists
every stored field and shows which one feeds each chart.

## The Analysis tab

`python -m gdash analyze` studies the whole history and writes `analysis.json`
to the data folder. The code is in `gdash/lab/`:

- `extract.py` reads every activity file a second time for detail the charts
  do not need: steady pace/heart-rate segments, time in pace bands, work
  bouts, and the values the watch itself writes into undocumented messages
  (Garmin's VO2 max estimate, performance condition, stamina, Body Battery at
  run time, sweat loss, and your RPE/feel ratings).
- `fitness.py` fits the fitness index: pace at 150 bpm, with heart rate, time
  into the run, measured temperature and dew point, season, time of day and the change of watch/strap separated
  out by regression.
- `response.py` fits how that index responds to training over four-week
  blocks, with bootstrap intervals and held-out tests.
- `study.py` adds the day-level and overnight-recovery models (gradient
  boosting scored on unseen periods), session clustering, the speed profile,
  and writes the conclusions.

The study is observational: it describes patterns in one person's history and
states its uncertainty. It is not a controlled experiment or medical advice.
