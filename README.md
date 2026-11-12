# Garmin dashboard

A local dashboard for your own Garmin data: training load, running fitness and
performance, per-run breakdowns, and sleep/recovery biomarkers with insights.

Data comes from Garmin's official **Personal API** (opened October 2026), is
stored on this PC only, and is served to your browser from `127.0.0.1`.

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

## Commands

| Command | What it does |
|---|---|
| `sync` | Pulls anything new. Safe to stop and re-run; it resumes. `--since 2023-01-01` limits health history, `--files runs` skips non-run files. |
| `serve` | Starts the dashboard. `--demo` for simulated data, `--port N` to change port. The **Sync now** button does the same as `sync`. |
| `probe` | Tests the key and writes the *structure* (no values) of each response to `probe.json` in the data folder. |
| `status` | Shows what is stored locally. |
| `reprocess` | Recomputes all metrics from files already on disk, with no API calls. |
| `analyze` | Runs the training-response study that fills the **Analysis** tab. Takes about 20 seconds. Also runs automatically after **Sync now**. |

## Where things live

- Code: this folder. `gdash/` is the Python package, `web/` the front end.
- Data: `%LOCALAPPDATA%\GarminDash\` (SQLite database, downloaded activity
  files, cached token). Override with the `GDASH_DATA_DIR` environment variable.
- Tests: `.\.venv\Scripts\python.exe tests\test_pipeline.py` (no account needed).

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
  into the run, season, time of day and the change of watch/strap separated
  out by regression.
- `response.py` fits how that index responds to training over four-week
  blocks, with bootstrap intervals and held-out tests.
- `study.py` adds the day-level and overnight-recovery models (gradient
  boosting scored on unseen periods), session clustering, the speed profile,
  and writes the conclusions.

The study is observational: it describes patterns in one person's history and
states its uncertainty. It is not a controlled experiment or medical advice.
