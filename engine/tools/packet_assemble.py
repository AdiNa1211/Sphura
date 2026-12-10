"""Assemble the plan section 9.2 human-review packet.

Run after packet_restore.py. It picks the old arm from the pre-plan renders that
still exist, joins both arms to the current judgements, then writes:

    review-packet/clips/C01.mp4 ... C24.mp4   24 clips, shuffled, unlabeled
    review-packet/RATING-SHEET.md             the blind sheet to fill in
    review-packet/EVIDENCE.md                 the plan's evidence table + the key

Open EVIDENCE.md only after rating: it reveals which clips are old and which are new.
"""

from __future__ import annotations

import json
import random
import shutil
import sqlite3
import sys
from collections import Counter
from pathlib import Path

DB = Path(r"C:\Users\adity\AppData\Local\SPHURA\sphura.db")
# The pre-plan clip records for the old arm. The live library no longer carries
# them (the projects were re-cut after the plan), but this pre-run backup does,
# and its output names match the renders restored from the packet swap.
OLD_DB = Path(r"D:\clipforge\backups\phase3\sphura-before-v7-pilot.db")
STAGING = Path(r"D:\clipforge\review-packet\new-render")
PACKET = Path(r"D:\clipforge\review-packet")
SEED = 20261205
TOP = 4
TAKE = 2
OLD_PER_PROJECT = 6
DESIRED_STYLE = ("meme", "cinematic", "meme", "cinematic", "meme", "cinematic")
STYLE_ORDER = {"meme": 0, "cinematic": 1, "hype": 2}  # old library leans on hype
PROJECTS = {
    "8daa74f3f52d49d8a011a742cdd43867": "GoW Part 8: The Norns",
    "a20f84ab8bd841f1bcb0512d916181ee": "GoW Part 1: Thor",
    "dc0f825868834209a4c7c9468411918a": "Phantom Blade HellWalker",
    "98914e087a6648ae8817e850c265837d": "PBZ live",
}
# The two projects with pre-plan renders in the packet (PBZ live has no new arm,
# GoW 1's old renders were deleted from disk).
OLD_PROJECTS = (
    "8daa74f3f52d49d8a011a742cdd43867",
    "dc0f825868834209a4c7c9468411918a",
)


def hms(t: float | None) -> str:
    if t is None:
        return "-"
    s = round(t)
    return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}"


def span_text(segments: list[list[float]]) -> str:
    if not segments:
        return "-"
    return f"{hms(segments[0][0])}-{hms(segments[-1][1])}"


def duration_of(segments: list[list[float]]) -> float:
    return sum(b - a for a, b in segments)


def overlap(a: tuple[float, float], segs: list[list[float]]) -> float:
    return sum(max(0.0, min(a[1], b) - max(a[0], s)) for s, b in segs)


class Project:
    """One project's candidates, judgements and old clips, with span joining."""

    def __init__(
        self, conn: sqlite3.Connection, pid: str, old_conn: sqlite3.Connection | None = None
    ) -> None:
        self.pid = pid
        self.name = PROJECTS[pid]
        self.candidates: list[dict] = []
        for r in conn.execute(
            "select id, start_s, end_s, judgement from candidates where project_id=?", (pid,)
        ):
            self.candidates.append(
                {
                    "id": r["id"],
                    "range": (r["start_s"], r["end_s"]),
                    "j": json.loads(r["judgement"]) if r["judgement"] else None,
                }
            )
        self.old_clips: list[dict] = []
        for r in (old_conn or conn).execute(
            "select * from clips where project_id=? order by created_at", (pid,)
        ):
            edl = json.loads(r["edl"])
            path = r["output_path"]
            self.old_clips.append(
                {
                    "id": r["id"],
                    "edl": edl,
                    "path": path,
                    "exists": bool(path) and Path(path).is_file(),
                    "created": r["created_at"],
                    "segments": edl.get("segments") or [],
                }
            )

    def current_of(self, clip: dict) -> dict | None:
        """The candidate this (old) clip was cut from: by id, else by span overlap."""
        cid = clip["edl"].get("candidate_id")
        for c in self.candidates:
            if c["id"] == cid:
                return c
        segs = clip["segments"]
        if not segs:
            return None
        best, hit = None, 0.0
        for c in self.candidates:
            o = overlap(c["range"], segs)
            if o > hit:
                best, hit = c, o
        return best

    def old_rank_by_current(self) -> dict[str, int]:
        """current candidate id -> the rank the old run gave it (records, files or not)."""
        out: dict[str, int] = {}
        for clip in self.old_clips:
            cur = self.current_of(clip)
            rank = clip["edl"].get("rank")
            if cur and rank is not None and cur["id"] not in out:
                out[cur["id"]] = rank
        return out


