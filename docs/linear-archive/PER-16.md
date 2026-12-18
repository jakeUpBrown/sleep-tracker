# PER-16: 2.3 Set up the Bangle.js 2 and test logging

- **Status:** Done 2026-10-15
- **Created:** 2026-10-14
- **Project:** Sleep Tracker
- **Milestone:** Part 2: After parts arrive
- **Priority:** High
- **Blocks:** PER-18 2.5 Test watch and SNOOZ on Bluetooth at the same time; PER-17 2.4 Record-only nights (3+) and tune thresholds from the data
- **Blocked by:** [PER-12](PER-12.md) 1.8 Write the Bangle.js sleep app; [PER-8](PER-8.md) 1.5 Get ready for the Bangle.js 2; [PER-11](PER-11.md) 1.7 Write watch_logger.py (Bangle → CSV over Bluetooth)

---

About 1 hour.

- [ ] Charge fully. In the app loader (Chrome, laptop): connect, update firmware if offered, "Set Bangle.js Time" (More tab)
- [ ] Install the custom sleep app via the Espruino Web IDE or the loader's custom upload
- [ ] On the Pi, run `watch_logger.py`: a line every minute, and moving the wrist raises the movement number
- [ ] Test the buzz command from the Pi
- [ ] Set a normal alarm on the watch (built-in Alarms app) a few minutes after usual wake time as the safety net
