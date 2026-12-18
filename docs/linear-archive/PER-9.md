# PER-9: 1.2 Run a SNOOZ-only "dumb" alarm for a few nights

- **Status:** Canceled 2026-12-17
- **Created:** 2026-10-14
- **Project:** Sleep Tracker
- **Milestone:** Part 1: Before parts arrive
- **Priority:** High
- **Blocks:** PER-18 2.5 Test watch and SNOOZ on Bluetooth at the same time

---

A usable first version that proves the Bluetooth link is reliable from the bedroom.

- [ ] At bedtime, turn the SNOOZ on (menu or `snooz_ctl.py on 40`)
- [ ] Schedule the fade, e.g. for a 6:30 wake: `systemd-run --user --on-calendar="06:15" ~/snooz-env/bin/python ~/snooz_ctl.py fadeout 900`
- [ ] Check it's queued with `systemctl --user list-timers`. If user timers don't fire while logged out, run `sudo loginctl enable-linger <user>` once
- [ ] Each morning check whether it faded. Failures are usually the phone app holding the connection or the Pi being too far away; the `snooz_ctl.py` error says which
- [ ] Repeat for a few nights

Keep the phone alarm on.
