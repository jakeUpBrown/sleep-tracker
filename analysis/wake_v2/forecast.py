"""Forecast skill on the Walch nights: how well the sleep stage h minutes ahead can be told from
(a) the clock, (b) the watch's own signals, (c) the true PSG stage now. Leave-one-subject-out.

Usage: python forecast.py ROWS_DIR OUT_JSON [--jobs N]
"""
import argparse
import json
import math
import pickle
import sys
from collections import defaultdict
from multiprocessing import Pool
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))  # found under python -I too
from common import (BASE, EPOCH, N1, N2, N3, NO_WRIST, REM, W, Logistic, Night, auc, brier, cluster_bootstrap,
                    detector_pass, mean, subjects, within_night)

GRID = 300
HORIZONS = (0, 5, 10, 15, 20, 30, 40, 50, 60, 90)       # minutes ahead
TARGETS = {"deep": (N3,), "lightwake": (W, N1), "rem": (REM,), "wake": (W,)}
REGIMES = {"late": 4.0, "night": 1.0}                    # the target time is at least this many hours after sleep onset
POSTURE_DEGREES = 15.0


# ---------- features from the watch rows, as known at decision time s ----------

def wrist_snapshot(det, s, recent):
    """Features at s seconds from PSG start, from the Detector's state and the last hour of rows. None when
    there is no onset yet or the data stops short of s."""
    if det.onset is None or not det.minutes:
        return None
    mins = det.minutes
    if BASE + s - (mins[-1].t + 60) > 180:
        return None  # a gap in the wrist data
    hours = (BASE + s - det.onset) / 3600
    if hours < 0.5 or det.resting_mov is None:
        return None

    def back(minutes):
        lo = BASE + s - minutes * 60
        out = []
        for m in reversed(mins):
            if m.t < lo:
                break
            out.append(m)
        return out

    w5, w15, w30, w60 = back(5), back(15), back(30), back(60)
    rest = max(det.resting_mov, 1e-6)

    def lmov(window):
        values = [m.mov for m in window if m.mov is not None]
        return math.log(max(mean(values), 1e-6) / rest) if values else 0.0

    since_act = 180.0
    for m in reversed(mins):
        if m.active:
            since_act = min(180.0, (BASE + s - m.t) / 60)
            break
        if BASE + s - m.t > 180 * 60:
            break
    hr5 = [m.hr for m in w5 if m.hr is not None]
    hr10 = [m.hr for m in back(10) if m.hr is not None]
    hr_old = [m.hr for m in w30 if m.hr is not None and m.t < BASE + s - 20 * 60]
    resting_hr = det.resting_hr
    rows10 = [row.hr for rs, row, _ in recent if s - 600 < rs <= s and row.hr is not None]
    hr_sd = 0.0
    if len(rows10) >= 10:
        mu = mean(rows10)
        hr_sd = math.sqrt(mean((v - mu) ** 2 for v in rows10))

    def lclean(seconds):
        rows = [(clean, row.samples) for rs, row, clean in recent if s - seconds < rs <= s and row.samples]
        total = sum(n for _, n in rows)
        return math.log10(sum(c for c, _ in rows) / total + 1e-4) if total else -4.0

    hr_ok = bool(hr5) and resting_hr is not None
    features = {
        "t": hours, "t2": hours * hours,
        "lmov5": lmov(w5), "lmov15": lmov(w15), "lmov60": lmov(w60),
        "act30": float(sum(m.active for m in w30)),
        "since_act": math.log1p(since_act),
        "post60": float(sum(1 for m in w60 if m.posture_deg is not None and m.posture_deg > POSTURE_DEGREES)),
        "hr5d": mean(hr5) - resting_hr if hr_ok else 0.0,
        "hr_slope": mean(hr10) - mean(hr_old) if hr10 and hr_old else 0.0,
        "hr_sd": hr_sd,
        "light30": mean(1.0 if (m.light or m.awake) else 0.0 for m in w30) if w30 else 0.0,
        "awake60": float(sum(m.awake for m in w60)),
        "lclean5": lclean(300), "lclean15": lclean(900), "lclean60": lclean(3600),
    }
    return s, features


