# Moment Selection Overhaul — Audit and Implementation Plan

**Status:** implemented. Phases 0–5 are in the code, plus the section 5.8 game profiles,
5.9 explainability, compare prompt v2, the `SPHURA_SELECTION_V2` flag and the section 9.2
review packet. Automated suite: 257 passed / 13 skipped, `ruff` clean. Each section below
carries an implementation-status note; section 12 records how each open decision was closed.
**Scope:** God of War Ragnarök and Phantom Blade Zero VODs, existing local pipeline, workflow and Review Queue.
**Goal:** select fewer, genuinely entertaining moments; keep enough setup for a cold viewer; always include the payoff and reaction; avoid repetitive fights and duplicate style variants; do not pad to a target count.

---

## 0. Scope gate: this conflicts with the earlier freeze

The earlier VOD-to-Shorts workflow task explicitly froze:

- AI judging, Gemma prompts and model choice
- frame counts and sampling
- scoring, ranking, tiers and quality thresholds
- the analysis pipeline

This request necessarily changes some of those: the current judge prompt and ranking are the main reason the picks feel generic. There are two possible scopes:

| Option | What changes | What does not change | Risk |
|---|---|---|---|
| **A. Boundary + diversity only** | Cut boundaries, payoff protection, dedupe, no-padding | Judge prompt, model, frames, scores, tiers | Low |
| **B. Full selection overhaul (recommended)** | A + judge prompt v7, entertainment scoring, ranking/tier changes | Model, provider, frame count, analysis stages, workflow/review architecture | Medium |
| **C. B + new candidate windows** | B + setup/payoff window generation and story padding | Same model/frames | Medium-high |

This plan describes **B**, with **C** as an optional phase only if B misses the quality bar. If the freeze remains in force, only Phase 1 and the dedupe/no-padding part of Phase 2 can be implemented.

**No model change, no paid API, no cloud call, no frame-count increase, no new GPU pipeline.** The same local judge model receives the same 12 images.

---

## 1. Executive summary

The pipeline is good at finding *loud, eventful* moments. It is not yet good at finding *entertaining Shorts*.

The three biggest problems, in order:

1. **The crop is often wrong.** The judge finds a payoff, but the clip cutter re-centres on the loudest impact and can cut the payoff out. In the current library, **5 of 44 rendered clips with payoff metadata do not contain the judged payoff**; one ends 14.4 s before it, two start after it. This is the most visible “incomplete clip” failure.
2. **The judge rewards event tags, not entertainment.** A boss finisher gets credited for `finisher`, `boss/giant`, `high spectacle` and often `cutscene`; the prompt does not require a cold-viewer hook, understandable context, a visible outcome, a reaction, or freshness. Result: most boss kills score 7–8, and the same generic “Taking Down the Armored Giant” moment is selected repeatedly.
3. **The workflow deliberately duplicates and pads.** `top=4` is applied **per style**, with two default styles, so four moments become eight clips. Every fight finale is then forced in even when it ranks below the top four. On the audit set, the default workflow produced **38 clips from 19 unique moments** (2× duplication), plus extra finales.

The proposed fix is not a new AI pipeline. It is a tighter use of what already exists:

- keep the factual `quality` score, add a small **entertainment** judgement;
- repair and protect clip boundaries around the judged **payoff** and **hook**;
- rank with **entertainment + payoff + context + novelty**, not just quality and signal;
- dedupe by **story arc / boss / near-identical title**;
- make the workflow choose **unique moments, one best-fit style each**, and stop when nothing clears the floor.

Expected outcome on the audit recordings: fewer clips (roughly 4 per run instead of 8–12), every clip contains its payoff, one clip per boss/story arc, and visibly more variety between a quiet story beat, a rare event, and a finisher.

---

## 2. What the pipeline does today

### 2.1 Candidate detection

`engine/src/sphura/pipeline/candidates.py`

- Interest curve is a hand-weighted mix of loudness, impact flux, shouting, motion, visual novelty and speech (`signals.py:224-232`).
- Peaks above the **90th percentile** become candidates (`candidates.py:79`), with 20 s non-maximum suppression and 15–90 s windows.
- Windows are extended while the curve is above a local baseline, then padded with 4 s context and a 3 s tail (`candidates.py:178-196`).
- Fight endings get a “fight finale” window: the last 20 s of a sustained action block plus 35 s after it (`candidates.py:28-33`, `136-163`).
- Story scenes are added from the transcript (`story_windows.py`): runs of dialogue, scored for episode topic, names, revelation words, camera cuts, lateness, and penalties for chatter.
- Windows are snapped to scene cuts and, within 8 s, to sentence starts/ends (`candidates.py:213-230`).

### 2.2 Judge

`engine/src/sphura/pipeline/judge.py`

- `PROMPT_VERSION = 6` (`judge.py:39`).
- 8 evenly spaced frames + 3 subtitle close-ups + 1 HUD close-up (`judge.py:40-44`, `238-252`, `698-712`).
- The prompt asks for a factual checklist, quality, standalone, payoff, hook, formats, emotion, intensity, dialogue importance and visual quality (`judge.py:154-231`, `65-152`).
- `quality` is `0.8 * rubric + 0.2 * model_quality` (`judge.py:384`).
- The rubric gives +1 finisher, +1 boss, +1 cutscene, +2 rare, +2 funny, +1.5 high spectacle, −1.5 routine (`judge.py:317-332`).
- Keep gate: `is_highlight and category and menu != mostly and confidence >= 0.35 and (quality >= 6 or emotion >= 7 or funny)` (`judge.py:386-392`).

### 2.3 Ranking

`engine/src/sphura/pipeline/ranking.py`

