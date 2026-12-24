"""What v1 did, and would have done, on your own recorded nights. Prints only; writes nothing.

Usage: python my_nights.py DATA_DIR [--alarm HH:MM] [--window 30] [--fade 15]

DATA_DIR is a copy of the Pi's ~/sleeptracker/data: watch-YYYY-MM-DD.csv per night, and wake-YYYY-MM-DD.json
for the nights the alarm ran. Every night is replayed through simulate_wake() with today's thresholds and the
window and fade given here, at that night's logged alarm time (--alarm for nights without a wake log).
"""
import argparse
import json
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from analysis.sleep_analysis import (DEFAULT_SETTINGS, Detector, alarm_unix_for_night, analyze,  # noqa: E402
                                     read_rows, simulate_wake)

LAST_MINUTES = 90        # trigger episodes are counted over this long before the alarm
EPISODE_SECONDS = 300    # triggers closer together than this are one episode
MIN_ROWS = 360           # an hour of 10-second rows
TRAILING_NIGHTS = 14


def clock12(unix) -> str:
    return datetime.fromtimestamp(unix).strftime("%I:%M %p").lstrip("0")


def median(values):
    s = sorted(values)
    return (s[(len(s) - 1) // 2] + s[len(s) // 2]) / 2 if s else float("nan")


def second_of_day(unix) -> int:
    t = datetime.fromtimestamp(unix)
    return t.hour * 3600 + t.minute * 60 + t.second


def trigger_episodes(rows, start, end) -> list[tuple[int, str]]:
    detector = Detector()
    episodes = []
    for row in rows:
        if row.t > end:
            break
        detector.add(row)
        if row.t < start:
            continue
        text = detector.arousal_now()
        if text and (not episodes or row.t - episodes[-1][0] > EPISODE_SECONDS):
            episodes.append((row.t, text.split()[0]))
    return episodes


def replay(date: str, rows: list, log: dict | None, alarm_time: str, window: int, fade: int) -> dict:
    alarm = (log or {}).get("alarm_unix") or alarm_unix_for_night(date, alarm_time, rows)
    sim = simulate_wake(rows, alarm, window, fade)
    night = analyze(rows)
    return {"date": date, "rows": len(rows), "alarm": alarm, "sim": sim, "asleep": night["asleep_minutes"],
            "final_wake": night["final_wake"],
            "episodes": trigger_episodes(rows, alarm - LAST_MINUTES * 60, alarm)}


def describe(night: dict) -> str:
    sim, alarm = night["sim"], night["alarm"]
    lead = (alarm - sim["fade_start"]) / 60
    did = f"{sim['trigger'].split()[0]} at {clock12(sim['trigger_t'])}" if sim["trigger"] else sim["reason"]
    kinds = Counter(kind for _, kind in night["episodes"])
    up = night["final_wake"]
    awake = "-" if up is None else f"{clock12(up)} ({(up - alarm) / 60:+.0f} min)"
    asleep = f"{night['asleep'] // 60}h{night['asleep'] % 60:02d}"
    return (f"{night['date']}  {night['rows']:5d}  {asleep:>6}  {clock12(alarm):>8}  {did:22}  {lead:4.0f} min  "
            f"{', '.join(f'{k} {v}' for k, v in sorted(kinds.items())) or 'none':28}  {awake}")


def summarise(nights: list[dict], window: int, fade: int) -> None:
    fired = [n for n in nights if n["sim"]["trigger"]]
    leads = sorted((n["alarm"] - n["sim"]["fade_start"]) / 60 for n in fired)
    print(f"\n{len(nights)} nights replayed with window {window}, fade {fade}")
    print(f"  v1 would have triggered on {len(fired)}: "
          f"{dict(Counter(n['sim']['trigger'].split()[0] for n in fired))}")
    if leads:
        opening = sum(1 for n in fired if n["sim"]["trigger_t"] - n["sim"]["window_start"] <= 60)
        print(f"  fade start: a median {median(leads):.1f} min before the alarm "
              f"(range {leads[0]:.1f}-{leads[-1]:.1f}); within a minute of the window opening on {opening}")
    kinds = Counter(kind for n in nights for _, kind in n["episodes"])
    print(f"  trigger episodes in the last {LAST_MINUTES} min, all nights: {dict(kinds)} "
          "(a heart-rate trigger only fires when no movement or turn does)")

    woke = [n for n in nights if n["final_wake"] is not None]
    if woke:
        offsets = [(n["final_wake"] - n["alarm"]) / 60 for n in woke]
        print(f"  final wake found on {len(woke)} nights: before the window opened on "
              f"{sum(o < -window for o in offsets)}, inside it on {sum(-window <= o < 0 for o in offsets)}, "
              f"at or after the alarm on {sum(o >= 0 for o in offsets)}")
    errors, alarm_errors = [], []
    for i, n in enumerate(woke):
        earlier = [second_of_day(m["final_wake"]) for m in woke[max(0, i - TRAILING_NIGHTS):i]]
        if len(earlier) >= 3:
            errors.append(abs(second_of_day(n["final_wake"]) - median(earlier)) / 60)
            alarm_errors.append(abs(n["final_wake"] - n["alarm"]) / 60)
    if errors:
        print(f"  predicting the final wake time on {len(errors)} nights: the median of the {TRAILING_NIGHTS} nights "
              f"before is off by a median {median(errors):.0f} min, the alarm time by {median(alarm_errors):.0f} min")


def summarise_logs(logs: dict) -> None:
    ran = [log for log in logs.values() if log.get("fade_start")]
    if not ran:
        return
    leads = [(log["alarm_unix"] - log["fade_start"]) / 60 for log in ran]
    buzz = [log.get("buzz") or {} for log in ran]
    # from the alarm time, not first_sent: since the buzz ramp that is when the alarm screen went up
    presses = [log["buzz"]["awake"] - log["alarm_unix"] for log in ran
               if (log.get("buzz") or {}).get("awake") and log["buzz"].get("first_sent")]
    print(f"\n{len(ran)} wake logs with a fade (what the alarm really did)")
    print(f"  reasons: {dict(Counter(log.get('reason') for log in ran))}")
    print(f"  triggers: {dict(Counter((log.get('trigger') or 'none').split()[0] for log in ran))}")
    print(f"  fade start: a median {median(leads):.1f} min before the alarm")
    print(f"  buzz ended by: {dict(Counter(b.get('stopped') for b in buzz))}; "
          f"never sent because already awake: {sum(1 for b in buzz if b.get('awake') and not b.get('first_sent'))}")
    if presses:
        print(f"  button pressed a median {median(presses):.0f} s after the alarm time ({len(presses)} mornings)")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("data", type=Path)
    parser.add_argument("--alarm", default=DEFAULT_SETTINGS["alarm_time"])
    parser.add_argument("--window", type=int, default=DEFAULT_SETTINGS["window_minutes"])
    parser.add_argument("--fade", type=int, default=DEFAULT_SETTINGS["fade_minutes"])
    args = parser.parse_args()

    logs = {p.stem[5:]: json.loads(p.read_text(encoding="utf-8")) for p in sorted(args.data.glob("wake-*.json"))}
    nights = []
    print(f"{'night':10}  {'rows':>5}  {'asleep':>6}  {'alarm':>8}  {'v1 would have':22}  {'before':>8}  "
          f"{f'episodes, last {LAST_MINUTES} min':28}  final wake (vs alarm)")
    for path in sorted(args.data.glob("watch-*.csv")):
        date = path.stem[6:]
        rows = read_rows(path)
        if len(rows) < MIN_ROWS:
            print(f"{date}  {len(rows):5d}  too short, skipped")
            continue
        nights.append(replay(date, rows, logs.get(date), args.alarm, args.window, args.fade))
        print(describe(nights[-1]))
    if nights:
        summarise(nights, args.window, args.fade)
    summarise_logs(logs)
    return 0


if __name__ == "__main__":
    sys.exit(main())
