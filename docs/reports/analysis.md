# SPHURA — Architecture & Pipeline Analysis

**Scope:** read-only review of the repository at `D:\clipforge`  
**Focus:** engine architecture, AI/Ollama integration, Gemma 4 12B judging, the full VOD analysis pipeline, Moment storage, the handoff into Make Shorts, and rendering/background processing.  
**Status:** descriptive analysis. No application code was changed.

---

## 1. Executive summary

SPHURA is a **local-first Python application** that turns long gameplay recordings into vertical shorts:

1. A video is ingested in place (never copied or moved).
2. An analysis job extracts audio, transcribes speech, computes audio/visual signals, finds candidate Moments, judges them with a local vision LLM, compares them pairwise, and stores them in SQLite.
3. The browser UI ranks Moments cheaply on every request, lets the user pick styles, and generates edit plans (EDLs).
4. Render jobs run FFmpeg to produce MP4s, with optional copy text (title, description, hashtags) and an export folder.

The real application is `engine/src/sphura/` plus a single-file browser UI. The repository’s `apps/`, `packages/`, and `deploy/` directories are placeholders; the Flutter desktop app described in `docs/ARCHITECTURE.md` is not present.

The architecture is a credible hexagonal design with strong idempotence and caching, but it is **single-node by construction**: SQLite queue, in-process worker threads, one engine process, and a serial local Ollama instance for all vision/LLM work.

---

## 2. Repository reality vs. documentation

| Area | Documented / implied | Actually present |
|---|---|---|
| Desktop app | Flutter desktop client in `apps/desktop` | `apps/desktop/README.md` is a placeholder; no client source |
| Web app | Separate web client | `apps/web/README.md` is a placeholder |
| API contract | Shared contract package | Only `packages/api_contract/openapi.json` + placeholder README |
| Deployment | Deployable services | `deploy/README.md` only |
| UI | Desktop application | FastAPI-served single-file UI: `engine/src/sphura/web/index.html` |
| Engine | Processing engine | Real, complete Python package under `engine/src/sphura` |
| AI models | Local AI | Ollama for vision/LLM; faster-whisper for speech; `ai/` holds vendored runtime/model data (ACE-Step, Qwen3-TTS) |

The README itself admits there is no packaged installer yet. Operationally, `SPHURA.bat` starts Ollama if it is not running, then launches `python -m sphura ui`.

---

## 3. Layering and composition

```
engine/src/sphura/
├── domain/          models, transcript, clip codec, events, errors
├── ports/           protocols: ai, media, repositories, queue, storage
├── pipeline/        pure algorithms: signals, candidates, judge, compare,
│                    ranking, planner, effects, reframe, stories, copywriter
├── application/     use cases: ingest, analyze, clips, queries, automake,
│                    trending, research, lore
├── infrastructure/  adapters: ai, media/ffmpeg, persistence/sqlite,
│                    queue, storage, events, research, youtube
├── api/             FastAPI app + UI endpoints
├── web/             index.html
├── container.py     composition root
├── config.py        settings/env defaults
└── cli.py           `sphura` entry point
```

**Layer rules observed:**

- `domain` has no infrastructure imports.
- `pipeline` is mostly pure NumPy/string logic; it imports domain models and ports, not concrete adapters.
- `application` orchestrates pipeline functions and ports.
- `infrastructure` implements ports and is wired only in `container.py` / `cli.py` / `api`.

`container.py` builds the SQLite repositories, local storage, FFmpeg toolchain/decoder/renderer, Whisper provider, selected LLM provider, all services, and registers job handlers before starting the queue.

---

## 4. Runtime topology

- **Process:** one Python process (`python -m sphura ui`).
- **HTTP:** FastAPI/uvicorn serving the UI and REST endpoints, plus a WebSocket for job progress.
- **Access control:** local-only host validation to prevent DNS rebinding; an auth dependency protects `/v1` routes.
- **Queue:** `LocalJobQueue`, SQLite-backed, in-process daemon threads.
- **Workers:** `SPHURA_WORKERS` (default 2) plus one dedicated preview worker for editor drafts.
- **Database:** SQLite, owned by the engine process. On startup, any `RUNNING` job is assumed to be from a dead process and is requeued.
- **AI:** Ollama at `http://localhost:11434` by default, separate process; optional Anthropic cloud API.

This is a local workstation design, not a horizontally scalable service.

---

## 5. Data model and persistence

Key domain objects (`domain/models.py`):