- `candidate_score = 0.75 * AI + 0.25 * signal`; comparison score replaces 60% of AI (`ranking.py:108-117`).
- Small bonuses for emotion/payoff, penalties for non-standalone, dark/blurry, routine (`ranking.py:120-135`).
- Greedy diversity only subtracts `0.12` for a peak within 90 s and `0.03` for the same category (`ranking.py:25`, `160-167`).
- Tiers are relative: top 15%, strong 25% of accepted moments (`ranking.py:28-29`, `40-69`). TOP requires quality ≥ 7, standalone, and payoff or emotion ≥ 7; STRONG only quality ≥ 6.

### 2.4 Clip building and workflow

- `build_clip` uses the candidate’s refined range if it is ≥ 15 s (`models.py:226-231`), removes dead time (`clips.py:26-96`), then `ClipService.generate` chooses a key moment with `key_moment()` — the strong impact nearest the signal peak — and trims for style (`application/clips.py:195-206`).
- `meme` keeps 14 s before / 6 s after the key; `cinematic` keeps 11 s before / 8 s after (`styles.py:52`, `92-99`).
- Fight finales get a separate key rule, but ordinary clips do not use the judge’s `payoff_s`.
- Workflow defaults: styles `["meme", "cinematic"]`, `top=4` (`workflow.py:328-334`). `generate` is called once per style, so `top` is per style, and all finales outside the top four are appended (`application/clips.py:163-168`).

---

## 3. Audit evidence from real recordings

### 3.1 Data used

Six analysed VODs were read from the live SQLite database:

| Project | Length | Candidates | Judged |
|---|---:|---:|---:|
| God of War Ragnarök Part 8: The Norns | 132 min | 46 | 44 |
| Phantom Blade Zero live | 108 min | 39 | 38 |
| Phantom Blade HellWalker | 60 min | 25 | 23 |
| God of War Ragnarök Part 1: Thor | 74 min | 26 | 26 |
| God of War Ragnarök Part 3 | — | 34 | 33 |
| Reel / Timeline test | — | 4 | 4 |
| **Total** | | **174** | **168** |

120 judged candidates had a visible payoff. In the stored candidate ranges, **all 120 payoffs were inside the judge-refined candidate range**. The failure happens later, in style cutting.

### 3.2 Finding 1 — clips can omit the payoff

`engine/src/sphura/pipeline/clips.py` and `styles.py` cut around a **signal key**, not `judgement.payoff_s`. In the rendered library:

| Project | Clips with payoff metadata | Contains payoff | Missing | Typical miss |
|---|---:|---:|---:|---|
| GoW Part 8 | 10 | 8 | 2 | “Kratos’s Resolve” 6665–6673 vs payoff 6688 → **14.4 s late** |
| PBZ HellWalker | 14 | 11 | 3 | “Unblockable Longblade Chain” 2507–2517 vs payoff 2497 → **10 s before the clip** |
| Others | 20 | 20 | 0 | — |
| **Total** | **44** | **39** | **5** | |

The PBZ HellWalker examples also include “Fighting Peng Meng” 1289–1308 vs payoff 1277 (payoff before the clip) and “Brutal Finisher” 697–716 vs payoff 718 (ends 1.9 s early). This is the clearest cause of “the clip stops before the good part.”

### 3.3 Finding 2 — the default workflow duplicates moments and pads

On the four main projects, the current default `top=4 × 2 styles` plus finale overrides gave:

| Project | Selected unique moments | Rendered clips |
|---|---:|---:|
| GoW Part 8 | 5 (4 + finale) | 10 |
| PBZ live | 6 (4 + 2 finales) | 12 |
| PBZ HellWalker | 4 | 8 |
| GoW Part 1 | 4 | 8 |
| **Total** | **19** | **38** |

Every selected moment is rendered twice, once per default style. This is not a bug in the UI; it is the workflow contract. It directly conflicts with “quality over quantity” and “no padding.”

Near-duplicate selected pairs were found in all four projects:

- GoW Part 1: two “Taking Down THOR” moments at 3526 s and 3669 s.
- PBZ live: two Lei Dang moments at 947 s and 1146 s.
- PBZ HellWalker: 2359 s and 2454 s.
- GoW Part 8: 6551 s and 6642 s.

The current diversity penalty is too weak to stop these: only `-0.12` within 90 s and `-0.03` for the same category.

### 3.4 Finding 3 — quality is inflated and routine fights pass

| Project | Judged | Kept | Quality ≥ 7 | Tagged routine | Payoff seen |
|---|---:|---:|---:|---:|---:|
| PBZ live | 38 | 33 | 28 | 9 | 37 |
| GoW Part 8 | 44 | 29 | 14 | 22 | 40 |
| PBZ HellWalker | 23 | 17 | 12 | 5 | 17 |
| GoW Part 1 | 26 | 14 | 8 | 4 | **0** |

Two things stand out:

- PBZ live keeps 33 of 38 candidates and rates 28 at 7+; the judge is not discriminating enough for a 108-minute VOD.
- GoW Part 1 keeps 14 moments although **no candidate has a visible payoff**, and still selects four clips. A finisher/checklist bonus is enough to pass.

The rubric double-counts action: a boss finisher with high spectacle already gets +1 finisher, +1 boss, +1.5 spectacle. Adding `cutscene` or `rare` pushes it to 8–9 without asking whether the clip is understandable or entertaining.

### 3.5 Finding 4 — titles and moments look repetitive

Many PBZ entries are titled “Taking Down the Armored Giant”, “Brutal Finisher on Armored Enemy”, “Heavy Strike in the Snow”, etc. They are different fights, but the review queue looks like the same clip repeated. The judge is following the “specific to what happens” instruction only weakly when no HUD name is available. This is partly a prompt problem and partly a dedupe problem: the pipeline cannot tell “different generic fight” from “same fight twice” using titles alone.

