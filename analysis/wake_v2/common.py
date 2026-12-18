"""Shared helpers for the numbers in docs/wake-prediction-v2-design.md. Standard library only."""
import math
import random
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from analysis.sleep_analysis import Detector, read_fields  # noqa: E402

BASE = 1_700_000_040
EPOCH = 30
W, N1, N2, N3, REM = 0, 1, 2, 3, 5
STAGE_NAMES = {W: "W", N1: "N1", N2: "N2", N3: "N3", REM: "REM"}
STAGES = (W, N1, N2, N3, REM)
# 7749105 has wrist data for under a fifth of the night; the wrist analyses leave it out
NO_WRIST = {"7749105"}


def subjects(rows_dir: Path) -> list[str]:
    return sorted(p.stem.split("-", 1)[1] for p in rows_dir.glob("walch-*.csv"))


def read_epochs(path: Path) -> list[int | None]:
    """PSG stage per 30 s epoch from the start of the recording; None where unscored. 4 (N4) counts as N3."""
    out = []
    for line in path.read_text().splitlines():
        if not line.strip():
            continue
        t, stage = line.split()
        stage = int(float(stage))
        index = int(float(t)) // EPOCH
        while len(out) < index:
            out.append(None)
        out.append(None if stage < 0 else (N3 if stage == 4 else stage))
    return out


def psg_onset(epochs: list[int | None]) -> int | None:
    """Index of the first of three consecutive scored sleep epochs."""
    for i in range(len(epochs) - 2):
        if all(e is not None and e != W for e in epochs[i:i + 3]):
            return i
    return None


def final_wake(epochs: list[int | None]) -> int:
    """Index just after the last sleep epoch."""
    for i in range(len(epochs) - 1, -1, -1):
        if epochs[i] is not None and epochs[i] != W:
            return i + 1
    return 0


