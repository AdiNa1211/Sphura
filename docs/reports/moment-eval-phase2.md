# Moment Selection Phase 2 (after)

Database data dir: `C:\Users\adity\AppData\Local\SPHURA`
Default workflow: `top=4`, styles `meme, cinematic` (one clip per style).

## Summary

| Metric | Value |
|---|---:|
| Projects | 4 |
| Candidates | 136 |
| Judged | 131 |
| Accepted by judge | 93 |
| Selected unique moments | 14 |
| Simulated rendered clips | 28 |
| Duplicate-arc selected pairs | 0 |
| Clips with payoff metadata | 16 |
| Clips containing payoff | 16 |
| Clips missing payoff | 0 |

## Projects

| Project | Length | Candidates | Judged | Accepted | Selected | Clips | Payoff misses |
|---|---:|---:|---:|---:|---:|---:|---:|
| GoW Part 8: The Norns | 132 min | 46 | 44 | 29 | 4 | 8 | 0 |
| GoW Part 1: Thor | 74 min | 26 | 26 | 14 | 4 | 8 | 0 |
| PBZ live | 108 min | 39 | 38 | 33 | 2 | 4 | 0 |
| PBZ HellWalker | 60 min | 25 | 23 | 17 | 4 | 8 | 0 |

### GoW Part 8: The Norns

| # | Tier | Source | Payoff | Duration | Style | Segments | Setup | Reaction | Payoff in clip |
|---:|---|---:|---:|---:|---|---|---:|---:|---|
| 1 | top | 1:50:42 | 1:51:27 | 20.0s | meme | 6674-6694 | 14.0s | 6.0s | yes |
| 1 | top | 1:50:42 | 1:51:27 | 19.5s | cinematic | 6676-6696 | 11.0s | 8.5s | yes |
| 2 | top | 2:04:14 | 2:04:26 | 16.4s | meme | 7456-7472 | 10.4s | 6.0s | yes |
| 2 | top | 2:04:14 | 2:04:26 | 16.8s | cinematic | 7456-7473 | 10.4s | 6.4s | yes |
| 3 | top | 0:26:25 | 0:26:52 | 20.0s | meme | 1598-1618 | 14.0s | 6.0s | yes |
| 3 | top | 0:26:25 | 0:26:52 | 18.4s | cinematic | 1602-1620 | 11.0s | 7.4s | yes |
| 12 | strong | 1:29:02 | 1:29:12 | 15.5s | meme | 5342-5358 | 10.0s | 5.5s | yes |
| 12 | strong | 1:29:02 | 1:29:12 | 15.5s | cinematic | 5342-5358 | 10.0s | 5.5s | yes |

Clips starting/ending mid-sentence: 1

### GoW Part 1: Thor

| # | Tier | Source | Payoff | Duration | Style | Segments | Setup | Reaction | Payoff in clip |
|---:|---|---:|---:|---:|---|---|---:|---:|---|
| 1 | strong | 0:58:46 | - | 17.0s | meme | 3526-3544 | - | - | n/a |
| 1 | strong | 0:58:46 | - | 16.8s | cinematic | 3527-3544 | - | - | n/a |
| 2 | strong | 0:37:25 | - | 20.0s | meme | 2277-2297 | - | - | n/a |
| 2 | strong | 0:37:25 | - | 19.0s | cinematic | 2278-2297 | - | - | n/a |
| 3 | strong | 1:03:12 | - | 20.0s | meme | 3826-3846 | - | - | n/a |
| 3 | strong | 1:03:12 | - | 19.0s | cinematic | 3827-3846 | - | - | n/a |
| 4 | strong | 0:20:45 | - | 17.0s | meme | 1246-1262 | - | - | n/a |
| 4 | strong | 0:20:45 | - | 17.5s | cinematic | 1246-1263 | - | - | n/a |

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
| 1 | top | 0:40:54 | 0:41:37 | 20.0s | meme | 2483-2503 | 14.0s | 6.0s | yes |
| 1 | top | 0:40:54 | 0:41:37 | 19.0s | cinematic | 2486-2505 | 11.0s | 8.0s | yes |
| 2 | top | 0:11:29 | 0:11:58 | 20.0s | meme | 704-724 | 14.0s | 6.0s | yes |
| 2 | top | 0:11:29 | 0:11:58 | 17.5s | cinematic | 707-724 | 11.0s | 6.5s | yes |
| 5 | strong | 0:39:19 | - | 15.5s | meme | 2359-2374 | - | - | n/a |
| 5 | strong | 0:39:19 | - | 16.5s | cinematic | 2359-2376 | - | - | n/a |
| 6 | strong | 0:32:53 | - | 13.0s | meme | 1974-1987 | - | - | n/a |
| 6 | strong | 0:32:53 | - | 15.0s | cinematic | 1974-1989 | - | - | n/a |

## Notes

- Simulated cuts mirror `ClipService.generate` for a fresh clip with no explicit
  length: `build_clip` -> payoff key -> `trim_for_style` -> `snap_to_sentences` ->
  `ensure_span` (no source-duration clamp: the harness has no asset).
- `Payoff` is the judge's `payoff_s`; `Setup`/`Reaction` are measured from the cut
  segments when the payoff is present.
- This is a read-only run. No analysis, judging or rendering was performed.
