"""Render the new arm of the plan section 9.2 human-review packet.

Production path only: `select_explained` -> `generate` (best-fit style + one
complement, plan 5.7) -> `render`, using the judgements already in the database.
No analysis, no judging, nothing leaves this computer (the copy/music LLM is the
local Ollama).

Before anything can touch the library the script snapshots the database and
swaps every involved project's `renders` folder aside, so the run can mutate
clip records freely and `packet_restore.py` puts the library back exactly as it
was. The new MP4s are exported to `review-packet/new-render/` and described in
`manifest.json` there.
"""

from __future__ import annotations

import json
import shutil
import sqlite3
import sys
import time
from pathlib import Path

from sphura.application.workflow import best_fit_style
from sphura.config import Settings
from sphura.container import build_local_engine
from sphura.domain.models import AspectRatio, JobStatus
from sphura.pipeline.lore import GAMES, game_of
from sphura.pipeline.styles import STYLES

DATA_DIR = Path(r"C:\Users\adity\AppData\Local\SPHURA")
DB = DATA_DIR / "sphura.db"
PROJECTS = (
    "8daa74f3f52d49d8a011a742cdd43867",  # GoW Part 8: The Norns
    "a20f84ab8bd841f1bcb0512d916181ee",  # GoW Part 1: Thor
    "dc0f825868834209a4c7c9468411918a",  # Phantom Blade HellWalker
    # PBZ live is left out: its source video is gone, so it cannot have a new arm.
)
TOP = 4  # the run's selection size (plan default)
TAKE = 2  # top-ranked moments per project -> 2 moments x 2 styles = 4 clips
RESULT_KEYS = ("duration_s", "encoder", "aspect")
STAGING = Path(r"D:\clipforge\review-packet\new-render")
SNAPSHOT = Path(r"C:\Users\adity\AppData\Local\Temp\opencode\sphura.db.packet-snapshot")
MARKER = Path(r"C:\Users\adity\AppData\Local\Temp\opencode\packet-needs-restore.txt")


def preflight() -> None:
    """Fail before touching anything if a source video or the snapshot is off."""
    conn = sqlite3.connect(DB)
    for pid in PROJECTS:
        row = conn.execute(
            "select source_uri from media_assets where project_id=? limit 1", (pid,)
        ).fetchone()
        if row is None or not Path(row[0]).is_file():
            raise SystemExit(f"source video missing for {pid}: {row and row[0]}")
    conn.close()
    if not DB.is_file():
        raise SystemExit(f"no database at {DB}")


def snapshot_db() -> None:
    if SNAPSHOT.exists():
        SNAPSHOT.unlink()
    conn = sqlite3.connect(DB)
    conn.execute(f"VACUUM INTO '{SNAPSHOT}'")
    conn.close()
    print(f"database snapshot: {SNAPSHOT}")


def swap_renders() -> None:
    """Move each project's renders and tmp folders aside: no old file can be touched
    and nothing the run leaves in tmp survives the restore."""
    for pid in PROJECTS:
        root = DATA_DIR / "workspace" / "projects" / pid
        for kind in ("renders", "tmp"):
            live, bak = root / kind, root / f"{kind}.packetbak"
            if bak.exists():
                raise SystemExit(f"leftover {bak}; run packet_restore.py first")
            if live.is_dir():
                live.rename(bak)
    MARKER.write_text("swap done; run packet_restore.py after this script", encoding="utf-8")
    print("renders/tmp folders swapped aside")


def wait_job(engine, job_id: str, label: str):
    last: tuple | None = None
    while True:
        job = engine.queries.job(job_id)
        key = (job.status.value, job.stage, round(job.progress, 2))
        if key != last:
            print(f"  {label}: {job.status.value} {job.stage or ''} {job.progress:.0%}", flush=True)
            last = key
        if job.status.is_terminal:
            return job
        time.sleep(1.0)