### 3.6 Finding 5 — candidate structure is reasonable, but context is thin

Candidate windows already include 4 s of lead-in and a 3 s tail, and story windows exist. The weakness is not “no context at all”; it is:

- the judge’s refined range is often tighter than the candidate, and
- the style cutter can start after the setup or end before the payoff.

So the first fix should be **boundary correctness**, not a rewrite of candidate detection.

---

## 4. Root causes, ranked by impact

1. **Cut key ignores the judged payoff.** `key_moment()` uses signal impacts; `trim_for_style()` centres meme/cinematic on that key. The judge’s `payoff_s` is stored but not used for ordinary clips. → incomplete clips.
2. **No cold-viewer entertainment score.** The judge answers “is this a highlight?” (event tags) rather than “would a viewer stop, understand, and watch to the end?”
3. **Context and reaction are not required or scored.** `standalone` is a single boolean; there is no measure of how much setup is needed or whether a reaction lands after the payoff.
4. **Ranking is dominated by `quality` and `compare_score`.** Signal is only 25%, and diversity is a tiny penalty. Same-boss / same-arc repetition survives.
5. **Tier quotas are relative and permissive.** Top 15% / strong 25% always produce recommendations if candidates pass quality 6; there is no absolute “this is not good enough” floor.
6. **Workflow is per-style and finale-padded.** `top=4` means four per style, and finales are unconditional. This is structural over-production.
7. **Candidate windows are peak-centred.** They are acceptable, but not designed around setup → escalation → payoff; story windows help only dialogue scenes. This is a lower-priority cause after boundary repair.

---

## 5. Proposed design

### 5.1 Selection philosophy

A good gaming Short in this pipeline should satisfy four questions:

1. **Hook:** would a cold viewer stop in the first 1.5 s?
2. **Context:** can they tell who is doing what, and why it matters, by about 3 s?
3. **Payoff:** is the outcome visible, and is there a reaction or beat after it?
4. **Freshness:** is this different from the other moments in this VOD and this run?

The first three are judged per moment. The fourth is enforced at selection time.

### 5.2 Judge prompt v7 — same model, same frames, better questions

Keep:
- same provider/model
- same 8 frames + 3 subtitle close-ups + 1 HUD close-up
- same local-only execution
- same factual checklist and grounding rules

Add a small, explicit entertainment layer.

#### New schema fields

Add to `SCHEMA`, `AIJudgement`, `judgement_to_dict`, `judgement_from_dict`:

| Field | Type | Meaning | Anchors |
|---|---|---|---|
| `entertainment` | int 1–10 | Would a cold viewer watch to the end and want more? | 1–3 skip, 4–5 competent but forgettable, 6–7 strong, 8–9 exceptional, 10 all-time |
| `hook_strength` | int 0–3 | Does the first ~1.5 s create a question or visual jolt? | 0 none, 1 mild, 2 strong, 3 instant |
| `context_needed` | int 0–3 | How much prior knowledge does a cold viewer need? | 0 self-contained, 1 one line, 2 needs the previous scene, 3 incomprehensible |
| `payoff_strength` | int 0–3 | How visible and satisfying is the outcome? | 0 none, 1 implied, 2 visible, 3 visible + reaction |
| `reaction_seen` | bool | A character or player visibly reacts after the payoff | — |
| `originality` | int 0–3 | How fresh is this relative to ordinary play? | 0 routine, 1 familiar, 2 fresh, 3 genuinely surprising |

Six fields is deliberate but still small. Old cached JSON loads with defaults, so no migration is needed. If the local model handles this poorly, fall back to only `entertainment` + `context_needed` + `payoff_strength`.

#### Prompt changes

Replace the current “would it make an engaging standalone short” framing with an explicit retention rubric:

```
You are programming a Shorts feed, not logging highlights.
Judge the moment as a cold viewer who has never seen this game or this VOD.

A strong Short has:
1. a hook in the first 1.5 seconds,
2. enough context by ~3 seconds to know who is doing what and why it matters,
3. escalation or tension,
4. a visible payoff,
5. a reaction or a beat after the payoff that lets it land.

Do not reward loudness, a boss bar, a finisher, or a cutscene by itself.
Most boss kills are routine: entertainment 3-5 even when quality is 6-7.
A quiet story scene can be entertainment 8+ if the stakes are clear and the
dialogue pays off without prior context.

Penalise:
- starting mid-action or mid-sentence,
- no visible outcome,
- no reaction after the outcome,
- needing the previous 30 seconds to understand,
- menus/HUD clutter,
- the same fight we have already seen in this run.

Use the full 1-10 range. A 7 is already good; 8+ is exceptional.
```

Add specific instructions for the new fields:

- `entertainment`: “your willingness to keep watching, not production value.”
- `context_needed`: “what the clip itself must explain; do not count the episode context the pipeline already gave you.”
- `payoff_strength`: “0 if the outcome is only implied or the health bar is still up.”
- `reaction_seen`: “only if a face/body/player reaction is visible after the outcome.”
- `originality`: “0 for the 40th identical armored-enemy finisher; 3 for a glitch, an unusual mechanic, a genuine surprise.”
- Titles: “name the specific enemy, place, or action. Never submit ‘Taking Down the Armored Giant’ if a more specific detail is visible.”

#### Quality and keep gate

Keep `quality` factual, but stop double-counting and add an entertainment gate.

Proposed `rubric_quality` adjustments:

```
start 4.0
+0.75 finisher
+0.75 player dies/fails
+0.75 boss/giant
+0.5 multiple enemies
+0.75 cutscene/story
+1.5 rare
+1.5 funny
-2.0 routine combat
+0.5 outcome clear, -1.0 unclear
+1.0 high spectacle, +0.25 medium
-1.0 some menu/loading, -4.0 mostly
-0.5 dark/blurry
```