class Night:
    def __init__(self, rows_dir: Path, subject: str):
        self.subject = subject
        fields = read_fields(rows_dir / f"walch-{subject}.csv")
        self.rows = [row for row, _ in fields]
        self.clean = [float(text.get("mov_clean") or 0.0) for _, text in fields]
        self.epochs = read_epochs(rows_dir / f"labels-{subject}.txt")
        self.onset = psg_onset(self.epochs)
        self.final_wake = final_wake(self.epochs)
        self.end = len(self.epochs) * EPOCH  # seconds from PSG start: lights on

    def stage_before(self, seconds: float) -> int | None:
        """Stage of the epoch that ends at `seconds` from PSG start (the state when a wake time arrives)."""
        index = int(math.ceil(seconds / EPOCH)) - 1
        return self.epochs[index] if 0 <= index < len(self.epochs) else None

    def stage_at(self, seconds: float) -> int | None:
        index = int(seconds // EPOCH)
        return self.epochs[index] if 0 <= index < len(self.epochs) else None


def detector_pass(night: Night, grid_seconds: int = 300, tuning: dict | None = None, snapshot=None):
    """One causal pass of the project's Detector over a night's rows.

    Returns (detector, triggers, snapshots): triggers are (seconds from PSG start, text) for every row at
    which arousal_now() fires after onset; snapshots are snapshot(detector, seconds, recent_rows) taken at
    each grid time, knowing only the rows before it."""
    det = Detector(tuning)
    triggers = []
    snaps = []
    next_grid = None
    recent = []
    for row, clean in zip(night.rows, night.clean):
        s = row.t - BASE + 1  # seconds from PSG start at the end of this row
        if next_grid is None:
            next_grid = (int(s) // grid_seconds + 1) * grid_seconds
        det.add(row)
        recent.append((s, row, clean))
        if len(recent) > 400:
            del recent[:40]
        # taken once the first row past the grid time is in, which closes the minute before it
        while snapshot is not None and s > next_grid:
            snaps.append(snapshot(det, next_grid, recent))
            next_grid += grid_seconds
        if det.onset is not None:
            text = det.arousal_now()
            if text:
                triggers.append((s, text))
    return det, triggers, snaps


# ---------- small statistics ----------

def mean(xs):
    xs = list(xs)
    return sum(xs) / len(xs) if xs else float("nan")


def quantile(sorted_xs, q):
    if not sorted_xs:
        return float("nan")
    pos = q * (len(sorted_xs) - 1)
    lo = int(math.floor(pos))
    hi = min(lo + 1, len(sorted_xs) - 1)
    return sorted_xs[lo] + (sorted_xs[hi] - sorted_xs[lo]) * (pos - lo)


def auc(scores, labels) -> float:
    """Area under the ROC curve by the rank-sum formula, ties sharing ranks."""
    pairs = sorted(zip(scores, labels))
    n_pos = sum(1 for _, y in pairs if y)
    n_neg = len(pairs) - n_pos
    if not n_pos or not n_neg:
        return float("nan")
    rank_sum = 0.0
    i = 0
    while i < len(pairs):
        j = i
        while j < len(pairs) and pairs[j][0] == pairs[i][0]:
            j += 1
        avg_rank = (i + j + 1) / 2  # ranks are 1-based
        rank_sum += avg_rank * sum(1 for k in range(i, j) if pairs[k][1])
        i = j
    return (rank_sum - n_pos * (n_pos + 1) / 2) / (n_pos * n_neg)


def brier(probs, labels) -> float:
    return mean((p - (1.0 if y else 0.0)) ** 2 for p, y in zip(probs, labels))


def cluster_bootstrap(groups: dict, statistic, n_boot: int = 1000, seed: int = 7):
    """95% interval of statistic(list of items) when whole groups (subjects) are resampled."""
    rng = random.Random(seed)
    keys = sorted(groups)
    values = []
    for _ in range(n_boot):
        sample = []
        for _ in keys:
            sample.extend(groups[rng.choice(keys)])
        value = statistic(sample)
        if value == value:  # not NaN
            values.append(value)
    values.sort()
    return quantile(values, 0.025), quantile(values, 0.975)


# ---------- ridge logistic regression (Newton's method), standard library only ----------

def _solve(a, b):
    """Solve a x = b for a symmetric positive-definite a (Gaussian elimination with pivoting)."""
    n = len(b)
    m = [row[:] + [b[i]] for i, row in enumerate(a)]
    for col in range(n):
        pivot = max(range(col, n), key=lambda r: abs(m[r][col]))
        m[col], m[pivot] = m[pivot], m[col]
        p = m[col][col]
        if abs(p) < 1e-12:
            continue
        for r in range(col + 1, n):
            f = m[r][col] / p
            if f:
                row_r, row_c = m[r], m[col]
                for c in range(col, n + 1):
                    row_r[c] -= f * row_c[c]
    x = [0.0] * n
    for r in range(n - 1, -1, -1):
        s = m[r][n] - sum(m[r][c] * x[c] for c in range(r + 1, n))
        x[r] = s / m[r][r] if abs(m[r][r]) > 1e-12 else 0.0
    return x


class Logistic:
    """Standardises the features, then fits an L2-penalised logistic regression."""

    def __init__(self, ridge: float = 1.0, iterations: int = 25):
        self.ridge = ridge
        self.iterations = iterations

    def fit(self, xs, ys):
        n, p = len(xs), len(xs[0])
        self.mu = [sum(x[j] for x in xs) / n for j in range(p)]
        self.sd = []
        for j in range(p):
            var = sum((x[j] - self.mu[j]) ** 2 for x in xs) / n
            self.sd.append(math.sqrt(var) if var > 1e-12 else 1.0)
        z = [[1.0] + [(x[j] - self.mu[j]) / self.sd[j] for j in range(p)] for x in xs]
        w = [0.0] * (p + 1)
        base = min(max(sum(ys) / n, 1e-4), 1 - 1e-4)
        w[0] = math.log(base / (1 - base))

        def loss(weights):
            total = 0.5 * self.ridge * sum(v * v for v in weights[1:])
            for zi, yi in zip(z, ys):
                eta = sum(a * b for a, b in zip(weights, zi))
                total += max(eta, 0.0) + math.log1p(math.exp(-abs(eta))) - yi * eta
            return total

        current = loss(w)
        for _ in range(self.iterations):
            grad = [0.0] * (p + 1)
            hess = [[0.0] * (p + 1) for _ in range(p + 1)]
            for zi, yi in zip(z, ys):
                eta = sum(a * b for a, b in zip(w, zi))
                mu = 1.0 / (1.0 + math.exp(-eta)) if eta >= 0 else math.exp(eta) / (1.0 + math.exp(eta))
                d = mu - yi
                v = mu * (1 - mu)
                for a in range(p + 1):
                    za = zi[a]
                    grad[a] += d * za
                    if v:
                        vza = v * za
                        ha = hess[a]
                        for b in range(a, p + 1):
                            ha[b] += vza * zi[b]
            for a in range(p + 1):
                for b in range(a):
                    hess[a][b] = hess[b][a]
            for a in range(1, p + 1):  # the intercept is not penalised
                grad[a] += self.ridge * w[a]
                hess[a][a] += self.ridge
            hess[0][0] += 1e-9
            step = _solve(hess, grad)
            # plain Newton steps overshoot on rare outcomes, so halve until the penalised loss falls
            scale = 1.0
            while True:
                trial = [wi - scale * si for wi, si in zip(w, step)]
                value = loss(trial)
                if value <= current or scale < 1e-4:
                    break
                scale /= 2
            if value > current:
                break
            done = current - value < 1e-9 * max(1.0, abs(current))
            w, current = trial, value
            if done:
                break
        self.w = w
        return self

    def predict(self, x) -> float:
        eta = self.w[0] + sum(self.w[j + 1] * (x[j] - self.mu[j]) / self.sd[j] for j in range(len(x)))
        return 1.0 / (1.0 + math.exp(-max(-30.0, min(30.0, eta))))


def within_night(groups: dict, score_index: int = 0, label_index: int = 1, n_boot: int = 1000, seed: int = 11):
    """Concordance over pairs from the same night only: does the score rank that night's times correctly?
    Returns (value, low, high, nights with both classes). Whole nights are resampled for the interval."""
    parts = []
    for items in groups.values():
        labels = [bool(i[label_index]) for i in items]
        n_pos = sum(labels)
        n_neg = len(labels) - n_pos
        if n_pos and n_neg:
            parts.append((auc([i[score_index] for i in items], labels) * n_pos * n_neg, n_pos * n_neg))
    if not parts:
        return float("nan"), float("nan"), float("nan"), 0
    value = sum(u for u, _ in parts) / sum(n for _, n in parts)
    rng = random.Random(seed)
    values = []
    for _ in range(n_boot):
        sample = [parts[rng.randrange(len(parts))] for _ in parts]
        values.append(sum(u for u, _ in sample) / sum(n for _, n in sample))
    values.sort()
    return value, quantile(values, 0.025), quantile(values, 0.975), len(parts)