- `Project`, `MediaAsset`, `MediaInfo`, `AudioStream`, `VideoStream`
- `HighlightCandidate` (a Moment): time range, peak, summary, tags, signals
- `AIJudgement`: structured judge output
- `Clip`: EDL with segments, effects, overlays, audio mix, crop path, publish metadata
- `Job`, `JobType`, `JobStatus`

SQLite migrations (`infrastructure/persistence/sqlite/migrations/`):

- `0001` projects/assets
- `0002_candidates.sql` — candidate Moments, including serialized judgement
- `0003` clips
- `0004` adds `compare_score`
- `0005`/`0006` later additions (feedback, etc.)

Artifacts on disk are managed by `LocalStorage` under per-project folders:

`proxy`, `analysis`, `renders`, `drafts`, `tmp`, `thumbs`, `music`, `voice`.

Originals are read-only via `LocalSourceReader`; the pipeline never rewrites the source recording.

### 5.1 Moment identity and lifecycle

- Candidates are replaced per asset with `SqliteCandidateRepository.replace_for_asset(...)`, generally in one transaction.
- `QueryService.candidates()` canonicalizes character names across the video and flags unfinished fights.
- `QueryService.highlights()` loads candidates and re-ranks them on demand with `pipeline/ranking.py`.
- `QueryService.clips()` only shows clips whose `candidate_id` still exists in the current candidate set (plus lore clips). A re-analysis that replaces candidates therefore hides older clips from the normal list even if their EDL rows still exist.

---

## 6. Ingest

**Files:** `application/ingest.py`, `infrastructure/media/ffmpeg/probe.py`, `infrastructure/media/ffmpeg/toolchain.py`, `infrastructure/storage/local.py`.

- The source path is validated and read in place.
- Identity uses a fast fingerprint (size + head/tail samples), later upgraded by a checksum job.
- `ffprobe` extracts stream layout, duration, rotation, HDR/VFR flags, audio tracks, display dimensions.
- Container sniffing rejects unsupported files early.
- Duplicate fingerprints are detected before re-ingestion.
- Project and asset rows are created; the asset’s `media_info` is persisted for later planning/rendering.

---

## 7. Analysis pipeline

**Orchestrator:** `application/analyze.py` (`AnalysisService`, `AnalyzeHandler`).  
**Caching:** `pipeline/manifest.py` (`StageManifest`, `stage_key`).  
**Job type:** `JobType.ANALYZE`.

Each stage has a key derived from its inputs (file, options, stage version). If the key matches and the output files still exist, the stage is skipped on re-run. This makes re-analysis inexpensive after a crash or a settings change that only affects later stages.

### 7.1 Extract audio

**Files:** `pipeline/stages.py` (`ExtractAudioStage`), `infrastructure/media/ffmpeg/audio.py`.

- Decodes every requested audio stream to 16-bit mono WAV at 16 kHz in a single read of the source.
- Writes to `.part` files and renames on success.
- Reports progress via the job context.

### 7.2 Transcribe

**Files:** `pipeline/stages.py` (`TranscribeStage`), `infrastructure/ai/whisper.py`.

- faster-whisper / CTranslate2; CUDA when available.
- Long audio is split into ~600 s chunks with checkpoints.
- VAD plus hallucination filtering:
  - drops segments with high `no_speech_prob`,
  - drops low-logprob segments,
  - detects language in 30 s windows.
- Hinglish handling:
  - estimates Hindi/Urdu share,
  - uses a Hinglish prompt when appropriate,
  - romanizes Devanagari for searchable/display text.
- Produces `Transcript` segments and word timings, consumed by story detection, captions, dialogue-aware planning, and the judge prompt.

### 7.3 Signals

**Files:** `pipeline/signals.py`, `pipeline/timeline.py`, `infrastructure/media/ffmpeg/frames.py`.

- **Audio features:** loudness, spectral flux, high-frequency ratio, speech activity.
- **Speech features:** speaking rate, pauses, emphasis.
- **Visual features:** decodes a small proxy (roughly 4 fps, 256×144) through `FFmpegFrameDecoder`; computes frame-to-frame change/motion and scene cuts.
- Fuses features into an `interest` curve on a fixed `hop_s` grid.
- Persists a `SignalTimeline` to `analysis/signals.npz`.

The proxy decode is the key scalability trick: scene/motion analysis never decodes full-resolution frames.

### 7.4 Candidate detection

