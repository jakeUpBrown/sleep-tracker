# PER-15: 2.2 Wire the LED strip and test the sunrise

- **Status:** Done 2026-12-17
- **Created:** 2026-10-14
- **Project:** Sleep Tracker
- **Milestone:** Part 2: After parts arrive
- **Priority:** High
- **Blocks:** PER-19 2.6 Run the full smart wake sequence (first try on a weekend)
- **Blocked by:** [PER-7](PER-7.md) 1.4 Check LED strip parts and plan where it goes; [PER-10](PER-10.md) 1.6 Write sunrise.py (LED light ramp)

---

1 to 2 hours. **Power off before wiring.**

- [ ] Strip 5 V and GND to the 5 V supply, 1000 µF capacitor across them at the strip end. Supply GND also to a Pi GND pin
- [ ] Data: Pi GPIO10 (pin 19, SPI MOSI) → level shifter → 330 Ω → strip data in (check the arrow). Shifter VCC from 5 V supply, enable pin to GND
- [ ] Add `core_freq=250` to `/boot/firmware/config.txt` and reboot (stops SPI flicker on a Pi 3)
- [ ] `~/snooz-env/bin/pip install adafruit-circuitpython-neopixel-spi`, then run Claude's test script (dim warm white)
- [ ] Run `sunrise.py` with a 2-minute ramp to check colours
- [ ] Run a full 15-minute ramp in the dark and set the end brightness to taste
