"""Which end time each policy would have picked on the Walch nights, and the PSG stage at that time.

Sleep in these recordings was not disturbed by any alarm, so this scores only "what state would the stimuli
have ended in", never how the sleeper responds.

Usage: python policy.py ROWS_DIR FORECAST_JSON
"""
import json
import random
import sys
from collections import Counter, defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))  # found under python -I too
from common import BASE, N1, N2, N3, NO_WRIST, REM, STAGE_NAMES, W, Night, mean, quantile, subjects
from analysis.sleep_analysis import simulate_wake  # common puts the repo on sys.path

WINDOW, FADE = 30, 15
CANDIDATES = (30, 20, 10, 0)                          # minutes before the alarm
HORIZON_AT_LEAD = {30: 30, 20: 40, 10: 50, 0: 60}     # forecast horizon when deciding at alarm - 60 min
GROUPS = {"short night (alarm 4.5-5.5 h after sleep onset)": (4.5, 5.0, 5.5),
          "normal night (alarm 6-7.5 h after sleep onset)": (6.0, 6.5, 7.0, 7.5)}
LIGHT = (W, N1)
# forecasts aimed at one stage: (feature set, target, pick the highest or lowest chance, stage, label)
AIMED = (("wrist", "wake", max, W, "forecast, wrist: most likely awake"),
         ("psg_now", "wake", max, W, "forecast, true PSG stage known: most likely awake"),
         ("wrist", "rem", max, REM, "forecast, wrist: most likely REM"),
         ("wrist", "rem", min, REM, "forecast, wrist: least likely REM"),
         ("psg_now", "rem", max, REM, "forecast, true PSG stage known: most likely REM"),
         ("psg_now", "rem", min, REM, "forecast, true PSG stage known: least likely REM"))


def load_predictions(path: Path) -> dict:
    raw = json.loads(path.read_text(encoding="utf-8"))["predictions"]
    out = {}
    for key, rows in raw.items():
        name, target, h, regime = key.split("|")
        if regime == "late":
            out[(name, target, int(h))] = {(sub, s): p for sub, s, p, _ in rows}
    return out


def one_shot(pred, name, target, subject, alarm, best):
    """Decide once, an hour before the alarm, from the forecasts for each candidate end time."""
    s0 = alarm - 3600
    scored = []
    for lead in CANDIDATES:
        p = pred[(name, target, HORIZON_AT_LEAD[lead])].get((subject, s0))
        if p is None:
            return None
        scored.append((p, lead))
    # ties go to the later end time
    return best(scored, key=lambda item: (item[0], item[1] if best is min else -item[1]))[1]


def sequential(pred, name, subject, alarm, threshold):
    """Every 10 minutes ask the 30-minute forecast; start the light the first time it is high enough."""
    for lead in (30, 20, 10):
        p = pred[(name, "lightwake", 30)].get((subject, alarm - (lead + 30) * 60))
        if p is None:
            return None
        if p >= threshold:
            return lead
    return 0


