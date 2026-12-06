# Moment Selection Phase 3 (after, v7 judge)

Database data dir: `C:\Users\adity\AppData\Local\SPHURA`
Default workflow: `top=4`, styles `meme, cinematic` (one clip per style).

## Summary

| Metric | Value |
|---|---:|
| Projects | 4 |
| Candidates | 147 |
| Judged | 143 |
| Accepted by judge | 124 |
| Selected unique moments | 8 |
| Simulated rendered clips | 16 |
| Duplicate-arc selected pairs | 0 |
| Clips with payoff metadata | 12 |
| Clips containing payoff | 12 |
| Clips missing payoff | 0 |

## Projects

| Project | Length | Candidates | Judged | Accepted | Selected | Clips | Payoff misses |
|---|---:|---:|---:|---:|---:|---:|---:|
| GoW Part 8: The Norns | 132 min | 53 | 52 | 48 | 2 | 4 | 0 |
| GoW Part 1: Thor | 74 min | 30 | 30 | 25 | 3 | 6 | 0 |
| PBZ live | 108 min | 39 | 38 | 33 | 2 | 4 | 0 |
| PBZ HellWalker | 60 min | 25 | 23 | 18 | 1 | 2 | 0 |

### GoW Part 8: The Norns

| # | Tier | Source | Payoff | Duration | Style | Segments | Setup | Reaction | Payoff in clip |
|---:|---|---:|---:|---:|---|---|---:|---:|---|
| 1 | top | 1:50:42 | - | 20.0s | meme | 6677-6697 | - | - | n/a |
| 1 | top | 1:50:42 | - | 19.0s | cinematic | 6678-6697 | - | - | n/a |
| 2 | strong | 1:02:25 | 1:03:18 | 17.8s | meme | 3784-3802 | 14.0s | 3.8s | yes |
| 2 | strong | 1:02:25 | 1:03:18 | 14.8s | cinematic | 3787-3802 | 11.0s | 3.8s | yes |

### GoW Part 1: Thor

| # | Tier | Source | Payoff | Duration | Style | Segments | Setup | Reaction | Payoff in clip |
|---:|---|---:|---:|---:|---|---|---:|---:|---|
| 1 | top | 0:37:25 | 0:37:55 | 20.0s | meme | 2262-2282 | 14.0s | 6.0s | yes |
| 1 | top | 0:37:25 | 0:37:55 | 19.0s | cinematic | 2264-2284 | 11.0s | 8.0s | yes |
| 3 | strong | 0:40:19 | 0:40:29 | 15.0s | meme | 2420-2435 | 10.0s | 5.0s | yes |
| 3 | strong | 0:40:19 | 0:40:29 | 15.0s | cinematic | 2420-2435 | 10.0s | 5.0s | yes |
| 4 | strong | 1:03:12 | 1:03:23 | 17.8s | meme | 3792-3810 | 11.0s | 6.8s | yes |
| 4 | strong | 1:03:12 | 1:03:23 | 19.0s | cinematic | 3792-3811 | 11.0s | 8.0s | yes |

Clips starting/ending mid-sentence: 1

### PBZ live

| # | Tier | Source | Payoff | Duration | Style | Segments | Setup | Reaction | Payoff in clip |
|---:|---|---:|---:|---:|---|---|---:|---:|---|
| 1 | top | 0:46:19 | 0:47:11 | 20.0s | meme | 2817-2837 | 14.0s | 6.0s | yes |
| 1 | top | 0:46:19 | 0:47:11 | 17.5s | cinematic | 2820-2838 | 11.0s | 6.5s | yes |
| 2 | top | 0:59:00 | 0:59:13 | 18.5s | meme | 3540-3559 | 12.5s | 6.0s | yes |
| 2 | top | 0:59:00 | 0:59:13 | 17.5s | cinematic | 3542-3560 | 11.0s | 6.5s | yes |

### PBZ HellWalker

| # | Tier | Source | Payoff | Duration | Style | Segments | Setup | Reaction | Payoff in clip |
|---:|---|---:|---:|---:|---|---|---:|---:|---|
| 1 | strong | 0:20:57 | - | 21.2s | meme | 1287-1308 | - | - | n/a |
| 1 | strong | 0:20:57 | - | 19.0s | cinematic | 1289-1308 | - | - | n/a |

## Notes

- Simulated cuts mirror `ClipService.generate` for a fresh clip with no explicit
  length: `build_clip` -> payoff key -> `trim_for_style` -> `snap_to_sentences` ->
  `ensure_span` (no source-duration clamp: the harness has no asset).
- `Payoff` is the judge's `payoff_s`; `Setup`/`Reaction` are measured from the cut
  segments when the payoff is present.
- This is a read-only run. No analysis, judging or rendering was performed.
