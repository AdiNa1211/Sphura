"""Read-only baseline/after evaluator for moment selection.

Run with the engine venv and src on PYTHONPATH:

    python engine/tools/moment_eval.py \
        --db "%LOCALAPPDATA%\\SPHURA\\sphura.db" \
        --out moment-eval-baseline.md

The script reads the local SQLite database and the stored analysis artifacts. It does not
analyse, judge or render anything.
"""

from __future__ import annotations

import argparse
import csv
import json
import sqlite3
import sys
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from pathlib import Path

from sphura.domain.models import EditingMode, HighlightCandidate, HighlightTier, TimeRange
from sphura.domain.transcript import Transcript
from sphura.pipeline.candidates import FINALE
from sphura.pipeline.clips import build_clip, snap_to_sentences
from sphura.pipeline.effects import key_moment
from sphura.pipeline.judge import judgement_from_dict
from sphura.pipeline.ranking import RankedHighlight, common_keys, is_duplicate, rank
from sphura.pipeline.ranking import shortlist_explained as shortlist
from sphura.pipeline.stages import read_text_any
from sphura.pipeline.stories import canonical_names, unfinished_fights, with_names
from sphura.pipeline.styles import ensure_span, trim_for_style, window_after
from sphura.pipeline.timeline import SignalTimeline
from sphura.pipeline.trending import detect_game

DEFAULT_PROJECTS = {
    "8daa74f3f52d49d8a011a742cdd43867": "GoW Part 8: The Norns",
    "a20f84ab8bd841f1bcb0512d916181ee": "GoW Part 1: Thor",
    "98914e087a6648ae8817e850c265837d": "PBZ live",
    "dc0f825868834209a4c7c9468411918a": "PBZ HellWalker",
}
DEFAULT_STYLES = ("meme", "cinematic")
DEFAULT_TOP = 4


@dataclass(slots=True)
class ClipEval:
    project: str
    rank: int
    tier: str
    title: str
    source_start: float
    source_end: float
    style: str
    segments: list[TimeRange]
    quality: int
    entertainment: int | None
    payoff_s: float | None
    setup_s: float | None
    reaction_s: float | None
    starts_mid_sentence: bool
    ends_mid_sentence: bool
    reason: str = ""  # why this moment was cut (plan 5.9 / plan 9.2 one-line reason)

    @property
    def duration_s(self) -> float:
        return sum(s.duration_s for s in self.segments)

    @property
    def contains_payoff(self) -> bool | None:
        if self.payoff_s is None:
            return None
        return any(s.start_s <= self.payoff_s <= s.end_s for s in self.segments)


@dataclass(slots=True)
class ProjectEval:
    project_id: str
    name: str
    duration_s: float
    candidates: int
    judged: int
    accepted: int
    selected: list[RankedHighlight] = field(default_factory=list)
    clips: list[ClipEval] = field(default_factory=list)
    duplicate_pairs: list[tuple[int, int, float]] = field(default_factory=list)
    arc_pairs: list[tuple[int, int]] = field(default_factory=list)  # production is_duplicate


def _row_candidates(conn: sqlite3.Connection, project_id: str) -> list[HighlightCandidate]:
    rows = list(
        conn.execute(
            "select * from candidates where project_id=? order by start_s", (project_id,)
        )
    )
    out = []
    for r in rows:
        j = judgement_from_dict(json.loads(r["judgement"])) if r["judgement"] else None
        out.append(
            HighlightCandidate(
                project_id=r["project_id"],
                asset_id=r["asset_id"],
                range=TimeRange(r["start_s"], r["end_s"]),
                peak_s=r["peak_s"],
                signal_score=r["signal_score"],
                peak_score=r["peak_score"],
                drivers=tuple(json.loads(r["drivers"] or "[]")),
                features=json.loads(r["features"] or "{}"),
                judgement=j,
                compare_score=r["compare_score"],
                id=r["id"],
            )
        )
    canon = canonical_names(out)
    out = [with_names(c, canon) for c in out]
    unfinished_fights(out)
    return out


def _artifacts(data_dir: Path, project_id: str) -> tuple[SignalTimeline, Transcript] | None:
    base = data_dir / "workspace" / "projects" / project_id / "analysis"
    signals = base / "signals.npz"
    transcript = base / "transcript.json"
    if not signals.is_file() or not transcript.is_file():
        return None
    return (
        SignalTimeline.load(signals),
        Transcript.from_dict(json.loads(read_text_any(transcript))),
    )


