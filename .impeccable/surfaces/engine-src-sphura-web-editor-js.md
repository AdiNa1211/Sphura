---
version: 1
slug: "engine-src-sphura-web-editor-js"
primary_target: "engine/src/sphura/web/editor.js"
related_targets: ["engine/src/sphura/web/index.html"]
---

# Editor workspace

Scope: the timeline editor (`#edit/<clip>`), rendered by `engine/src/sphura/web/editor.js` with styles in `index.html`. Mode: Operate. Shared tokens, buttons, type and icons from this pass apply app-wide; other screens keep their layouts for now.

Audience and task: a solo gaming creator trimming an AI-cut Short (parts, captions, text, voice-over, music) on a Windows gaming laptop, often late at night while long jobs run. Success: every edit reachable without page scrolling at 1366x768, the preview reflects edits without a manual step, export settings sit next to Export.

Decisions from the owner (2026-12-02): direction "Cutting bench"; one identity, the four colour themes are dropped; scope editor + shared styles; preview auto-updates after a pause in editing.

## Direction contract

THESIS: The editor is a cutting bench, not a web page: one fixed workspace (viewer, inspector, timeline) where the work is marked up by hand. It refuses the category default of a grey NLE clone with one blue accent and the AI-dashboard stack of cards.

OWN-WORLD: Warm charcoal bench surfaces, panels separated by single hairlines, never carded. One working colour, grease-pencil yellow, carries the playhead cap, selection, in/out marks, markers, loop and AI suggestion ranges. Clip families in muted film-can tones (slate video, moss game audio, plum music, rose text, teal captions, copper voice). Windows system UI face for labels, a monospaced face only for timecode and measurements. Drawn SVG icons only.

STORY: The creator sees the Short and the whole cut at once, selects a part, adjusts it in the inspector's Clip tab, watches the preview catch up on its own, and exports from a panel that states quality and destination.

FIRST VIEWPORT: Full-window grid. Top bar 44px: back, title, save state, undo/redo, preview state, Export. Middle: viewer (frame centred on a sunk ground, Short/Full recording switch, transport with timecode below) left; inspector 340px right with tabs Clip, Audio, Captions, Style, Assist. Bottom: timeline toolbar then track headers column plus lanes, resizable by a splitter. The signature lives on the timeline: grease-pencil marks.

FORM: Impeccable's pick (my top-ranked grounded direction, position 1 on my list; the roll assigned position 5, "film edge codes", which the owner declined). seed:7aef67492fc30bc8

FINISH: unreviewed and undocumented is unfinished; this build ends with the finish review, the verdict, DESIGN.md, and every shipping raster carrying its provenance
