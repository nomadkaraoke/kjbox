# Auto Order: weaving in a crowd of new singers (2026-12)

**Status:** shipped in v0.159.0 · **Code:** `kj-controller/auto_order.py` (`newcomer_window`,
`newcomer_max`, `w_newcomer_cap`, `rate_fairness`, `max_wait_minutes`, `w_overdue`) ·
**Replay harness:** `scripts/auto_order_replay.py` · **Parent design:**
[2026-07-16-auto-order-rotation-plan.md](2026-07-16-auto-order-rotation-plan.md)

## The problem (Andrew, 2026-12-13)

> at my regular thursday karaoke night it's common for us to have 5-10 regulars ... then at some point in
> the evening when the rotation is already a few hours in ... a big group of students (e.g. 10-15 people
> who all know each other) will all come in at the same time ... because they're all new singers, the
> auto-order system puts them all ahead of all the regulars. so the regulars go from having an expected
> wait time of 10-30 minutes to all having to wait over an hour before they get to sing again, which often
> leads to those regulars getting frustrated, giving up and leaving.

Later: the group "all end up singing along with each others' songs anyway regardless of which person/name
put something into the rotation, which ... tends to make it feel like that group immediately took over
the whole venue once they arrived". A newcomer's first song: "ideally less than 30 mins but if it's super
busy ... i could see it being up to an hour even for a new singer if that's the only way to keep things
feeling more fair".

## What the data showed (Thursday 2026-12-10, Auto Order in auto mode)

- Not one burst but four: 31 new singers arrived after the first hour, in waves of 6-10 (22:04, 22:38,
  23:59, 00:32).
- Regulars went from ~20 min between songs to **83-95 min** (Mars W 95, Tirth 95, Gus M 94, harly 93,
  Moss 90). From 00:00 to 01:45, 7 of 25 songs went to people who arrived before 23:00. Aislinn sang once
  at 23:06; her two queued songs were never sung (Left 00:43 / 01:12).
- Same pattern on 10-22, 11-05 and 11-19 (archive labels 10-27, 11-12, 11-26).

**Why the ceiling was ~90 min:** a brand-new singer scores ~560 (fairness 160 + new-singer 400). A
regular with 4-5 songs only beat that once the overdue term caught up — at `max_wait 60`,
`w_overdue 450` that is a projected wait of ~90 min. And the "fewest songs tonight" term then let a late
arrival's 2nd and 3rd songs leapfrog regulars too (Juan G sang 3 songs in ~70 min while Mars W waited 95),
because 1 song at midnight looks "owed" next to 5 songs since 9pm.

**What no ordering can fix:** by 01:20 there were 19 different people with songs waiting, ~87 min to get
round everyone once. A rule only decides *who* absorbs the extra wait and how suddenly.

## Approaches considered

| Approach | Trade-off | Outcome |
|---|---|---|
| A. Cap first songs only ("weave", Andrew's idea) | Stops the stampede; late arrivals still catch up on song count | Kept, as one half |
| B. Arrival-relative fairness (no catch-up) | Fixes the 2nd/3rd-song leapfrog; does nothing about the stampede | Kept, as the other half |
| C. Hard wait ceiling for regulars | Protects regulars most; newcomers could wait very long | Rejected |
| Cap the late crowd's share of ALL songs all night | Strongest anti-takeover; newcomers' later songs penalised for arriving together | Modelled, not shipped (see below) |

Andrew picked **A + B combined**. The weave ratio and overdue threshold were chosen by replaying every
recorded night (`scripts/auto_order_replay.py`) across a grid of settings, scoring each by the worse of
the two groups' p90 wait plus a quarter of the worst single wait.

## What shipped

1. **Newcomer weave** — at most `newcomer_max=2` first songs in any `newcomer_window=3` consecutive
   rows ("two new singers, then someone who's already sung"). Soft: a penalty `w_newcomer_cap=5000` that
   beats every scoring term except the KJ bump (8000) and the back-to-back veto, so a KJ bump on a
   newcomer still wins and a queue of only newcomers is still placed. The window counts the songs that
   played just before the queue (`RotationStore.get_recent_first_song_flags` →
   `compute_auto_order(recent_first=...)`), so it holds across the queue boundary. On a normal night
   (1-2 newcomers at a time) it never triggers.
   *Why 2:1 not 2:2:* 2:2 left last Thursday's newcomers waiting up to ~2 h for a first song; 2:1 kept
   both groups' worst waits roughly level.
2. **Arrival-relative fairness** (`rate_fairness=True`) — the fairness term's song count is scaled by
   (longest time here in the queue) / (this singer's time here), both projected to the slot, floored at
   30 min. One song in 35 min counts like ~4.5 songs for someone here 3 h. New singers (0 songs) are
   unaffected. `here_minutes` comes from the existing first-entered timestamps (`_add_wait_pills`).
3. **Overdue earlier and stronger** — `max_wait_minutes` 60 → 45, `w_overdue` 450 → 700, so a regular
   breaks through a stream of newcomers well before the old ~90 min.

## Results (replays, minutes p50 / p90 / max)

| Night | First song, before | First song, now | Next turn, before | Next turn, now |
|---|---|---|---|---|
| 2026-12-10 (the crowd night) | 24 / 55 / 61 | 40 / 67 / 72 | 72 / 97 / 113 | 54 / 72 / 74 |
| 2026-12-03 | 24 / 37 / 41 | 32 / 53 / 57 | 42 / 70 / 89 | 36 / 62 / 69 |
| 2026-11-05 | 20 / 32 / 34 | 20 / 40 / 41 | 35 / 64 / 69 | 36 / 59 / 65 |
| 2026-11-26 (quiet) | 24 / 24 / 24 | 24 / 24 / 24 | 16 / 22 / 26 | 16 / 22 / 26 |
| 2026-10-15 | 20 / 23 / 23 | 20 / 23 / 23 | 22 / 40 / 63 | 22 / 32 / 40 |
| Made-up: 20 walk in together | 64 / 98 / 102 | 86 / 138 / 143 | 120 / 122 / 126 | 68 / 122 / 122 |
| Made-up: 10 walk in together | 43 / 60 / 60 | 52 / 78 / 78 | 58 / 76 / 76 | 50 / 76 / 76 |

Quiet nights are unchanged. On busy nights regulars' worst wait for a turn falls (113 → 74 on 12-10)
while newcomers' first songs move from ~25 to ~40 min typical, within Andrew's "up to an hour when it's
busy". For 20 people arriving at once, a typical regular's next turn goes from 120 to 68 min; the last of
the 20 waits ~2 h 20 for a first song (unavoidable at 4.5 min a song unless regulars wait instead).

Caveats: replays use real request times, so they can't model regulars who would have stayed (or
requested more) under the new rules, nor the KJ's manual moves.

## Open / next

- **Whole-night cap on a late crowd's share.** After first songs, everyone in the room gets equal turns,
  so a crowd of 20 eventually takes 20/28 of the songs and regulars' gaps settle near one full round
  (~2 h with 28 people). Capping a group that arrived together at half the songs all night held regulars
  to ~72 min in the 20-person replay, at the cost of the group's 2nd songs. Not shipped: it treats
  newcomers' later songs as worth less for arriving together, which is Andrew's call.  Re-model with
  `scripts/auto_order_replay.py` (add a policy to `policies()`).
- Tuning knobs, in order of likely use: `newcomer_window`/`newcomer_max` (2-in-3 now; 2-in-4 favours
  regulars more), `max_wait_minutes`/`w_overdue`.
