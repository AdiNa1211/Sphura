"""Transitions between the parts of a Short, and fades at its start and end.

A transition is stored on the part it leads into (segment_audio[i]["tin"]), so it follows the
part when parts are split, moved or deleted. It never changes the Short's timing: each side of
the cut borrows half the transition's length of extra footage from the recording ("handles"),
and the two overlap by exactly that much. Captions, effects and music stay where they were.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from sphura.domain.models import Clip, TimeRange

# id -> (label, FFmpeg xfade transition)
KINDS: dict[str, tuple[str, str]] = {
    "dissolve": ("Cross dissolve", "fade"),
    "black": ("Dip to black", "fadeblack"),
    "white": ("Flash white", "fadewhite"),
    "zoom": ("Zoom in", "zoomin"),
    "blur": ("Blur", "hblur"),
    "slide_left": ("Slide left", "slideleft"),
    "slide_right": ("Slide right", "slideright"),
    "slide_up": ("Slide up", "slideup"),
    "smooth": ("Smooth push", "smoothleft"),
    "wipe": ("Wipe", "wipeleft"),
    "circle": ("Circle open", "circleopen"),
    "pixelize": ("Pixelize", "pixelize"),
    "squeeze": ("Squeeze", "squeezeh"),
}
# The Short's own start and end: from and to black (with the sound)
EDGES: dict[str, str] = {"fade_in": "Fade in from black", "fade_out": "Fade out to black"}
DEFAULT_S = 0.4
MIN_S, MAX_S = 0.1, 2.0
MIN_HANDLE_S = 0.05  # less footage than this on either side: the cut stays a cut


def clean(t: Any, edge: str | None = None) -> dict[str, Any] | None:
    """A stored transition checked: a known kind and a length in range; None otherwise.
    `edge` ("fade_in" / "fade_out") accepts the start/end fade instead of a join."""
    if not isinstance(t, dict):
        return None
    kind = t.get("type")
    if not (kind in KINDS or (edge is not None and kind == edge)):
        return None
    try:
        dur = float(t.get("dur", DEFAULT_S))
    except (TypeError, ValueError):
        dur = DEFAULT_S
    return {"type": kind, "dur": round(min(max(dur, MIN_S), MAX_S), 2)}


def spec() -> dict[str, Any]:
    """What the editor needs to offer them."""
    return {
        "kinds": {k: v[0] for k, v in KINDS.items()},
        "edges": dict(EDGES),
        "default_s": DEFAULT_S,
        "min_s": MIN_S,
        "max_s": MAX_S,
    }


@dataclass(frozen=True, slots=True)
class RenderPlan:
    segments: list[TimeRange]  # the inputs to decode, handles included
    joins: list[tuple[str, float] | None]  # between input k and k+1: (xfade kind, length)
    fade_in: float = 0.0
    fade_out: float = 0.0
    total_s: float = 0.0  # length of the joined footage (pre-speed), as without transitions

    @property
    def any(self) -> bool:
        return any(self.joins) or self.fade_in > 0 or self.fade_out > 0


def _tin(clip: Clip, i: int) -> dict[str, Any] | None:
    a = clip.segment_audio[i] if i < len(clip.segment_audio) else {}
    return a.get("tin") if isinstance(a, dict) else None


def _tout(clip: Clip, i: int) -> dict[str, Any] | None:
    a = clip.segment_audio[i] if i < len(clip.segment_audio) else {}
    return a.get("tout") if isinstance(a, dict) else None


def render_plan(clip: Clip, source_s: float | None) -> RenderPlan:
    """The parts to decode and how they join. A cold-open teaser, when there is one, joins
    the body with a plain cut (its own glitch effect sells that one)."""
    rs = clip.render_segments()
    lead = len(rs) - len(clip.segments)
    starts = [s.start_s for s in rs]
    ends = [s.end_s for s in rs]
    joins: list[tuple[str, float] | None] = [None] * max(0, len(rs) - 1)
    src = source_s if source_s and source_s > 0 else float("inf")
    for i in range(1, len(clip.segments)):
        t = clean(_tin(clip, i))
        if t is None:
            continue
        r = lead + i
        h = t["dur"] / 2
        h = min(h, max(0.0, src - ends[r - 1]), max(0.0, starts[r]))
        # Never eat more than half of either part's own footage
        h = min(h, (rs[r - 1].duration_s) / 2, (rs[r].duration_s) / 2)
        if h < MIN_HANDLE_S:
            continue
        ends[r - 1] += h
        starts[r] -= h
        joins[r - 1] = (KINDS[t["type"]][1], round(2 * h, 3))
    total = sum(s.duration_s for s in rs)
    fin = clean(_tin(clip, 0), "fade_in") if clip.segments else None
    fout = clean(_tout(clip, len(clip.segments) - 1), "fade_out") if clip.segments else None
    return RenderPlan(
        [TimeRange(a, b) for a, b in zip(starts, ends, strict=True)],
        joins,
        fin["dur"] if fin and fin["type"] == "fade_in" else 0.0,
        min(fout["dur"], total / 2) if fout and fout["type"] == "fade_out" else 0.0,
        total,
    )


def join_filters(plan: RenderPlan, video: bool, audio: bool) -> list[str]:
    """[v0][a0]..[vN][aN] -> [vc][ac]: runs of plain cuts concatenated, transitions as an
    xfade (picture) and acrossfade (sound) over the borrowed handles, then the edge fades."""
    n = len(plan.segments)
    lens = [s.duration_s for s in plan.segments]
    groups: list[list[int]] = [[0]]
    for k, j in enumerate(plan.joins):
        if j is None:
            groups[-1].append(k + 1)
        else:
            groups.append([k + 1])
    out: list[str] = []
    vfin, afin = ("[vj]", "[aj]") if plan.fade_in or plan.fade_out else ("[vc]", "[ac]")
    cur_v = cur_a = ""
    cur_len = 0.0
    for g, idx in enumerate(groups):
        last = g == len(groups) - 1
        gv, ga = (vfin, afin) if last and len(groups) == 1 else (f"[gv{g}]", f"[ga{g}]")
        if len(idx) == 1:
            k = idx[0]
            if video:
                out.append(f"[v{k}]null{gv}")
            if audio:
                out.append(f"[a{k}]anull{ga}")
        else:
            if video and audio:
                pads = "".join(f"[v{k}][a{k}]" for k in idx)
                out.append(f"{pads}concat=n={len(idx)}:v=1:a=1{gv}{ga}")
            elif video:
                out.append(f"{''.join(f'[v{k}]' for k in idx)}concat=n={len(idx)}:v=1:a=0{gv}")
            else:
                out.append(f"{''.join(f'[a{k}]' for k in idx)}concat=n={len(idx)}:v=0:a=1{ga}")
        glen = sum(lens[k] for k in idx)
        if g == 0:
            cur_v, cur_a, cur_len = gv, ga, glen
            continue
        kind, d = plan.joins[idx[0] - 1] or ("fade", 0.0)
        nv, na = (vfin, afin) if last else (f"[xv{g}]", f"[xa{g}]")
        if video:
            out.append(
                f"{cur_v}{gv}xfade=transition={kind}:duration={d:.3f}:offset={cur_len - d:.3f}{nv}"
            )
        if audio:
            out.append(f"{cur_a}{ga}acrossfade=d={d:.3f}:c1=tri:c2=tri{na}")
        cur_v, cur_a, cur_len = nv, na, cur_len + glen - d
    if plan.fade_in or plan.fade_out:
        vf, af = [], []
        if plan.fade_in:
            vf.append(f"fade=t=in:st=0:d={plan.fade_in:.3f}")
            af.append(f"afade=t=in:st=0:d={plan.fade_in:.3f}")
        if plan.fade_out:
            st = max(0.0, plan.total_s - plan.fade_out)
            vf.append(f"fade=t=out:st={st:.3f}:d={plan.fade_out:.3f}")
            af.append(f"afade=t=out:st={st:.3f}:d={plan.fade_out:.3f}")
        if video:
            out.append(f"[vj]{','.join(vf)}[vc]")
        if audio:
            out.append(f"[aj]{','.join(af)}[ac]")
    if n == 0:
        return []
    return out