CLOCK = ("t", "t2")
WRIST = CLOCK + ("lmov5", "lmov15", "lmov60", "act30", "since_act", "post60", "hr5d", "hr_slope", "hr_sd",
                 "light30", "awake60")
WRIST_MOV = CLOCK + ("lmov5", "lmov15", "lmov60", "act30", "since_act", "post60", "light30", "awake60")
WRIST_CLEAN = WRIST + ("lclean5", "lclean15", "lclean60")
PSG = ("pt", "pt2", "is_n1", "is_n2", "is_n3", "is_rem", "bout", "since_rem", "since_n3", "since_w",
       "rem30", "n330")
FEATURE_SETS = {"clock": CLOCK, "wrist": WRIST, "wrist_mov": WRIST_MOV, "wrist_clean": WRIST_CLEAN, "psg_now": PSG,
                "psg_stage": ("pt", "pt2", "is_n1", "is_n2", "is_n3", "is_rem")}


def psg_features(night: Night, s: int):
    """What a perfect stager would know at s: the true stage now and the hypnogram so far."""
    index = s // EPOCH - 1  # the epoch that has just ended
    if index < night.onset or night.epochs[index] is None:
        return None
    now = night.epochs[index]
    bout = 0
    i = index
    while i >= 0 and night.epochs[i] == now:
        bout += 1
        i -= 1

    def since(stage, cap):
        for j in range(index, max(-1, index - cap * 2), -1):
            if night.epochs[j] == stage:
                return (index - j) / 2
        return float(cap)

    last30 = [e for e in night.epochs[max(0, index - 59):index + 1] if e is not None]
    hours = (s - night.onset * EPOCH) / 3600
    return {
        "pt": hours, "pt2": hours * hours,
        "is_n1": float(now == N1), "is_n2": float(now == N2), "is_n3": float(now == N3), "is_rem": float(now == REM),
        "bout": math.log1p(bout / 2), "since_rem": math.log1p(since(REM, 180)), "since_n3": math.log1p(since(N3, 240)),
        "since_w": math.log1p(since(W, 240)),
        "rem30": mean(1.0 if e == REM else 0.0 for e in last30), "n330": mean(1.0 if e == N3 else 0.0 for e in last30),
    }


def build_points(rows_dir: Path) -> list[dict]:
    points = []
    for subject in subjects(rows_dir):
        if subject in NO_WRIST:
            continue
        night = Night(rows_dir, subject)
        _, _, snaps = detector_pass(night, GRID, snapshot=wrist_snapshot)
        for snap in snaps:
            if snap is None:
                continue
            s, features = snap
            psg = psg_features(night, s)
            if psg is None:
                continue
            stages = {}
            for h in HORIZONS:
                tau = s + h * 60
                if tau <= night.end:
                    stages[h] = night.stage_before(tau)
            points.append({"subject": subject, "s": s, "x": {**features, **psg}, "stage": stages,
                           "hours": psg["pt"]})
    return points


# ---------- one configuration: leave-one-subject-out predictions ----------

def run_config(job):
    """Leave-one-subject-out predictions of every feature set for one target, horizon and regime."""
    path, target, horizon, regime, ridge = job
    with open(path, "rb") as f:
        points = pickle.load(f)
    positive = TARGETS[target]
    min_hours = REGIMES[regime]
    usable = [p for p in points if p["stage"].get(horizon) is not None
              and p["hours"] + horizon / 60 >= min_hours]
    by_subject = defaultdict(list)
    for p in usable:
        by_subject[p["subject"]].append(p)
    results = {}
    for set_name, names in FEATURE_SETS.items():
        predictions = []
        for held in sorted(by_subject):
            train = [p for s, ps in by_subject.items() if s != held for p in ps]
            xs = [[p["x"][n] for n in names] for p in train]
            ys = [1.0 if p["stage"][horizon] in positive else 0.0 for p in train]
            if sum(ys) < 3:
                rate = sum(ys) / len(ys)
                for p in by_subject[held]:
                    predictions.append((held, p["s"], rate, p["stage"][horizon] in positive))
                continue
            model = Logistic(ridge).fit(xs, ys)
            for p in by_subject[held]:
                predictions.append((held, p["s"], model.predict([p["x"][n] for n in names]),
                                    p["stage"][horizon] in positive))
        results[set_name] = predictions
    summaries = {name: summarise(predictions, results["clock"]) for name, predictions in results.items()}
    return (target, horizon, regime), results, summaries


