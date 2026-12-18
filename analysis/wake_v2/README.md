# Scripts behind `docs/wake-prediction-v2-design.md`

Every number in that doc marked as arithmetic comes from these. They run on a laptop from the repo root, use only the standard library, and never run on the Pi. Their data and output live in `data/`, which is gitignored.

| Script | What it prints |
|---|---|
| `walch_rows.py` | Converts the PhysioNet Walch recordings into this project's 10-second watch rows |
| `describe.py` | Stage mix by hour of the night, and the project's `Detector` scored against PSG |
| `forecast.py` | How well the sleep stage 0 to 90 minutes ahead can be forecast from the clock, the wrist and the true stage |
| `policy.py` | The stage at the end time each policy would have picked, and what v1's trigger finds |
| `learn.py` | Simulations: nights the randomised comparison needs, the end-time chooser, the up-down rule, what looking early costs |
| `my_nights.py` | A replay of v1 on your own nights, and what the wake logs say really happened |

`common.py` holds what they share: the label reader, one causal pass of the `Detector`, AUC, bootstrap and a small logistic regression.

## The Walch nights

`data/walch/rows/` holds the converted nights (7 MB), so the three analysis scripts run as they are:

```
python3 analysis/wake_v2/describe.py data/walch/rows
python3 analysis/wake_v2/forecast.py data/walch/rows data/walch/out/forecast.json
python3 analysis/wake_v2/policy.py data/walch/rows data/walch/out/forecast.json
python3 analysis/wake_v2/learn.py
```

On Windows use `py -3` for `python3`. `forecast.py` takes about two minutes with its default 20 worker processes (`--jobs`), `learn.py` a few minutes more. All four are seeded, so a re-run prints the same numbers.

To rebuild the rows from the source, download the ZIP (551 MB, 2.2 GB unpacked) from https://physionet.org/content/sleep-accel/1.0.0/ (Open Data Commons Attribution License v1.0), unpack it so that `data/walch/raw/` holds `motion/`, `heart_rate/` and `labels/`, then:

```
python3 analysis/wake_v2/walch_rows.py data/walch/raw data/walch/rows
```

## Your own nights

Copy the Pi's data folder into `data/` with the `scp` command in the main README, then:

```
python3 analysis/wake_v2/my_nights.py data
```

It prints one line per night (what v1 would have done at that night's alarm time, and the trigger episodes in the 90 minutes before it) and a summary of the wake logs. It writes nothing.
