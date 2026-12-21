# Smart alarm v2: predicting the wake time, and what to build instead

Written 17 December 2026. It builds on `docs/wake-prediction-research.md` ("the research doc") and does not repeat it. Every claim is a source with a URL, a fact read from this repo's code, or arithmetic marked as mine. The arithmetic comes from the scripts in `analysis/wake_v2/`, which are seeded and print the same numbers on every run. A † marks a source, or a search that found nothing, that a research sub-agent read and I did not check against the text.

## 1. Recommendation

**Do not build the predictor.** On the only open dataset with the watch's two channels and PSG labels, whether the sleeper will be awake, in light sleep or in deep sleep 30 to 60 minutes ahead cannot be forecast better than the clock already does, not even by a forecaster that is told the true sleep stage (section 4). REM can be, a little, and no evidence says whether to aim at it or away from it. A v2 that picks its end time from such a forecast ends up where a fixed alarm does. No published study was found that does better from the wrist at this horizon †, and there is still no published evidence that any smart alarm improves mornings [10].

**What kind of evidence that is.** No study shows that prediction cannot work; none has tested it. The case against is my own measurement on 30 strangers' single lab nights, plus nearby published results (section 4). It shows that a forecaster trained on other people finds nothing to use at this lead. It cannot show that one trained on your nights would find nothing, because Walch has one night per person. So this is "no reason found to expect a gain", not "shown not to work", and section 10 sets a check on your own nights that would overturn it.

**The misalignment has a fix that needs no code.** Setting the smart wake window to "Off (exact time)" in the web app makes `wake_window()` start the fade at `alarm_time - fade_minutes`, so the SNOOZ goes silent and the light peaks at the same moment, `alarm_time`. Nothing in the evidence says that is worse than v1.

**If v2 is built, build the schedule and the experiment.** Both stimuli end together at a chosen time, the choice is an explicit nightly action with a logged probability, and it is learned from the morning rating rather than predicted from the night. That is the second framing in the brief, cut down to three candidate times and no context (section 5).

| Piece | Verdict | Why |
|---|---|---|
| Forecast of sleep state 30-60 min ahead | Don't build | For wake, light sleep and deep sleep, the wrist forecast's probability skill over a clock-only forecast is indistinguishable from zero from 5 minutes ahead, and from 20 minutes ahead even when the true stage is known; chosen end times land in light sleep or wake 10-13% of the time against 12% for a time picked blind (section 4) |
| Scheduled mode: light and SNOOZ fade both end at `alarm_time - k` | Build | Aligns the stimuli at any end time; needs no forecast; `sunrise.py` already takes its three times as arguments |
| Learning `k` from each morning's rating (three candidates, Thompson sampling) | Build, after a baseline | Simulated: finds the best of three end times about 4 times in 5 after 90 scheduled nights, which is 270 nights of the trial below, if best and worst differ by half a rating point; exploring costs 2-4 extra bad mornings per 100 scheduled nights at first, nothing if the end times do not differ (section 5) |
| Nightly randomisation of v1 / fixed / scheduled | Build first | The only way to know whether v2 beats v1: about 270 nights for a half-point difference at the borrowed noise level, about 90 for a full point (section 8) |
| Live Detector moving the stimuli in scheduled mode | No | It records the response; it does not act (section 7) |
| A contextual model (which end time on which kind of night) | No | One rating per night cannot support it; a short night gets a fixed rule instead |

**The honest expectation** is that the trial finds no difference between the three arms. All three have the dawn light, which is the part with evidence behind it; they differ only in timing inside half an hour. Then the right outcome is the simplest one, the fixed aligned alarm, and v2's code is deleted. Section 10 sets the gates and section 13 lists the decisions that are yours.

## 2. What v1 does, and what that looks like on real sleep

Read from the code, not the summary in the brief:

- `_watch_window()` in `wake/wake.py` starts the fade on the first `Detector.arousal_now()` for a row with `window_start <= row.t <= latest_start`, else at `latest_start = alarm_time - fade_minutes` (`wake_window()`). `_start_fade()` runs the fade for `fade_seconds()` = `min(fade_minutes * 60, alarm_unix - now)`, never under `MIN_FADE_SECONDS`, so the trigger starts a fade of full length; it does not end one.
- The light is not stored state. Every tick `_tick_light()` compares the running `sunrise.py` arguments with `(*sunrise_times(alarm_unix), brightness)`, and `sunrise_times()` is `(alarm - 30 min, alarm, alarm + 60 min)`. Detection never moves it.
- `_buzz()` buzzes at `alarm_unix` unless the watch reports a press no earlier than `AWAKE_SLACK_SECONDS = 60` before it. A press earlier in the window is recorded nowhere (research doc §4.8).

So with the saved settings (window 30, fade 15) a trigger when the window opens gives silence from 15 minutes before the alarm with the light halfway up its ramp. That is the common case, not the rare one:

**On the Walch nights (my arithmetic, section 4 for the method).** Running the project's own `simulate_wake()` over 88 pretend alarms placed 6 to 7.5 hours after sleep onset on 24 nights, the trigger fired on 57 (65%), with the fade starting a median 23.8 minutes before the alarm (quartiles 20.7-27.7). In practice v1 is an early, unaligned schedule whose fade ends about 9 minutes before the alarm on two nights in three.

**The trigger is a real nowcast.** At the trigger the sleeper was in PSG wake or N1 on 56.1% of those alarms (95% CI 42.6-68.5) against 12.2% for a time picked blind. By the trigger's kind, over whole nights: the PSG stage in the epoch before a movement trigger was wake 49%, N1 12% (n=284); before a turn-over, wake 26%, N1 31% (n=226); before a heart-rate trigger, **REM 66%, wake 6%** (n=86). The heart-rate rule finds REM, not light sleep.

**It does not last.** By the time a 15-minute fade would have finished, the share in wake or N1 was back to 12.5% (6.8-18.7). The Walch sleepers were not being faded at, so this says only that the state at the trigger is gone 15 minutes later if nothing wakes them.

