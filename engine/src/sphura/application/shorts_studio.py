"""The Shorts Studio: one place that lists what a stream can become, makes what is picked and
holds every result, whichever engine made it."""

from __future__ import annotations

import contextlib
import logging
import threading
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from sphura.application.short_formats import GROUPS, Pick, Source, Stream, export_folder
from sphura.domain.errors import ConflictError, NotFoundError, SphuraError
from sphura.domain.models import Clip, JobType, ReviewItem, ReviewStatus, new_id

log = logging.getLogger(__name__)
SCAN_STARTS = 6  # the fight check has three steps; more starts than this means it keeps failing
DONE_SHOWN_S = 600.0  # a finished or failed request stays listed this long
# The states a person sees. "draft": cut and editable, never rendered
STATES = ("ready", "working", "draft", "exported", "rejected", "failed")
STATE_OF = {
    ReviewStatus.PROCESSING: "working",
    ReviewStatus.APPROVED: "working",
    ReviewStatus.READY: "ready",
    ReviewStatus.EXPORTED: "exported",
    ReviewStatus.PUBLISHED: "exported",
    ReviewStatus.REJECTED: "rejected",
    ReviewStatus.FAILED: "failed",
}


@dataclass(slots=True)
class Request:
    pick: Pick
    title: str
    format_name: str
    id: str = field(default_factory=new_id)
    status: str = "queued"  # queued | working | done | failed | cancelled
    step: str = ""
    error: str = ""
    clip_ids: list[str] = field(default_factory=list)
    reel_id: str = ""
    finished: float = 0.0
    scans: int = 0
    told: bool = False  # its failure was passed on
    analysed: str = ""  # the stream whose analysis this request started

    def view(self) -> dict[str, Any]:
        p = self.pick
        return {"id": self.id, "project_id": p.project_id, "format": p.format, "idea": p.idea,
                "title": self.title, "format_name": self.format_name, "status": self.status,
                "step": self.step, "error": self.error, "clip_ids": self.clip_ids,
                "reel_id": self.reel_id}  # fmt: skip


def _streams_of(clip: Clip) -> list[str]:
    """The streams a film is listed under: those it shows and the one it was asked for on."""
    f = clip.publish.get("film") or {}
    return [*(f.get("streams") or []), f.get("home") or ""]


