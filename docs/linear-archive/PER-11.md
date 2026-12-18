# PER-11: 1.7 Write watch_logger.py (Bangle → CSV over Bluetooth)

- **Status:** Done 2026-10-15
- **Created:** 2026-10-14
- **Project:** Sleep Tracker
- **Milestone:** Part 1: Before parts arrive
- **Priority:** High
- **Blocks:** [PER-16](PER-16.md) 2.3 Set up the Bangle.js 2 and test logging
- **Related:** [PER-21](PER-21.md) 1.10 Install the phone web app (alarm settings + sleep charts)

---

Software Claude writes before the hardware lands (2 of 4).

* Connects to the Bangle.js 2 over Bluetooth from the Pi
* Logs one line a minute (time, movement, heart rate) to a CSV
* Can send a buzz command to the watch