**The one real night on the laptop** (the watch's own log, section 12) fits that picture: replayed with the saved settings, v1 fires at the instant the window opens, on the heart-rate rule, and in the last 90 minutes of the recording six of the ten trigger episodes are heart-rate ones with neither movement nor a turn. One night is not a conclusion. It is the first thing to check on the nights still on the Pi.

## 3. The target: what "best time to wake" means

**Three things it could mean, and what each is worth as a label.**

1. *The moment sleep is lightest.* Measurable only with PSG, and not forecastable at this lead (section 4). The one replicated harm, waking from deep sleep (research doc §2), has almost no room to occur: N3 was 1.7% of scored epochs in hour 6-7 after sleep onset and 0.0% in hour 7-8 on the Walch nights, and in the dawn study nobody woke from slow-wave sleep in either condition [8].
2. *The end time after which the stimuli, not the buzz, have you awake by `alarm_time`.* Objective, and learnable in under a week (section 5). But it is a process measure, and optimising it moves the end time earlier by construction.
3. *The end time whose mornings feel best.* The only one that is about the morning. One noisy number per night.

**Primary outcome: the sleepiness rating on the watch, Karolinska scale 1-9, two minutes after the "I'm awake" press.** It is the research doc's primary outcome (§6) unchanged, so baseline nights stay comparable. The best end time is then the candidate with the lowest expected rating, and the same number is both the training label and the yardstick for v2 against v1.

**Changed December 2026 (owner's choice): the watch rating is dropped as too complicated to collect there.** The primary outcome is now the web diary's **Rested right now** rating, 1-10 with higher better, given on the phone on waking (`wake.rested` in `diary.json`, with `wake.rested_at`). The best end time is therefore the candidate with the *highest* expected rating. The first secondary outcome is the diary's **Rested an hour later** rating (`later.rested`), in place of one at +30 minutes. The Karolinska figures below (the 1.15 spread, the 1-2 unit sensitivity) were for the watch rating and do not carry over to a 1-10 "rested" scale, so the baseline nights matter more, not less. The caution in the second bullet does carry over: the rating has to be the first thing done on the phone, every time. No baseline night had a watch rating, so nothing already collected is lost.

**What is weak about it, plainly.**

- It has no validation as a single in-bed rating at waking, and no published minimal important difference (none found †).
- The night-to-night spread at home is unknown. The nearest published figure is a within-person residual variance of 1.315 (SD 1.15, my arithmetic) in the size of the sleep-inertia effect on the Karolinska rating, over 102 lab awakenings in 20 people [11]. That is not the same measurement as one rating at home, and no home diary study reporting a within-person SD of the morning rating was found †. Your own baseline nights must replace 1.15 before the trial length is fixed.
- It is sensitive to what you did before rating: "physical activity, social interaction and light exposure will reduce KSS values by 1-2 units" (a review's abstract) [12]. The rating has to be given in bed, before the phone, every time.
- The two-minute point may be the least sensitive one. In the dawn study sleepiness was lower over the 90 minutes after waking (F(1,15)=4.58, P<0.05) but not at the first rating after waking (F(1,15)=0.32) [8]. That is why the +30 minute diary rating (research doc §6) stays as the first secondary outcome.
- Rated relative to waking, it does not charge for sleep given up. Ending 30 minutes early costs up to 30 minutes of sleep whatever the rating says, so the design caps earliness at `window_minutes` and reports minutes asleep as a secondary outcome.

**What must be logged to get it** (section 9 has the full list): the press time, with presses accepted from the moment the light starts; the rating, when it was asked and when it was answered; the arm, the end time and the probability with which each was chosen; and whether the buzz fired first. Two of those need watch work that the research doc proposed as 2.30 and 2.31 and that was never created in Linear.

**Why not meaning 2 as the label.** It has far more information per night, and it has some support. The research doc (§2) made "woke before the buzz" the headline outcome, on self-awakening studies of about ten people. In the dawn study each minute awake in the half hour before the alarm went with 0.16 points less sleepiness afterwards (−0.16 ± 0.05 per minute, P<0.01, n=16, a correlation inside one study part-funded by the lamp's maker) [8]. Against it:

- A light that wakes you is not self-awakening, and minutes awake before the alarm are also minutes of sleep lost.
- As a reward it has no interior optimum: earlier always scores better. Tracking a target rate fixes that, and section 5 shows what it then does: where the stimuli rarely wake you it pins the end time to the start of the window for nothing.
- The stimuli may well rarely wake you. Under a 300 lux dawn the final awakening came a mean 4.7 minutes before the alarm against 2.2 without [8]; in the multimodal trial "None of the participants woke up prior to the completion" of the alarm [10]; closed eyelids pass about 1% of light (optical density 2.1 ± 0.3; the percentage is my arithmetic) † [13]; and no study at all was found on waking someone by fading out masking noise †.

It is logged every morning as a secondary outcome, and section 13 says when it would be the better label.

## 4. Feasibility: what can be predicted 30 to 60 minutes ahead

### Data and method

The PhysioNet Walch set: 31 adults (21 women, aged 19-55, mean 29), one lab night each, Apple Watch acceleration and heart rate, PSG scored every 30 s, "an 8-hour sleep opportunity" with "lights out at the time of habitual bedtime" [1][2]. All 125 files matched PhysioNet's SHA-256 list.

`analysis/wake_v2/walch_rows.py` turns each recording into this project's 10-second rows: acceleration averaged into 12.5 Hz samples, `mov_sum` as the summed sample-to-sample change, `ax/ay/az` as the row mean, `hr` as the mean of the watch's readings in the row. Gaussian noise of 0.007 g per axis is added so that a still wrist reads about 12 per minute, which is what the comment on `active_floor` in `analysis/sleep_analysis.py` records for the Bangle. The project's real `Detector` then runs over the rows in order, never looking ahead.

Choices that are mine: label -1 (438 epochs, not in the dataset's key) is unscored; label 4 (also not in the key, on three nights) counts as N3; one subject with wrist data for under a fifth of the night is left out, leaving 30 nights; PSG sleep onset is the first of three consecutive scored sleep epochs.

Forecasts are ridge logistic regressions fitted leave-one-subject-out on decision points every 5 minutes. Feature sets:

- *clock*: hours since the Detector's sleep onset, and its square.
- *wrist*: the clock plus movement over the last 5, 15 and 60 minutes relative to the night's resting level, active minutes, time since the last active minute, posture changes, heart rate against the resting rate, its trend and spread, and the Detector's own light and awake labels.
- *true stage*: an upper bound. The PSG stage now, how long it has lasted, time since the last REM, N3 and wake, and the share of REM and N3 in the last 30 minutes.

Skill is reported two ways. Within-night AUC asks whether the forecast ranks one night's times correctly, which is the only thing that helps choose a time tonight (0.5 is chance). The Brier skill score asks whether the probabilities beat the clock-only forecast (0 is no better). Intervals resample whole nights.

### The base rates leave little to predict

Stage mix by hour since sleep onset, % of scored epochs (my arithmetic):

| Hour after onset | Nights | Wake | N1 | N2 | N3 | REM |
|---|---|---|---|---|---|---|
| 0-1 | 31 | 5.1 | 8.2 | 45.0 | 40.1 | 1.6 |
| 4-5 | 26 | 5.3 | 8.2 | 53.2 | 5.8 | 27.5 |
| 5-6 | 26 | 5.3 | 6.6 | 51.9 | 8.6 | 27.5 |
| 6-7 | 24 | 5.6 | 4.9 | 53.9 | 1.7 | 34.0 |
| 7-8 | 21 | 15.7 | 8.9 | 40.1 | 0.0 | 35.2 |

In the last 30 minutes before lights-on on the 24 full-length nights, N3 was 0.0% of epochs. The dawn study agrees: stages 3 and 4 together were 1.5% of the last 30 minutes of its control night (its Table 1) [8].

### Forecast skill by lead time

Target times at least 4 hours after sleep onset: 1,073 of the 2,332 decision points on 30 nights (my arithmetic).

**Light sleep or wake (PSG wake or N1; 14.4% of target times; 25 nights have both outcomes):**

| Minutes ahead | Clock, AUC | Wrist, AUC [95% CI] | Wrist, Brier skill vs clock [95% CI] | True stage, AUC | True stage, Brier skill |
|---|---|---|---|---|---|
| 0 | 0.46 | 0.77 [0.72, 0.82] | +0.182 [+0.085, +0.261] | 1.00 | +0.998 |
| 5 | 0.44 | 0.56 [0.49, 0.62] | +0.034 [-0.018, +0.092] | 0.61 | +0.162 |
| 10 | 0.46 | 0.53 [0.45, 0.59] | +0.013 [-0.024, +0.059] | 0.55 | +0.055 |
| 15 | 0.43 | 0.52 [0.45, 0.58] | -0.001 [-0.029, +0.031] | 0.56 | +0.032 |
| 20 | 0.41 | 0.52 [0.45, 0.60] | +0.001 [-0.033, +0.040] | 0.48 | -0.004 |
| 30 | 0.45 | 0.55 [0.48, 0.63] | -0.011 [-0.039, +0.014] | 0.48 | -0.009 |
| 40 | 0.48 | 0.57 [0.50, 0.64] | -0.003 [-0.034, +0.020] | 0.48 | -0.012 |
| 60 | 0.48 | 0.59 [0.53, 0.65] | +0.001 [-0.026, +0.025] | 0.50 | -0.018 |

The watch knows a light or wakeful moment when it is in one (0.77) and has lost it five minutes later (0.56). A forecaster told the true stage has lost it by 20 minutes. At 40-60 minutes the wrist AUC sits a little above chance with no probability skill behind it, and over the whole night instead of its last hours the 60-minute figure is 0.53 [0.48, 0.58].

For PSG wake alone (6.1% of target times, 65 points on 18 nights) the wrist ranking is, oddly, higher at an hour than at half an hour: 0.59 at 30 minutes, 0.65 at 40, 0.58 at 50, 0.68 [0.63, 0.74] at 60. It carries no probability skill (-0.008 [-0.042, +0.013] at 60), it is 0.58 [0.51, 0.64] over the whole night, and the true-stage forecaster does not have it (0.48). It comes from the movement features, so my reading, untested, is a slow drift: a restless stretch stays restless for an hour. That raises the odds for the whole window at once, which is no help in choosing between times ten minutes apart, and the policy test below finds none.

**Deep sleep (N3; 4.3% of target times, 46 points on 13 nights):**

| Minutes ahead | Clock, AUC | Wrist, AUC [95% CI] | Wrist, Brier skill vs clock [95% CI] | True stage, AUC | True stage, Brier skill |
|---|---|---|---|---|---|
| 0 | 0.71 | 0.96 [0.93, 0.99] | +0.191 [-0.061, +0.332] | 1.00 | +1.000 |
| 15 | 0.71 | 0.86 [0.80, 0.92] | +0.013 [-0.159, +0.094] | 0.86 | +0.132 |
| 30 | 0.71 | 0.83 [0.75, 0.91] | -0.013 [-0.171, +0.067] | 0.86 | +0.029 |
| 40 | 0.71 | 0.78 [0.74, 0.83] | -0.032 [-0.131, +0.011] | 0.86 | -0.006 |
| 60 | 0.71 | 0.76 [0.68, 0.83] | -0.068 [-0.251, +0.006] | 0.78 | -0.037 |

The wrist does rank deep sleep 30 minutes ahead better than the clock (0.83 against 0.71), because deep sleep comes in the still, steady-pulse part of a cycle. But the event is so rare late in the night that the probabilities carry no skill past 15 minutes, and the policy test below shows what that ranking buys.

**REM (31.7% of target times)** is the one state with real forecastability, because REM and NREM alternate. Told the true stage, a forecaster reaches AUC 0.78 [0.73, 0.83] at 30 minutes with Brier skill +0.128 [+0.056, +0.197], and still +0.095 [+0.028, +0.154] at 50. From the wrist it is a hint: AUC 0.66 [0.61, 0.72] at 30 minutes against 0.57 for the clock, Brier skill +0.036 [-0.013, +0.087]. It is also the state with no settled direction. Spontaneous awakenings come out of REM more often than chance, "40% of the time" in "72 ad libitum sleep episodes, recorded from 9 young adults", four of whom supplied 82% of the awakenings from REM (abstract) [23]; beyond "not deep", the research doc (§2) found the stage evidence unsettled.

**Without any model.** Given the true stage now, the chance of the same state later, late-night minute pairs pooled over nights:

| Minutes later | Wake/N1 if in it now | if not | N3 if in it now | if not | REM if in it now | if not |
|---|---|---|---|---|---|---|
| 5 | 0.48 | 0.09 | 0.63 | 0.02 | 0.80 | 0.09 |
| 15 | 0.36 | 0.11 | 0.33 | 0.03 | 0.54 | 0.21 |
| 30 | 0.27 [0.15, 0.40] | 0.13 | 0.08 [0.00, 0.15] | 0.04 | 0.24 [0.18, 0.31] | 0.34 |
| 45 | 0.22 | 0.13 | 0.00 | 0.05 | 0.11 | 0.39 |
| 60 | 0.15 [0.09, 0.22] | 0.15 | 0.03 | 0.04 | 0.12 | 0.38 |

The stage 30 minutes on matched the stage now in 35% of pairs, which is what two unrelated draws from the late-night mix give (36%, my arithmetic from the base rates). At 45-60 minutes it matched less often than chance (27%), because REM and NREM alternate. The wake/N1 gap that survives at 30 minutes here (0.27 against 0.13) is mostly between nights: a restless night stays restless, and on at least five of the 24 full nights the sleeper was already awake when the lights came on. Within a night, which is what choosing a time needs, the true-stage AUC at 30 minutes is 0.48.

### What each policy would have picked

Pretend alarms at 6, 6.5, 7 and 7.5 hours after sleep onset, window 30, fade 15, candidate end times 30, 20, 10 and 0 minutes before the alarm, decision one hour before the alarm as the brief requires. The score is the PSG stage at the chosen end time (my arithmetic). Sleep here was undisturbed, so this measures where the stimuli would have ended, not how anyone responded.

**Normal nights (88 alarms, 24 nights):**

| Policy | In wake or N1 at the end time, % [95% CI] | In N3, % | Minutes before the alarm |
|---|---|---|---|
| Fixed: end at the alarm | 13.6 [7.7, 19.8] | 0.0 | 0 |
| Fixed: end at the window start | 11.4 [5.6, 17.4] | 1.1 | 30 |
| Wrist forecast, most likely light or awake | 10.2 [4.5, 16.5] | 2.3 | 11.5 |
| Wrist forecast, least likely deep | 12.5 [5.6, 21.4] | 0.0 | 15.0 |
| Wrist forecast, wait and re-ask every 10 min (30 min ahead) | 12.5 [6.7, 18.8] | 1.1 | 14.4 |
| True-stage forecast, most likely light or awake | 13.6 [6.8, 20.7] | 2.3 | 12.2 |
| True-stage forecast, wait and re-ask | 10.2 [4.4, 17.2] | 1.1 | 12.0 |
| Any candidate picked blind | 12.2 [8.8, 16.0] | 1.1 | 15 |
| Hindsight: a light or awake candidate if there is one | 37.5 [28.4, 46.7] | 0.0 | 4.3 |
| v1, at its trigger (57 of 88 alarms) | 56.1 [42.6, 68.5] | 0.0 | median 23.8 at fade start |
| v1, when its fade ends (all alarms) | 12.5 [6.8, 18.7] | 0.0 | |

Every forecast policy is indistinguishable from the fixed alarm and from picking blind, including the ones told the true stage. Only v1's nowcast finds light sleep, and only for the moment it fires. Even hindsight finds a light or wakeful candidate on 37.5% of alarms, so most windows contain no such moment to aim at.

Two other aims, same alarms. Aimed at wake alone, 3.4% [0.0, 7.3] of the wrist forecast's end times were in PSG wake and 4.5% [1.1, 9.2] of the true-stage forecast's, against 4.8% [2.3, 7.5] picked blind. Aimed at REM, where a forecast does exist, the true-stage forecast put 45.5% [34.1, 57.0] of end times in REM, and 31.8% [23.2, 40.9] when told to avoid it, against 38.6% [32.7, 44.8] blind; the wrist forecast 44.3% [33.7, 54.9] and 34.1% [26.8, 41.6]. So the one forecastable state moves by about seven points either way, inside intervals that include the blind rate.

**Short nights, alarms 4.5 to 5.5 h after onset (75 alarms, 25 nights):** N3 at the alarm was 5.3% [1.3, 10.7] for the fixed alarm. The wrist forecast choosing the least-likely-deep candidate brought it to 2.7% [0.0, 6.7] and the true-stage forecast to 1.3% [0.0, 4.0], each by ending about 14-16 minutes earlier on average. The intervals overlap the fixed alarm's, and giving up a quarter of an hour of a five-hour night to maybe halve a 5% risk is the wrong trade: restriction is the more reliable cause of inertia (research doc §2). This is the only place the forecast showed any promise, and it is why a short night gets a fixed rule in section 6.

### What other people have measured

- **Nobody forecasts this far from the wrist.** No published study was found that forecasts sleep stage, the final awakening or a best wake time 30-60 minutes ahead from wrist movement and pulse against a persistence or clock baseline †. The forecasting papers found use EEG at one to ten minutes. A recent one forecasts a transition into sleep 60, 90 and 120 s ahead with AUROC 0.801, 0.791 and 0.786 from two frontal EEG channels, and a coming awakening at the same leads with AUROC between 0.50 and 0.53: chance, with EEG, one to two minutes out [3].
- **The one "smart alarm by stage prediction" paper** (Samsung; "over 138 nocturnal sleep periods from 92 respondents") reports "66-70% accuracy for Deep, Light, Wake, REM sleep stages" and wakes the user "at the moment when Easy Wake (Wake/Light) stage is the most probable". Its abstract gives no look-ahead time, no comparison in numbers and no outcome on waking [4].
- **Awakenings are close to memoryless.** Durations of sleep episodes in mice, rats, cats and humans "follow exponential distributions" (abstract) [5], the distribution for which time already asleep says nothing about when the episode ends. The human time constant, 22 minutes in 52 people, is from the full text as a research sub-agent read it †.
- **Cycle clocks do not carry over.** Across 6,064 PSG-scored cycles the median was 96 minutes with a cycle-to-cycle coefficient of variation of 29.3% [6]: an SD near 28 minutes (my arithmetic), the width of the window.
- **Physiological lead times are seconds to minutes.** Heart rate accelerates "at least 10 beats prior to the EEG arousal", and the heart-rate-variability shift of REM begins "several minutes prior" to scored REM (12 adults, abstract) [7]. Nothing in the pulse runs half an hour ahead.

### Limits

Thirty-one young healthy adults, one first night in a lab each. An Apple Watch, not a Bangle: movement is imitated and the heart rate is cleaner than yours. A linear model only; the true-stage rows bound what a stager-then-forecaster of this kind can do, and a non-linear model on the same inputs could do slightly better. The AUC ranks one night's decision times at a single lead, while choosing an end time compares forecasts across leads; the policy table is the direct test of that. Late-night deep sleep rests on 46 points from 13 nights. And nothing here measures the response to light or to a fade.

**No personal model was tested.** Every forecaster here was trained on other people and scored on a night from someone new, and the model-free table pools everyone, so a pattern specific to one sleeper would not show. The one published number that bears on it argues against a large personal gain in cycle timing: cycle length varied more from cycle to cycle (coefficient of variation 29.3%) than from night to night (18.5%) or from person to person (12.7%) [6]. That is a hint, not a test. The test is in section 10.

**Baselines from the brief.** Fixed time and v1's reactive trigger are in the tables. The third, your trailing median wake time, cannot be measured: Walch has one night per person and one real night is on the laptop. `analysis/wake_v2/my_nights.py` computes it once the Pi's nights are copied over (section 12).

## 5. Framing: forecast then schedule, or treat the time as an action

**Forecast then schedule** needs the state at a future time, and needs that state to be what it would have been without the stimuli. Section 4 removes the first. The dawn study removes the second: with the ramp, "the accumulation of wakefulness started to differ" between 5 and 10 minutes in, at 0.4 to 4.5 lux at the pillow, and the cumulative arousals differed from the control night between 10.5 and 14.5 minutes ("two-tailed P-values between 0.04 and 0.09"; no correction for the repeated tests is reported), while "Most subjects fell asleep again" [8]. A forecast trained on undisturbed sleep describes a night the stimuli will not allow to happen. Recommendation: drop it.

**The time as an action** asks only which end time gives the best mornings, whatever the mechanism: stage, minutes of light before waking, minutes of silence, sleep given up. It needs no model of sleep. It needs randomisation, a morning outcome and patience. Two learners fit one data point per night.

*A bandit over a few end times, rewarded by the rating.* Thompson sampling: keep a belief about each end time's mean rating and choose each end time with the probability that it is the best one under those beliefs. Simulated exactly as section 6 specifies it (my arithmetic; ratings rounded and clipped to 1-9, mean 6, night-to-night SD 1.15, 1,000 runs per row):

| True difference between the three end times | Scheduled nights | Picks the truly best one | Share of nights on it so far | Extra bad mornings (rating 8 or 9) per 100 scheduled nights so far |
|---|---|---|---|---|
| Best vs worst 0.5 | 30 / 90 / 180 / 365 | 59% / 78% / 84% / 87% | 33% / 46% / 53% / 57% | +2.7 / +2.0 / +1.7 / +1.5 |
| Best vs worst 1.0 | 30 / 90 / 180 | 77% / 96% / 99% | 33% / 56% / 66% | +3.6 / +2.2 / +1.7 |
| Middle one better by 0.4 | 30 / 90 / 180 | 67% / 85% / 91% | 33% / 48% / 55% | +3.1 / +2.4 / +2.0 |
| None | any | no best exists | | 0 |

Equal allocation for ever identifies the best end time about as fast (74% at 90 nights in the first row) but never stops paying: +2.6 bad mornings per 100 scheduled nights however long it runs. So the bandit buys comfort, not knowledge, which is what a simulation study of bandits in N-of-1 trials also found: the bandit "chose the best treatment for each patient more often", but "this did not translate into providing more information about which treatment is better" † [17]. And it is slow in calendar time: in a three-arm trial 90 scheduled nights are 270 nights.

*An up-down rule on "awake before the buzz".* After a morning the buzz was needed, end the stimuli earlier by a step; after a morning it was not, later by a smaller step. It settles where the expected step is zero, which for a target success rate p means a step ratio of p to 1-p (my arithmetic; this is the weighted up-down method of psychophysics [21], whose text I could not read). Simulated with invented response rates, target 0.75, steps 2 and 6 minutes: it is within 4 minutes of its resting point after a median of 3 or 4 nights. But where the stimuli hardly wake the sleeper it ends them 29.6 minutes early every night and the buzz is still needed on 82% of mornings; where they work moderately it ends them 22.6 minutes early and has the sleeper awake before the buzz on 71% of mornings, by 15.8 minutes on those. It learns quickly, and what it learns is how early the stimuli must end for you to be up first, not whether being up first is better.

**Recommendation: the bandit on the rating, as one arm of a randomised trial.** It optimises the outcome that matters, it is the same data the trial needs, its exploration costs little, and when the end times do not differ it does no harm. The closest precedent is SleepBandits, an app that ran Thompson sampling on its users' own sleep experiments, of 4 or 10 nights at the least; with 365 active users, a t-test on their data "revealed that none of them would have reached a statistically significant result at the end of their experiments" [15]. A bandit tells you what to do next, not whether you know anything, which is why section 8 keeps a fixed-allocation comparison around it.

**No contextual bandit yet.** Every context feature splits one rating per night further, and no night-level feature showed forecast skill to justify it. It is deferred, not ruled out: the decision record stores tonight's features beside the randomised end time and its probability (section 9), so once the nights exist any rule of the form "on a night like this, end earlier" can be scored on them without ever having run, which is what the logged probabilities are for [16]. No peer-reviewed study was found in which a bandit or reinforcement learner chooses an alarm time from a morning outcome †.

## 6. The v2 design

### The schedule

Scheduled mode picks one number, `k`: the minutes before `alarm_time` at which both stimuli finish. With `A` the alarm and `T = A - k`:

| Event | Time | Today (v1) |
|---|---|---|
| Decision written to the wake log | `A - window_minutes - 31 min` | none |
| Light ramp starts | `T - 30 min` | `A - 30 min` |
| SNOOZ fade starts | `T - fade_minutes` | first trigger in the window, else `A - fade_minutes` |
| Light at peak, SNOOZ silent | `T` | light `A`; SNOOZ when its fade ends |
| Buzz, unless already confirmed awake | `A` | `A` |
| Light off | `A + 60 min` | `A + 60 min` |

The brief's example comes out as asked: window 6:30-7:00 AM, fade 20, T = 6:40 AM gives the light from 6:10 AM and the fade from 6:20 AM. `alarm_time` stays the hard deadline and the buzz the last resort. The light stays on until `A + 60` in every arm so that the light after the alarm, the part with the best evidence (research doc §2), is identical and the arms differ only in what happens before the deadline.

Candidates are `window_minutes / 3` apart, rounded to 5 minutes: 10, 20 and 30 for the saved window. The fixed arm is `k = 0`.

### The chooser

Each night gets an **arm**, then, in the scheduled arm, a **k**.

- **Arm.** `detect` (v1 as it is), `fixed` (both stimuli end at `A`: v1 with the window off, which `wake_window()` already supports), or `scheduled`. Permuted blocks of three: every three consecutive nights contain each arm once, in an order that is a pure function of a stored seed and the block number. Never adaptive, which keeps the test in section 8 simple. The third arm is needed because v1 is in practice an early schedule (section 2): without `fixed`, a difference between `scheduled` and `detect` could not be put down to alignment or to earliness.
- **k, first 30 scheduled nights.** Permuted blocks of three over the candidates: ten nights each, no learning.
- **k, after that.** Thompson sampling. Each candidate's mean rating has a Normal belief that starts at your baseline mean with SD 0.5. With a night-to-night SD of 1.15 that prior weighs as much as 5 nights (1.15² / 0.5², my arithmetic), enough to stop three unlucky mornings deciding anything. Each morning's rating updates the belief for the end time used; only the last 120 scheduled nights count, so a change of season or habit is relearned. The probability that each candidate has the lowest mean is computed by numerical integration, and the chance of picking it is 0.1 plus 0.7 times that, so it is never below 0.1 or above 0.8, and it is logged. Those are the HeartSteps bounds, kept for their two reasons: clipping "enables off-policy data analyses after the study is over" and "ensures that the RL algorithm will continue to explore" [16]. The prior SD and the 120-night memory are my choices.

**Priors from public data.** The public evidence sets the scale, not the direction. Dawn-against-control sleepiness differences were about 0.5 points where the light stayed on after the alarm (6.05 against 5.56 over two weeks per condition, n=23, one-tailed tests, no blinding, supported by the lamp's maker, "We cannot exclude a placebo effect") [9], about 0.6 in a lab study of eight † [14], and nil for a multimodal smart alarm [10]. Those compare a dawn with none; the candidates here all have the dawn and differ by minutes, so the differences between them should be smaller still. Hence a prior SD of 0.5 centred on no difference. The Walch nights supply nothing to the prior.

**Personal baselines.** The 14 baseline nights give the prior mean, the SD that replaces 1.15, and the lag-one correlation that sets the trial length.

### Rules that override the draw

Rules 1 to 3 are evaluated at decision time from data that exists before the arm matters, so excluding those nights cannot bias the comparison. An excluded night keeps its slot in its block.

1. **Short night.** Fewer than 6 hours between the Detector's sleep onset and `A`: run `fixed`, mark the night `excluded: short_night`. The reason is the cost: ending early takes most from the nights with least sleep, and restriction is the more reliable cause of inertia (research doc §2). The 6-hour line is my choice from thin counts. On the Walch nights a fixed alarm 4.5, 5 and 5.5 hours after onset arrived in N3 on 2, 2 and 4 of 26 nights, and from 6 hours on on none or one of 21 to 25 (my arithmetic). Moving the alarm by under five minutes changes those counts: section 4's short-night alarms, on a five-minute grid, met N3 on 4 of 75.
2. **No watch data** in the last `NO_DATA_SECONDS` (180 s) or no sleep onset yet: run `fixed`, excluded. No outcome could be recorded anyway.
3. **Chooser state unreadable:** run `fixed`, excluded.
4. **Alarm changed or switched off after the decision:** if the time moved, run `fixed` to the new time (today's `_replan_window()` logic). The night is flagged but not excluded: a change made once a stimulus may have started can depend on the arm (switching the alarm off because the light already woke you), so dropping these nights could bias the comparison. It stays in the analysis under the arm it was drawn for, and the count per arm is reported.

### Surviving a restart

Today the light survives a restart because nothing about it is remembered: `_tick_light()` recomputes its times from `alarm_unix` and relaunches `sunrise.py run --start --full --off --brightness`, which is a pure function of the clock. v2 keeps that property with one stored fact per night.

- **Write-ahead.** The decision record (arm, k, `target_unix`, both probabilities, block number, seed id, any override) goes into `wake-DATE.json` through the existing `write_json_atomic()` before the earliest stimulus could start. `_new_alarm()` already re-reads that file for the same `alarm_unix` after a restart (`_carry_light()`, `_resume()`), so the schedule comes back with it.
- **Pure functions of the record.** Light times are `(target - 30 min, target, alarm + 60 min)` and the fade runs to `target`. A restart mid-ramp relaunches `sunrise.py` with the same three times and it resumes at the right brightness. A restart mid-fade restarts a shorter fade, as `_resume()` does now.
- **If the record was never written** (a crash in the minute before it, or the Pi down until later): the arm and k draws are pure functions of the seed, the date and the chooser's state file, which changes only when a morning's rating is ingested, so re-deciding gives the same answer whenever it happens. If the state file is unreadable, rule 3.
- **What changes in `wake.py`, none of it done here:** the five calls of `sunrise_times(alarm_unix)` (`new_light_log()`, `_tick_light()`, `_light_target()`, `_adopt_light()`, `show_status()`) take the record's times; `fade_seconds()` counts to `target_unix`; `_watch_window()` stops acting in the scheduled and fixed arms; `_buzz()` honours a press from the light's start on. `sunrise/sunrise.py` needs no change.

### What it needs from the Pi

Nothing beyond the standard library. The chooser is a JSON file and under a thousand calls to `math.erfc` once a night, which a 3B+ does in well under a second. It belongs in `analysis/` as pure functions (`analysis/wake_schedule.py`) so that `wake.py`, the web app and the tests share one definition, as they share the `Detector`. The Walch analysis ran on the laptop in about two minutes on 20 processes, also standard library only, and nothing from it has to run on the Pi because no forecaster ships.

## 7. Uncertainty, the live Detector, and lead time

**When v2 is not confident.** Its uncertainty is the width of its beliefs, and Thompson sampling acts on that directly: while the candidates' beliefs overlap it spreads its choices, and it can never give one more than 80% or less than 10%. There is no confidence threshold to tune and no night on which it bets heavily on thin evidence. Before 30 scheduled nights it does not learn at all. When tonight's inputs are missing it runs `fixed` (rules 2 and 3). On every night the deadline and the buzz are untouched.

**What the Detector does once a schedule is set: it records, and does nothing else.**

- A trigger that could move the fade recreates v1's misalignment inside v2 and blurs the arms.
- During a ramp it would be circular. The ramp itself produces arousals from about 10 minutes in, at 5 to 18 lux at the pillow [8], so the Detector would be reacting to the stimulus it is steering.
- Its trigger is not specific enough to steer by: 44% of its triggers in the window were neither wake nor N1 on the Walch nights, and its heart-rate rule fires in REM (section 2).

What it records is worth having: the time from the light's start to the first `arousal_now()`, and to the first run of awake minutes. That is a dose-response curve for your own stimuli that no published study provides. In the `detect` arm it acts exactly as now.

**Lead time.** The decision is needed 30 minutes before the earliest candidate end time: `A - window_minutes - 30 min`, 6:00 AM for a 7:00 AM alarm with a 30-minute window. Starting earlier buys nothing, because v2 predicts nothing about tonight: the draw depends on past mornings, and the only tonight-input is sleep onset, which is known hours before. So the decision is made once, one minute before that point.

**No revision.** After the decision the schedule is frozen. Nothing observed later improves it (forecast skill at 30 minutes is nil), a started light cannot be un-started, and every revision rule would be one more probability to model in the analysis. A wait-and-see version that re-asks a 30-minute forecast every ten minutes was tested in section 4 and did no better than deciding once. The switches that exist today still work: turning the alarm off, and the web app's light-off button.

**One untested cost.** v2 moves the end of the stimuli around inside the window from night to night. No study was found on whether an unpredictable wake time is harder than a predictable one †. Born et al. 1999 [22] is the usual citation for hormonal anticipation of an announced wake time; it has no abstract and I could not read the letter, so it carries no weight here. The fixed arm is the control for this too.

## 8. How we will know v2 beats v1

**Design.** Every night is one randomised decision between `detect`, `fixed` and `scheduled`, in blocks of three (section 6), recorded before any stimulus. This is the research doc's §6 design with a third arm, and with the assignment made a pure function of a seed rather than a coin written into `settings.json`. Tonight's arm is not shown anywhere before the morning. The light cannot be blinded, as in every dawn study [9].

**Primary analysis, fixed before the first trial night.** The difference in mean rating, `scheduled` minus `detect`, over nights not excluded by rules 1 to 3 of section 6, tested by re-drawing the arm order within every block 10,000 times and comparing the observed difference with those. That is a randomisation test whose reference set mirrors the actual assignment scheme, as it must † [20]. It stays valid while the chooser inside the scheduled arm is adapting, because the arm order never depends on anything observed, and under the hypothesis that nothing makes a difference the ratings are the same whatever order was drawn. Secondary contrasts: `scheduled` minus `fixed`, and `detect` minus `fixed` (the research doc's original question), with a Holm correction across the three.

**What that test does not show.** It judges the scheduled arm as it ran: a mix of end times for its first 30 nights and a slowly concentrating one after (46% on the best end time by 90 scheduled nights in the simulated half-point case). If one end time is much better than the others the arm's mean understates it, so a null result does not rule out a single good end time. The means per end time are reported for that reason, as description only: sample means from adaptively collected data are biased † [18], and the logged probabilities keep weighted estimators possible afterwards † [19].

**How many nights (my arithmetic).** Simulated trials with the test above; ratings rounded and clipped to 1-9; SD 1.15; 400 trials per cell, so each power figure is good to about ±0.05.

| Design | True difference | Power by nights, night-to-night correlation 0 | Same, correlation 0.3 |
|---|---|---|---|
| Two arms (drop `fixed`) | 0.5 | 120: 0.56 · 168: 0.73 · 204: 0.81 · 252: 0.90 | 120: 0.69 · 168: 0.86 · 204: 0.94 |
| Two arms | 1.0 | 40: 0.64 · 80: 0.94 | 40: 0.80 · 80: 0.98 |
| Three arms, one pairwise contrast | 0.5 | 180: 0.54 · 252: 0.74 · 270: 0.82 · 378: 0.91 | 180: 0.71 · 252: 0.86 · 270: 0.89 |
| Three arms | 1.0 | 60: 0.70 · 90: 0.87 · 120: 0.94 | 60: 0.79 · 90: 0.93 |

So a half-point difference needs roughly 270 nights with three arms or 200 with two; a full point shows in about 90 or 60. Positive night-to-night correlation helps, because the blocks compare neighbouring nights. The closed form for nights per arm, 2 × (1.96 + 0.84)² × SD² / difference², gives 84 at SD 1.15 and 0.5, 41 at SD 0.8, 142 at SD 1.5. By the same formula the research doc's "~70 randomised nights" (35 per arm) detects differences of 0.77 or more at SD 1.15, which is larger than any dawn effect on this scale in the literature above.

**Looks.** One at 30 nights per arm that reports completeness and the SD only, no arm comparison. The final one at the length fixed after the baseline. No arm comparison in between: in simulated 270-night trials with no true difference, the test reached P < 0.05 at the one planned look in 5% of trials, and at one or more of nine looks spaced 30 nights apart in 17% (4% and 15% with a night-to-night correlation of 0.3; my arithmetic, 4,000 trials each).

**Decision rule.** Keep scheduled mode if it beats `detect` at P < 0.05 and by at least 0.3 points. If the interval for the difference excludes a 0.5 benefit, stop and delete it. Otherwise keep the simplest arm that is not worse, `fixed`. 0.3 is my threshold, not a published one: no minimal important difference exists for this scale †.

**Secondary outcomes, reported for every arm:** the +30 minute rating; whether the buzz was needed; minutes awake before `alarm_time`; minutes asleep; time from light start to first arousal; missing-rating rate.

## 9. Logging prerequisites

Nothing in sections 6-8 works until these exist. The first two are the research doc's 2.30 and 2.31, re-proposed here because they were never created and Linear's numbering has moved past them.

| What | Where | Why |
|---|---|---|
| "I'm awake" press accepted and timestamped from the light's start, cancelling the buzz | watch app, `watch_logger.py`, `_buzz()` | Today a press counts only within 60 s of the alarm; in scheduled mode the wake-up is meant to happen before it |
| **Rested right now**, 1-10, with the time it was answered (was: a 1-9 rating on the watch two minutes after the press) | web diary → `diary.json` (`wake.rested`, `wake.rested_at`) | The primary outcome |
| Decision record: arm, k, `target_unix`, `decided_at`, probability of the arm and of k, block number, seed id, override and exclusion reason, and tonight's features at decision time (sleep onset, minutes asleep, movement and heart rate over the last hour, the Detector's labels) | `wake-DATE.json`, before any stimulus | Restart survival, every later analysis, and scoring a personal predictor later |
| Chooser state: seed, trial start date, per-candidate counts and sums, last date ingested | `~/sleeptracker/wake-chooser.json`, outside the repo | The beliefs; updated once per morning, idempotent by date |
| Detector response: seconds from light start to first `arousal_now()` and to the first awake run | `wake-DATE.json` | Dose-response to your own stimuli |
| Derived per night: buzz needed, minutes awake before the alarm, minutes asleep, short-night flag | `nights.jsonl` (research doc §6) | Secondary outcomes and exclusions |
| **Rested an hour later**, 1-10 (was: a +30 minute rating) | web diary → `diary.json` (`later.rested`, `later.rested_at`) | First secondary outcome |

`wake-DATE.json` already holds the fade times, the light's start, full and off times and the buzz record (`new_wake_log()`).

## 10. Rollout, staged by nights

| Stage | Nights | What runs | Gate to the next stage |
|---|---|---|---|
| 0. Instrument | 0 | Section 9 built. Night files copied to the laptop (section 12). | A test alarm writes a complete record, rating included |
| 1. Baseline | 1-14 | v1 exactly as now, no randomisation | Rating present on at least 12 of 14 mornings. Report: its SD and lag-one correlation; how often the buzz was needed; when and on which rule v1's trigger fired. **If the SD is above 1.5, stop here**: a half-point difference would need about 430 nights (142 per arm), so fix the measure first, for instance by averaging the two ratings |
| 2. Shadow | 15-21 | v1 acts. The chooser decides and writes the record each night; nothing follows it. One daytime restart drill with `wake.py --dry-run`: kill it mid-ramp and mid-fade, confirm both resume | Seven records written on time; the drill passes |
| 3. Trial, fixed allocation | 22-111 | Three arms in blocks of three; k in blocks of three | 30 nights per arm: the completeness-and-SD look. Trial length fixed here from your SD |
| 4. Trial, learning | 112 to the fixed length (night 291 at SD 1.15) | Same arms; k by Thompson sampling | The final analysis of section 8 |
| 5. Decide | after | Keep scheduled mode with its 10% floor still exploring, or keep `fixed` and delete the rest | |

**The check that would overturn section 1.** At 30 recorded nights of your own, and again at 60, run the section 4 forecast on them: same features, same leads, fitted leave-one-night-out, target times at least 4 hours after sleep onset and before any stimulus starts that night. With no PSG at home the target is the Detector's own light-or-awake label, which caught 62% of PSG wake minutes on the Walch nights (section 11), so this tests whether your own arousals are predictable, not your sleep stage. Thirty nights give about the precision of the Walch tables (my estimate, by analogy with their 30 nights). If the wrist forecast at 30 minutes ahead has a Brier skill over the clock whose interval excludes zero and a within-night AUC of at least 0.65, the forecaster is worth building and enters the chooser as context. The thresholds are mine, fixed here before any of your nights are scored. If it fails at 60 nights, the question is closed for a population model and for a personal one.

The calendar is long because the effect, if there is one, is small. Nothing in stages 3-5 costs sleep beyond the window you already accept, and the simulated price of exploring is 2-4 extra bad mornings per 100 scheduled nights early on, which is about one per 100 calendar nights, and nothing if the end times do not differ (section 5).

## 11. Corrections and additions to the research doc

1. **§6, "arousals diverging from 5-10 min into the ramp".** Accumulated wakefulness "started to differ" then; the difference reached significance only between 10.5 and 14.5 minutes (P 0.04-0.09, no correction reported), most subjects fell back asleep, no sleep-stage percentage differed significantly (wake 10.3% against 16.7% of the last 30 minutes, P=0.07), and the final awakening was 2.5 minutes earlier (4.7 against 2.2 minutes before the alarm) [8].
2. **§2, the multimodal smart-alarm trial.** Its wake time was fixed. Only the light's start moved, 15-30 minutes before the wake time, on a mattress sensor's five-minute bout of light sleep, a sensor with light-sleep sensitivity 0.57. Sleepiness was measured on the Stanford scale [10]. So it tested a sleep-triggered light, not a stage-chosen wake time; no controlled test of a stage-chosen wake time against a fixed alarm was found at all †.
3. **§6, "~70 randomised nights".** At SD 1.15 that detects 0.77 points or more (section 8).
4. **§3, `active_floor` 10.0 and `active_ratio` 4.0.** The code now has 20.0 and 2.0 (`DEFAULT_TUNING`).
5. **Proposed task 2.24 (score the Detector against Walch)** is done as `analysis/wake_v2/`. Whole-night result: of 613 PSG wake minutes after the Detector's onset it labelled 26.9% awake and 61.8% awake or light, and it labelled 2.6% of 11,844 sleep minutes awake (30 nights, my arithmetic).

## 12. Your recorded nights

On this machine: one real night, as the watch's own `pilog.csv` in the laptop's Downloads folder, outside the repo. The two `watch-*.csv` files in the laptop's `~/sleeptracker/data` carry the signature of `analysis/make_test_night.py` (every row's `pi_unix` is `watch_unix + 1`, which is what that script writes), so I treated them as synthetic and used them only to check that `my_nights.py` runs. Nothing here was concluded from a synthetic night, and no sleep data is in this change: the converted Walch nights sit in `data/walch/`, which is gitignored.

To bring the rest over, the README's own command, run on the laptop with your Pi's username and address filled in:

```powershell
scp -r <user>@<pi-address>:sleeptracker/data "D:/Coding Projects/Github/sleep-tracker/"
```

That copies `watch-YYYY-MM-DD.csv`, `wake-YYYY-MM-DD.json` and `diary.json` into `data/`. Then:

```powershell
py -3 analysis/wake_v2/my_nights.py data
```

It prints, per night, what v1 would have done at that night's alarm time and the trigger episodes in the 90 minutes before it, and overall: how often and how early v1 triggers and on which rule, how often you were up before the window or inside it, the trailing-median wake time against the alarm time as a predictor of when you got up, and what the wake logs say the alarm really did. Those are the three things Walch cannot give.

## 13. Decisions that are yours

1. **Whether to run the trial at all.** It is about nine months of nightly randomisation for a likely null. The alternative is to switch the smart window off today (section 1) and stop: aligned stimuli, no code, nothing learned. My recommendation: switch the window off now either way, build stage 0, run the 14 baseline nights, and decide from your own SD and buzz-needed rate.
2. **What v2 learns from.** The rating (recommended: it is the outcome) or "awake before the buzz" by the up-down rule. The second is the better choice only if the baseline shows the stimuli wake you before the deadline on a usable share of mornings, and you want that for its own sake; it would then run as the scheduled arm in place of the bandit, with the rating still the judge.
3. **Three arms or two.** Three (recommended) separates alignment from earliness and answers the research doc's detect-against-fixed question in the same run. Two (`detect` against `scheduled`) saves about 70 nights.
4. **How small a benefit counts.** 0.3 points is my threshold for keeping v2; the trial is sized for 0.5.
5. **The scripts.** `analysis/wake_v2/` is about 1,500 lines of Python that no other code imports. Keep it for task 2.46, or delete it once you have read the numbers.

## 14. Proposed Linear tasks

Proposed here only; none is created. Numbering continues from 2.35.

- **2.36** Accept and timestamp the "I'm awake" press from the light's start on, and let it cancel the buzz (watch app, `watch_logger.py`, `_buzz()`). Replaces the research doc's uncreated 2.30. Done when a press 20 minutes before a test alarm is in `wake-DATE.json` and no buzz follows.
- **2.37** Rating screen on the watch, 1-9, two minutes after the press, forwarded into `wake-DATE.json` with asked-at and answered-at times. Replaces the research doc's uncreated 2.31. Run `python3 watch/build_installer.py` and commit both.
- **2.38** `analysis/nightly.py` writing `nights.jsonl` (research doc 2.15) with the section 9 fields.
- **2.39** Baseline report after 14 nights: SD and lag-one correlation of the rating, completion rate, buzz-needed rate, v1 trigger time and rule per night. Its output fixes the trial length.
- **2.40** `analysis/wake_schedule.py`, standard library only: schedule times from a decision record, the seeded arm and k sequences, the Thompson chooser with its floor, the override rules. Tests: the brief's 6:40 AM example; the same seed and date always give the same draw; every block holds each arm once.
- **2.41** `wake.py`: `fixed` and `scheduled` arms driven by a write-ahead decision record; the Detector record-only in both; light off at `alarm + 60 min` in every arm. Tests: restart mid-ramp and mid-fade resumes the same schedule; a missing record re-derives the same decision; an unreadable state file gives `fixed`.
- **2.42** Shadow week and the restart drill (stage 2).
- **2.43** Web app: an alarm-mode setting (detect only, or trial) and last night's arm and end time on the night's chart, shown only after the alarm is over. Times on a 12-hour clock.
- **2.44** `analysis/trial.py`: the randomisation test and secondary outcomes of section 8, with the analysis plan committed before the first trial night.
- **2.45** Decide whether `analysis/wake_v2/` stays. If it does, add a test that converts a small made-up recording and one for `my_nights.py`.
- **2.46** With the Pi's nights copied over, run `my_nights.py` and write up: v1's trigger rate, timing and rule per night; the trailing-median wake time baseline; whether the heart-rate rule accounts for most late-night triggers.
- **2.47** Final analysis and the keep-or-delete decision (stage 5).
- **2.48** Personal forecast check: adapt `analysis/wake_v2/forecast.py` to read your own nights with the Detector's labels as the target, and run it at 30 and 60 nights against the thresholds in section 10. Needs no new hardware and no change on the Pi.

## 15. Sources

1. Walch et al., Sleep stage prediction with raw acceleration and photoplethysmography heart rate data derived from a consumer wearable device. Sleep 2019;42(12):zsz180 — https://pmc.ncbi.nlm.nih.gov/articles/PMC6930135/
2. PhysioNet: Motion and heart rate from a wrist-worn wearable and labeled sleep from polysomnography, v1.0.0 (Open Data Commons Attribution License v1.0) — https://physionet.org/content/sleep-accel/1.0.0/
3. Kang & Wang, A temporally causal two-layer framework for wearable EEG sleep staging and short-horizon sleep-transition forecasting (128 recordings, 100 participants). Sensors 2026;26(22):7144 — https://www.mdpi.com/1424-8220/26/22/7144 (the into-sleep figures are quoted from the text; the awakening figures are as two page readers reported them from its results, 0.500-0.518 with the model's own staging and 0.518-0.530 with PSG staging)
4. Slyusarenko & Fedorin, Smart alarm based on sleep stages prediction. EMBC 2020 (abstract) — https://developer.samsung.com/health/publications/4.html
5. Lo et al., Common scale-invariant patterns of sleep-wake transitions across mammalian species. PNAS 2004;101(50):17545-17548 (abstract; the human figures †) — https://pmc.ncbi.nlm.nih.gov/articles/PMC536051/
6. Cajochen et al., Ultradian sleep cycles: frequency, duration, and associations with individual and environmental factors (369 people). Sleep Health 2024;10(1S):S52-S62 — https://orbi.uliege.be/bitstream/2268/327789/1/PIIS2352721823002048.pdf
7. Bonnet & Arand, Heart rate variability: sleep stage, time of night, and arousal influences. Electroencephalogr Clin Neurophysiol 1997;102(5):390-396 (abstract) — https://pubmed.ncbi.nlm.nih.gov/9191582/
8. van de Werken et al., Effects of artificial dawn on sleep inertia, skin temperature, and the awakening cortisol response (n=16; part-funded by Philips, the lamp's maker). J Sleep Res 2010;19:425-435 — https://pure.rug.nl/ws/portalfiles/portal/6750196/2010JSleepResvdWerken.pdf
9. Giménez et al., Effects of artificial dawn on subjective ratings of sleep inertia and dim light melatonin onset (supported by Philips, the lamp's maker). Chronobiol Int 2010;27(6):1219-1241 — https://pure.rug.nl/ws/files/6752157/2010ChronobiolIntGimenez.pdf
10. Campanella et al., The efficacy of a multimodal bedroom-based "smart" alarm system on mitigating the effects of sleep inertia (29 analysed of 37 recruited). Clocks & Sleep 2024;6(1):183-199 — https://www.mdpi.com/2624-5175/6/1/13
11. Lundholm et al., Trait interindividual differences in the magnitude of subjective sleepiness from sleep inertia. Clocks & Sleep 2021;3(2):298-311 — https://www.mdpi.com/2624-5175/3/2/19
12. Åkerstedt, Anund, Axelsson & Kecklund, Subjective sleepiness is a sensitive indicator of insufficient sleep and impaired waking function. J Sleep Res 2014;23(3):240-252 (abstract) — https://pubmed.ncbi.nlm.nih.gov/24750198/
13. † Bierman, Figueiro & Rea, Measuring and predicting eyelid spectral transmittance. J Biomed Opt 2011;16(6):067011 (abstract) — https://doi.org/10.1117/1.3593151
14. † Thompson, Jones, Gregson & Atkinson, Effects of dawn simulation on markers of sleep inertia and post-waking performance in humans. Eur J Appl Physiol 2014;114:1049-1056, read as a chapter of the first author's thesis, whose numbers may differ from the journal's — https://researchonline.ljmu.ac.uk/6186/1/590088.pdf
15. Daskalova et al., SleepBandits: guided flexible self-experiments for sleep. CHI 2020 — https://jeffhuang.com/papers/SleepBandits_CHI20.pdf
16. Liao, Greenewald, Klasnja & Murphy, Personalized HeartSteps: a reinforcement learning algorithm for optimizing physical activity. 2019 — https://arxiv.org/abs/1909.03539
17. † Senarathne, Overstall & McGree, Bayesian adaptive N-of-1 trials for estimating population and individual treatment effects. Stat Med 2020;39:4499-4518 — https://arxiv.org/pdf/1911.00878
18. † Nie, Tian, Taylor & Zou, Why adaptively collected data have negative bias and how to correct for it. AISTATS 2018 — https://arxiv.org/pdf/1708.01977
19. † Hadad, Hirshberg, Zhan, Wager & Athey, Confidence intervals for policy evaluation in adaptive experiments. PNAS 2021 — https://arxiv.org/pdf/1911.02768
20. † Bulté & Onghena, An R package for single-case randomization tests. Behav Res Methods 2008;40(2):467-478 — https://link.springer.com/content/pdf/10.3758/BRM.40.2.467.pdf
21. Kaernbach, Simple adaptive testing with the weighted up-down method. Percept Psychophys 1991;49:227-229 (citation page only; the article was behind a login) — https://link.springer.com/article/10.3758/BF03214307
22. Born, Hansen, Marshall, Mölle & Fehm, Timing the end of nocturnal sleep. Nature 1999;397(6714):29-30 (not read: no abstract, and the letter is behind a login) — https://doi.org/10.1038/16166
23. Campbell, Spontaneous termination of ad libitum sleep episodes with special reference to REM sleep. Electroencephalogr Clin Neurophysiol 1985;60(3):237-242 (abstract) — https://pubmed.ncbi.nlm.nih.gov/2578933/

The searches behind every "none found" were run on 17 December 2026 with a general web search and the Europe PMC and Crossref indexes. They were not systematic database searches, so a conference paper or a thesis could have been missed.