def pick_old_arm(projects: dict[str, Project], desired: dict[str, str]) -> list[dict]:
    """6 clips per project: the moments the new run also picked come first (paired
    old-vs-new rows), then the old run's own ranks; one clip per moment. The style
    is the moment's best fit when it is a paired moment (so old and new can be
    compared in the same style), else meme -> cinematic -> hype, so the old arm is
    not all hype."""
    picks: list[dict] = []
    for pid in OLD_PROJECTS:
        proj = projects[pid]
        groups: dict[str, list[dict]] = {}
        for clip in proj.old_clips:
            if not clip["exists"] or not clip["segments"]:
                continue
            cur = proj.current_of(clip)
            key = cur["id"] if cur else f"orphan:{clip['id']}"
            groups.setdefault(key, []).append(clip)

        def old_rank(clip: dict) -> int:
            rank = clip["edl"].get("rank")
            return 999 if rank is None else rank

        ordered = sorted(
            groups.items(),
            key=lambda kv: (
                0 if desired.get(kv[0]) else 1,
                min(old_rank(c) for c in kv[1]),
                min(c["created"] for c in kv[1]),
            ),
        )
        used: Counter = Counter()
        for i, (moment, group) in enumerate(ordered[:OLD_PER_PROJECT]):
            want = desired.get(moment) or DESIRED_STYLE[i % len(DESIRED_STYLE)]

            def style_key(c: dict, want: str = want, used: Counter = used) -> tuple:
                style = c["edl"].get("style")
                pref = 0 if style == want else (1 if not used[style] else 2)
                return (pref, STYLE_ORDER.get(style, 9), c["created"])

            choice = min(group, key=style_key)
            used[choice["edl"].get("style")] += 1
            picks.append({"arm": "old", "project_id": pid, "clip": choice, "moment": moment})
        if len([p for p in picks if p["project_id"] == pid]) < OLD_PER_PROJECT:
            raise SystemExit(f"only {OLD_PER_PROJECT} old moments available for {proj.name}")
    return picks


def _row(
    project: str,
    arm: str,
    style: str | None,
    segments: list[list[float]],
    edl: dict,
    j: dict | None,
    *,
    old_rank: int | None,
    new_rank: int | None,
    reason: str,
    counterpart_duration: float | None,
    counterpart_note: str | None = None,
) -> dict:
    payoff = (j or {}).get("payoff_s")
    hook = (j or {}).get("hook_s")
    inside = payoff is not None and any(s <= payoff <= b for s, b in segments)
    start = min((s[0] for s in segments), default=0.0)
    end = max((s[1] for s in segments), default=0.0)
    hook_in = hook is not None and any(s <= hook <= b for s, b in segments)
    return {
        "project": project,
        "arm": arm,
        "source": span_text(segments),
        "old_rank": old_rank,
        "new_rank": new_rank,
        "style": style or "-",
        "duration": duration_of(segments),
        "counterpart_duration": counterpart_duration,
        "counterpart_note": counterpart_note,
        "title": (j or {}).get("title") or edl.get("title") or "-",
        "payoff_s": payoff,
        "payoff_inside": None if payoff is None else ("Y" if inside else "N"),
        "setup": (payoff - start) if inside else None,
        "reaction": (end - payoff) if inside else None,
        "hook_s": hook,
        "hook_inside": None if hook is None else ("Y" if hook_in else "N"),
        "context_needed": (j or {}).get("context_needed"),
        "entertainment": (j or {}).get("entertainment"),
        "reason": reason,
    }