This keeps the score explainable and reduces the “boss finisher = 8” floor.

Proposed keep gate:

```python
keep = (
    is_highlight
    and category is not None
    and menu_or_loading != "mostly"
    and confidence >= 0.35
    and context_needed <= 2
    and (
        entertainment >= 6
        or (emotion >= 8 and dialogue_matters)
        or funny
        or rare_or_surprising
    )
    and (payoff_seen or emotion >= 7 or funny or rare_or_surprising)
)
```

Rationale:
- A cold viewer should not need an incomprehensible prior scene.
- A 6/10 entertainment moment can still be a useful Short if it has a payoff.
- A story scene can pass on emotion even with no action, but only at 8+ and only if dialogue matters.
- A pure finisher with entertainment 4 and no payoff visibility no longer passes.

`PROMPT_VERSION` becomes `7`. This invalidates the judge cache for future runs, but **does not automatically rejudge the existing library**. See §10.

### 5.3 Selection score — explainable, additive

Keep `quality` for “is this a real highlight?” and use a separate `short_score` for “is this a good Short?”

```
q      = quality / 10
e      = entertainment / 10
cmp    = compare_score if present else q
sig    = clamp((signal_score - 0.9) / 0.1, 0, 1)

short_score =
    0.40 * q
  + 0.30 * e
  + 0.15 * cmp
  + 0.15 * sig
  + 0.06 * (payoff_strength / 3)
  + 0.04 * (hook_strength / 3)
  + 0.04 * standalone
  + 0.03 * (originality / 3)
  - 0.08 * (context_needed / 3)
  - 0.10 * routine
  - 0.08 * visual_bad
  - 0.06 * generic_title
```

Then apply selection-time diversity (below). The score is not a user-facing precision number; it is an ordering value. The reasons are logged as components, e.g.:

```
selected: entertainment 8/10, payoff visible +2.1 s, hook at +0.6 s, standalone,
first Freya story beat; skipped: same Thor arc as 00:58:46.
```

`generic_title` is a small regex penalty for titles that contain only generic action words and no proper noun, e.g. `Taking Down|Finisher|Brutal|Heavy Strike|Massive|Epic` with no name from HUD/CAST. It is a tie-breaker, not a hard reject.

### 5.4 Boundaries — always contain hook and payoff

This is Phase 1 and the highest-value, lowest-risk change.

#### A. Repair judge bounds immediately after parsing

In `parse_judgement`, after `payoff_s` and `hook_s` are computed:

1. If `payoff_seen` and `payoff_s` is outside `[refined_start, refined_end]`:
   - extend `end` to `payoff_s + 2.0 s` (reaction beat),
   - extend `start` to at least `payoff_s - 8.0 s` if the current start is after the payoff.
2. If `hook_s` is outside the range, extend `start` to `hook_s - 0.5 s`.
3. Snap start/end to transcript sentence boundaries when within 4 s:
   - start → segment start,
   - end → segment end + 0.2 s.
4. Enforce `MIN_REFINED_S` (15 s) and `MAX_LEN_S` (90 s).
5. Preserve the original candidate range as the upper bound.

This ensures `HighlightCandidate.clip_range` cannot omit the payoff, even before style cutting.

#### B. Use the payoff as the style key

In `ClipService.generate`:

- For `meme` and `cinematic`: `key = payoff_s` when `payoff_seen`; fall back to `key_moment()` only when no payoff exists.
- For `hype`: keep the impact key for the cold open, but pass `must_include=payoff_s` to the trim step.
- For a finale: use `payoff_s` if available; otherwise keep the existing “end of footage - window_after(style)” rule.
- `trim_for_style` / `fit_length` gain a `must_include: TimeRange | None` argument, or a post-step `ensure_span(segments, payoff_s, 1.5)`.

Guarantee:
- output segments contain `[payoff_s - 0.5, payoff_s + 1.5]`;
- if the style window cannot fit both setup and payoff, shorten the setup, not the payoff;
- never start after the payoff and never end before it.

#### C. Protect the payoff and reaction from dead-time removal

`remove_dead_time` currently removes quiet/still runs. A reaction after a finisher can be quiet. Pass a protected range:

```
protect = (hook_s, payoff_s + 2.0)
```

Do not cut inside it. This keeps the reaction and the “landing” of the moment.

#### D. Sentence-boundary snap after style trim

After `trim_for_style` / `fit_length`, snap each segment edge to a transcript sentence boundary within 2 s. This prevents the common “starts mid-word / ends mid-sentence” problem that the candidate snap fixed but the style trim reintroduced.

`CUT_VERSION` goes from 3 to 4, so existing selected clips are recognised as stale when regenerated. No automatic library-wide re-render.

### 5.5 Diversity and dedupe — one moment per arc, not one per score

Replace the weak nearby/category penalty with a hybrid:

1. **Hard dedupe by arc**
   - Same canonical HUD/boss name and gap < 600 s → keep only the higher `short_score`.
   - Same known cast/boss name extracted from title/`what_happens` and gap < 600 s → same rule.
   - Same normalized title/`what_happens` similarity ≥ 0.72 and gap < 600 s → same rule.
   - Overlapping time ranges > 20% → same rule.

2. **Soft diversity for everything else**
   - `-0.45 * max_similarity(selected)` where similarity combines:
     - 0.45 name overlap,
     - 0.35 text similarity of title/`what_happens`,
     - 0.20 time proximity.
   - Hard reject if similarity > 0.80.

3. **Category / format caps**
   - At most 2 selected moments of the same category (`action`, `cinematic`, etc.) per run.
   - At most 2 of the same format (`combat`, `story`, etc.), matching the planner’s existing `MAX_PER_FORMAT=2`.
   - The first story/lore beat gets a small freshness bonus (`+0.05`) so a strong quiet scene is not crowded out by four combat clips.