class ShortsStudioService:
    def __init__(
        self, sources: list[Source], studio: Any, queries: Any, clips: Any, clip_repo: Any,
        reviews: Any, workflow: Any, reels: Any, films: Any = None,
    ) -> None:  # fmt: skip
        self._sources = {s.id: s for s in sources}
        self._studio, self._queries, self._clips = studio, queries, clips
        self._repo, self._reviews, self._workflow = clip_repo, reviews, workflow
        self._reels, self._films = reels, films
        self._lock = threading.Lock()
        self._wake = threading.Condition(self._lock)
        self._work: list[Request] = []
        self._thread: threading.Thread | None = None
        self.on_failed: Callable[[str], None] | None = None  # title of a Short not made
        self._scan: set[str] = set()  # streams whose boss-fight check you asked for

    # ------------------------------------------------------------ what can be made

    def _stream(self, project_id: str, seed: int) -> Stream:
        name = self._queries.project(project_id).name
        try:
            moments = self._queries.highlights(project_id)
        except NotFoundError:
            moments = []
        bible = None
        if moments:
            with contextlib.suppress(NotFoundError):
                bible = self._studio.bible(project_id)
        return Stream(project_id, name, seed, bible, moments, self._studio.ready(project_id))

    def catalog(self, project_id: str, seed: int = 0) -> dict[str, Any]:
        """Every format this stream can carry now, grouped, strongest first. Nothing starts."""
        s = self._stream(project_id, seed)
        if project_id in self._scan:
            if s.scanned:
                self._scan.discard(project_id)
            else:  # the check has several steps, each started when the one before is saved
                self._studio.scan(project_id)
        made = self._made(project_id)
        groups: dict[str, list[dict[str, Any]]] = {g: [] for g in GROUPS}
        for src in self._sources.values() if s.moments else []:
            try:
                found = src.formats(s)
            except Exception:  # one engine in trouble must not hide the others
                log.exception("the %s formats of %s failed", src.id, project_id)
                continue
            for f in found:
                if not f.ideas:
                    continue
                f.ideas.sort(key=lambda i: -i.score)
                fid = f"{src.id}:{f.id}"
                d = asdict(f)
                d["id"], d["best"] = fid, f.ideas[0].score
                for i in d["ideas"]:
                    i["made"] = made.get((fid, i["id"]), 0)
                groups.setdefault(f.group, []).append(d)
        for fs in groups.values():
            fs.sort(key=lambda d: -d["best"])
        return {
            "analysed": bool(s.moments), "scanned": s.scanned,
            "scanning": self._studio.scanning(project_id),
            "scan_progress": self._studio.scan_progress(project_id),
            "asset_id": s.bible.asset_id if s.bible else None,
            "groups": [{"id": g, "label": GROUPS.get(g, g.capitalize()), "formats": fs}
                       for g, fs in groups.items() if fs],
        }  # fmt: skip

    def preview(self, p: Pick) -> dict[str, Any]:
        """The parts of the recording a Short would use, before it is made."""
        source = self._sources.get(p.format.split(":", 1)[0])
        if source is None:
            raise NotFoundError("SPHURA can't make that kind of Short")
        return asdict(source.preview(self._stream(p.project_id, p.seed), p))

    def scan(self, project_id: str) -> None:
        """Find the boss fights, deaths and wins: asked for, never on its own."""
        self._scan.add(project_id)
        self._studio.scan(project_id)

    def _made(self, project_id: str) -> dict[tuple[str, str], int]:
        out: dict[tuple[str, str], int] = {}
        for c, _ in self._queries.all_clips(project_id):
            r = recipe_of(c)
            if r is not None:
                out[(r.format, r.idea)] = out.get((r.format, r.idea), 0) + 1
        return out

    # ------------------------------------------------------------ making

    def submit(self, picks: list[Pick], names: list[tuple[str, str]]) -> list[dict[str, Any]]:
        """Queue Shorts to make, one after another. names: (title, format name) of each."""
        for p in picks:
            self._queries.project(p.project_id)
            if p.format.split(":", 1)[0] not in self._sources:
                raise SphuraError("SPHURA can't make that kind of Short")
        new = [Request(p, t or "Short", f) for p, (t, f) in zip(picks, names, strict=True)]
        with self._lock:
            for r in new:
                same = [w for w in self._work if w.status in ("queued", "working")
                        and w.pick == r.pick]  # fmt: skip
                if not same:
                    self._work.append(r)
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(target=self._run, daemon=True, name="shorts-studio")
                self._thread.start()
            self._wake.notify_all()
        return self.requests()

    def requests(self, project_id: str | None = None) -> list[dict[str, Any]]:
        with self._lock:
            now = time.time()
            self._work = [w for w in self._work
                          if not w.finished or now - w.finished < DONE_SHOWN_S]  # fmt: skip
            return [w.view() for w in self._work
                    if project_id is None or w.pick.project_id == project_id]  # fmt: skip

    def drop(self, request_id: str) -> None:
        """Take a waiting request out of the line, or clear a finished one off the list."""
        with self._lock:
            w = next((w for w in self._work if w.id == request_id), None)
            if w is not None and w.status == "working":
                raise ConflictError("This Short is being cut right now")
            self._work = [x for x in self._work if x.id != request_id]

    def _run(self) -> None:
        while True:
            waiting = self._check_fights()
            self._tell_failed()
            with self._lock:
                w = next((w for w in self._work if w.status == "queued" and w.id not in waiting),
                         None)  # fmt: skip
                if w is None and waiting:
                    self._wake.wait(3)
                    continue
                if w is None:
                    if not self._wake.wait(30):
                        self._thread = None
                        return
                    continue
                w.status, w.step = "working", "starting"
            try:
                self._make(w)
                w.status = "done"
                w.step = w.step if w.step != "rendering" else ""
            except SphuraError as e:
                w.status, w.error = "failed", str(e)
            except Exception as e:
                log.exception("making %s failed", w.pick.format)
                w.status, w.error = "failed", str(e) or type(e).__name__
            w.finished = time.time()

    def _tell_failed(self) -> None:
        with self._lock:
            new = [w for w in self._work if w.status == "failed" and not w.told]
            for w in new:
                w.told = True
        if self.on_failed is not None:
            for w in new:
                self.on_failed(w.title)

    def _check_fights(self) -> set[str]:
        """Trends and films tell real deaths and wins. One asked for on a stream that wasn't
        read yet waits here while that runs; other Shorts go first. Returns who is waiting."""
        with self._lock:
            asked = [w for w in self._work if w.status == "queued"
                     and w.pick.format.startswith(("trend:", "film:"))]  # fmt: skip
        waiting: set[str] = set()
        for w in asked:
            pid = w.pick.project_id
            if w.pick.format.startswith("film:"):
                try:
                    need = self._films.waiting_for(pid, w.pick.options)
                except SphuraError as e:
                    w.status, w.error, w.finished = "failed", str(e), time.time()
                    continue
                if need is None:
                    continue
                if need[1] == "analysis":
                    if self._analyse(w, need[0]):
                        waiting.add(w.id)
                    continue
                if pid != need[0]:
                    pid = need[0]
            elif self._studio.ready(pid):
                continue
            if self._studio.scanning(pid) is None:
                w.scans += 1
                if w.scans > SCAN_STARTS:
                    w.status, w.error = "failed", "The boss fights of this stream couldn't be read"
                    w.finished = time.time()
                    continue
                self._studio.scan(pid)
            at = self._studio.scan_progress(pid)
            w.step = "Finding the boss fights first"
            if at:
                w.step += f": step {at['step']} of {at['steps']}, {round(at['progress'] * 100)}%"
            waiting.add(w.id)
        return waiting

    def _analyse(self, w: Request, project_id: str) -> bool:
        """Keeps the analysis of a stream a film needs going; False when it failed."""
        jobs = [j for j in self._queries.jobs(project_id) if j.type == JobType.ANALYZE]
        job = max(jobs, key=lambda j: j.created_at, default=None)
        if w.analysed == project_id and job is not None and job.status.is_terminal:
            w.status, w.finished = "failed", time.time()
            w.error = job.error or "This stream has no moments SPHURA could use"
            return False
        if w.analysed != project_id:
            job, w.analysed = self._films.analyse(project_id), project_id
        name = self._queries.project(project_id).name
        w.step = f"Reading {name} first"
        if job is not None and job.progress:
            w.step += f": {round(job.progress * 100)}%"
        return True

    def _make(self, w: Request) -> None:
        p = w.pick
        source, fid = p.format.split(":", 1)
        if source == "trend":
            can = self._sources[source].formats(self._stream(p.project_id, p.seed))
            if not any(f.id == fid for f in can):
                raise SphuraError("There are too few usable moments on this stream for a script")
        made = self._sources[source].make(p, lambda s: setattr(w, "step", s))
        w.reel_id, w.step = made.reel_id, made.note
        name = self._queries.project(p.project_id).name
        for clip in made.clips:
            one = len(made.clips) == 1
            clip.publish = {**clip.publish, "made_by": {
                "format": p.format, "idea": p.idea if one else clip.candidate_id or p.idea,
                "name": w.format_name, "options": p.options, "seed": p.seed}}  # fmt: skip
            clip.publish["take"] = self._take(clip)
            self._repo.save(clip)
            w.clip_ids.append(clip.id)
            jobs = []
            if not made.rendered:  # rendered for review; approving puts it in your folder
                w.step = "rendering"
                folder = export_folder(name, made.folder, clip.style)
                jobs = self._clips.render([clip], folder)
            self._workflow.track([clip], jobs)

    def _take(self, clip: Clip) -> int:
        """Which version of the same title this is, so their files keep different names."""
        if clip.candidate_id:
            return 1
        clips = [c for c, _ in self._queries.all_clips(clip.project_id)]
        same = [int(c.publish.get("take") or 1) for c in clips
                if c.id != clip.id and c.title == clip.title and not c.candidate_id]  # fmt: skip
        return max(same, default=0) + 1

    def again(self, clip_id: str) -> list[dict[str, Any]]:
        """Another version of a Short: the same idea with a different take. The first stays."""
        clip = self._clip(clip_id)
        p = recipe_of(clip)
        if p is None:
            raise SphuraError("This Short was cut by hand. Open it in the editor to change it.")
        if p.format.startswith("plan:"):
            plan = clip.publish.get("plan") or {}
            versions = self._versions(p)
            if len(versions) < 2:
                raise SphuraError("This moment has only one version. Change it in the editor.")
            at = versions.index(plan["variant"]) if plan.get("variant") in versions else -1
            p.options = {**p.options, "version": versions[(at + 1) % len(versions)]}
        elif p.format.split(":")[0] in ("trend", "studio", "film"):
            made = [recipe_of(c) for c, _, _ in self._repo.shelf(None if self._of_film(clip) else
                                                                 p.project_id)]  # fmt: skip
            taken = [r.seed for r in made if r and (r.format, r.idea) == (p.format, p.idea)]
            p.seed = max(taken, default=p.seed) + 1
            if p.options.get("from_clip"):  # a new take of the wish, not of the edit before it
                wish = f"{p.options.get('prompt', '')}\n{p.options.get('change', '')}".strip()
                p.options = {k: v for k, v in p.options.items() if k not in ("from_clip", "change")}
                p.options["prompt"] = wish
        else:
            raise SphuraError("This kind has one version per moment. Change it in the editor.")
        by = clip.publish.get("made_by") or {}
        return self.submit([p], [(clip.title, str(by.get("name") or "New version"))])

    @staticmethod
    def _of_film(clip: Clip) -> bool:
        return isinstance(clip.publish.get("film"), dict)

    def change(self, clip_id: str, words: str) -> list[dict[str, Any]]:
        """A new version of a Short made from a prompt, changed the way `words` ask. The first
        stays."""
        clip = self._clip(clip_id)
        p = recipe_of(clip)
        if p is None or not self._of_film(clip):
            raise SphuraError("Only a Short made from a prompt can be changed with words")
        if not words.strip():
            raise SphuraError("Say what should change")
        p.options = {**p.options, "from_clip": clip_id, "change": words.strip()}
        return self.submit([p], [(clip.title, "Your idea")])

    def _versions(self, p: Pick) -> list[str]:
        s = self._stream(p.project_id, 0)
        src, fid = p.format.split(":", 1)
        for f in self._sources[src].formats(s):
            if f.id == fid:
                return next((i.versions for i in f.ideas if i.id == p.idea), [])
        return []

    # ------------------------------------------------------------ results

    def results(
        self, project_id: str | None = None
    ) -> list[tuple[Clip, str | None, ReviewItem | None, str, str]]:
        """Every Short, newest first: (clip, its rendered file, review entry, state,
        when it was made)."""
        if project_id is None:
            hidden = set(self._reels.hidden_projects())
        else:
            self._queries.project(project_id)
            hidden = set()
        items = {i.clip_id: i for i in self._reviews.list(project_id=project_id, limit=100_000)
                 if i.clip_id}  # fmt: skip
        out = []
        rows = self._repo.shelf(project_id)
        if project_id is not None:  # a film of several streams is listed under each of them
            have = {c.id for c, _, _ in rows}
            rows += [r for r in self._repo.shelf(None) if r[0].id not in have
                     and project_id in _streams_of(r[0])]
            rows.sort(key=lambda r: r[2], reverse=True)
            items |= {i.clip_id: i for c, _, _ in rows if c.id not in have
                      and (i := self._reviews.get_by_clip(c.id)) is not None}  # fmt: skip
        for clip, path, made_at in rows:
            item = items.get(clip.id)
            if clip.project_id in hidden or (clip.publish.get("opened") and not path):
                continue  # parts of a reel, or a video you only opened in the editor
            state = STATE_OF.get(item.status) if item else None
            if state is None:
                state = "ready" if path and Path(path).is_file() else "draft"
            out.append((clip, path, item, state, made_at))
        return out

    def approve(self, clip_id: str) -> ReviewItem:
        """Yes to this Short: it is rendered if needed and put in your Shorts folder."""
        clip = self._clip(clip_id)
        item = self._item(clip)
        if item.status in (ReviewStatus.REJECTED, ReviewStatus.FAILED):
            self._reviews.transition(item.id, (item.status,), status=ReviewStatus.READY,
                                     stage="edited", error=None, rejected_at=None)  # fmt: skip
        done: ReviewItem = self._workflow.approve(item.id)
        return done

    def reject(self, clip_id: str) -> ReviewItem:
        done: ReviewItem = self._workflow.reject(self._item(self._clip(clip_id)).id)
        return done

    def reopen(self, clip_id: str) -> ReviewItem:
        done: ReviewItem = self._workflow.reopen(self._item(self._clip(clip_id)).id)
        return done

    def _clip(self, clip_id: str) -> Clip:
        c: Clip | None = self._repo.get(clip_id)
        if c is None:
            raise NotFoundError("this Short no longer exists")
        return c

    def _item(self, clip: Clip) -> ReviewItem:
        item: ReviewItem | None = self._reviews.get_by_clip(clip.id)
        if item is None:
            item = ReviewItem(project_id=clip.project_id, clip_id=clip.id, title=clip.title,
                              candidate_id=clip.candidate_id, style=clip.style,
                              status=ReviewStatus.READY, stage="edited",
                              clip_version=clip.version)  # fmt: skip
            self._reviews.add(item)
        elif item.status is ReviewStatus.PROCESSING:
            raise ConflictError("This Short is still being made")
        return item


