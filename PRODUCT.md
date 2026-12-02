# Product

<!-- impeccable:product-schema 1 -->

## Platform

web

## Users

- Primary user today: the owner, a solo gaming creator who records long playthroughs (for example a God of War Ragnarök walkthrough) and posts Shorts and lore videos on YouTube.
- Plan: built for the owner first, to be released to other gaming creators later. Design for a creator who did not build the tool.
- They know CapCut-style editors and YouTube Shorts conventions. They want speed and control, not hand-holding.
- They start long jobs (analysis, rendering, voicing) and come back later, so state, progress and time remaining must read at a glance.
- Some speech and captions are Hindi or Hinglish (Roman script).

## Product Purpose

SPHURA turns long gameplay recordings and streams into ready-to-post YouTube Shorts. It finds the moments, ranks them, and cuts each into a vertical Short with effects, captions, music, an optional AI narrator, a title, a description and hashtags. Lore Studio makes lore and story Shorts and longer videos from the creator's own footage. Success means a creator posts good Shorts from hours of footage with little manual editing, while still controlling every line and cut.

## Positioning

What CapCut, Opus Clip and similar tools cannot truthfully claim together:

- Runs locally and privately: the video never leaves the PC unless the user picks a cloud AI judge.
- Gaming-specific: it knows fights, finishers, clutch moments, characters and game lore, not generic talking-head clipping.
- Ranked by real YouTube data: moments are ranked against how Shorts about that game actually perform (observed views, not guesses).
- Sourced lore narration: the AI narrator and lore videos state only facts that have sources.

## Operating Context

- Windows desktop app served as a local web UI at `http://127.0.0.1:47821/`; a LAN mode also exists. Not a hosted SaaS.
- Runs heavy local AI on the user's GPU: Whisper, a local LLM through Ollama, Qwen3-TTS or Kokoro voices, ACE-Step music.
- Inputs: multi-hour recordings (often from OBS) or YouTube videos the user owns. Outputs: MP4 Shorts plus a `.txt` with title, description and hashtags, saved next to the recording.
- Main workflows: Library and Downloads, Moments and Shorts, the timeline editor, Lore Studio, Shorts research, Voice Intelligence, AI Highlight Reel, Storage, Settings.

## Capabilities and Constraints

- Every AI line, caption, title and description is editable before anything is recorded or posted. Nothing is rejected automatically.
- Research numbers are observed only. Never show or imply that a quality score predicts virality.
- Narration states only sourced facts; lore lines show their citations.
- Verified pronunciations are never overwritten automatically.
- No cloning of real actors' voices.
- Storage cleanup never deletes source footage, models, the database or settings without explicit confirmation. It prefers the Recycle Bin and makes no permanent deletes.
- Editor conventions follow CapCut and NLE norms: J/K/L, Ctrl+scroll zoom, right-click menus, snapping, named undo.
- Undecided: whether a public landing page will exist for the release, and how SPHURA will be distributed or priced.

## Brand Commitments

- Name: SPHURA (formerly SPHURI and ClipForge).
- Interface voice: plain, short and direct. Say what happened and what to do next, for example "No music added: no highlights yet; run analyze first". No hype words in UI copy and no emoji in controls.

## Evidence on Hand

- Real app screenshots in `docs/screenshots/` (Shorts, editor, editor suggestions, Lore Studio, research, voice and other screens).
- Real exported Shorts from the owner's God of War Ragnarök recordings on the owner's PC.
- No users, testimonials, reviews, download counts, benchmarks or pricing exist. Do not fabricate any of them. README screenshots must show only real app output.

## Product Principles

1. The creator stays in control: AI proposes, the creator decides, and every change can be undone.
2. Truth over hype: show only observed data and sourced facts, and say plainly what is unknown.
3. Local first: privacy and the user's own hardware are part of the product, not a setting.
4. Built for long jobs: progress, time left and results stay visible and easy to find again.
5. Gaming-native: speak the language of fights, characters and lore, not generic video editing.

## Accessibility & Inclusion

Target delegated to the agent: WCAG 2.2 AA contrast for text and controls in all four themes, with every core action reachable by keyboard (the editor already has shortcuts and Shift+F10 menus). Captions support Hindi and Hinglish speech.