4. **Finale is a bonus, not an override**
   - Remove the unconditional `worthy[top:]` finale append.
   - Add `+0.05` to a finale’s score, but only if it passes the floor and is not already in the same arc as a selected moment.

5. **Generic-title handling**
   - `generic_title` penalty is soft; it prevents the review queue from being all “Taking Down the Armored Giant”.
   - Do not hard-dedupe generic titles alone: two different armored giants are legitimately different moments. Use names/time/text together.

### 5.6 Quality gate and no padding

- `top` is a **maximum**, not a target.
- Selection stops when the next candidate is below the floor:
  - `short_score < 0.55`, or
  - `entertainment < 6` and not a strong story/funny/rare exception.
- Tiers become absolute + relative:
  - **TOP:** quality ≥ 7, entertainment ≥ 7, standalone, (payoff_seen or emotion ≥ 8), short_score ≥ 0.70; cap 15% of eligible, but allow **zero** TOP if nothing clears.
  - **STRONG:** quality ≥ 6, entertainment ≥ 6, short_score ≥ 0.55; cap 25%.
    - *Amended after judge v7:* a **story/funny/rare exception** clears STRONG at
      quality ≥ 5 when entertainment ≥ 7. The fact-based v7 rubric scores quiet story
      beats 5, and the floor rule below already treats story/funny/rare as an exception —
      without this, every story beat would sit in MAYBE and no run would cut one.
      Ranking-time only: tiers are computed on read, so no rejudge is needed.
  - **MAYBE:** everything else that still passed the judge.
- Remove `max(1, round(n * 0.15))` forcing a TOP when the pool is small. A run with no TOP should say “nothing strong enough”, not promote a MAYBE.
- `ClipService.generate` returns fewer clips when fewer pass. Workflow only fails when zero pass.

### 5.7 Workflow — unique moments, best-fit style

`engine/src/sphura/application/workflow.py`

Current behavior:
- `styles = ["meme", "cinematic"]`
- `top = 4`
- call `generate(...top...)` once per style
- append every finale

Proposed behavior:
- Treat `styles` as **allowed** styles, not a requirement to render every moment in every style.
- Select up to `top` unique moments once.
- Workflow default `styles` = every style (`["hype", "meme", "cinematic"]`) — *amended
  after Phase 4 evidence:* with the old `["meme", "cinematic"]` default, the 3 of 8
  selected moments whose best-fit is `hype` (combat/boss) fell back to `meme`, and no
  automated run could ever reach `hype`. Still exactly one style per moment. The manual
  `/v1/projects/{id}/shorts` default stays `["meme", "cinematic"]`.
- Assign each moment its best-fit style:
  - `story` / `lore` / `dialogue_matters` → `cinematic`
  - `combat` / `boss` / `action` → `hype`
  - `funny` / `unexpected` / `rare` → `meme`
  - fallback: first requested style
- Group moments by chosen style and call `generate(only=[ids], style=...)` per group.
- `top` now means “maximum unique Shorts in this run”, not “per style”.
- `styles` remains in the API for manual `/v1/projects/{id}/shorts`; the automated workflow just does not duplicate by default.
- `count` for `plans` mode stays as is.

This is the only workflow-level change. It preserves the `workflows`/`review_items` schema and the reconciler; it only changes which clips are queued.

### 5.8 Game profiles

Use the existing `detect_game()` / `GAME_BIAS` idea, but only as small defaults, not hard rules:

- **God of War Ragnarök:** story/lore/dialogue scenes matter; a quiet reveal can beat a routine fight. `cinematic` first for story; `hype` for boss finishers. Give `emotion`/`originality` a small bonus; penalise generic “armored giant” fights harder.
- **Phantom Blade Zero:** combat clarity, finisher, spectacle, surprise. `hype`/`meme` first; require a visible payoff and a reaction for a finisher to rank highly; penalise generic repeated “armored giant” titles more.

Do not add a new game-detection model. Reuse `detect_game(project.name)` and the existing `GAME_BIAS` table from `planner.py`.

### 5.9 Explainability

Every selection decision should be reconstructible from stored fields:

- `short_score` components (quality, entertainment, compare, signal, payoff, hook, context, originality, penalties)
- `why_selected` / `why_skipped` text for logs and the plan report
- `payoff_s`, `hook_s`, `payoff_strength`, `context_needed`, `reaction_seen`
- selected arc key / boss name, and the moment it displaced

No hidden learned weights. No new model. A reviewer can point at a clip and say exactly why it was chosen.

---

## 6. Implementation phases

### Phase 0 — Baseline and evaluation harness (no production behavior change)

- Freeze the audit set: GoW Part 8, GoW Part 1, PBZ live, PBZ HellWalker.
- Export each selected clip’s timestamp, duration, payoff offset, hook offset, style, rank, and human rating.
- Record baseline metrics from §9.
- Add a local evaluation script under `engine/tools/` or `scripts/` (report only, not in the app).
- **Output:** `moment-eval-baseline.md` with per-clip evidence.

### Phase 1 — Boundary correctness (highest impact, lowest risk)

Files:
- `pipeline/judge.py` — `parse_judgement` bound repair; old JSON defaults.
- `pipeline/clips.py` — protect hook/payoff in `remove_dead_time`.
- `pipeline/styles.py` — `must_include` / `ensure_span`.
- `application/clips.py` — payoff key for meme/cinematic, must-include for hype; `CUT_VERSION=4`.
- `tests/` — payoff containment, sentence snap, old-clip fallback.

No prompt/model/scoring change in this phase. It can ship even under the original freeze.

**Exit criteria:** 0 of the calibration clips omit the judged payoff; no clip starts after its payoff; no clip ends more than 0.5 s before it.

