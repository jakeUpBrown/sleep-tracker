"""Descriptive numbers for the Walch nights: PSG structure, and the project's Detector against PSG.

Usage: python describe.py ROWS_DIR
"""
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))  # found under python -I too
from common import BASE, EPOCH, N3, NO_WRIST, STAGE_NAMES, STAGES, W, Night, detector_pass, mean, quantile, subjects

rows_dir = Path(sys.argv[1])
nights = [Night(rows_dir, s) for s in subjects(rows_dir)]

raw = {s: [int(float(line.split()[1])) for line in (rows_dir / f"labels-{s}.txt").read_text().splitlines() if line.strip()]
       for s in subjects(rows_dir)}
print(f"label -1 (unscored): {sum(v.count(-1) for v in raw.values())} epochs on {sum(-1 in v for v in raw.values())} nights; "
      f"label 4 (counted as N3): {sum(v.count(4) for v in raw.values())} epochs on {sum(4 in v for v in raw.values())} nights\n")

print("subject   hours onset(min) TST(h) finalwake(h) end(h) trailing_wake(min) %W %N1 %N2 %N3 %REM (of sleep period)")
for n in nights:
    sp = [e for e in n.epochs[n.onset:n.final_wake] if e is not None]
    c = Counter(sp)
    tst = sum(v for k, v in c.items() if k != W) * EPOCH / 3600
    print(f"{n.subject:>8} {n.end/3600:5.2f} {n.onset*EPOCH/60:6.1f} {tst:6.2f} {n.final_wake*EPOCH/3600:6.2f} "
          f"{n.end/3600:6.2f} {(n.end - n.final_wake*EPOCH)/60:6.1f}   "
          + " ".join(f"{100*c[s]/len(sp):5.1f}" for s in STAGES))

full = [n for n in nights if n.end >= 7.5 * 3600]
print(f"\n{len(nights)} nights, {len(full)} of at least 7.5 h in bed")
tsts = sorted(sum(1 for e in n.epochs if e not in (None, W)) * EPOCH / 3600 for n in full)
print("TST of full nights: median", round(quantile(tsts, .5), 2), "range", round(tsts[0], 2), round(tsts[-1], 2))

# stage mix by hour since PSG sleep onset
print("\nstage mix by hour since sleep onset (all nights; share of scored epochs; n nights contributing)")
print("hour   n   " + "  ".join(f"{STAGE_NAMES[s]:>5}" for s in STAGES))
for hour in range(0, 9):
    c = Counter()
    contributing = 0
    for n in nights:
        a = n.onset + hour * 120
        seg = [e for e in n.epochs[a:a + 120] if e is not None]
        if len(seg) >= 60:
            contributing += 1
            c.update(seg)
    total = sum(c.values())
    if total:
        print(f"{hour}-{hour+1}  {contributing:3d}  " + "  ".join(f"{100*c[s]/total:5.1f}" for s in STAGES))

