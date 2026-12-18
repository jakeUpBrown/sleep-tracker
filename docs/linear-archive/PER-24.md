# PER-24: 2.10 Watch alarm screen and logger command channel

- **Status:** Done 2026-12-17
- **Created:** 2026-10-15
- **Started:** 2026-10-15
- **Project:** Sleep Tracker
- **Milestone:** Part 2: After parts arrive
- **Priority:** High

---

The watch takes one Bluetooth connection, so `watch_logger.py` stays the only process talking to it and `wake.py` asks it to buzz through a small command file.

* `watch/src/pilog.alarm.js`: alarm screen the Pi starts at alarm time. Buzzes every 30 s, stops on the button (not on touch), sends `PL,AWAKE,<time>` back to the Pi, gives up after 10 minutes. Recording keeps running underneath
* `watch_logger.py`: reads `~/sleeptracker/watch-cmd.json` (`alarm`, `stop`, `buzz`), writes `~/sleeptracker/watch-status.json` (connected, last row, awake), handles the `PL,AWAKE` line
* Rebuilt `watch/pilog_install.js` (version 0.4): upload it again with the Web IDE after updating

After `git pull && ./install.sh`:

- [ ] Re-upload the watch app
- [ ] Restart the logger (`pkill -f watch_logger.py`, then start it as usual)
- [ ] `~/snooz-env/bin/python ~/sleeptracker/code/wake/wake.py --test-buzz` buzzes the watch
