"""Arithmetic for the learning loop in docs/wake-prediction-v2-design.md. Simulation only: every number
depends on the assumptions printed with it (a sleepiness rating whose night-to-night SD is borrowed from a
lab study, and made-up response rates to the wake stimuli).

Usage: python learn.py [--jobs N]
"""
import argparse
import math
import random
import sys
from multiprocessing import Pool

SD = 1.15          # within-person SD of sleepiness after waking, Karolinska units (Lundholm 2021, lab)
BASE = 6.0         # typical rating just after waking
BAD = 8            # a rating this high counts as a bad morning


def rating(mean, noise):
    return max(1, min(9, round(mean + noise)))


def ar1(n, rho, rng):
    """n noise values with standard deviation SD and lag-1 correlation rho."""
    out, prev = [], rng.gauss(0, SD)
    for _ in range(n):
        out.append(prev)
        prev = rho * prev + math.sqrt(1 - rho * rho) * rng.gauss(0, SD)
    return out


# ---------- 1. power of the nightly-randomised comparison ----------

def randomisation_p(blocks, arms, draws, rng):
    """Two-sided p for the mean within-block difference, arm 1 minus arm 0, by re-drawing each block's order."""
    def contrast(assign):
        total = 0.0
        for (_, ys), order in zip(blocks, assign):
            total += ys[order.index(1)] - ys[order.index(0)]
        return total / len(blocks)

    observed = abs(contrast([order for order, _ in blocks]))
    extreme = 1
    for _ in range(draws):
        assign = []
        for _ in blocks:
            order = arms[:]
            rng.shuffle(order)
            assign.append(order)
        if abs(contrast(assign)) >= observed - 1e-12:
            extreme += 1
    return extreme / (draws + 1)


def power_job(job):
    nights, effect, rho, block, sims, draws, seed = job
    rng = random.Random(seed)
    arms = list(range(block))          # 0 = v1, 1 = v2, 2 = fixed
    hits = 0
    for _ in range(sims):
        noise = ar1(nights, rho, rng)
        blocks = []
        for start in range(0, nights - block + 1, block):
            order = arms[:]
            rng.shuffle(order)
            ys = [rating(BASE - (effect if arm == 1 else 0.0), noise[start + i]) for i, arm in enumerate(order)]
            blocks.append((order, ys))
        if randomisation_p(blocks, arms, draws, rng) < 0.05:
            hits += 1
    return nights, effect, rho, block, hits / sims


