# Moment Selection Phase 4 (workflow: unique moments, best-fit style; incl. 5.6 story exception)

Database: `C:\Users\adity\AppData\Local\SPHURA\sphura.db`
Default workflow: `top=4`, styles `hype, meme, cinematic`.

## Summary

| Metric | Value |
|---|---:|
| Projects | 4 |
| Selected unique moments (per run) | 10 |
| Clips before (top x styles, one per style) | 30 |
| Clips after (one best-fit style per moment) | 10 |
| Duplicated clips removed | 20 |

## Projects

| Project | Unique moments | Clips before | Clips after | Style split | Best fit outside requested styles |
|---|---:|---:|---:|---|---:|
| GoW Part 8: The Norns | 2 | 6 | 2 | cinematic 2 | 0 |
| GoW Part 1: Thor | 4 | 12 | 4 | cinematic 3, hype 1 | 0 |
| PBZ live | 2 | 6 | 2 | hype 2 | 0 |
| PBZ HellWalker | 2 | 6 | 2 | cinematic 2 | 0 |

### GoW Part 8: The Norns

| # | Tier | Title | Best-fit style |
|---:|---|---|---|
| 1 | top | Kratos's Resolve to Atreus | cinematic |
| 2 | strong | Frigg's Warning: "You will not harm him!" | cinematic |

### GoW Part 1: Thor

| # | Tier | Title | Best-fit style |
|---:|---|---|---|
| 1 | top | Final Blow to the Armored Giant | hype |
| 2 | strong | Thor vs Kratos: The Final Struggle | cinematic |
| 4 | strong | Kratos's Emotional Reaction | cinematic |
| 5 | strong | Kratos's Stand in the Snow | cinematic |

### PBZ live

| # | Tier | Title | Best-fit style |
|---:|---|---|---|
| 1 | top | Massive Energy Blast Finisher | hype |
| 2 | top | Crushing Blow to the Armored Giant | hype |

### PBZ HellWalker

| # | Tier | Title | Best-fit style |
|---:|---|---|---|
| 1 | strong | Fighting Peng Meng, the Axemaster | cinematic |
| 2 | strong | Soul and the Ethereal Swordsman | cinematic |

## Notes

- Selection is the production path: `ClipService.select` -> `QueryService.highlights` -> `rank` -> taste filter -> `shortlist` (top, floor, dedupe, caps).
- Style assignment is the production `best_fit_style` (plan 5.7).
- Before: the workflow called `generate(top)` once per requested style, so each selected moment was cut once per style.
- After: one selection for the run, one style per moment; `top` is the run's total.
- Manual `/v1/projects/{id}/shorts` keeps its per-style behavior.
- Read-only run: no analysis, judging or rendering was performed.
