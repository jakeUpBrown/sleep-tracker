#!/usr/bin/env python3
"""Convert the PhysioNet Walch "sleep-accel" files into this project's 10-second watch rows.

Usage:
  python walch_rows.py WALCH_ROOT OUT_DIR [--noise-g 0.007] [--seed 1] [--jobs N]

WALCH_ROOT holds motion/, heart_rate/ and labels/ from https://physionet.org/content/sleep-accel/1.0.0/.
OUT_DIR gets one walch-SUBJECT.csv per subject in the watch logger's schema, plus a mov_clean column,
and the labels copied as labels-SUBJECT.txt.

What the watch does, and how it is imitated here:
- The Bangle.js 2 reads its accelerometer at 12.5 Hz and sums |change in acceleration| (in g) over each
  10 s row (watch/src/pilog.boot.js). The Apple Watch files are 10-66 Hz, so samples are averaged into
  80 ms ticks; empty ticks inside gaps of up to 1 s are filled by linear interpolation.
- Lying still, the Bangle's own sensor noise adds up to about 12 per minute (first real night,
  2026-10-14: the median still row is 0.0158 g per sample). The Apple Watch is much quieter, so
  Gaussian noise of --noise-g per axis is added to each tick: the difference of two noisy 3-axis
  samples has mean length 2.257 * sigma, so 0.007 g gives 0.0158 g. mov_clean is the same sum without
  the added noise.
- Heart rate: the watch keeps one reading per row. Here it is the mean of the Apple Watch readings
  that fall in the row (about one every 5 s), with hr_conf 100.

Times: the labels count seconds from the start of the PSG. Rows are stamped BASE + seconds, at the last
second of the 10 s they cover, so each row sits in the clock minute its data came from.
"""
import argparse
import math
import random
import shutil
import sys
from datetime import datetime
from multiprocessing import Pool
from pathlib import Path

BASE = 1_700_000_040      # divisible by 60, so PSG epochs line up with the Detector's clock minutes
TICK = 0.08               # 12.5 Hz
ROW_SECONDS = 10
LEAD_SECONDS = 600        # keep this much wrist data from before the PSG starts
MAX_FILL_TICKS = 12       # gaps up to about 1 s are interpolated; longer ones stay missing
HEADER = "time,watch_unix,samples,mov_sum,mov_max,ax,ay,az,hr,hr_conf,battery,pi_unix,mov_clean"


def read_labels(path: Path) -> list[tuple[int, int]]:
    out = []
    for line in path.read_text().splitlines():
        if line.strip():
            t, stage = line.split()
            out.append((int(float(t)), int(float(stage))))
    return out


def read_heart_rate(path: Path, start: float, end: float) -> list[tuple[float, float]]:
    out = []
    for line in path.read_text().splitlines():
        if not line.strip():
            continue
        t, bpm = line.split(",")
        t = float(t)
        if start <= t < end:
            out.append((t, float(bpm)))
    out.sort()
    return out