def summarise(predictions, clock_predictions):
    groups = defaultdict(list)
    clock = {(sub, s): p for sub, s, p, _ in clock_predictions}
    for sub, s, p, y in predictions:
        groups[sub].append((p, y, clock[(sub, s)]))
    everything = [item for items in groups.values() for item in items]

    def auc_of(items):
        return auc([i[0] for i in items], [i[1] for i in items])

    def bss_of(items):
        ref = brier([i[2] for i in items], [i[1] for i in items])
        return 1 - brier([i[0] for i in items], [i[1] for i in items]) / ref if ref else float("nan")

    def auc_gain(items):
        return auc_of(items) - auc([i[2] for i in items], [i[1] for i in items])

    wn = within_night(groups, 0)
    wn_clock = within_night(groups, 2)
    return {
        "wn_auc": wn[0], "wn_ci": (wn[1], wn[2]), "wn_nights": wn[3], "wn_clock": wn_clock[0],
        "n": len(everything), "positives": sum(1 for i in everything if i[1]), "subjects": len(groups),
        "rate": mean(1.0 if i[1] else 0.0 for i in everything),
        "auc": auc_of(everything), "auc_ci": cluster_bootstrap(groups, auc_of, 400),
        "bss": bss_of(everything), "bss_ci": cluster_bootstrap(groups, bss_of, 400),
        "auc_gain": auc_gain(everything), "auc_gain_ci": cluster_bootstrap(groups, auc_gain, 400),
    }


# ---------- model-free: how long does the true stage stay informative? ----------

