---
name: SPHURA
description: Cutting bench for gaming Shorts. Warm charcoal workspace, one grease-pencil yellow.
colors:
  bench-bg: "#1b1916"
  bench-panel: "#22201c"
  bench-panel-2: "#2a2723"
  bench-raised: "#322f2a"
  bench-sunk: "#100f0d"
  bench-track: "#252219"
  hairline: "#343029"
  hairline-strong: "#45403a"
  ink: "#ece7df"
  ink-muted: "#b1a99e"
  ink-faint: "#a39b90"
  grease-yellow: "#f2c230"
  grease-yellow-hover: "#ffd24d"
  on-yellow: "#1c1604"
  warn-amber: "#e0913a"
  good-green: "#6cbf7a"
  bad-red: "#ef6a5f"
  info-blue: "#79a7de"
  clip-video: "#2f3b4d"
  clip-game-audio: "#26382e"
  clip-music: "#352c42"
  clip-text: "#43293a"
  clip-caption: "#1f3a40"
  clip-voice: "#40301f"
typography:
  title:
    fontFamily: "Segoe UI Variable Text, Segoe UI, system-ui, sans-serif"
    fontSize: "19px"
    fontWeight: 600
    lineHeight: 1.3
  heading:
    fontFamily: "Segoe UI Variable Text, Segoe UI, system-ui, sans-serif"
    fontSize: "15px"
    fontWeight: 600
    lineHeight: 1.4
  body:
    fontFamily: "Segoe UI Variable Text, Segoe UI, system-ui, sans-serif"
    fontSize: "13px"
    fontWeight: 400
    lineHeight: 1.5
  label:
    fontFamily: "Segoe UI Variable Text, Segoe UI, system-ui, sans-serif"
    fontSize: "12px"
    fontWeight: 500
    lineHeight: 1.4
  timecode:
    fontFamily: "Cascadia Mono, Consolas, ui-monospace, monospace"
    fontSize: "13px"
    fontWeight: 500
    lineHeight: 1.2
  small:
    fontFamily: "Segoe UI Variable Text, Segoe UI, system-ui, sans-serif"
    fontSize: "11px"
    fontWeight: 400
    lineHeight: 1.4
rounded:
  clip: "3px"
  sm: "4px"
  md: "6px"
spacing:
  s1: "4px"
  s2: "8px"
  s3: "12px"
  s4: "16px"
  s5: "24px"
  s6: "32px"
components:
  button-primary:
    backgroundColor: "{colors.grease-yellow}"
    textColor: "{colors.on-yellow}"
    rounded: "{rounded.md}"
    padding: "6px 14px"
  button-primary-hover:
    backgroundColor: "{colors.grease-yellow-hover}"
  button-secondary:
    backgroundColor: "{colors.bench-panel-2}"
    textColor: "{colors.ink}"
    rounded: "{rounded.md}"
    padding: "6px 12px"
  button-tool:
    backgroundColor: "transparent"
    textColor: "{colors.ink-muted}"
    rounded: "{rounded.sm}"
    padding: "3px 8px"
  inspector-tab:
    textColor: "{colors.ink-muted}"
    typography: "{typography.label}"
    height: "36px"
  timeline-clip-video:
    backgroundColor: "{colors.clip-video}"
    textColor: "{colors.ink}"
    rounded: "{rounded.clip}"
  input:
    backgroundColor: "{colors.bench-bg}"
    textColor: "{colors.ink}"
    rounded: "{rounded.md}"
    padding: "6px 10px"
---

# Design System: SPHURA

## Overview

SPHURA is a cutting bench, not a web page. The editor is one fixed window: viewer, inspector and timeline sit on a warm charcoal bench, separated by single hairlines and never boxed into cards. The work is marked up by hand: selection, playhead cap, markers, in/out points, loop and AI suggestion ranges are all drawn in one grease-pencil yellow with a faint hand-made wobble.

It refuses two defaults: the grey NLE clone with one blue accent, and the AI-dashboard stack of cards with glows. Every surface is for a solo gaming creator working late on a Windows gaming laptop while long renders run, so status, timecode and the current selection must read at a glance.

Key characteristics:
- One fixed workspace; nothing in the editor scrolls as a page.
- One working colour (grease yellow). Everything else is warm neutral or a muted clip-family tone.
- Dense where editing needs it (timeline, inspector rows), calm around the preview.
- Drawn SVG icons only; no emoji or symbol glyphs as icons.

## Colors