def convert(job) -> dict:
    root, out_dir, subject, noise_g, seed = job
    root, out_dir = Path(root), Path(out_dir)
    labels = read_labels(root / "labels" / f"{subject}_labeled_sleep.txt")
    end = labels[-1][0] + 30
    start = -LEAD_SECONDS
    ticks = int((end - start) / TICK) + 1
    sx = [0.0] * ticks
    sy = [0.0] * ticks
    sz = [0.0] * ticks
    n = [0] * ticks
    raw = 0
    with open(root / "motion" / f"{subject}_acceleration.txt") as f:
        for line in f:
            parts = line.split()
            if len(parts) != 4:
                continue
            t = float(parts[0])
            if t < start or t >= end:
                continue
            k = int((t - start) / TICK)
            sx[k] += float(parts[1])
            sy[k] += float(parts[2])
            sz[k] += float(parts[3])
            n[k] += 1
            raw += 1
    present = [c > 0 for c in n]
    for k in range(ticks):
        if n[k]:
            sx[k] /= n[k]
            sy[k] /= n[k]
            sz[k] /= n[k]
    # fill short gaps
    filled = 0
    k = 0
    while k < ticks:
        if present[k]:
            k += 1
            continue
        j = k
        while j < ticks and not present[j]:
            j += 1
        if 0 < k and j < ticks and j - k <= MAX_FILL_TICKS:
            a, b = k - 1, j
            for m in range(k, j):
                w = (m - a) / (b - a)
                sx[m] = sx[a] + (sx[b] - sx[a]) * w
                sy[m] = sy[a] + (sy[b] - sy[a]) * w
                sz[m] = sz[a] + (sz[b] - sz[a]) * w
                present[m] = True
                filled += 1
        k = j
    rng = random.Random(f"{seed}:{subject}")
    gauss = rng.gauss
    heart = read_heart_rate(root / "heart_rate" / f"{subject}_heartrate.txt", start, end)
    hi = 0
    per_row = int(round(ROW_SECONDS / TICK))
    lines = [HEADER]
    rows = 0
    prev_clean = prev_noisy = None
    for r0 in range(0, ticks - per_row + 1, per_row):
        samples = 0
        mov = mov_clean = mov_max = 0.0
        ax = ay = az = 0.0
        for k in range(r0, r0 + per_row):
            if not present[k]:
                prev_clean = prev_noisy = None
                continue
            clean = (sx[k], sy[k], sz[k])
            noisy = (clean[0] + gauss(0.0, noise_g), clean[1] + gauss(0.0, noise_g), clean[2] + gauss(0.0, noise_g))
            if prev_clean is not None:
                d = math.sqrt((noisy[0] - prev_noisy[0]) ** 2 + (noisy[1] - prev_noisy[1]) ** 2
                              + (noisy[2] - prev_noisy[2]) ** 2)
                mov += d
                if d > mov_max:
                    mov_max = d
                mov_clean += math.sqrt((clean[0] - prev_clean[0]) ** 2 + (clean[1] - prev_clean[1]) ** 2
                                       + (clean[2] - prev_clean[2]) ** 2)
            prev_clean, prev_noisy = clean, noisy
            samples += 1
            ax += noisy[0]
            ay += noisy[1]
            az += noisy[2]
        t0 = start + r0 * TICK
        t1 = t0 + ROW_SECONDS
        beats = []
        while hi < len(heart) and heart[hi][0] < t1:
            if heart[hi][0] >= t0:
                beats.append(heart[hi][1])
            hi += 1
        if not samples:
            continue
        unix = BASE + int(round(t1)) - 1
        hr = f"{round(sum(beats) / len(beats))}" if beats else ""
        lines.append(",".join([
            datetime.fromtimestamp(unix).isoformat(timespec="seconds"), str(unix), str(samples),
            f"{mov:.3f}", f"{mov_max:.3f}", f"{ax / samples:.2f}", f"{ay / samples:.2f}", f"{az / samples:.2f}",
            hr, "100" if beats else "0", "", str(unix), f"{mov_clean:.4f}",
        ]))
        rows += 1
    (out_dir / f"walch-{subject}.csv").write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    shutil.copyfile(root / "labels" / f"{subject}_labeled_sleep.txt", out_dir / f"labels-{subject}.txt")
    return {"subject": subject, "rows": rows, "raw_samples": raw, "rate_hz": round(raw / (end - start), 1),
            "filled_ticks": filled, "missing_ticks": present.count(False), "hours": round(end / 3600, 2),
            "hr_readings": len(heart)}


def main() -> int:
    parser = argparse.ArgumentParser(description="Walch sleep-accel files to 10-second watch rows.")
    parser.add_argument("root", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("--noise-g", type=float, default=0.007)
    parser.add_argument("--seed", type=int, default=1)
    parser.add_argument("--jobs", type=int, default=8)
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    subjects = sorted(p.name.split("_")[0] for p in (args.root / "labels").iterdir())
    jobs = [(str(args.root), str(args.out), s, args.noise_g, args.seed) for s in subjects]
    with Pool(args.jobs) as pool:
        for info in pool.imap_unordered(convert, jobs):
            print(info, flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
