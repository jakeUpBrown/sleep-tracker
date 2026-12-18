# PER-7: 1.4 Check LED strip parts and plan where it goes

- **Status:** Done 2026-12-17
- **Created:** 2026-10-14
- **Project:** Sleep Tracker
- **Milestone:** Part 1: Before parts arrive
- **Priority:** High
- **Blocks:** [PER-15](PER-15.md) 2.2 Wire the LED strip and test the sunrise

---

- [ ] **Level shifter:** check whether a 74AHCT125 was ordered (Pi data is 3.3 V, strip expects 5 V). If not, order one plus female-to-male jumpers, a 1000 µF capacitor and a 330 Ω resistor
- [ ] **Strip type:** SK6812 RGBW (true warm white) is assumed; WS2812B (RGB) also works
- [ ] Check whether the strip has wires attached or needs soldering
- [ ] Pick the spot: behind the headboard or along the top of a wall facing the bed, for indirect light. Measure the length and find the nearest outlet
- [ ] Confirm the strip has its own 5 V supply (not the Pi), and plan a shared ground between Pi and supply
