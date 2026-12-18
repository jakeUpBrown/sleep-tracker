# PER-22: 2.8 Sleep analysis module: sleep onset, light sleep, wake simulation

- **Status:** Done 2026-12-17
- **Created:** 2026-10-15
- **Started:** 2026-10-15
- **Project:** Sleep Tracker
- **Milestone:** Part 2: After parts arrive
- **Priority:** High

---

`analysis/sleep_analysis.py`, standard library only, shared by the web app and `wake.py` so the chart and the alarm always agree.

* Minute bins from the 10-second watch rows (movement scaled by sample count, confident heart rate, posture change from the gravity vector)
* Per-night adaptive thresholds: resting movement level and resting heart rate, so no fixed numbers are needed before real nights exist
* Detects sleep onset, awake stretches, light-sleep stretches, and the live "arousal" signal the alarm fires on
* `simulate_wake()` replays a night against the current alarm settings and reports when the fade would have started and why
* Every threshold is a named tunable with a default; overrides go in `settings.json` under `tuning`
* `analysis/make_test_night.py` writes a realistic synthetic night so the web app and tests work before any real data
* Unit tests in `tests/`, run with `python3 -m unittest discover -s tests`

No real nights are recorded yet, so defaults are first-principles. Tune them from the chart overlay (2.9) once a few nights are in.