**Files:** `pipeline/candidates.py`, `pipeline/story_windows.py`.

- Peak-picks the interest curve.
- Snaps boundaries to scene cuts and silence.
- Enforces minimum/maximum duration and non-overlap.
- Adds finale windows: endings of fights are often the payoff even when the preceding minutes are noisy.
- Adds **story scene** windows from the transcript (`story_windows.py`):
  - runs of dialogue with short gaps,
  - scoring for title/topic words, recurring names, revelation words,
  - camera cuts during speech (cutscenes cut; gameplay chatter usually does not),
  - lateness in the video,
  - penalties for directions/loot chatter.
- Emits `HighlightCandidate` windows with peak time, summary, tags and signal metadata.

This hybrid is important: pure loudness/motion misses quiet cutscenes, which are often the best narrative Shorts.

### 7.5 AI judging (Gemma 4 12B)

**Files:** `pipeline/judge.py`, `infrastructure/ai/ollama.py`, `infrastructure/ai/anthropic.py`, `ports/ai.py`.

**How frames are sampled**

- **8 frames per candidate**, at 512 px.
- Plus two close-ups at 1280 px:
  - subtitle crop `(0.05, 0.64, 0.95, 0.97)`,
  - HUD crop `(0.15, 0.0, 0.85, 0.13)`.
- Frames and a transcript excerpt are sent with candidate metadata.

**Prompt and output**

- `PROMPT_VERSION = 6`.
- The model is asked for a structured `AIJudgement` under a JSON schema: hook, payoff, clarity, title/copy material, tags, claims, and related fields.
- `guard_claims` filters claims unsupported by the supplied evidence.
- Invalid/empty answers are errors, not silently accepted.

**Caching**

- Verdicts are cached in `judgements.jsonl`.
- Cache identity includes the provider, media fingerprint and candidate window bounds.
- Re-running analysis reuses verdicts when the frames/inputs are unchanged.

**Concurrency**

- Bounded by `llm.max_concurrency`.
- Ollama is **1**; Anthropic is 4.
- Judging is therefore serial on a local machine and is the dominant wall-clock cost for long VODs.

**Provider selection** (`container.py: build_llm`)

1. If `ANTHROPIC_API_KEY` is set and provider is `auto`/`anthropic` → `AnthropicProvider`.
2. Else if provider is `auto`/`ollama` and `OllamaProvider.available()` → Ollama.
3. Else `None` → signals-only ranking; LLM-dependent copy/music/narration steps degrade or are skipped.

**Ollama specifics** (`infrastructure/ai/ollama.py`)

- Endpoint: `/api/chat`.
- Default model: **`gemma4:12b`** (`SPHURA_OLLAMA_MODEL`).
- Host: `http://localhost:11434`.
- Request options: `temperature = 0.0`, `num_predict = max_tokens + 1024`, `num_ctx = 16384`, `think: false`.
- JSON schema is passed for structured output.
- On HTTP 400 mentioning `think`, retries once without the field.
- Empty content raises an error including `done_reason` and thinking-token length.
- Availability is checked against `/api/tags` for the exact model name (or `:latest`); an exact-tag mismatch can silently disable AI.

**Important distinction:** Gemma is not doing speech recognition or CV feature extraction. Whisper handles speech; NumPy/FFmpeg handle signals. Gemma performs **vision-language judgement and writing** over sampled frames and text.

Other verified LLM consumers:

- `pipeline/compare.py` — pairwise judging.
- `pipeline/copywriter.py` — titles/descriptions/hashtags, with generic-hype rejection and retry.
- `pipeline/music_picker.py` — track selection from a measured candidate list.
- `pipeline/narration.py` — voice-over scripts.
- `application/lore_script.py` — lore Shorts scripts.

### 7.6 Pairwise comparison

**File:** `pipeline/compare.py`.

- Groups candidates into small Swiss-style groups (4).
- Asks the LLM to compare them side by side.
- Converts outcomes into a **Bradley–Terry** score stored as `compare_score`.
- Caches comparisons in `comparisons.jsonl`.

This complements the absolute judge scores with relative preference, which is generally more stable when several Moments look similar.

### 7.7 Ranking

**Files:** `pipeline/ranking.py`, `pipeline/preferences.py`.

`rank(...)` is a pure re-rank over stored candidates:

- mode bonuses (e.g. hype vs. story),
- tier assignment: `TOP`, `STRONG`, `MAYBE`,
- tag-frequency discounting so repetitive moments fall,
- taste model learned from user feedback,
- diversity penalties to avoid near-duplicate picks.