def _segments_for(
    r: RankedHighlight,
    style: str,
    tl: SignalTimeline,
    transcript: Transcript,
) -> list[TimeRange]:
    """Mirror of `ClipService.generate`'s cut path for a fresh clip with no explicit
    length: payoff key, style trim, sentence snap, payoff guarantee. The harness has no
    asset, so the source-duration clamp (`max_s`) is not applied."""
    base = build_clip(r, tl, transcript)
    j = r.candidate.judgement
    payoff = j.payoff_s if (j and j.payoff_seen and j.payoff_s is not None) else None
    key = key_moment(base, r.candidate.peak_s, tl, None)
    centred = payoff is not None and style in ("meme", "cinematic")
    if centred:
        key = payoff
    finale = FINALE in r.candidate.drivers and bool(base.segments)
    if payoff is None and finale and base.segments:
        key = max(key, max(s.end_s for s in base.segments) - window_after(style))
    out = trim_for_style(base.segments, key, style)
    out = snap_to_sentences(out, transcript)
    return ensure_span(out, payoff)


def _mid_sentence(t: float, transcript: Transcript) -> bool:
    return any(s.start_s < t < s.end_s for s in transcript.segments)


def _clip_eval(
    project: str,
    r: RankedHighlight,
    style: str,
    segments: list[TimeRange],
    transcript: Transcript,
    reason: str = "",
) -> ClipEval:
    c = r.candidate
    j = c.judgement
    payoff = j.payoff_s if j else None
    inside = (
        any(s.start_s <= payoff <= s.end_s for s in segments) if payoff is not None else None
    )
    starts = min((s.start_s for s in segments), default=c.range.start_s)
    ends = max((s.end_s for s in segments), default=c.range.end_s)
    return ClipEval(
        project=project,
        rank=r.rank,
        tier=r.tier.value if r.tier else "-",
        title=(j.title if j else "") or f"Moment at {c.peak_s:.0f}s",
        source_start=c.range.start_s,
        source_end=c.range.end_s,
        style=style,
        segments=segments,
        quality=j.quality if j else 0,
        entertainment=getattr(j, "entertainment", None) if j else None,
        payoff_s=payoff,
        setup_s=payoff - starts if inside and payoff is not None else None,
        reaction_s=ends - payoff if inside and payoff is not None else None,
        starts_mid_sentence=_mid_sentence(starts, transcript),
        ends_mid_sentence=_mid_sentence(ends, transcript),
        reason=reason,
    )


def _similarity(a: HighlightCandidate, b: HighlightCandidate) -> float:
    ja, jb = a.judgement, b.judgement
    if ja is None or jb is None:
        return 0.0
    na = {n.lower() for n in ja.names} | {sp.lower() for sp, _ in ja.dialogue if sp}
    nb = {n.lower() for n in jb.names} | {sp.lower() for sp, _ in jb.dialogue if sp}
    names = len(na & nb) / max(1, min(len(na), len(nb))) if na and nb else 0.0
    text = max(
        SequenceMatcher(None, ja.title.lower(), jb.title.lower()).ratio(),
        SequenceMatcher(None, ja.what_happens.lower(), jb.what_happens.lower()).ratio(),
    )
    near = max(0.0, 1.0 - abs(a.peak_s - b.peak_s) / 300.0)
    return min(1.0, 0.45 * names + 0.35 * text + 0.20 * near)


def _current_selection(
    ranked: list[RankedHighlight], top: int
) -> tuple[list[RankedHighlight], dict[str, str]]:
    """Mirror of `ClipService.generate`'s pick for the default run: TOP/STRONG only,
    then one moment per arc, caps per category/format, stop at the floor - with the
    plan 5.9 reason per candidate."""
    worthy = [
        r
        for r in ranked
        if r.tier in (HighlightTier.TOP, HighlightTier.STRONG)
    ]
    return shortlist(worthy, top)


