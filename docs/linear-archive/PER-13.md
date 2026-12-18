# PER-13: 1.9 Write wake.py (smart wake controller service)

- **Status:** Done 2026-12-17
- **Created:** 2026-10-14
- **Started:** 2026-10-15
- **Project:** Sleep Tracker
- **Milestone:** Part 1: Before parts arrive
- **Priority:** Medium
- **Blocks:** PER-19 2.6 Run the full smart wake sequence (first try on a weekend)
- **Related:** [PER-21](PER-21.md) 1.10 Install the phone web app (alarm settings + sleep charts)

---

Smart wake controller, running as the `sleepwake` systemd service in `~/snooz-env`. No LED for now: the SNOOZ fade is the wake stimulus, the watch buzz is the last resort.

* Reads `~/sleeptracker/settings.json` written by the web app: `enabled`, `alarm_time` (the time you must be awake by), `window_minutes`, `fade_minutes`
* From `alarm_time - window_minutes` it follows the live watch CSV and starts the SNOOZ fade at the first light-sleep sign (movement burst, turning over, or heart-rate rise)
* If nothing is seen by `alarm_time - fade_minutes`, the fade starts then. The fade always ends by `alarm_time`
* At `alarm_time` the watch buzzes every 30 s until the button is pressed (the watch reports "awake" back to the Pi) or 10 minutes pass
* Works with no watch data at all (fade at the fallback time), so it is also the "dumb" alarm
* Writes `~/sleeptracker/data/wake-YYYY-MM-DD.json` with what happened each night; the web app shows it on that night's chart
* `wake.py --status`, `--simulate DATE`, `--test-buzz`, `--test-fade SECONDS` for checking it over SSH
