# PER-23: 2.9 Web app: sleep diary, fade length, light-sleep overlay

- **Status:** Done 2026-12-17
- **Created:** 2026-10-15
- **Started:** 2026-10-15
- **Project:** Sleep Tracker
- **Milestone:** Part 2: After parts arrive
- **Priority:** High

---

Changes to `web/sleepweb.py` and `web/sleepweb.html`.

* **Diary card** per night: melatonin yes/no, sober yes/no, sleep rating 1 to 10, notes. Saved to `~/sleeptracker/data/diary.json`. This is the ground truth for judging whether the light-sleep signal means anything
* **Fade length** setting on the alarm card (`fade_minutes`, default 15), and a summary sentence that explains the window, fade and buzz in plain words
* **Chart overlay**: light-sleep and awake stretches shaded, sleep onset and final wake marked, and the moment the fade would have started under the current settings (or did start, when `wake-YYYY-MM-DD.json` exists for that night)
* Stats: time asleep, average and lowest heart rate
* Still standard library only, 12-hour clock everywhere
