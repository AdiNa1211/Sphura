# Moment Selection v2 read-time selection: game profiles (5.8), explainability (5.9), compare v2, SPHURA_SELECTION_V2 flag; Phase 5 windows for future analyses

Database data dir: `C:\Users\adity\AppData\Local\SPHURA`
Simulated cut: `top=4`, one clip per moment per style in `meme, cinematic` (moment-level harness; the Phase 4 workflow evidence is `moment-eval-phase4.md`).

## Summary

| Metric | Value |
|---|---:|
| Projects | 4 |
| Candidates | 147 |
| Judged | 143 |
| Accepted by judge | 124 |
| Selected unique moments | 10 |
| Simulated rendered clips | 20 |
| Duplicate-arc selected pairs | 0 |
| Clips with payoff metadata | 12 |
| Clips containing payoff | 12 |
| Clips missing payoff | 0 |

## Projects

| Project | Length | Candidates | Judged | Accepted | Selected | Clips | Payoff misses |
|---|---:|---:|---:|---:|---:|---:|---:|
| GoW Part 8: The Norns | 132 min | 53 | 52 | 48 | 2 | 4 | 0 |
| GoW Part 1: Thor | 74 min | 30 | 30 | 25 | 4 | 8 | 0 |
| PBZ live | 108 min | 39 | 38 | 33 | 2 | 4 | 0 |
| PBZ HellWalker | 60 min | 25 | 23 | 18 | 2 | 4 | 0 |

### GoW Part 8: The Norns

| # | Tier | Source | Payoff | Duration | Style | Segments | Setup | Reaction | Payoff in clip | Reason |
|---:|---|---:|---:|---:|---|---|---:|---:|---|---|
| 1 | top | 1:50:42 | - | 20.0s | meme | 6677-6697 | - | - | n/a | TOP 0.89, arc 'atreus' |
| 1 | top | 1:50:42 | - | 19.0s | cinematic | 6678-6697 | - | - | n/a | TOP 0.89, arc 'atreus' |
| 2 | strong | 1:02:25 | 1:03:18 | 17.8s | meme | 3784-3802 | 14.0s | 3.8s | yes | STRONG 0.80, arc 'regiondiscovered' |
| 2 | strong | 1:02:25 | 1:03:18 | 14.8s | cinematic | 3787-3802 | 11.0s | 3.8s | yes | STRONG 0.80, arc 'regiondiscovered' |

### GoW Part 1: Thor

| # | Tier | Source | Payoff | Duration | Style | Segments | Setup | Reaction | Payoff in clip | Reason |
|---:|---|---:|---:|---:|---|---|---:|---:|---|---|
| 1 | top | 0:37:25 | 0:37:55 | 20.0s | meme | 2262-2282 | 14.0s | 6.0s | yes | TOP 0.89 |
| 1 | top | 0:37:25 | 0:37:55 | 19.0s | cinematic | 2264-2284 | 11.0s | 8.0s | yes | TOP 0.89 |
| 2 | strong | 0:58:53 | - | 20.1s | meme | 3566-3586 | - | - | n/a | STRONG 0.93, arc 'thor' |
| 2 | strong | 0:58:53 | - | 20.1s | cinematic | 3566-3586 | - | - | n/a | STRONG 0.93, arc 'thor' |
| 3 | strong | 0:20:45 | 0:20:56 | 17.0s | meme | 1246-1262 | 11.0s | 6.0s | yes | STRONG 0.82 |
| 3 | strong | 0:20:45 | 0:20:56 | 17.5s | cinematic | 1246-1263 | 11.0s | 6.5s | yes | STRONG 0.82 |
| 5 | strong | 0:48:09 | - | 11.2s | meme | 2890-2901 | - | - | n/a | STRONG 0.76 |
| 5 | strong | 0:48:09 | - | 13.2s | cinematic | 2890-2903 | - | - | n/a | STRONG 0.76 |

### PBZ live

| # | Tier | Source | Payoff | Duration | Style | Segments | Setup | Reaction | Payoff in clip | Reason |
|---:|---|---:|---:|---:|---|---|---:|---:|---|---|
| 1 | top | 0:46:19 | 0:47:11 | 20.0s | meme | 2817-2837 | 14.0s | 6.0s | yes | TOP 0.80 |
| 1 | top | 0:46:19 | 0:47:11 | 17.5s | cinematic | 2820-2838 | 11.0s | 6.5s | yes | TOP 0.80 |
| 2 | top | 0:59:00 | 0:59:13 | 18.5s | meme | 3540-3559 | 12.5s | 6.0s | yes | TOP 0.78 |
| 2 | top | 0:59:00 | 0:59:13 | 17.5s | cinematic | 3542-3560 | 11.0s | 6.5s | yes | TOP 0.78 |

### PBZ HellWalker

| # | Tier | Source | Payoff | Duration | Style | Segments | Setup | Reaction | Payoff in clip | Reason |
|---:|---|---:|---:|---:|---|---|---:|---:|---|---|
| 1 | strong | 0:20:57 | - | 21.2s | meme | 1287-1308 | - | - | n/a | STRONG 0.81, arc 'festeringsecret' |
| 1 | strong | 0:20:57 | - | 19.0s | cinematic | 1289-1308 | - | - | n/a | STRONG 0.81, arc 'festeringsecret' |
| 2 | strong | 0:22:08 | 0:22:39 | 17.4s | meme | 1346-1363 | 14.0s | 3.4s | yes | STRONG 0.78, arc 'etherealswordsman' |
| 2 | strong | 0:22:08 | 0:22:39 | 14.4s | cinematic | 1349-1363 | 11.0s | 3.4s | yes | STRONG 0.78, arc 'etherealswordsman' |

## Notes

- Simulated cuts mirror `ClipService.generate` for a fresh clip with no explicit
  length: `build_clip` -> payoff key -> `trim_for_style` -> `snap_to_sentences` ->
  `ensure_span` (no source-duration clamp: the harness has no asset).
- `Payoff` is the judge's `payoff_s`; `Setup`/`Reaction` are measured from the cut
  segments when the payoff is present.
- `Reason` is why the run took the moment (plan 5.9): tier, score and arc key for
  chosen ones; the rule that stopped the rest of the pool.
- This is a read-only run. No analysis, judging or rendering was performed.