Because ranking is cheap and stateless, changing mode or giving feedback does not require re-running the AI pipeline.

---

## 8. Moment storage and the handoff to Make Shorts

### 8.1 Storage

A Moment is a row in `candidates`:

- project/asset IDs, start/end/peak times,
- title/summary/tags,
- serialized `AIJudgement`,
- `compare_score`,
- signal-derived metadata.

### 8.2 Read path

`QueryService.highlights(project_id, mode, limit)`:

1. Loads stored candidates.
2. Canonicalizes names and flags unfinished fights.
3. Calls `rank(...)`.
4. Returns `RankedHighlight` objects with scores, tiers, reasons.

### 8.3 Make Shorts

**Endpoint:** `POST /v1/projects/{project_id}/shorts` in `api/ui.py`.

1. Validate requested styles against `pipeline/styles.py`.
2. Reject concurrent batches for the same project.
3. Start a **daemon thread** for planning/copy generation (not a queued job).
4. Track progress in an in-memory `batches[project_id]` dictionary (step, error, job count, output folder).
5. For each style, call `ClipService.generate(...)`.
6. Enqueue `JobType.RENDER` per clip via `ClipService.render(...)`.

`ClipService.generate(...)` (`application/clips.py`):

- reads ranked highlights,
- keeps `TOP`/`STRONG` (plus `MAYBE` when requested, and always fight finales),
- creates or reuses one clip per `(candidate, style, format)`,
- calls `build_clip` (`pipeline/clips.py`) to remove dead time and construct the EDL,
- applies style effects, reframing, captions, music, optional narration,
- writes copy with the LLM,
- saves the EDL JSON in the `clips` table.

The planner (`pipeline/planner.py`) proposes genuinely different cuts (cinematic story, high-impact, original audio) and explains why each was made. Planner variants are a separate axis from edit styles.

### 8.4 Other generation paths

- **Auto-make** (`application/automake.py`): off by default; after analysis, makes the top planned Shorts not already made (1–6, default 3), first variant only, into the `stories` folder. Never publishes.
- **Trending** (`application/trending.py`): proposes formats/moments from research, then generates approved ones.
- **Plans** (`api/ui.py`): lists story/format plans and makes selected variants.

All of them converge on `ClipService` and the same render queue.

---

## 9. Rendering and background processing

### 9.1 Queue

**File:** `infrastructure/queue/local_queue.py`.

- SQLite-backed; survives restarts.
- `enqueue` persists the job, publishes an event, wakes workers.
- `start` requeues stale `RUNNING` jobs (single-owner assumption) and launches:
  - `SPHURA_WORKERS` general workers (default 2),
  - one preview worker.
- `claim_next` atomically claims work.
- Progress persistence is throttled to ~0.5 s; events are emitted every report.
- Cancellation is polled about every second and raises `JobCancelledError`.
- Exceptions are converted into `FAILED` jobs with a concise domain message; unexpected exceptions log a traceback.

### 9.2 Render handler

**File:** `application/clips.py` (`RenderHandler`, around line 1236).

- Serializes renders per clip with an in-process lock, so a queued re-render picks up the latest edit.
- Resolves asset + media info.
- Chooses the audio mix track (`choose_mix_track`).
- Builds the output name: `NN_title[_style|_variant].mp4`.
- Reframes if needed:
  - if the crop path is missing or `reframe.VERSION` changed,
  - runs `plan_reframe` with the optional people detector,
  - saves keyframes and layout back onto the latest stored EDL version.
- **Draft mode** (`payload["draft"]`):
  - renders to `drafts/<clip>.mp4`,
  - removes text overlays and caption effects because the editor draws them live,
  - supports “solo” listening by muting other tracks,
  - writes a `.json` sidecar with `draft_key` so the UI can detect stale previews,
  - deletes older draft files for the clip.
- **Final mode**:
  - renders to `renders/`,
  - stores the output path with `set_output`,
  - writes a `.key` sidecar containing `final_key(clip)`,
  - `final_key` includes render-relevant EDL state but excludes copy, IDs, rank and candidate ID,
  - `final_fresh(...)` lets Publish tell whether an export matches the current edit.
- **Export**:
  - if `export_dir` is set, copies the MP4 there,
  - writes a `.txt` sidecar with title, description, hashtags and music credit.

### 9.3 FFmpeg renderer