# what a fixed alarm lands in, by hours since sleep onset
print("\nstage when a fixed alarm arrives D hours after sleep onset (nights long enough; subject still in the sleep period or not)")
print("D(h)  n   " + "  ".join(f"{STAGE_NAMES[s]:>5}" for s in STAGES) + "   N3-in-prev-30min(share of epochs)  nights-with-any-N3-in-prev-30")
for d10 in range(40, 81, 5):
    d = d10 / 10
    c = Counter()
    n3_share = []
    any_n3 = 0
    for n in nights:
        t = n.onset * EPOCH + d * 3600
        if t > n.end:
            continue
        st = n.stage_before(t)
        if st is None:
            continue
        c[st] += 1
        seg = [e for e in n.epochs[int(t // EPOCH) - 60:int(t // EPOCH)] if e is not None]
        if seg:
            share = sum(e == N3 for e in seg) / len(seg)
            n3_share.append(share)
            any_n3 += share > 0
    total = sum(c.values())
    if total:
        print(f"{d:3.1f}  {total:3d}  " + "  ".join(f"{100*c[s]/total:5.1f}" for s in STAGES)
              + f"   {100*mean(n3_share):5.1f}   {any_n3}/{len(n3_share)}")

# the dataset's own end of night
print("\nlast 30 / 60 / 90 minutes before lights-on (full nights): share of scored epochs")
for span in (30, 60, 90):
    c = Counter()
    for n in full:
        c.update(e for e in n.epochs[-span * 2:] if e is not None)
    total = sum(c.values())
    print(f"last {span:2d} min  " + "  ".join(f"{STAGE_NAMES[s]} {100*c[s]/total:5.1f}" for s in STAGES))
c = Counter(n.epochs[-1] if n.epochs[-1] is not None else n.epochs[-2] for n in full)
print("stage of the last epoch before lights-on:", {STAGE_NAMES.get(k, k): v for k, v in c.items()})

# the Detector on the imitated rows, against PSG
print("\nDetector on imitated watch rows vs PSG (minutes after the Detector's onset, to the end of the record)")
print("subject  det_onset-psg_onset(min) resting_mov  active%  awake%  light%  | PSG wake min  detected awake  awake|light | false awake of sleep min | triggers/h asleep")
agg = Counter()
trigger_stage = Counter()
all_stage = Counter()
for n in nights:
    if n.subject in NO_WRIST:
        continue
    det, triggers, _ = detector_pass(n)
    if det.onset is None:
        print(n.subject, "no onset found")
        continue
    det.finish()
    det_onset = det.onset - BASE
    mins = [m for m in det.minutes if m.t >= det.onset and m.t - BASE < n.end]
    tp = fn = fp = tn = tp_l = 0
    for m in mins:
        s = m.t - BASE
        e2 = [n.stage_at(s), n.stage_at(s + 30)]
        e2 = [e for e in e2 if e is not None]
        if not e2:
            continue
        if sum(e == W for e in e2) * 2 > len(e2):
            tp += m.awake
            fn += not m.awake
            tp_l += m.awake or m.light
        else:
            fp += m.awake
            tn += not m.awake
    agg.update(tp=tp, fn=fn, fp=fp, tn=tn, tp_l=tp_l)
    # 5-minute separated trigger episodes
    eps = []
    for s, text in triggers:
        if not eps or s - eps[-1][0] > 300:
            eps.append((s, text.split()[0]))
    for s, kind in eps:
        st = n.stage_before(s)
        if st is not None:
            trigger_stage[(kind, st)] += 1
    for m in mins:
        st = n.stage_at(m.t - BASE)
        if st is not None:
            all_stage[st] += 1
    hours = len(mins) / 60
    print(f"{n.subject:>8} {(det_onset - n.onset*EPOCH)/60:7.1f} {det.resting_mov or float('nan'):8.1f} "
          f"{100*mean(m.active for m in mins):6.1f} {100*mean(m.awake for m in mins):6.1f} {100*mean(m.light for m in mins):6.1f}"
          f" | {tp+fn:4d} {tp:4d} {tp_l:4d} | {fp:4d} of {fp+tn:4d} | {len(eps)/hours:4.1f}")
print("pooled: wake minutes", agg["tp"] + agg["fn"], "detected awake", agg["tp"], f"({100*agg['tp']/(agg['tp']+agg['fn']):.1f}%)",
      "awake or light", agg["tp_l"], f"({100*agg['tp_l']/(agg['tp']+agg['fn']):.1f}%)",
      "| sleep minutes called awake", agg["fp"], "of", agg["fp"] + agg["tn"], f"({100*agg['fp']/(agg['fp']+agg['tn']):.1f}%)")
print("\nPSG stage in the epoch before each trigger episode (5-min separated), by trigger kind, against the stage mix of all minutes")
total_all = sum(all_stage.values())
print("all minutes   ", "  ".join(f"{STAGE_NAMES[s]} {100*all_stage[s]/total_all:5.1f}" for s in STAGES))
for kind in ("movement", "turned", "heart"):
    total = sum(v for (k, _), v in trigger_stage.items() if k == kind)
    if total:
        print(f"{kind:9s} n={total:4d}", "  ".join(f"{STAGE_NAMES[s]} {100*trigger_stage[(kind, s)]/total:5.1f}" for s in STAGES))