def evaluate_project(
    conn: sqlite3.Connection,
    data_dir: Path,
    project_id: str,
    name: str,
    top: int,
    styles: tuple[str, ...],
) -> ProjectEval | None:
    cands = _row_candidates(conn, project_id)
    arts = _artifacts(data_dir, project_id)
    if not cands or arts is None:
        return None
    tl, transcript = arts
    # Plan 5.8: the project's game gets its small ranking defaults, like production
    ranked = rank(cands, EditingMode.AUTO, game=detect_game(name) or "")
    selected, reasons = _current_selection(ranked, top)
    common = common_keys([r.candidate for r in selected])
    out = ProjectEval(
        project_id=project_id,
        name=name,
        duration_s=tl.duration_s,
        candidates=len(cands),
        judged=sum(1 for c in cands if c.judgement),
        accepted=sum(1 for c in cands if c.judgement and c.judgement.is_highlight),
        selected=selected,
    )
    for r in selected:
        for style in styles:
            segs = _segments_for(r, style, tl, transcript)
            out.clips.append(
                _clip_eval(name, r, style, segs, transcript, reasons.get(r.candidate.id, ""))
            )
    for i, a in enumerate(selected):
        for b in selected[i + 1 :]:
            if is_duplicate(a.candidate, b.candidate, common):
                out.arc_pairs.append((a.rank, b.rank))
            sim = _similarity(a.candidate, b.candidate)
            if sim >= 0.60:
                out.duplicate_pairs.append((a.rank, b.rank, round(sim, 2)))
    return out


def _fmt_t(t: float) -> str:
    t = int(t)
    return f"{t // 3600}:{t % 3600 // 60:02d}:{t % 60:02d}"