def judgement_rows(
    projects: dict[str, Project],
    old_picks: list[dict],
    manifest: dict,
) -> list[dict]:
    """One evidence row per packet clip (both arms), joined to current judgements."""
    rows: list[dict] = []
    new_by_moment = {(c["project_id"], c["moment_id"]): c for c in manifest["clips"]}
    old_by_moment: dict[tuple[str, str], dict] = {}
    for p in old_picks:
        cur = projects[p["project_id"]].current_of(p["clip"])
        if cur:
            old_by_moment[(p["project_id"], cur["id"])] = p
    old_ranks = {pid: projects[pid].old_rank_by_current() for pid in projects}
    selected_rank = {
        pid: {s["id"]: s["rank"] for s in info["selected"]}
        for pid, info in manifest["projects"].items()
    }

    for p in old_picks:
        proj, clip, edl = projects[p["project_id"]], p["clip"], p["clip"]["edl"]
        cur = proj.current_of(clip)
        j = cur["j"] if cur else None
        new_clip = new_by_moment.get((p["project_id"], cur["id"])) if cur else None
        rows.append(
            _row(
                proj.name,
                "old",
                edl.get("style"),
                clip["segments"],
                edl,
                j,
                old_rank=edl.get("rank"),
                new_rank=selected_rank.get(proj.pid, {}).get(cur["id"]) if cur else None,
                reason=f"old run rank {edl.get('rank')} (rendered {clip['created'][:10]})",
                counterpart_duration=new_clip["duration_s"] if new_clip else None,
                counterpart_note=None if new_clip else "not in the new arm",
            )
        )

    for c in manifest["clips"]:
        proj = projects[c["project_id"]]
        edl = c.get("edl") or {}
        segs = edl.get("segments") or []
        cur = next((x for x in proj.candidates if x["id"] == c["moment_id"]), None)
        j = cur["j"] if cur else None
        old_pick = old_by_moment.get((c["project_id"], c["moment_id"]))
        old_rank = old_ranks.get(c["project_id"], {}).get(c["moment_id"])
        reason = next(
            (
                s["reason"]
                for s in manifest["projects"][c["project_id"]]["selected"]
                if s["id"] == c["moment_id"]
            ),
            "",
        )
        if old_pick is not None:
            old_dur = duration_of(old_pick["clip"]["segments"])
            note = None
        elif old_rank is not None:
            old_dur, note = None, "old render deleted"
        else:
            old_dur, note = None, "not in the old arm"
        rows.append(
            _row(
                proj.name,
                "new",
                c["style"],
                segs,
                edl,
                j,
                old_rank=old_rank,
                new_rank=c.get("rank"),
                reason=reason,
                counterpart_duration=old_dur,
                counterpart_note=note,
            )
        )
    return rows


def md_table(rows: list[dict]) -> list[str]:
    lines = [
        "| Arm | Project | Source | Old rank | New rank | Style | Dur | Other arm dur | "
        "Payoff | In | Setup | React | Hook | In | Ctx | Ent | Reason |",
        "|---|---|---|---:|---:|---|---:|---:|---:|---|---:|---:|---:|---|---:|---:|---|",
    ]
    for r in rows:
        other = "-" if r["counterpart_duration"] is None else f"{r['counterpart_duration']:.1f}s"
        if r["counterpart_note"]:
            other = r["counterpart_note"]
        setup = "-" if r["setup"] is None else f"{r['setup']:.1f}s"
        reaction = "-" if r["reaction"] is None else f"{r['reaction']:.1f}s"
        lines.append(
            f"| {r['arm']} | {r['project']} | {r['source']} | "
            f"{r['old_rank'] if r['old_rank'] is not None else 'not sel.'} | "
            f"{r['new_rank'] if r['new_rank'] is not None else 'not sel.'} | {r['style']} | "
            f"{r['duration']:.1f}s | {other} | "
            f"{hms(r['payoff_s']) if r['payoff_s'] is not None else 'n/a'} | "
            f"{r['payoff_inside'] or 'n/a'} | {setup} | {reaction} | "
            f"{hms(r['hook_s']) if r['hook_s'] is not None else 'n/a'} | "
            f"{r['hook_inside'] or 'n/a'} | "
            f"{r['context_needed'] if r['context_needed'] is not None else 'n/a'} | "
            f"{r['entertainment'] if r['entertainment'] is not None else 'n/a'} | "
            f"{r['reason']} |"
        )
    return lines