def recipe_of(clip: Clip) -> Pick | None:
    """How a Short was made, also for those made before the Shorts Studio existed."""
    p, pid = clip.publish, clip.project_id
    if isinstance(p.get("film"), dict):
        pid = str(p["film"].get("home") or pid)  # not the footage gathered for it
    if by := p.get("made_by"):
        return Pick(pid, by["format"], by["idea"], dict(by.get("options") or {}),
                    int(by.get("seed") or 0))  # fmt: skip
    if st := p.get("studio"):
        key = str(st.get("key") or "")
        seed = int(st.get("seed") or 0)
        if key.startswith("trend:"):
            form = key.split(":", 1)[1]
            return Pick(pid, f"trend:{form}", form, {}, seed)
        base = key.rsplit("_", 1)[0] if key.rsplit("_", 1)[-1].isdigit() else key
        return Pick(pid, f"studio:{base}", key, {}, seed) if key else None
    if (pl := p.get("plan")) and pl.get("format"):
        return Pick(pid, f"plan:{pl['format']}", str(pl.get("story") or ""),
                    {"version": pl.get("variant")})  # fmt: skip
    if (t := p.get("trend")) and t.get("format") and clip.candidate_id:
        return Pick(pid, f"top:{t['format']}", clip.candidate_id)
    if clip.candidate_id and not clip.candidate_id.startswith(("lore:", "kept:")):
        return Pick(pid, f"style:{clip.style}", clip.candidate_id)
    return None