def persistence_job(job):
    rows_dir, regime, h = job
    min_hours = REGIMES[regime]
    nights = [Night(Path(rows_dir), s) for s in subjects(Path(rows_dir))]
    groups = defaultdict(list)
    for night in nights:
        first = night.onset * EPOCH
        for tau in range(int(first + min_hours * 3600), night.end + 1, 60):
            s = tau - h * 60
            if s < first:
                continue
            a, b = night.stage_before(s), night.stage_before(tau)
            if a is not None and b is not None:
                groups[night.subject].append((a, b))
    pairs = [p for ps in groups.values() for p in ps]
    row = {"pairs": len(pairs), "agree": mean(1.0 if a == b else 0.0 for a, b in pairs)}
    for name, positive in TARGETS.items():
        def stay(items, positive=positive):
            inside = [b in positive for a, b in items if a in positive]
            return mean(1.0 if v else 0.0 for v in inside) if inside else float("nan")

        def base(items, positive=positive):
            return mean(1.0 if b in positive else 0.0 for _, b in items)

        def other(items, positive=positive):
            outside = [b in positive for a, b in items if a not in positive]
            return mean(1.0 if v else 0.0 for v in outside) if outside else float("nan")

        row[name] = {"now_in": stay(pairs), "now_in_ci": cluster_bootstrap(groups, stay, 400),
                     "now_out": other(pairs), "base": base(pairs),
                     "n_in": sum(1 for a, _ in pairs if a in positive),
                     "nights_in": sum(1 for ps in groups.values() if any(a in positive for a, _ in ps))}
    return regime, h, row


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("rows", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("--jobs", type=int, default=20)
    parser.add_argument("--ridge", type=float, default=1.0)
    args = parser.parse_args()

    points = build_points(args.rows)
    print(f"{len(points)} decision points from {len({p['subject'] for p in points})} nights", flush=True)
    cache = args.out.with_name(args.out.stem + "-points.pkl")  # read back by the worker processes
    with open(cache, "wb") as f:
        pickle.dump(points, f)

    jobs = [(str(cache), target, h, regime, args.ridge)
            for regime in REGIMES for target in TARGETS for h in HORIZONS]
    lags = (1, 5, 10, 15, 20, 30, 45, 60, 90)
    results, summary = {}, {}
    persist = {regime: {} for regime in REGIMES}
    with Pool(args.jobs) as pool:
        pending = pool.imap_unordered(persistence_job, [(str(args.rows), r, h) for r in REGIMES for h in lags])
        for (target, h, regime), predictions, summaries in pool.imap_unordered(run_config, jobs, chunksize=1):
            for set_name in FEATURE_SETS:
                results[(set_name, target, h, regime)] = predictions[set_name]
                summary[f"{regime}|{target}|{h}|{set_name}"] = summaries[set_name]
        for regime, h, row in pending:
            persist[regime][h] = row
    persist = {regime: dict(sorted(rows.items())) for regime, rows in persist.items()}
    args.out.write_text(json.dumps({
        "summary": summary, "persistence": persist,
        "predictions": {"|".join(map(str, k)): v for k, v in results.items()},
    }), encoding="utf-8")

    for regime in REGIMES:
        print(f"\n=== target time at least {REGIMES[regime]} h after sleep onset ===")
        for target in TARGETS:
            first = summary[f"{regime}|{target}|0|clock"]
            print(f"\n{target}: within-night AUC [95% CI] by minutes ahead   (h=0: n={first['n']}, positives={first['positives']}, base rate {first['rate']:.3f})")
            print("ahead nights " + "  ".join(f"{name:>22}" for name in FEATURE_SETS) + "   | pooled AUC: " + " ".join(FEATURE_SETS))
            for h in HORIZONS:
                cells, pooled = [], []
                for name in FEATURE_SETS:
                    r = summary[f"{regime}|{target}|{h}|{name}"]
                    cells.append(f"{r['wn_auc']:.2f} [{r['wn_ci'][0]:.2f},{r['wn_ci'][1]:.2f}]")
                    pooled.append(f"{r['auc']:.2f}")
                nights = summary[f"{regime}|{target}|{h}|clock"]["wn_nights"]
                print(f"{h:4d} {nights:5d}  " + "  ".join(f"{c:>22}" for c in cells) + "   | " + " ".join(pooled))
            print("Brier skill score against the clock-only forecast [95% CI]")
            for h in HORIZONS:
                cells = []
                for name in FEATURE_SETS:
                    if name == "clock":
                        continue
                    r = summary[f"{regime}|{target}|{h}|{name}"]
                    cells.append(f"{r['bss']:+.3f} [{r['bss_ci'][0]:+.3f},{r['bss_ci'][1]:+.3f}]")
                print(f"{h:4d}   " + "  ".join(f"{c:>24}" for c in cells))
    for regime in REGIMES:
        print(f"\n=== persistence of the true stage, target time at least {REGIMES[regime]} h after onset ===")
        print("ahead  pairs agree | " + " | ".join(f"{t}: P(in later | in now) [CI]  P(in later | out now)  base" for t in TARGETS))
        for h, row in persist[regime].items():
            cells = []
            for t in TARGETS:
                r = row[t]
                cells.append(f"{r['now_in']:.2f} [{r['now_in_ci'][0]:.2f},{r['now_in_ci'][1]:.2f}] {r['now_out']:.2f} {r['base']:.2f} (n_in={r['n_in']})")
            print(f"{h:4d} {row['pairs']:6d} {row['agree']:.2f} | " + " | ".join(cells))
    return 0


if __name__ == "__main__":
    sys.exit(main())
