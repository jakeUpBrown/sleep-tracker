# PER-10: 1.6 Write sunrise.py (LED light ramp)

- **Status:** Done 2026-12-17
- **Created:** 2026-10-14
- **Project:** Sleep Tracker
- **Milestone:** Part 1: Before parts arrive
- **Priority:** High
- **Blocks:** [PER-15](PER-15.md) 2.2 Wire the LED strip and test the sunrise

---

Software Claude writes before the hardware lands (1 of 4).

* Ramp from off to full over 15 minutes: deep red → orange → warm white, brightness rising slowly at first
* "Fake strip" mode that prints the colour at each step, so timing can be checked before the strip arrives
* Target SK6812 RGBW, with WS2812B fallback (warm colours mixed from red and green)