def main() -> int:
    rows_dir, forecast = Path(sys.argv[1]), Path(sys.argv[2])
    pred = load_predictions(forecast)
    thresholds = {name: quantile(sorted(pred[(name, "lightwake", 30)].values()), 2 / 3)
                  for name in ("wrist", "psg_now")}
    nights = [Night(rows_dir, s) for s in subjects(rows_dir) if s not in NO_WRIST]

    for title, hours in GROUPS.items():
        picks = defaultdict(list)       # policy -> [(subject, lead minutes, stage)]
        aimed = defaultdict(list)
        v1 = []                         # (subject, triggered, lead minutes, reason word, stage at start, stage at end)
        skipped = 0
        for night in nights:
            first = night.onset * 30
            for d in hours:
                alarm = -(-int(first + d * 3600) // 300) * 300
                if alarm > night.end:
                    continue
                stage = {lead: night.stage_before(alarm - lead * 60) for lead in CANDIDATES}
                choice = {
                    "fixed: end at the alarm": 0,
                    "fixed: end at window start": 30,
                    "forecast, wrist: most likely light or awake": one_shot(pred, "wrist", "lightwake", night.subject, alarm, max),
                    "forecast, wrist: least likely deep": one_shot(pred, "wrist", "deep", night.subject, alarm, min),
                    "forecast, wrist: wait-and-see, 30 min ahead": sequential(pred, "wrist", night.subject, alarm, thresholds["wrist"]),
                    "forecast, true PSG stage known: light or awake": one_shot(pred, "psg_now", "lightwake", night.subject, alarm, max),
                    "forecast, true PSG stage known: least likely deep": one_shot(pred, "psg_now", "deep", night.subject, alarm, min),
                    "forecast, true PSG stage known: wait-and-see": sequential(pred, "psg_now", night.subject, alarm, thresholds["psg_now"]),
                }
                if any(v is None for v in stage.values()) or any(v is None for v in choice.values()):
                    skipped += 1
                    continue
                light = [lead for lead in CANDIDATES if stage[lead] in LIGHT]
                choice["hindsight: a light or awake candidate if any"] = min(light) if light else 0
                choice["hindsight: latest candidate not in deep sleep"] = min(
                    [lead for lead in CANDIDATES if stage[lead] != N3] or [0])
                for name, lead in choice.items():
                    picks[name].append((night.subject, lead, stage[lead]))
                for lead in CANDIDATES:
                    picks["any candidate (base rate)"].append((night.subject, lead, stage[lead]))
                for name, target, best, _, label in AIMED:
                    lead = one_shot(pred, name, target, night.subject, alarm, best)
                    aimed[label].append((night.subject, lead, stage[lead]))

                sim = simulate_wake(night.rows, BASE + alarm, WINDOW, FADE)
                start = sim["fade_start"] - BASE + (1 if sim["trigger"] else 0)
                end = min(start + FADE * 60, alarm)
                v1.append((night.subject, bool(sim["trigger"]), (alarm - start) / 60,
                           (sim["trigger"] or "none").split()[0], night.stage_before(start), night.stage_before(end)))

        def share(items, stages):
            return mean(1.0 if stage in stages else 0.0 for _, _, stage in items)

        def interval(items, stages, n_boot=2000):
            by_night = defaultdict(list)
            for item in items:
                by_night[item[0]].append(item)
            keys = sorted(by_night)
            rng = random.Random(5)
            values = []
            for _ in range(n_boot):
                sample = [i for _ in keys for i in by_night[rng.choice(keys)]]
                values.append(share(sample, stages))
            values.sort()
            return quantile(values, 0.025), quantile(values, 0.975)

        n = len(picks["fixed: end at the alarm"])
        n_nights = len({sub for sub, _, _ in picks["fixed: end at the alarm"]})
        print(f"\n=== {title}: {n} alarms on {n_nights} nights ({skipped} skipped: unscored epoch or wrist gap) ===")
        print(f"{'policy':52} {'light/awake [95% CI]':>24} {'deep [95% CI]':>22}   W   N1   N2   N3  REM   min early")
        for name, items in picks.items():
            lo, hi = interval(items, LIGHT)
            dlo, dhi = interval(items, (N3,))
            mix = Counter(stage for _, _, stage in items)
            cells = " ".join(f"{100 * mix[s] / len(items):4.0f}" for s in (W, N1, N2, N3, REM))
            print(f"{name:52} {100 * share(items, LIGHT):5.1f} [{100 * lo:4.1f},{100 * hi:5.1f}]      "
                  f"{100 * share(items, (N3,)):5.1f} [{100 * dlo:4.1f},{100 * dhi:5.1f}]   {cells}   "
                  f"{mean(lead for _, lead, _ in items):5.1f}")

        print(f"{'aimed at one stage':52} {'in that stage [95% CI]':>24} {'any candidate [95% CI]':>24}   min early")
        for _, _, _, wanted, label in AIMED:
            lo, hi = interval(aimed[label], (wanted,))
            base = picks["any candidate (base rate)"]
            blo, bhi = interval(base, (wanted,))
            print(f"{label:52} {100 * share(aimed[label], (wanted,)):5.1f} [{100 * lo:4.1f},{100 * hi:5.1f}]      "
                  f"{100 * share(base, (wanted,)):5.1f} [{100 * blo:4.1f},{100 * bhi:5.1f}]        "
                  f"{mean(lead for _, lead, _ in aimed[label]):5.1f}")

        fired = [x for x in v1 if x[1]]
        leads = sorted(x[2] for x in fired)
        print(f"v1 (simulate_wake, window {WINDOW}, fade {FADE}): trigger on {len(fired)}/{len(v1)} alarms; "
              f"fade starts a median {quantile(leads, 0.5):.1f} min before the alarm "
              f"(quartiles {quantile(leads, 0.25):.1f}-{quantile(leads, 0.75):.1f}); "
              f"within 1 min of the window opening on {sum(1 for x in leads if x >= WINDOW - 1)}/{len(fired)}")
        print("   trigger kinds:", dict(Counter(x[3] for x in fired)))
        for label, index, items in (("at the trigger (triggered alarms)", 4, fired), ("when the fade ends (all alarms)", 5, v1)):
            scored = [(sub, 0, x) for sub, *_rest, x in [(i[0], i[index]) for i in items] if x is not None]
            lo, hi = interval(scored, LIGHT)
            dlo, dhi = interval(scored, (N3,))
            mix = Counter(stage for _, _, stage in scored)
            cells = " ".join(f"{STAGE_NAMES[s]} {100 * mix[s] / len(scored):.0f}" for s in (W, N1, N2, N3, REM))
            print(f"   stage {label}: light/awake {100 * share(scored, LIGHT):.1f} [{100 * lo:.1f},{100 * hi:.1f}], "
                  f"deep {100 * share(scored, (N3,)):.1f} [{100 * dlo:.1f},{100 * dhi:.1f}]  ({cells}; n={len(scored)})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