**Files:** `infrastructure/media/ffmpeg/render.py`, `compile.py`, `ass.py`, `process.py`.

- Each EDL segment is a separate input with fast input seek, so only selected ranges are decoded.
- One filter graph handles:
  - scale/crop/reframe,
  - punch-ins, pushes, shake,
  - flash, RGB split, glitch, pixelize, ghost, vignette, letterbox,
  - speed ramps (slow motion also drops pitch and muffles audio),
  - caption bar and ASS subtitles/overlays.
- Audio:
  - game audio, SFX, music and narration mixed with gains,
  - music envelope (fade in/out, dip before the hit, duck under dialogue),
  - sidechain compression: music under game, everything under narration,
  - final `loudnorm` to social-platform loudness.
- Draft renders deliberately omit burned-in text; final renders include it.

---

## 10. AI integration details

### 10.1 Provider abstraction

`ports/ai.py` defines `LLMProvider`, `TranscriptionProvider`, `ImageInput`, `LLMRequest`, `LLMResponse`, `ProviderInfo`. `ProviderInfo.runs_locally` exists so the UI can disclose when data leaves the machine.

### 10.2 Local path (default)

- Ollama + `gemma4:12b`.
- All judging, comparison and writing can run locally.
- Speech is faster-whisper.
- `think: false` avoids reasoning-token overhead on models that support thinking.
- `num_ctx 16384` bounds prompt size; frames are downscaled before sending.

### 10.3 Cloud path (optional)

- Anthropic Messages API when a key is configured.
- Sends frames and transcript excerpts off-machine.
- `max_concurrency = 4` versus Ollama’s 1.
- Same request/response contract, so pipeline code is provider-neutral.

### 10.4 Failure and degradation

- If no provider is available, judging/comparison are skipped.
- Ranking falls back to signals-only.
- Copywriter and other LLM-dependent features must handle `None`; some paths simply leave text out rather than ship generic hype.
- Ollama errors surface as job failures with useful diagnostics rather than silent bad output.

---

## 11. API and UI surface

**Files:** `api/app.py`, `api/ui.py`, `web/index.html`, `cli.py`.

Observed endpoints include:

- `GET /health`
- `POST /v1/ingest`
- `GET /v1/projects`, `GET /v1/projects/{id}`, assets, jobs, transcript, signals
- `POST /v1/projects/{id}/analyze`
- `GET /v1/projects/{id}/highlights`, `/stories`
- `POST/GET /v1/projects/{id}/clips`
- render endpoints
- Moment thumbnail and rating endpoints
- plans, trending, reels endpoints
- `GET /v1/jobs/{id}`, cancel job
- WebSocket job progress

The UI is server-rendered HTML + JavaScript in one file, polling/streaming job state.

---

## 12. Strengths

1. **Clear hexagonal boundaries.** Domain/pipeline code is insulated from FFmpeg, SQLite, Ollama and the API.
2. **Local-first privacy.** Default path keeps video, audio, frames and transcripts on the machine.
3. **Strong idempotence.** Stage manifests, `.part` renames, judgement/comparison caches, fingerprints, draft/final keys and per-clip render locks.
4. **Graceful degradation.** Missing LLM yields signals-only ranking instead of a broken pipeline.
5. **Cheap iteration.** Ranking, modes, styles and plans are recomputed from stored data; only judging is expensive.
6. **Long-video awareness.** Proxy decoding, chunked transcription with checkpoints, per-segment seeking and never decoding the entire source for a render.
7. **Good separation of judging and writing.** Structured judgements are cached and reused by copy, music and narration.
8. **Draft/final distinction.** Editor previews are fast and don’t burn in text; exports are tracked for freshness.

---

## 13. Risks and rough edges

### Architecture / operations

- **Single-process, single-node.** SQLite queue + in-process threads + in-memory batch state. A second engine process would violate the “only owner” assumption behind stale-job requeue.
- **Worker contention.** Two general workers are shared by analysis and rendering. A multi-hour analysis occupies one for a long time; previews have a dedicated worker but analysis throughput does not scale.
- **Ollama serialization.** `max_concurrency = 1` makes judging O(candidates) sequential. Compare adds more calls. This is the main AI throughput ceiling.
- **GPU contention.** Whisper CUDA, FFmpeg hardware decode/encode and Ollama can compete for the same GPU.
- **SQLite write pressure.** Progress writes are throttled, but API polling, job updates and clip autosaves share one database. WAL/busy-timeout behavior was not fully verified in this pass.