### Phase 2 — Ranking, dedupe, no padding

Files:
- `pipeline/ranking.py` — `short_score`, arc dedupe, category/format caps, absolute floor, no forced TOP, finale bonus.
- `application/clips.py` — remove unconditional finale append; stop at floor.
- `tests/` — same-boss dedupe, same-title guard, no-padding, tier behavior.
- `application/queries.py` — pass game into ranking (optional, small).

No model calls. Re-ranking existing candidates is instant; good for before/after on the same judgements.

**Exit criteria:** on the audit set, no duplicate boss/arc in a run; max `top` unique moments; fewer than `top` when the pool is weak; no clip with entertainment < 6 unless it is a story/funny/rare exception.

### Phase 3 — Judge v7 (entertainment, context, payoff strength)

Files:
- `pipeline/judge.py` — `PROMPT_VERSION=7`, schema fields, `SYSTEM`, `rubric_quality`, keep gate.
- `domain/models.py` — additive `AIJudgement` fields.
- `pipeline/judge.py` — `judgement_to_dict/from_dict` defaults.
- `tests/` — parse old/new JSON, gate behavior, prompt schema snapshot.
- Optional: `pipeline/compare.py` — `COMPARE_VERSION=2` if we want a clean comparison baseline.

**Cost:** one rejudge of the calibration set. Same 12 images, same model. No frame increase. The local judge will take slightly longer because the prompt/output is longer; measure it.

**Exit criteria:** on the calibration set, human-rated entertainment improves; routine fights drop out; strong story beats survive; no more than 20% judge latency increase.

### Phase 4 — Workflow unique moments / best-fit style

Files:
- `application/workflow.py` — select once, assign style, group by style, `top` = unique moments.
- `application/clips.py` — expose a `shortlist()` / `select()` helper if needed, or use `generate(only=...)`.
- `tests/test_workflow_selection.py`, `test_workflow_service.py` — update expectations from `top × styles` to unique moments.
- `api/ui.py` / schemas — only if default values or response text need changing; otherwise no API change.

**Exit criteria:** a default run produces at most `top` unique moments; no style duplicates; Review Queue stays compatible; workflow reconciler unchanged.

### Phase 5 — Candidate/story window refinement (only if needed)

**Status — done (W5).** `PAD_BEFORE_S` 1.5 → 4.0 (`story_windows.py`), finale pre-roll
28 s (`candidates.py`), payoff-adjacent quiet-after-action windows that **displace** the
weakest peaks instead of adding to them (judge cost stays flat: `limit // 4` cap, never
a finale, calm ≥ 0.6, speech present, still ≤ 0.5, taken windows untouched), and
`beat_plans` now cuts story/lore moments in `shorts` mode behind the flag
(`planner.is_talky` / `moment_beat`, intersected with `clip.segments` in `generate()`).
`CUT_VERSION` was not bumped. Covered by `engine/tests/test_phase5_windows.py`.

Files:
- `pipeline/story_windows.py` — increase `PAD_BEFORE_S` from 1.5 to ~3–5 s, include the previous short line as setup when it belongs to the same exchange; keep 15–75 s scene bounds.
- `pipeline/candidates.py` — optional wider finale pre-roll (20 → 25–30 s) and payoff-adjacent quiet-after-action detection; keep total candidate count capped by `max_candidates` and `max_story`.
- `pipeline/planner.py` — optional: use `beat_plans` for story/lore moments in `shorts` mode, because it already cuts one continuous dialogue/combat beat (`planner.py:109-247`). This is the best existing tool for setup → payoff and should be preferred over inventing a new one.

Do **not** increase the number of judged candidates without explicit approval. If a new window type is added, remove an equivalent number of weaker peak windows to keep judge cost flat.

---

## 7. File-by-file change map

| File | Change | Phase |
|---|---|---|
| `engine/src/sphura/pipeline/judge.py` | v7 prompt/schema, entertainment fields, rubric weights, keep gate, bound repair, old-JSON defaults | 1, 3 |
| `engine/src/sphura/domain/models.py` | additive `AIJudgement` fields | 3 |
| `engine/src/sphura/pipeline/candidates.py` | optional setup/payoff and finale pre-roll; keep count flat | 5 |
| `engine/src/sphura/pipeline/story_windows.py` | earlier setup padding for dialogue scenes | 5 |
| `engine/src/sphura/pipeline/ranking.py` | `short_score`, arc dedupe, category caps, absolute floor, no forced TOP, finale bonus | 2 |
| `engine/src/sphura/pipeline/clips.py` | protect hook/payoff in dead-time removal | 1 |
| `engine/src/sphura/pipeline/styles.py` | `must_include` / `ensure_span`, sentence snap | 1 |
| `engine/src/sphura/application/clips.py` | payoff key, unique selection, remove finale padding, `CUT_VERSION=4` | 1, 2 |
| `engine/src/sphura/application/workflow.py` | unique moments, best-fit style, `top` not per style | 4 |
| `engine/src/sphura/application/queries.py` | pass game into ranking if game profiles are enabled | 2 |
| `engine/src/sphura/api/ui.py` | only if default semantics/text need exposing; no new routes | 4 |
| `engine/src/sphura/web/index.html` | no change required; Review Queue can display the same data | — |
| `engine/tests/` | new boundary/dedupe/no-padding/v7 tests | all |
| `moment-selection-plan.md` | this document | — |

No database migration. `judgement` is already JSON. `workflows` and `review_items` are untouched. No new `JobType`.

---

## 8. Performance and cost