def _markdown(
    results: list[ProjectEval],
    data_dir: Path,
    top: int,
    styles: tuple[str, ...],
    label: str = "Baseline",
) -> str:
    total_c = sum(r.candidates for r in results)
    total_j = sum(r.judged for r in results)
    total_a = sum(r.accepted for r in results)
    total_m = sum(len(r.selected) for r in results)
    total_clips = sum(len(r.clips) for r in results)
    with_payoff = [c for r in results for c in r.clips if c.payoff_s is not None]
    contains = [c for c in with_payoff if c.contains_payoff]
    lines = [
        f"# Moment Selection {label}",
        "",
        f"Database data dir: `{data_dir}`",
        f"Simulated cut: `top={top}`, one clip per moment per style in `{', '.join(styles)}` "
        "(moment-level harness; the Phase 4 workflow evidence is `moment-eval-phase4.md`).",
        "",
        "## Summary",
        "",
        "| Metric | Value |",
        "|---|---:|",
        f"| Projects | {len(results)} |",
        f"| Candidates | {total_c} |",
        f"| Judged | {total_j} |",
        f"| Accepted by judge | {total_a} |",
        f"| Selected unique moments | {total_m} |",
        f"| Simulated rendered clips | {total_clips} |",
        f"| Duplicate-arc selected pairs | {sum(len(r.arc_pairs) for r in results)} |",
        f"| Clips with payoff metadata | {len(with_payoff)} |",
        f"| Clips containing payoff | {len(contains)} |",
        f"| Clips missing payoff | {len(with_payoff) - len(contains)} |",
        "",
        "## Projects",
        "",
        "| Project | Length | Candidates | Judged | Accepted | Selected | Clips | Payoff misses |",
        "|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for r in results:
        with_p = [c for c in r.clips if c.payoff_s is not None]
        missing = sum(1 for c in with_p if not c.contains_payoff)
        lines.append(
            f"| {r.name} | {r.duration_s / 60:.0f} min | {r.candidates} | {r.judged} | "
            f"{r.accepted} | {len(r.selected)} | {len(r.clips)} | {missing} |"
        )
    for r in results:
        lines += [
            "",
            f"### {r.name}",
            "",
            "| # | Tier | Source | Payoff | Duration | Style | Segments | Setup | "
            "Reaction | Payoff in clip | Reason |",
            "|---:|---|---:|---:|---:|---|---|---:|---:|---|---|",
        ]
        for c in r.clips:
            segs = ", ".join(f"{s.start_s:.0f}-{s.end_s:.0f}" for s in c.segments)
            payoff = _fmt_t(c.payoff_s) if c.payoff_s is not None else "-"
            setup = f"{c.setup_s:.1f}s" if c.setup_s is not None else "-"
            reaction = f"{c.reaction_s:.1f}s" if c.reaction_s is not None else "-"
            if c.contains_payoff is None:
                inside = "n/a"
            else:
                inside = "yes" if c.contains_payoff else "**no**"
            lines.append(
                f"| {c.rank} | {c.tier} | {_fmt_t(c.source_start)} | {payoff} | "
                f"{c.duration_s:.1f}s | {c.style} | {segs} | {setup} | {reaction} | "
                f"{inside} | {c.reason} |"
            )
        if r.duplicate_pairs:
            pairs = "; ".join(f"#{a}/#{b} sim {s:.2f}" for a, b, s in r.duplicate_pairs)
            lines += ["", f"Near-duplicate selected pairs: {pairs}"]
        if r.arc_pairs:
            arcs = "; ".join(f"#{a}/#{b}" for a, b in r.arc_pairs)
            lines += ["", f"Duplicate-arc selected pairs (production rule): {arcs}"]
        mid = [c for c in r.clips if c.starts_mid_sentence or c.ends_mid_sentence]
        if mid:
            lines += ["", f"Clips starting/ending mid-sentence: {len(mid)}"]
    lines += [
        "",
        "## Notes",
        "",
        "- Simulated cuts mirror `ClipService.generate` for a fresh clip with no explicit",
        "  length: `build_clip` -> payoff key -> `trim_for_style` -> `snap_to_sentences` ->",
        "  `ensure_span` (no source-duration clamp: the harness has no asset).",
        "- `Payoff` is the judge's `payoff_s`; `Setup`/`Reaction` are measured from the cut",
        "  segments when the payoff is present.",
        "- `Reason` is why the run took the moment (plan 5.9): tier, score and arc key for",
        "  chosen ones; the rule that stopped the rest of the pool.",
        "- This is a read-only run. No analysis, judging or rendering was performed.",
        "",
    ]
    return "\n".join(lines)


def _write_csv(results: list[ProjectEval], path: Path) -> None:
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(
            [
                "project",
                "rank",
                "tier",
                "source_start_s",
                "source_end_s",
                "style",
                "duration_s",
                "quality",
                "entertainment",
                "payoff_s",
                "contains_payoff",
                "setup_s",
                "reaction_s",
                "starts_mid_sentence",
                "ends_mid_sentence",
                "reason",
                "title",
            ]
        )
        for r in results:
            for c in r.clips:
                w.writerow(
                    [
                        c.project,
                        c.rank,
                        c.tier,
                        round(c.source_start, 1),
                        round(c.source_end, 1),
                        c.style,
                        round(c.duration_s, 1),
                        c.quality,
                        c.entertainment,
                        None if c.payoff_s is None else round(c.payoff_s, 1),
                        c.contains_payoff,
                        None if c.setup_s is None else round(c.setup_s, 1),
                        None if c.reaction_s is None else round(c.reaction_s, 1),
                        c.starts_mid_sentence,
                        c.ends_mid_sentence,
                        c.reason,
                        c.title,
                    ]
                )


def _project_name(conn: sqlite3.Connection, project_id: str) -> str:
    row = conn.execute("select name from projects where id=?", (project_id,)).fetchone()
    return row[0] if row else project_id


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--data-dir", type=Path, default=None)
    parser.add_argument("--out", type=Path, default=Path("moment-eval-baseline.md"))
    parser.add_argument("--csv", type=Path, default=None)
    parser.add_argument("--label", default="Baseline")
    parser.add_argument("--top", type=int, default=DEFAULT_TOP)
    parser.add_argument("--styles", default=",".join(DEFAULT_STYLES))
    parser.add_argument("--project", action="append", default=[])
    args = parser.parse_args(argv)

    data_dir = args.data_dir or args.db.parent
    styles = tuple(s.strip() for s in args.styles.split(",") if s.strip())
    project_ids = args.project or list(DEFAULT_PROJECTS)
    conn = sqlite3.connect(args.db)
    conn.row_factory = sqlite3.Row
    results = []
    for pid in project_ids:
        name = DEFAULT_PROJECTS.get(pid) or _project_name(conn, pid)
        result = evaluate_project(conn, data_dir, pid, name, args.top, styles)
        if result is None:
            print(f"skip {name} ({pid}): no candidates or analysis artifacts", file=sys.stderr)
            continue
        results.append(result)
    if not results:
        print("no projects evaluated", file=sys.stderr)
        return 1
    args.out.write_text(
        _markdown(results, data_dir, args.top, styles, args.label), encoding="utf-8"
    )
    if args.csv:
        _write_csv(results, args.csv)
    print(f"wrote {args.out} ({sum(len(r.clips) for r in results)} simulated clips)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