def main() -> int:
    preflight()
    if STAGING.exists():
        shutil.rmtree(STAGING)
    STAGING.mkdir(parents=True)
    snapshot_db()
    swap_renders()

    engine = build_local_engine(Settings.from_env())
    llm = engine.llm
    print(f"copy/music LLM: {llm.info.name if llm else 'none (template copy)'}", flush=True)
    manifest: dict = {
        "top": TOP,
        "take": TAKE,
        "style_rule": "per moment: best fit (plan 5.7) + one complement style",
        "projects": {},
        "clips": [],
    }
    failed = 0
    engine.queue.start()
    try:
        for pid in PROJECTS:
            name = engine.queries.project(pid).name
            selected, reasons = engine.clips.select_explained(pid, TOP, False)
            entries: list[dict] = []
            plan: dict[str, list[str]] = {}  # style -> moment ids to cut in it
            for i, r in enumerate(selected):
                want = best_fit_style(r.candidate, list(STYLES))
                entries.append(
                    {
                        "id": r.candidate.id,
                        "rank": r.rank,
                        "tier": r.tier.value if r.tier else None,
                        "title": (r.candidate.judgement.title if r.candidate.judgement else ""),
                        "range": [r.candidate.range.start_s, r.candidate.range.end_s],
                        "reason": reasons.get(r.candidate.id, ""),
                        "best_fit": want,
                    }
                )
                if i < TAKE:  # the run's top moments: best fit + one complement style
                    for style in dict.fromkeys((want, next(s for s in STYLES if s != want))):
                        plan.setdefault(style, []).append(r.candidate.id)
            manifest["projects"][pid] = {"name": name, "selected": entries}
            slug = game_of(name)
            game = GAMES[slug]["name"] if slug else None
            cut = ", ".join(f"{len(ids)} x {style}" for style, ids in plan.items())
            print(f"\n== {name}: {len(selected)} selected, cutting {cut}", flush=True)
            for style, ids in plan.items():
                # one export folder per (project, style): two runs' files can never
                # share a name in here, whatever the ranks and titles come out as
                batch = STAGING / f"{pid[:8]}_{style}"
                clips = engine.clips.generate(
                    pid,
                    TOP,
                    None,
                    False,
                    AspectRatio.VERTICAL,
                    None,
                    True,
                    style,
                    game,
                    None,
                    None,
                    only=ids,
                )
                if len(clips) != len(ids):
                    raise SystemExit(f"generate returned {len(clips)} clip(s), expected {len(ids)}")
                jobs = engine.clips.render(clips, batch)
                for clip, job in zip(clips, jobs, strict=True):
                    done = wait_job(engine, job.id, f"{style} rank {clip.rank} {clip.title[:30]}")
                    result = done.result or {}
                    if done.status is not JobStatus.SUCCEEDED:
                        failed += 1
                        print(f"    FAILED: {done.error}", flush=True)
                    exported = result.get("exported")
                    if exported and Path(exported).is_file():
                        # unique name in the staging folder (rank+title can repeat across runs)
                        moment = clip.candidate_id or clip.id
                        target = STAGING / f"{pid[:8]}_{moment[:8]}_{style}.mp4"
                        Path(exported).rename(target)
                        sidecar = Path(exported).with_suffix(".txt")
                        if sidecar.is_file():
                            sidecar.rename(target.with_suffix(".txt"))
                        exported = str(target)
                    manifest["clips"].append(
                        {
                            "project_id": pid,
                            "project": name,
                            "moment_id": clip.candidate_id,
                            "clip_id": clip.id,
                            "style": style,
                            "rank": clip.rank,
                            "title": clip.title,
                            "status": done.status.value,
                            "error": done.error,
                            "export": exported,
                            "duration_s": clip.duration_s,
                            "result": {k: result.get(k) for k in RESULT_KEYS},
                        }
                    )
                    # written after every clip, so an interrupted run still says
                    # exactly which clips made it out of the renderer
                    (STAGING / "manifest.json").write_text(
                        json.dumps(manifest, indent=2), encoding="utf-8"
                    )
    finally:
        engine.queue.stop()

    # The clip records die with the restore, so keep their final EDLs here.
    conn = sqlite3.connect(DB)
    for entry in manifest["clips"]:
        row = conn.execute("select edl from clips where id=?", (entry["clip_id"],)).fetchone()
        entry["edl"] = json.loads(row[0]) if row else None
    conn.close()
    (STAGING / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    ok = sum(1 for c in manifest["clips"] if c["status"] == "succeeded" and c["export"])
    print(f"\n{ok}/{len(manifest['clips'])} clips rendered -> {STAGING}", flush=True)
    if failed:
        print(f"{failed} job(s) failed; see manifest.json", flush=True)
    print("NEXT: run packet_restore.py (library restore), then packet_assemble.py", flush=True)
    return 0 if ok == len(manifest["clips"]) else 1


if __name__ == "__main__":
    sys.exit(main())