| Area | Impact |
|---|---|
| Candidate detection | No change by default; Phase 5 is capped at the current candidate count. |
| Judge v7 | Same model, same 12 images, ~150–250 extra input tokens and ~50–100 output tokens per candidate; expect a small wall-time increase, measured against the 20% budget. No VRAM increase beyond a slightly longer context. |
| Compare | Unchanged by default; optional version bump means one calibration re-run. |
| Ranking/dedupe | CPU-only, milliseconds; no GPU. |
| Rendering | Only selected clips are re-cut. `CUT_VERSION=4` marks them stale on regeneration; it does not auto-render the library. |
| Disk | No new assets. |
| Paid APIs | None. |

The only “new compute” is the one-time calibration rejudge if Phase 3 is approved. Existing projects can keep their old judgements until explicitly re-analysed.

---

## 9. Testing and before/after evaluation

### 9.1 Automated tests

Add or extend tests for:

1. **Boundary containment**
   - `parse_judgement` expands a refined range that excludes `payoff_s`.
   - `trim_for_style` / `fit_length` never returns segments without the payoff.
   - `remove_dead_time` does not remove a quiet reaction inside the protected range.
   - Sentence snap works at both edges.

2. **Ranking**
   - Two moments with the same boss within 600 s keep only the higher score.
   - Two near-identical generic titles within 600 s are deduped.
   - Two different bosses with the same generic title are both allowed.
   - Category cap 2; format cap 2.
   - No forced TOP when nothing clears the absolute floor.
   - `top=N` returns fewer than N when the pool is weak (no padding).
   - Finale bonus does not override a duplicate or a below-floor moment.

3. **Judge v7**
   - Old JSON without new fields loads with defaults.
   - New JSON round-trips.
   - Keep gate rejects a routine finisher with entertainment 4 and no payoff.
   - Keep gate accepts a strong quiet story scene with emotion 8 and dialogue_matters.
   - Prompt/schema snapshot test.

4. **Workflow**
   - `_short_clips` returns unique moments, one style each.
   - `top=4` with two allowed styles yields at most 4 clips, not 8.
   - Existing review reconciliation and status transitions unchanged.

5. **Regression**
   - Full suite, Ruff, inline SPA script `node --check`.
   - No changes to `index.html` unless strictly necessary.

### 9.2 Real-data before/after

Use the four calibration VODs. For each selected clip record:

```
project, source_timestamp, old_rank, new_rank, style,
old_duration, new_duration,
payoff_s, payoff_inside (Y/N), setup_before_payoff_s, reaction_after_payoff_s,
hook_s, hook_inside (Y/N), context_needed, entertainment,
human_hook (1-5), human_context (1-5), human_payoff (1-5),
human_originality (1-5), human_overall (1-5),
one-line reason
```

Run three comparisons:

1. **Ranking-only** (same old judgements, new `ranking.py`): isolates selection/dedupe/no-padding. No model cost.
2. **Boundary-only** (same old judgements, new cut logic): isolates payoff containment. Re-render selected clips.
3. **Full v7** (rejudge calibration set): isolates prompt/scoring effect. Compare against both.

Human review: 12 old clips and 12 new clips, shuffled and unlabeled, rated by the user on the five axes. The agent prepares the clips and the evidence table; the user is the judge.

### 9.3 Acceptance criteria

- **Boundary:** 100% of selected clips contain the judged payoff; 0 clips start after payoff; 0 clips end more than 0.5 s before payoff; ≥ 90% end on a sentence boundary.
- **Diversity:** 0 duplicate boss/arc per run; ≤ 2 per category; ≤ 2 per format.
- **No padding:** a run with 2 qualifying moments produces 2 clips, not 4.
- **Workflow:** default run produces at most `top` unique clips; no per-style duplicates.
- **Quality:** human mean overall ≥ 4.0/5 and at least +0.5 over baseline; ≥ 70% of clips rated “would watch to the end”.
- **Judge cost:** latency increase ≤ 20%; token increase ≤ 25%; no VRAM increase beyond noise.
- **Compatibility:** existing tests pass; no DB migration; old review items still load; old clips still play.

---

## 10. Backward compatibility and rollout

- **No DB migration.** New judge fields live in the existing `judgement` JSON.
- **Old judgements load.** `judgement_from_dict` defaults:
  - `entertainment = quality` (so old moments are not unfairly penalised),
  - `hook_strength = 1`,
  - `context_needed = 0`,
  - `payoff_strength = 2 if payoff_seen else 0`,
  - `reaction_seen = False`,
  - `originality = 1`.
- **No automatic rejudge.** Existing projects keep their old scores until the user re-analyses them. The calibration set is rejudged explicitly for evaluation.
- **No automatic re-render.** `CUT_VERSION=4` marks selected clips stale when the user regenerates; it does not queue the whole library.
- **Workflow/review unchanged.** Same tables, same statuses, same reconciler, same Review Queue cards.
- **Feature flag — done.** The read-time selection rules are behind
  `SPHURA_SELECTION_V2` (`config.selection_v2()`, default **on**, read at call time so a
  change applies to the next run without a restart): shortlist dedupe/category/format caps
  and the floor, the story exception, one moment per run with best-fit styles, per-game
  defaults (5.8) and the story-beat cut (Phase 5). Turning it off restores the pre-plan
  read-time behaviour without a code revert. Not flag-gated, because they are not
  read-time selection: judge v7 fields (they live in the judgement JSON and only affect
  newly judged moments), the compare v2 prompt, and the explainability helpers.
- **No UI redesign.** The Review Queue continues to show title, thumbnail, status and playback. New explanation text, if any, goes into the existing reason/copy fields or logs.

---

## 11. Risks and mitigations

