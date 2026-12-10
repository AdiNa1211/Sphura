"""Natural-language editing: "zoom in when he gets hit, cinematic look, cut part 3".

The model sees the Short's timeline as compact JSON and answers with a list of edit
operations from a fixed vocabulary (cutscene's approach: the agent writes an edit list,
the editor executes it). Operations are checked here; the editor applies them to its
timeline as one undo step and saves them through the normal save path, which cleans every
value again. Nothing here renders or saves on its own.
"""

from __future__ import annotations

import json
import logging
import math
from typing import Any

from sphura.domain.errors import SphuraError
from sphura.pipeline import enhance, fxspec, keyframes, looks, textlook, transitions
from sphura.ports.ai import LLMProvider, LLMRequest

log = logging.getLogger(__name__)

# op: (what it does, its fields) - shown to the model and checked below
OPS: dict[str, tuple[str, tuple[str, ...]]] = {
    "split": ("split the part under time `at`", ("at",)),
    "delete_part": ("remove part `part` (1-based)", ("part",)),
    "move_part": ("move part `part` to position `to` (1-based)", ("part", "to")),
    "trim_part": ("cut `start` seconds off the start and `end` off the end of part `part`",
                  ("part", "start", "end")),
    "transition": ("set the transition at cut `cut` (between part cut and cut+1; 0 = the "
                   "start, parts = the end) to `kind` for `duration` s; kind none removes it",
                   ("cut", "kind", "duration")),
    "text": ("add on-screen text from `start` to `end`; optional `preset` (text look), "
             "`anim_in`, `anim_out`, `y` (0 top..1 bottom)",
             ("text", "start", "end", "preset", "anim_in", "anim_out", "y")),
    "effect": ("add effect `kind` from `start` to `end` (or at `at`)",
               ("kind", "start", "end", "at")),
    "speed": ("play `start`..`end` at `factor` (0.25-2)", ("start", "end", "factor")),
    "speed_ramp": ("smooth slow-motion ramp centred on `at`: down to `factor` and back over "
                   "`duration` s", ("at", "factor", "duration")),
    "color": ("set the colour grade: `preset`, `amount` 0-1 and/or slider `values`",
              ("preset", "amount", "values")),
    "audio": ("set game-audio enhancement `values` (denoise, clarity, punch, compress 0-1) "
              "and/or loudness `target`", ("values", "target")),
    "mix": ("set track volumes in dB: `values` with game_db, music_db, voice_db", ("values",)),
    "part_volume": ("set part `part` volume `gain_db`, or `mute` true/false",
                    ("part", "gain_db", "mute")),
    "zoom": ("camera move at `at`: `kind` smart (punch in and back), whip (quick turn), "
             "push (slow push-in over the whole Short) or clear", ("kind", "at")),
    "keyframe": ("set `prop` (scale 1-3, x/y -1..1 pan, rotation degrees) to `value` at "
                 "time `at` with easing `ease`", ("prop", "value", "at", "ease")),
}  # fmt: skip
NUMS = ("at", "start", "end", "duration", "factor", "amount", "y", "gain_db", "value")
INTS = ("part", "to", "cut")
MAX_OPS = 40

SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "reply": {"type": "string"},
        "ops": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "op": {"type": "string", "enum": list(OPS)},
                    **{k: {"type": "number"} for k in NUMS},
                    **{k: {"type": "integer"} for k in INTS},
                    **{k: {"type": "string"} for k in ("kind", "text", "preset", "anim_in",
                                                       "anim_out", "target", "prop", "ease")},
                    "mute": {"type": "boolean"},
                    "values": {"type": "object"},
                },
                "required": ["op"],
            },
        },
    },
    "required": ["reply", "ops"],
}  # fmt: skip


def vocabulary() -> dict[str, Any]:
    """Names the model may use, from the tables the renderer reads."""
    return {
        "transitions": [*transitions.spec()["kinds"], "fade_in", "fade_out", "none"],
        "effects": [k for k, v in fxspec.KINDS.items() if v.shape != fxspec.WHOLE],
        "text_presets": ["gamer", "clean_box", "label", "brush", "neon", "comic"],
        "anim_in": [*textlook.ANIM_IN, "none"],
        "anim_out": [*textlook.ANIM_OUT, "none"],
        "color_presets": list(looks.PRESETS),
        "color_sliders": {k: [v[1], v[2]] for k, v in looks.SLIDERS.items()},
        "audio_values": list(enhance.SLIDERS),
        "loudness_targets": list(enhance.TARGETS),
        "eases": list(keyframes.EASES),
    }


SYSTEM = """You edit a gaming Short (vertical video) for a creator, inside a timeline editor.
You get the timeline as JSON and the creator's request. Answer with JSON: a short `reply`
saying what you changed (one or two sentences, plain words), and `ops`, the edits to make,
in order. Use only these operations:
{ops}
Allowed names: {vocab}
Rules:
- Times are seconds on the Short's timeline (0 = its first frame, `length` = its end).
- Parts are 1-based, as the creator sees them. Ops apply in order, so after a split or a
  delete later part numbers shift.
- Do only what was asked. If the request is unclear or impossible, return no ops and say
  why in `reply`.
- Prefer the creator's moments: "the kill", "when he gets hit" refer to the dialogue,
  markers and effect blocks in the timeline."""


def _num(v: Any) -> float | None:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if math.isfinite(x) else None


def check_ops(raw: Any) -> list[dict[str, Any]]:
    """Known ops with known fields of the right type; the rest is dropped."""
    out: list[dict[str, Any]] = []
    for o in raw if isinstance(raw, list) else []:
        if not isinstance(o, dict) or o.get("op") not in OPS:
            continue
        clean: dict[str, Any] = {"op": o["op"]}
        for k in OPS[o["op"]][1]:
            v = o.get(k)
            if v is None:
                continue
            if k in NUMS:
                n = _num(v)
                if n is not None:
                    clean[k] = round(n, 3)
            elif k in INTS:
                n = _num(v)
                if n is not None:
                    clean[k] = int(n)
            elif k == "mute":
                clean[k] = bool(v)
            elif k == "values":
                if isinstance(v, dict):
                    clean[k] = {str(a): b for a, b in v.items() if _num(b) is not None}
            else:
                clean[k] = str(v)[:200]
        out.append(clean)
        if len(out) >= MAX_OPS:
            break
    return out


def plan(llm: LLMProvider | None, timeline: dict[str, Any], request: str) -> dict[str, Any]:
    """{"reply": str, "ops": [...]} for a request about the given timeline."""
    request = request.strip()
    if not request:
        raise SphuraError("Say what to change")
    if llm is None:
        raise SphuraError("No AI is set up: start Ollama or add an Anthropic key in Settings")
    ops = "\n".join(f"- {k}: {v[0]}" for k, v in OPS.items())
    system = SYSTEM.format(ops=ops, vocab=json.dumps(vocabulary()))
    prompt = f"Timeline:\n{json.dumps(timeline, ensure_ascii=False)}\n\nRequest: {request[:1000]}"
    try:
        resp = llm.complete(LLMRequest(system=system, prompt=prompt, json_schema=SCHEMA,
                                       max_tokens=2048))  # fmt: skip
        data = json.loads(resp.text)
    except (ValueError, TypeError) as e:
        log.warning("assistant answer was not JSON: %s", e)
        raise SphuraError("The AI's answer couldn't be read. Try saying it another way.") from e
    return {"reply": str(data.get("reply") or "")[:600], "ops": check_ops(data.get("ops"))}
