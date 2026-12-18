# PER-21: 1.10 Install the phone web app (alarm settings + sleep charts)

- **Status:** Done 2026-10-15
- **Created:** 2026-10-15
- **Started:** 2026-10-15
- **Project:** Sleep Tracker
- **Milestone:** Part 1: Before parts arrive
- **Related:** [PER-13](PER-13.md) 1.9 Write wake.py (smart wake controller service); [PER-11](PER-11.md) 1.7 Write watch_logger.py (Bangle → CSV over Bluetooth)

---

The Pi serves a small page on port 8000 that you add to your phone's home screen. Set the smart alarm (on/off, wake-up time, smart wake window) and view each night's movement and heart rate from the watch.

Code is written and tested on sample data. Files are in the project folder `web/`: `install_sleepweb.sh` (paste into the Pi over SSH), `setup.md` (steps), `sleepweb.py`, `sleepweb.html`.

- [X] Paste `install_sleepweb.sh` into the Pi's terminal
- [X] Reserve the Pi's IP address in the router
- [X] Open the printed address in Chrome on the phone and Add to Home screen

Settings are saved to `~/sleeptracker/settings.json`, which [wake.py](<http://wake.py>) (1.9) will read.