| Risk | Mitigation |
|---|---|
| v7 over-filters and returns too few clips | Calibrate on the four VODs; keep story/funny/rare exceptions; allow zero TOP but not zero STRONG if quality is high; measure “no clips” rate. |
| Small local model handles six new fields poorly | Start with three fields (`entertainment`, `context_needed`, `payoff_strength`); add the rest only if parse reliability is high. Keep JSON schema strict and defaults. |
| Prompt change invalidates cache / costs time | Do not auto-rejudge the library; rejudge only the calibration set; version the cache key. |
| Dedupe removes legitimately different fights | Hard dedupe only when names/title similarity/time overlap agree; use soft penalties otherwise; expose the displaced moment in logs and allow manual override in review. |
| Payoff repair extends clips beyond style length | Prefer shortening setup, not payoff; cap at style window; if setup cannot fit, lower the score rather than produce a long, slow clip. |
| Removing forced TOP leaves the UI empty | Show “no strong moment” state; workflow fails gracefully only when zero clips; Review Queue handles empty lists. |
| Game profiles overfit GoW/PBZ | Keep them as small defaults; no hard rule that blocks a good moment; validate on both games. |
| Boundary changes re-render existing clips | `CUT_VERSION` stale-only; user-triggered regeneration; no background mass render. |
| `top` semantics change surprises API users | Document that automated workflow `top` is unique moments; manual `/shorts` endpoint keeps per-style behavior. Update tests and response text. |

---

## 12. Decisions — all closed

Implementation decisions taken while executing this plan (7 and 8 were closed by the
instruction to finish the plan in full):

1. **Scope:** approve A (boundary + diversity only), B (full selection overhaul, recommended), or C (B + candidate windows). — **Closed: B plus Phase 5** (option C's window work was done as Phase 5, see its status note).
2. **Freeze:** confirm the earlier “do not change judge/scoring/ranking” freeze is lifted for this selection subsystem. If not, only A is possible. — **Closed: lifted** for this subsystem; the model, provider, frame count and analysis stages were left untouched.
3. **Top semantics:** should automated workflow `top` mean unique Shorts (recommended), or per-style as today? — **Closed: unique Shorts** (Phase 4).
4. **Dedupe strength:** hard cap one per boss/arc (recommended) or soft penalty only? — **Closed: hard cap**, with the category/format caps of §5.6.
5. **Judge fields:** six fields (recommended for signal) or three fields (safer for a small local model)? — **Closed: six** (judge v7, Phase 3).
6. **Rejudge policy:** calibration set only (recommended) or rejudge the whole existing library? — **Closed: no automatic rejudge**; the library keeps its old scores until the user re-analyses.
7. **Planner integration:** use `beat_plans` for story/lore moments in `shorts` mode now, or defer until after v7 metrics? — **Closed: now** (Phase 5 / W5c, behind `SPHURA_SELECTION_V2`, tested in `test_phase5_windows.py`).
8. **Feature flag:** add `SPHURA_SELECTION_V2` for rollback, or ship directly after tests? — **Closed: flag added**, default on (§10).

---

## Appendix A — Baseline numbers

### Default workflow, current code

| Project | Candidates | Judged | Accepted | Selected moments | Rendered clips | Near-duplicate pairs |
|---|---:|---:|---:|---:|---:|---:|
| GoW Part 8 | 46 | 44 | 29 | 5 | 10 | 1 |
| PBZ live | 39 | 38 | 33 | 6 | 12 | 1 |
| PBZ HellWalker | 25 | 23 | 17 | 4 | 8 | 1 |
| GoW Part 1 | 26 | 26 | 14 | 4 | 8 | 1 |
| **Total** | **136** | **131** | **93** | **19** | **38** | **4** |

### Payoff containment in rendered clips

| Project | With payoff | Contains | Missing |
|---|---:|---:|---:|
| GoW Part 8 | 10 | 8 | 2 |
| PBZ HellWalker | 14 | 11 | 3 |
| Other analysed projects | 20 | 20 | 0 |
| **Total** | **44** | **39** | **5** |

### Example failures

- **GoW Part 8, “Kratos’s Resolve: ‘Atreus… I am coming!’”** — clip segments 6665–6673, judged payoff 6688. The clip ends 14.4 s before the payoff.
- **PBZ HellWalker, “Unblockable Longblade Chain”** — clip starts 2507, judged payoff 2497. The payoff happened before the clip began.
- **PBZ HellWalker, “Fighting Peng Meng THE AXEMASTER”** — clip starts 1289, judged payoff 1277. Same issue.
- **PBZ HellWalker, “Brutal Finisher Against a Giant Enemy”** — clip ends 716, judged payoff 718. Ends 1.9 s before the outcome.

### Quality distribution

- PBZ live: 28/38 at quality ≥ 7, 33/38 kept.
- GoW Part 8: 22/44 tagged `routine`, yet 29/44 kept.
- GoW Part 1: 14/26 kept, but 0/26 have a visible payoff.

---

## Appendix B — What “better” should look like

These are illustrative targets, not final picks; they must be validated on the real clips.

- **GoW Part 8:** prefer the Freya/Frigg story beat, the rare “Unexpected Strike”, and a clear boss finisher; do not select two near-identical story/fight slices 90 s apart; do not include a 54 s window cut to 19 s that loses the payoff.
- **PBZ live:** prefer one Lei Dang arc, one distinct boss finisher with a visible outcome, one high-spectacle finisher, and one quiet lore beat; do not select two Lei Dang moments or four generic “Armored Giant” fights.
- **PBZ HellWalker:** prefer the cutscene warning, the distinct axe-master finisher, the glitch/unexpected moment, and a story beat; dedupe 2359/2454.
- **GoW Part 1:** one Thor finisher, not two; one bear finisher, not two; keep the quiet cinematic shift only if it is understandable cold; with zero visible payoffs, return fewer clips rather than four unresolved fights.

The measure of success is not “more clips” or “higher scores”. It is: **every clip has a reason to exist, a cold viewer understands it, and the payoff is on screen.**