### AI quality / behavior

- **Fixed 8-frame sampling** can miss short visual beats or text that appears between samples.
- **Strict model matching.** A local model under a different tag/quantization can make `available()` return false, silently disabling AI.
- **LLM-dependent copy** has no strong deterministic fallback; when the model is absent or repeatedly generic, text is omitted.
- **Prompt/version drift.** `PROMPT_VERSION` and cache keys must be bumped correctly or old verdicts will be reused after prompt changes.

### Data / UX

- **Re-analysis and clips.** `QueryService.clips()` filters by current candidate IDs, so replacing candidates can hide old clips even though their rows/renders still exist.
- **In-memory batch status.** Restarting the engine loses “preparing Shorts” progress even though render jobs persist.
- **Docs drift.** The documented multi-app/Flutter architecture does not match the shipped browser UI; this can mislead contributors and users.
- **Artifact lifecycle.** Renders, drafts, thumbnails and caches accumulate; no global retention policy was evident in this review.

---

## 14. File map by stage

| Stage | Primary files |
|---|---|
| Composition / config | `container.py`, `config.py`, `cli.py` |
| Ingest | `application/ingest.py`, `infrastructure/media/ffmpeg/probe.py`, `infrastructure/storage/local.py` |
| Audio extraction | `pipeline/stages.py`, `infrastructure/media/ffmpeg/audio.py` |
| Transcription | `infrastructure/ai/whisper.py`, `pipeline/stages.py` |
| Signals | `pipeline/signals.py`, `pipeline/timeline.py`, `infrastructure/media/ffmpeg/frames.py` |
| Candidates / stories | `pipeline/candidates.py`, `pipeline/story_windows.py` |
| AI judging | `pipeline/judge.py`, `infrastructure/ai/ollama.py`, `infrastructure/ai/anthropic.py` |
| Comparison | `pipeline/compare.py` |
| Ranking / taste | `pipeline/ranking.py`, `pipeline/preferences.py`, `application/queries.py` |
| Moment storage | `infrastructure/persistence/sqlite/repositories.py`, `migrations/0002_candidates.sql`, `migrations/0004_*.sql` |
| Make Shorts | `api/ui.py`, `application/clips.py`, `pipeline/planner.py`, `pipeline/clips.py`, `pipeline/styles.py` |
| Copy / music / narration | `pipeline/copywriter.py`, `pipeline/music_picker.py`, `pipeline/narration.py` |
| Reframe / effects | `pipeline/reframe.py`, `pipeline/effects.py`, `infrastructure/media/ffmpeg/render.py` |
| Rendering | `application/clips.py` (`RenderHandler`), `infrastructure/media/ffmpeg/render.py`, `compile.py`, `ass.py` |
| Queue / jobs | `infrastructure/queue/local_queue.py`, `ports/queue.py`, `container.py` |
| Auto-make | `application/automake.py` |
| API / UI | `api/app.py`, `api/ui.py`, `web/index.html`, `cli.py` |
| AI selection | `config.py`, `container.py` (`build_llm`), `infrastructure/ai/ollama.py` |

---

## 15. Unverified / follow-up questions

These would require a deeper pass to answer confidently:

1. Exact SQLite pragmas (WAL, busy timeout, synchronous) and behavior under concurrent render + UI load.
2. Whether every LLM consumer handles `llm is None` cleanly, or some paths assert/raise.
3. Exact stage progress weights and cancellation granularity inside long FFmpeg/Whisper calls.
4. Whether the `ai/` ACE-Step / Qwen3-TTS runtimes are actively invoked by the current voice/music code, and through what process boundary.
5. Artifact retention and cleanup policy for drafts, renders and caches.
6. Cross-platform assumptions in path handling, FFmpeg hardware fallbacks and Ollama startup.

---

## 16. Bottom line

SPHURA’s core is a well-structured, local-first media pipeline with sensible caching and a clean port/adapter design. The most important architectural facts are:

- **The engine, not the documented desktop apps, is the product.**
- **Gemma 4 12B is a frame-sampling vision judge and writer, not a video or speech model.**
- **Moments are durable SQLite rows; ranking is deliberately cheap and recomputed.**
- **Make Shorts turns Moments into EDLs; rendering is an asynchronous, per-clip job.**
- **The system is optimized for one workstation, with Ollama serialization and two worker threads as the main throughput limits.**