def peek_job(job):
    """No true difference, three arms: how often v2 vs v1 reaches p < 0.05 at the last look, and at any look."""
    nights, every, rho, sims, draws, seed = job
    rng = random.Random(seed)
    arms = [0, 1, 2]
    at_any = at_last = 0
    for _ in range(sims):
        noise = ar1(nights, rho, rng)
        blocks = []
        for start in range(0, nights - 2, 3):
            order = arms[:]
            rng.shuffle(order)
            blocks.append((order, [rating(BASE, noise[start + i]) for i in range(3)]))
        looks = [randomisation_p(blocks[:look // 3], arms, draws, rng) < 0.05
                 for look in range(every, nights + 1, every)]
        at_any += any(looks)
        at_last += looks[-1]
    return rho, at_any, at_last, sims


# ---------- 2. the chooser: three end times, rewarded by the rating ----------

PRIOR_SD = 0.5        # belief about each end time's mean rating, centred on the baseline mean
UNIFORM_NIGHTS = 30   # blocks of three before any learning
WINDOW_NIGHTS = 120   # only the latest scheduled nights count
FLOOR = 0.1           # chance of an end time = FLOOR + (1 - 3 * FLOOR) * its Thompson probability
SCENARIOS = {"no difference": (6.0, 6.0, 6.0), "each step earlier 0.25 better": (6.0, 5.75, 5.5),
             "each step earlier 0.5 better": (6.0, 5.5, 5.0), "middle one 0.4 better": (6.0, 5.6, 6.0)}
CHECKPOINTS = (30, 60, 90, 180, 365)


def beliefs(counts, totals, prior_mean):
    out = []
    for n, total in zip(counts, totals):
        var = 1 / (1 / PRIOR_SD ** 2 + n / SD ** 2)
        out.append((var * (prior_mean / PRIOR_SD ** 2 + total / SD ** 2), math.sqrt(var)))
    return out


def lowest_probabilities(normals, steps=120):
    """Chance that each (mean, sd) holds the lowest value: the Thompson probabilities, by integration."""
    out = []
    for i, (m, s) in enumerate(normals):
        total = 0.0
        for k in range(steps + 1):
            z = -6.0 + 12.0 * k / steps
            p = math.exp(-0.5 * z * z)
            for j, (mj, sj) in enumerate(normals):
                if j != i:
                    p *= 0.5 * math.erfc((m + s * z - mj) / (sj * math.sqrt(2)))
            total += p / 2 if k in (0, steps) else p
        out.append(total)
    scale = sum(out)
    return [p / scale for p in out]


def chooser_job(job):
    name, policy, reps, seed = job
    means = SCENARIOS[name]
    best = min(means)
    best_arms = [i for i, m in enumerate(means) if m == best]
    rng = random.Random(seed)
    right = {n: 0 for n in CHECKPOINTS}
    on_best = {n: 0.0 for n in CHECKPOINTS}
    lost = {n: 0.0 for n in CHECKPOINTS}
    bad = {n: 0.0 for n in CHECKPOINTS}
    for _ in range(reps):
        history = []
        counts, totals = [0, 0, 0], [0.0, 0.0, 0.0]
        block = []
        picks_best = extra = bad_extra = 0.0
        for night in range(1, CHECKPOINTS[-1] + 1):
            if policy == "uniform" or night <= UNIFORM_NIGHTS:
                if not block:
                    block = [0, 1, 2]
                    rng.shuffle(block)
                arm = block.pop()
            else:
                probs = [FLOOR + (1 - 3 * FLOOR) * p for p in lowest_probabilities(beliefs(counts, totals, BASE))]
                arm = rng.choices(range(3), probs)[0]
            noise = rng.gauss(0, SD)
            y = rating(means[arm], noise)
            history.append((arm, y))
            counts[arm] += 1
            totals[arm] += y
            if len(history) > WINDOW_NIGHTS:
                old_arm, old_y = history[-WINDOW_NIGHTS - 1]
                counts[old_arm] -= 1
                totals[old_arm] -= old_y
            picks_best += arm in best_arms
            extra += means[arm] - best
            bad_extra += (y >= BAD) - (rating(best, noise) >= BAD)
            if night in right:
                estimate = [m for m, _ in beliefs(counts, totals, BASE)]
                right[night] += estimate.index(min(estimate)) in best_arms
                on_best[night] += picks_best / night
                lost[night] += extra / night
                bad[night] += 100 * bad_extra / night
    return name, policy, {n: (right[n] / reps, on_best[n] / reps, lost[n] / reps, bad[n] / reps) for n in CHECKPOINTS}


# ---------- 3. an up-down rule on "awake before the buzz" ----------

RESPONSES = {"stimuli hardly wake me": (0.05, 0.005), "slow": (0.10, 0.02), "medium": (0.15, 0.05),
             "fast": (0.25, 0.15)}   # (awake by the end of the ramp, chance per minute afterwards)


def staircase_job(job):
    name, target, down, up, reps, seed = job
    during, rate = RESPONSES[name]
    rng = random.Random(seed)
    late_k, late_ok, late_lead, settle = [], [], [], []
    for _ in range(reps):
        k = 15.0
        path = []
        for night in range(1, 91):
            lead = None
            if rng.random() < during:
                lead = k
            else:
                wait = rng.expovariate(rate)
                if wait < k:
                    lead = k - wait
            path.append(k)
            if night > 30:
                late_k.append(k)
                late_ok.append(lead is not None)
                if lead is not None:
                    late_lead.append(lead)
            k = max(0.0, k - down) if lead is not None else min(30.0, k + up)
        final = sum(path[30:]) / 60
        settle.append(next((i + 1 for i, v in enumerate(path) if abs(v - final) <= 4), 90))
    mean_k = sum(late_k) / len(late_k)
    sd_k = math.sqrt(sum((v - mean_k) ** 2 for v in late_k) / len(late_k))
    settle.sort()
    return name, target, mean_k, sd_k, sum(late_ok) / len(late_ok), sum(late_lead) / max(1, len(late_lead)), \
        settle[len(settle) // 2]


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--jobs", type=int, default=20)
    args = parser.parse_args()
    with Pool(args.jobs) as pool:
        print(f"rating = round({BASE} - effect + noise), clipped to 1-9; noise SD {SD}")
        print("\n1. Share of 400 simulated trials in which v2 vs v1 reaches p < 0.05 "
              "(randomisation test within blocks, two-sided, 399 re-draws)")
        jobs = [(n, effect, rho, block, 400, 399, 1000 + i)
                for i, (block, n, effect, rho) in enumerate(
                    (block, n, effect, rho) for block in (2, 3) for effect in (0.5, 1.0) for rho in (0.0, 0.3)
                    for n in ((40, 80, 120, 168, 204, 252) if block == 2 else (60, 90, 120, 180, 252, 270, 378)))]
        results = sorted(pool.map(power_job, jobs, chunksize=1), key=lambda r: (r[3], r[1], r[2], r[0]))
        for nights, effect, rho, block, power in results:
            print(f"   {block} arms  effect {effect:.1f}  night-to-night correlation {rho:.1f}  {nights:3d} nights: {power:.2f}")
        z = 1.959964 + 0.841621
        for effect in (0.3, 0.5, 0.75, 1.0):
            for sd in (0.8, 1.15, 1.5):
                per_arm = 2 * z * z * sd * sd / effect ** 2
                print(f"   formula: effect {effect:.2f}, SD {sd:.2f}: {math.ceil(per_arm)} nights per arm")
        for per_arm in (35, 90):
            print(f"   formula: {per_arm} nights per arm at SD {SD} detects {z * SD * math.sqrt(2 / per_arm):.2f}")

        print(f"\n2. Chooser over three end times, mean rating per end time as listed (1000 simulated runs each). "
              f"Prior SD {PRIOR_SD} around {BASE}; nights 1-{UNIFORM_NIGHTS} in blocks of three, then Thompson "
              f"sampling with every end time kept at {FLOOR} or more; the latest {WINDOW_NIGHTS} nights count.")
        print("   columns per count of scheduled nights: P(best end time identified), share of nights on it, "
              "mean rating lost per night, extra bad mornings per 100 nights")
        jobs = [(name, policy, 1000, 50 + i) for i, (name, policy) in enumerate(
            (name, policy) for name in SCENARIOS for policy in ("thompson", "uniform"))]
        for name, policy, rows in pool.map(chooser_job, jobs, chunksize=1):
            cells = "  ".join(f"{n}: {r[0]:.2f} {r[1]:.2f} {r[2]:.2f} {r[3]:+.1f}" for n, r in rows.items())
            print(f"   {name:30} {policy:9} {cells}")

        print("\n3. Up-down rule on awake-before-the-buzz (start 15 min, limits 0-30, nights 31-90 summarised)")
        jobs = [(name, target, down, up, 2000, 80 + i) for i, (name, (target, down, up)) in enumerate(
            (name, steps) for name in RESPONSES for steps in ((0.75, 2.0, 6.0), (0.5, 3.0, 3.0)))]
        for name, target, mean_k, sd_k, ok, lead, settle in pool.map(staircase_job, jobs, chunksize=1):
            print(f"   {name:24} target {target:.2f}: end time {mean_k:4.1f} min before the alarm (SD {sd_k:.1f}), "
                  f"awake before the buzz {100 * ok:3.0f}% of mornings, by {lead:4.1f} min on those; "
                  f"within 4 min of that end time after {settle} nights (median)")

        print("\n4. No true difference, three arms, 270 nights: share of 4000 simulated trials in which v2 vs v1 "
              "reaches p < 0.05")
        jobs = [(270, 30, rho, 50, 399, 300 + i) for i, rho in enumerate(r for r in (0.0, 0.3) for _ in range(80))]
        results = pool.map(peek_job, jobs, chunksize=1)
        for rho in (0.0, 0.3):
            mine = [r for r in results if r[0] == rho]
            sims = sum(r[3] for r in mine)
            print(f"   night-to-night correlation {rho:.1f}: at the one planned look {sum(r[2] for r in mine) / sims:.2f}; "
                  f"at one or more of 9 looks, one every 30 nights, {sum(r[1] for r in mine) / sims:.2f}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