### Primary
- **Grease Yellow** (#f2c230): the only accent. Primary action (Export, Apply), selection, playhead, markers, in/out, loop, AI and narration-free ranges, active tab underline, focus ring. Text on it is **On Yellow** (#1c1604).

### Neutral
- **Bench** (#1b1916): app ground and timeline body.
- **Panel** (#22201c) / **Panel 2** (#2a2723) / **Raised** (#322f2a): inspector, bars, popovers, hover.
- **Sunk** (#100f0d): the viewer well behind the video.
- **Hairline** (#343029) / **Hairline Strong** (#45403a): all separation.
- **Ink** (#ece7df), **Ink Muted** (#b1a99e), **Ink Faint** (#a39b90): text tiers, all at least 4.5:1 on every surface.

### Clip families
Muted film-can tones, each with a lighter edge: video slate (#2f3b4d), game audio moss (#26382e), music plum (#352c42), text rose (#43293a), captions teal (#1f3a40), narration olive (#333620), voice-over copper (#40301f). They never compete with the yellow.

### Status
Warn amber (#e0913a), good green (#6cbf7a), bad red (#ef6a5f), info blue (#79a7de). Used for state only, never decoration.

### Named Rules
**The One Pencil Rule.** Yellow means "you marked this" or "this is the main action". If something yellow isn't one of those, it's wrong.

**The No Card Rule.** Regions are separated by hairlines and value steps, never by bordered boxes with backgrounds.

## Typography

The Windows system face (Segoe UI Variable) for every label; a monospaced face (Cascadia Mono, Consolas) only for timecode, durations, numeric inputs and file paths.

### Hierarchy
- **Title** (600, 19px): page titles outside the editor.
- **Heading** (600, 15px): editor Short title, panel titles.
- **Body** (400, 13px): inspector text and controls.
- **Label** (500, 12px): toolbar buttons, tabs, track names, hints.
- **Small** (400, 11px): ruler, badges, kbd hints. Nothing below 11px.
- **Timecode** (500, 13px mono, tabular): transport and every time value.

### Named Rules
**The Mono Means Measured Rule.** If it is a time, a size or a path, it is mono. If it is a word, it isn't.

## Layout

Editor: a full-window grid. 44px top bar (back, title, undo/redo, save state, preview state, Export); middle row with the viewer (Short/Full recording switch, frame, transport) and a 340px inspector; a 5px splitter; the timeline pane (36px toolbar, 128px track-header column, lanes). Inspector width and timeline height are dragged on the splitters and remembered per machine; the default timeline height fits the open tracks. The app sidebar hides while editing.

Spacing runs on a 4px scale (4, 8, 12, 16, 24, 32). Inspector sections are separated by hairlines with 12–14px padding, not by boxes.

## Elevation & Depth

Flat. Depth comes from value steps (sunk < bench < panel < raised). The only shadows belong to floating layers: the export panel and context menu (0 8–10px 24–30px rgba(0,0,0,.45–.5)).

## Shapes

Clips 3px, small controls 4px, buttons, inputs and popovers 6px. No pills except the 9px speed badges on the video track and the Assist count.

## Components

### Buttons
- **Primary**: yellow fill, dark ink, 6px radius. One per region (Export, Apply).
- **Secondary**: panel fill with hairline border.
- **Tool**: transparent, muted ink, raises on hover; `on` state turns the icon yellow (Snap, Loop).
- **Disabled primary**: neutral raised fill and muted ink, never a dimmed yellow.

### Inspector tabs
Clip, Audio, Captions, Style, Assist. 12px labels, a 2px yellow underline on the selected tab, arrow keys move between tabs. Selecting anything on the timeline brings Clip forward; the other tabs hold whole-Short settings. A fade at the bottom edge signals more content.

### Timeline
Track header column with collapse chevron, track icon and name. Lanes on the track ground with 1px hairlines and 4px resize gaps. Clips carry their family tone and a lighter edge; trim handles show two grip lines. Selection is a grease-yellow outline with a slight wobble. Playhead: 1px yellow line with a small pentagon cap above the ruler labels.

### Track headers
156px column: collapse chevron, track icon, name, then mute (game audio, music, voice-over) and lock buttons, dim until hover or until on. On turns the icon yellow. Mute changes the export; lock only blocks edits on that machine and hatches the lane.

### Jobs tray
"Background work" in the sidebar lists running, queued and just-finished jobs (2 min) with a thin yellow progress bar, mono percentage and time left, Cancel while running and Open folder when an export finishes. In the editor the top bar shows a one-line version; the open Short's own renders stay in the preview state.

### Grease-pencil marks (signature)
Markers, in/out marks, loop bracket, AI suggestion ranges, narration-free zones and selection share the `#grease` SVG displacement filter (low frequency, scale ≈2) so they read as marked by hand without looking broken.

### Inputs
Bench-coloured fields, hairline border, yellow caret. Numeric fields use mono. Steppers group −, value, + in one segmented control.

### Preview state
A dot and a sentence in the top bar: green "Preview up to date", yellow "Preview out of date: effects, sound" with "Update now", "Updating preview 42% · about 20 s left" with Cancel, red "Couldn't update the preview" with Try again. The preview re-renders by itself 2.5 s after editing stops (4 s after cut changes), never while playing, dragging or typing.

## Do's and Don'ts

### Do:
- **Do** keep the editor one fixed window at 1100×700 and up.
- **Do** use the yellow only for marks and the main action.
- **Do** show times as m:ss.ff in mono.
- **Do** put settings next to the action they change (export quality inside the Export panel).
- **Do** keep AI labelled as AI and applied as one undo step.

### Don't:
- **Don't** box regions into cards or add glows, gradients or decorative shadows.
- **Don't** use emoji or Unicode symbols as icons.
- **Don't** add a second accent colour or recolour per theme (themes were dropped).
- **Don't** quote possibly misheard transcript text as if it were a fact; show the time.
- **Don't** set UI text below 11px or text colour below 4.5:1.