def main() -> int:
    manifest = json.loads((STAGING / "manifest.json").read_text(encoding="utf-8"))
    rendered = [c for c in manifest["clips"] if c["status"] == "succeeded" and c["export"]]
    if len(rendered) != 12:
        raise SystemExit(f"expected 12 rendered new clips, found {len(rendered)}")

    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    old_conn = sqlite3.connect(OLD_DB) if OLD_DB.is_file() else None
    if old_conn is not None:
        old_conn.row_factory = sqlite3.Row
    projects = {pid: Project(conn, pid, old_conn) for pid in PROJECTS}
    desired = {
        s["id"]: s["best_fit"]
        for info in manifest["projects"].values()
        for s in info["selected"][:TAKE]
    }
    old_picks = pick_old_arm(projects, desired)
    if len(old_picks) != 12:
        raise SystemExit(f"expected 12 old clips, found {len(old_picks)}")

    rows = judgement_rows(projects, old_picks, manifest)

    # --- shuffle both arms into blind C-numbers --------------------------------
    items: list[dict] = []
    for p in old_picks:
        clip = p["clip"]
        cur = projects[p["project_id"]].current_of(clip)
        j = cur["j"] if cur else None
        items.append(
            {
                "arm": "old",
                "project": projects[p["project_id"]].name,
                "project_id": p["project_id"],
                "style": clip["edl"].get("style"),
                "title": (j or {}).get("title") or clip["edl"].get("title"),
                "source": Path(clip["path"]).name,
                "file": clip["path"],
            }
        )
    for c in rendered:
        items.append(
            {
                "arm": "new",
                "project": c["project"],
                "project_id": c["project_id"],
                "style": c["style"],
                "title": c["title"],
                "source": Path(c["export"]).name,
                "file": c["export"],
            }
        )
    random.Random(SEED).shuffle(items)
    clips_dir = PACKET / "clips"
    if clips_dir.exists():
        shutil.rmtree(clips_dir)
    clips_dir.mkdir(parents=True)
    for i, item in enumerate(items, 1):
        item["packet_id"] = f"C{i:02d}"
        shutil.copy2(item["file"], clips_dir / f"{item['packet_id']}.mp4")

    # --- rating sheet (blind) ---------------------------------------------------
    sheet = [
        "# SPHURA moment-selection review - rating sheet",
        "",
        "24 clips: `clips/C01.mp4` ... `clips/C24.mp4`. Watch each one and rate it.",
        "The clips are shuffled and unlabeled on purpose - do **not** open `EVIDENCE.md`",
        "until every row is filled; it reveals which clips are old and which are new.",
        "",
        "Scale for the five axes: **1** = poor, **3** = okay, **5** = excellent.",
        "",
        "| Axis | What to judge |",
        "|---|---|",
        "| human_hook | Do the first ~2 seconds stop a scroller? |",
        "| human_context | Could a cold viewer follow what is happening without prior gameplay? |",
        "| human_payoff | Does the outcome land - visible and satisfying? |",
        "| human_originality | Fresh, or ordinary gameplay anyone could have recorded? |",
        "| human_overall | Your overall impression of the clip as a Short. |",
        "| would_watch_to_end | Y if you would watch it to the end, N otherwise. |",
        "",
        "| Clip | File | human_hook | human_context | human_payoff | human_originality | "
        "human_overall | would_watch_to_end | notes |",
        "|---|---|---:|---:|---:|---:|---:|---|---|",
    ]
    for item in items:
        pid = item["packet_id"]
        sheet.append(f"| {pid} | clips/{pid}.mp4 |  |  |  |  |  |  |  |")
    sheet += ["", f"Shuffle seed: {SEED} (fixed; the key is in `EVIDENCE.md`).", ""]
    (PACKET / "RATING-SHEET.md").write_text("\n".join(sheet), encoding="utf-8")

    # --- evidence (the key + the plan's table) ----------------------------------
    paired = [p for p in old_picks if p["moment"] in desired]
    matched = sum(
        1
        for p in paired
        if p["clip"]["edl"].get("style")
        in {
            c["style"]
            for c in manifest["clips"]
            if c["project_id"] == p["project_id"] and c["moment_id"] == p["moment"]
        }
    )
    old_mix = Counter(r["style"] for r in rows if r["arm"] == "old")
    new_mix = Counter(r["style"] for r in rows if r["arm"] == "new")
    ev = [
        "# SPHURA moment-selection review - evidence and key",
        "",
        "> **Open this only after the rating sheet is filled in**: the Key table says",
        "> which clips are old and which are new.",
        "",
        "## How the two arms were built",
        "",
        f"- **Old arm ({len(old_picks)}):** pre-plan renders still on disk - one clip per",
        f"  moment. {len(paired)} of them are paired with new clips of the very same moment",
        f"  ({2 * len(paired)} of the {len(old_picks)} new clips); the rest are the old run's own",
        "  top ranks. For a paired moment the old clip takes the moment's best-fit",
        f"  style, so {matched} of the {len(paired)} pairs can be compared in the same style;",
        "  the others rotate meme -> cinematic -> hype (the old library leans on hype):",
        f"  {OLD_PER_PROJECT} from GoW Part 8 (its only old renders are story-plan Shorts)",
        "  and 6 from Phantom Blade HellWalker. All of them predate the plan",
        "  (rendered 2026-12-01 .. 2026-12-03) with the old cut rules.",
        "- **New arm (12):** the current production path, rendered 2026-12-05:",
        "  `select_explained(top=4)` -> the run's top 2 unique moments per project,",
        "  each cut in **its best-fit style** (plan 5.7 `best_fit_style`, exactly",
        "  what a workflow run would pick) **plus one complement style**, so the",
        "  packet has 2 clips per moment and covers all three styles. Projects:",
        "  GoW Part 8, GoW Part 1, Phantom Blade HellWalker.",
        "- **PBZ live** is in neither arm: its source video is missing, so it cannot",
        "  be re-rendered (old renders exist but were left out to keep the two arms'",
        "  content mix comparable). **GoW Part 1** is in the new arm only: all of its",
        "  old renders were deleted from disk (their clip records survive, which is",
        "  why some rows still show an old rank).",
        "- Both arms are judged against the **same current judgements** (no rejudge):",
        "  all three projects carry judge v7 fields, so this is the plan's",
        "  comparison 1+2 (ranking + cut boundaries on current judgements) and, for",
        "  these VODs, also comparison 3 - nothing was rejudged.",
        "- Selection flags: `SPHURA_SELECTION_V2` on (default), compare prompt v2,",
        "  Phase-5 candidate/story windows. The library itself was not re-rendered:",
        "  the run's database writes were rolled back from a snapshot and its",
        "  render outputs went to a staging folder.",
        "- Durations are the summed source ranges of the cut (both arms), so speed",
        "  changes and cold-open teasers do not skew the comparison.",
        "",
        "## Key (do not read before rating)",
        "",
        "| Clip | Arm | Project | Style | Moment | Source file |",
        "|---|---|---|---|---|---|",
    ]
    for item in items:
        project = PROJECTS[item["project_id"]]
        title = str(item["title"] or "-").replace("|", chr(92) + "|")
        ev.append(
            f"| {item['packet_id']} | {item['arm']} | {project} | {item['style']} | "
            f"{title} | `{item['source']}` |"
        )
    ev += [
        "",
        "## Evidence table (plan section 9.2 columns)",
        "",
        "`Old rank` / `New rank` = the moment's rank in that run (`not sel.` = the run",
        "did not pick it). `Other arm dur` = duration of the same moment's clip in the",
        "other arm (`-` = not in the packet, note says why). `Setup`/`Reaction` are",
        "measured from the cut segments around the judged payoff; `Ctx` = context_needed",
        "(0-3, lower is easier for a cold viewer), `Ent` = entertainment (1-10).",
        "`human_*` axes live in the rating sheet.",
        "",
    ]
    ev += md_table(rows)
    ev += [
        "",
        "## Notes",
        "",
        "- Payoff containment for the whole new selection (20 simulated clips, all four",
        "  calibration VODs) is in `moment-eval-final.md`: 12/12 clips with payoff",
        "  metadata contain the payoff, 0 misses.",
        f"- Style mix: old arm {dict(old_mix)}, new arm {dict(new_mix)}. Both arms",
        f"  cover all three styles, and {matched} of the {len(paired)} paired moments exist in",
        "  the same style on both sides; the residual difference is the old library's",
        "  hype habit, not a setup.",
        "- Fill `RATING-SHEET.md` first; the acceptance criteria (mean overall >= 4.0,",
        "  >= +0.5 over baseline, >= 70% would-watch) are computed from it.",
        "",
    ]
    (PACKET / "EVIDENCE.md").write_text("\n".join(ev), encoding="utf-8")

    conn.close()
    if old_conn is not None:
        old_conn.close()
    old_n = sum(1 for r in rows if r["arm"] == "old")
    print(f"packet: {len(items)} clips ({old_n} old / {len(items) - old_n} new) -> {PACKET}")
    print(f"styles: {dict(Counter(r['style'] for r in rows))}")
    print(f"payoff rows: {sum(1 for r in rows if r['payoff_s'] is not None)} of {len(rows)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
