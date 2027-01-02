"""Composition root: the only place that knows which adapters implement which ports."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path

from sphura.application.analytics import AnalyticsService
from sphura.application.analyze import AnalysisService, AnalyzeHandler
from sphura.application.automake import AutoMakeService
from sphura.application.boss_videos import BossVideoService
from sphura.application.channel_watch import ChannelWatcher
from sphura.application.clips import ClipService, RenderHandler
from sphura.application.direction import DirectorService
from sphura.application.downloads import DownloadManager
from sphura.application.events import EventService
from sphura.application.feedback import FeedbackService
from sphura.application.filmgather import Watcher
from sphura.application.filmmaker import FilmService
from sphura.application.found_files import FoundAssets
from sphura.application.hud import HudService
from sphura.application.ingest import ChecksumHandler, IngestService
from sphura.application.lore import LoreIndexHandler, LoreService
from sphura.application.lore_script import LoreScriptService
from sphura.application.phone import PhoneService
from sphura.application.publish import PublishService
from sphura.application.queries import QueryService
from sphura.application.reactions import FORMAT as REACTION
from sphura.application.reactions import ReactionService
from sphura.application.reels import ReelService
from sphura.application.research import ResearchService
from sphura.application.screens import ScreenService
from sphura.application.short_formats import Pick, all_sources
from sphura.application.shortcheck import ShortCheckService
from sphura.application.shorts_studio import ShortsStudioService
from sphura.application.stages import StageService
from sphura.application.stickers import StickerService
from sphura.application.storage import StorageService, build_references
from sphura.application.studio import StudioService
from sphura.application.superres import SuperResService
from sphura.application.trend_radar import TrendRadarService
from sphura.application.trending import TrendingService
from sphura.application.viral import ViralIntelService
from sphura.application.voice_bench import VoiceBenchService
from sphura.application.voice_intel import VoiceIntelService
from sphura.application.voice_qa import VoiceQAService
from sphura.application.voiceover import VoiceoverService
from sphura.application.workflow import WorkflowService
from sphura.config import Settings, default_data_dir
from sphura.domain.models import JobType, MediaAsset
from sphura.infrastructure.ai.accel import WhisperAccelChecker
from sphura.infrastructure.ai.acestep import AceStep
from sphura.infrastructure.ai.acestep import default_root as default_acestep_root
from sphura.infrastructure.ai.anthropic import AnthropicProvider
from sphura.infrastructure.ai.http import post_json
from sphura.infrastructure.ai.ollama import OllamaProvider
from sphura.infrastructure.ai.people import YoloxPeopleDetector
from sphura.infrastructure.ai.qwen_voice import QwenVoice
from sphura.infrastructure.ai.speaker import SpeakerEmbedder
from sphura.infrastructure.ai.superres import SuperResEngine
from sphura.infrastructure.ai.voice import KokoroVoice
from sphura.infrastructure.ai.whisper import FasterWhisperProvider
from sphura.infrastructure.events.bus import InProcessEventBus
from sphura.infrastructure.media.ffmpeg.audio import FFmpegAudioExtractor
from sphura.infrastructure.media.ffmpeg.bossvideo import BossVideoFiles
from sphura.infrastructure.media.ffmpeg.compile import FFmpegReelCompiler
from sphura.infrastructure.media.ffmpeg.frames import FFmpegFrameDecoder
from sphura.infrastructure.media.ffmpeg.gray import GrayFrameSampler
from sphura.infrastructure.media.ffmpeg.measure import VideoMeter
from sphura.infrastructure.media.ffmpeg.music import MusicLibrary
from sphura.infrastructure.media.ffmpeg.probe import FfprobeMediaProbe
from sphura.infrastructure.media.ffmpeg.render import FFmpegRenderer
from sphura.infrastructure.media.ffmpeg.stills import FFmpegFrameSampler, polish_wav, retime_wav
from sphura.infrastructure.media.ffmpeg.stitch import stitch
from sphura.infrastructure.media.ffmpeg.thumbs import ThumbMaker
from sphura.infrastructure.media.ffmpeg.toolchain import FFmpegToolchain
from sphura.infrastructure.media.sniff import MagicBytesSniffer
from sphura.infrastructure.media.ytdlp import YouTubeImporter
from sphura.infrastructure.persistence.sqlite.db import SqliteDatabase
from sphura.infrastructure.persistence.sqlite.downloads import (
    Download,
    SqliteDownloadRepository,
)
from sphura.infrastructure.persistence.sqlite.lore import SqliteLoreRepository
from sphura.infrastructure.persistence.sqlite.publish import SqlitePublishRepository
from sphura.infrastructure.persistence.sqlite.reels import SqliteReelRepository
from sphura.infrastructure.persistence.sqlite.repositories import (
    SqliteCandidateRepository,
    SqliteClipRepository,
    SqliteFeedbackRepository,
    SqliteJobRepository,
    SqliteMediaAssetRepository,
    SqliteProjectRepository,
)
from sphura.infrastructure.persistence.sqlite.research import SqliteResearchRepository
from sphura.infrastructure.persistence.sqlite.reviews import (
    SqliteReviewRepository,
    SqliteWorkflowRepository,
)
from sphura.infrastructure.persistence.sqlite.voice import SqliteVoiceRepository
from sphura.infrastructure.queue.local_queue import LocalJobQueue
from sphura.infrastructure.storage.local import LocalSourceReader, LocalWorkspaceStorage
from sphura.migrate import migrate_legacy
from sphura.pipeline.compare import CompareStage
from sphura.pipeline.judge import CAST, JudgeStage
from sphura.pipeline.lore import GAMES, game_of
from sphura.pipeline.signals import SignalsStage
from sphura.pipeline.stages import ExtractAudioStage, TranscribeStage
from sphura.pipeline.story_windows import StoryHints, title_terms
from sphura.ports.ai import LLMProvider

log = logging.getLogger(__name__)


@dataclass(slots=True)
class LocalEngine:
    settings: Settings
    events: InProcessEventBus
    queue: LocalJobQueue
    toolchain: FFmpegToolchain
    probe: FfprobeMediaProbe
    whisper: FasterWhisperProvider
    accel: WhisperAccelChecker
    llm: LLMProvider | None
    ingest: IngestService
    analysis: AnalysisService
    clips: ClipService
    shortcheck: ShortCheckService
    feedback: FeedbackService
    queries: QueryService
    sampler: FFmpegFrameSampler
    storage: LocalWorkspaceStorage
    music: MusicLibrary
    downloads: DownloadManager
    channel_watch: ChannelWatcher
    ai_music: AceStep
    reels: ReelService
    studio: StudioService
    radar: TrendRadarService
    films: FilmService
    shorts: ShortsStudioService
    director: DirectorService
    research: ResearchService
    viral: ViralIntelService
    stickers: StickerService
    super_res: SuperResService
    screens: ScreenService
    trending: TrendingService
    voiceover: VoiceoverService
    lore: LoreService
    lore_scripts: LoreScriptService
    voice_intel: VoiceIntelService
    voice_qa: VoiceQAService
    voice_bench: VoiceBenchService
    boss_videos: BossVideoService
    reactions: ReactionService
    storage_manager: StorageService
    publish: PublishService
    analytics: AnalyticsService
    automake: AutoMakeService
    phone: PhoneService
    workflows: SqliteWorkflowRepository
    reviews: SqliteReviewRepository
    workflow: WorkflowService

    def start(self) -> None:
        self.queue.start()
        self.downloads.start()
        self.channel_watch.start()
        self.reels.start()
        self.publish.start()
        self.analytics.start()
        try:
            self.workflow.backfill()
        except Exception:
            log.exception("could not import existing Shorts into the Review Queue")
        self.workflow.start()

    def stop(self) -> None:
        self.workflow.stop()
        self.publish.stop()
        self.analytics.stop()
        self.reels.stop()
        self.channel_watch.stop()
        self.downloads.stop()
        self.ai_music.stop()
        self.voiceover.stop()
        self.queue.stop()


def build_local_engine(settings: Settings) -> LocalEngine:
    settings = migrate_legacy(settings, default_data_dir())
    db = SqliteDatabase(settings.db_path)
    projects = SqliteProjectRepository(db)
    jobs = SqliteJobRepository(db)
    reader = LocalSourceReader()
    assets = FoundAssets(SqliteMediaAssetRepository(db), reader)
    storage = LocalWorkspaceStorage(settings.workspace_dir)
    events = InProcessEventBus()
    toolchain = FFmpegToolchain(settings.ffmpeg_dir, cache_path=settings.data_dir / "hardware.json")
    probe = FfprobeMediaProbe(toolchain)

    queue = LocalJobQueue(jobs, events, workers=settings.workers)
    queue.register(JobType.CHECKSUM, ChecksumHandler(assets, reader))

    candidates = SqliteCandidateRepository(db)
    llm = build_llm(settings)
    sampler = FFmpegFrameSampler(toolchain)
    judge = JudgeStage(llm, sampler, storage)
    accel = WhisperAccelChecker(
        settings.models_dir / "whisper", settings.data_dir / "whisper_accel.json"
    )
    whisper = FasterWhisperProvider(
        settings.whisper_model, settings.models_dir / "whisper", settings.whisper_device, accel
    )
    extract_stage = ExtractAudioStage(FFmpegAudioExtractor(toolchain), storage)
    transcribe_stage = TranscribeStage(whisper, storage)
    signals_stage = SignalsStage(FFmpegFrameDecoder(toolchain), storage)
    analyze_handler = AnalyzeHandler(
        assets,
        storage,
        extract_stage,
        transcribe_stage,
        signals_stage,
        judge,
        CompareStage(llm, sampler, storage),
        candidates,
        lambda asset: story_hints(projects, SqliteLoreRepository(db), asset),
    )
    queue.register(JobType.ANALYZE, analyze_handler)

    clip_repo = SqliteClipRepository(db)
    stickers = StickerService(settings.data_dir)
    people = YoloxPeopleDetector(settings.models_dir / "people")
    qwen_voice = QwenVoice(default_acestep_root().parent / "qwen-tts", default_acestep_root())
    super_res = SuperResService(
        clip_repo,
        assets,
        storage,
        SuperResEngine(
            settings.models_dir / "superres",
            default_acestep_root().parent / "superres",
            qwen_voice,
            toolchain,
        ),
        settings.data_dir,
    )
    queue.register(
        JobType.RENDER,
        RenderHandler(
            clip_repo,
            assets,
            storage,
            FFmpegRenderer(toolchain, stickers.logo),
            FFmpegFrameDecoder(toolchain),
            people,
            super_res.prepare,
        ),
    )
    feedback_repo = SqliteFeedbackRepository(db)
    queries = QueryService(projects, assets, jobs, storage, candidates, clip_repo, feedback_repo)
    music = MusicLibrary(
        settings.music_dir,
        toolchain,
        settings.data_dir / "music_cache.json",
        settings.data_dir / "music_folders.json",
    )
    ai_music = AceStep(default_acestep_root())
    ingest = IngestService(projects, assets, reader, storage, MagicBytesSniffer(), probe, queue)
    analysis = AnalysisService(projects, assets, jobs, queue, storage)
    stages = StageService(assets, storage, FFmpegFrameDecoder(toolchain))
    screen_events = EventService(
        assets, storage, FFmpegFrameDecoder(toolchain), queries.candidates, stages.eyes
    )
    queries.events_stats = screen_events.stats_of
    clips = ClipService(
        queries,
        clip_repo,
        queue,
        assets,
        storage,
        music.tracks,
        llm,
        lambda uri, times: sampler.sample(uri, times, 640),
        ai_music,
        music.analyze,
        music.envelope,
        HudService(assets, storage, GrayFrameSampler(toolchain)).caption_y,
        screen_events.ensure,
        screen_events.cached,
    )

    research = ResearchService(SqliteResearchRepository(db), settings.data_dir)

    def storage_places() -> list[tuple[Path, str, str]]:
        """Every folder SPHURA writes to or reads from: (folder, label, category)."""
        ds = downloads.settings()
        out = [(settings.data_dir, "SPHURA data", "data"),
               (Path.home() / "Videos" / "SPHURA", "Exported Shorts", "exports")]  # fmt: skip
        folders = dict.fromkeys([ds.folder, *ds.previous_folders])
        out += [(Path(f), "Downloads", "downloads") for f in folders]
        out += [(default_acestep_root().parent, "AI engines", "models"),
                (settings.music_dir, "Music library", "music_lib")]  # fmt: skip
        return out

    downloads = DownloadManager(
        SqliteDownloadRepository(db),
        YouTubeImporter(settings.data_dir / "tools", toolchain.ffmpeg),
        probe,
        ingest,
        analysis,
        queries,
        settings.data_dir,
        lambda uri, times, width: sampler.sample(uri, times, width),
    )
    viral = ViralIntelService(
        settings.data_dir,
        storage,
        probe,
        extract_stage,
        transcribe_stage,
        signals_stage,
        FFmpegFrameDecoder(toolchain),
        downloads,
    )
    clips.viral = viral.targets_for
    clips.stage = stages.canvas
    lore_repo = SqliteLoreRepository(db)
    queue.register(
        JobType.LORE_INDEX,
        LoreIndexHandler(
            assets,
            storage,
            extract_stage,
            transcribe_stage,
            lambda uri, times, width: sampler.sample(uri, times, width),
            llm,
            lore_repo,
            queries,
        ),
    )
    voice_intel = VoiceIntelService(SqliteVoiceRepository(db), queries, lore_repo, llm)
    lore = LoreService(
        lore_repo,
        queries,
        assets,
        queue,
        downloads,
        research,
        llm,
        lambda uri, times, width: sampler.sample(uri, times, width),
        settings.data_dir,
    )
    kokoro = KokoroVoice(settings.models_dir / "kokoro")
    voiceover = VoiceoverService(
        clip_repo,
        queries,
        storage,
        llm,
        kokoro,
        qwen_voice,
        settings.data_dir / "voice_cache",
        clips.frames_at,
        voice_intel,
        lambda path, speed: retime_wav(toolchain.ffmpeg, path, speed),
        lambda path, mode: polish_wav(toolchain.ffmpeg, path, mode),
    )
    clips.on_replan = voiceover.reanchor
    voice_qa = VoiceQAService(voiceover, voice_intel, whisper, SpeakerEmbedder(settings.models_dir),
                              settings.data_dir / "voice_reports")  # fmt: skip
    reels = ReelService(
        SqliteReelRepository(db),
        ingest,
        analysis,
        queries,
        queue,
        assets,
        clips,
        FFmpegRenderer(toolchain, stickers.logo),
        FFmpegReelCompiler(toolchain),
        FFmpegFrameDecoder(toolchain),
        probe,
        lambda uri, times, width: sampler.sample(uri, times, width),
        llm,
        settings.data_dir,
        people,
        screen_events,
    )
    shortcheck = ShortCheckService(
        clips,
        queries,
        VideoMeter(toolchain),
        GrayFrameSampler(toolchain),
        lambda uri, times: sampler.sample(uri, times, 720),
    )
    director = DirectorService(clips, shortcheck, clip_repo, assets)
    studio = StudioService(
        queries, assets, screen_events, clips, llm, director.budget, voiceover,
        settings.data_dir / "trend_sounds",
    )  # fmt: skip
    radar = TrendRadarService(settings.data_dir, research, studio, llm)
    automake = AutoMakeService(settings.data_dir, clips, queries)
    publish = PublishService(
        SqlitePublishRepository(db),
        settings.data_dir,
        clips,
        clip_repo,
        reels,
        probe,
        lambda uri, times, width: sampler.sample(uri, times, width),
        ThumbMaker(toolchain),
    )
    workflow_repo = SqliteWorkflowRepository(db)
    review_repo = SqliteReviewRepository(db)
    workflow = WorkflowService(
        ingest,
        analysis,
        queries,
        jobs,
        workflow_repo,
        review_repo,
        clips,
        clip_repo,
        publish,
    )

    lore_scripts = LoreScriptService(
        lore_repo,
        llm,
        settings.data_dir / "lore" / "scripts",
        voiceover,
        clips,
        clip_repo,
        assets,
        queries,
        lambda parts, out, w, h, fps: stitch(toolchain.ffmpeg, parts, out, w, h, fps),
        ingest,
    )
    trending = TrendingService(queries, clips, research, llm)
    films = FilmService(
        queries,
        assets,
        studio,
        clips,
        clip_repo,
        stages,
        Watcher(
            FFmpegFrameDecoder(toolchain), sampler.sample, clips.sound_of, llm,
            settings.data_dir / "films" / "seen",
        ),
        llm,
        ingest,
        lambda parts, out, w, h, fps: stitch(toolchain.ffmpeg, parts, out, w, h, fps, fine=True),
        analysis,
        settings.data_dir / "films",
    )  # fmt: skip
    video_files = BossVideoFiles(toolchain)
    reactions = ReactionService(
        settings.data_dir, queries, screen_events, clips, clip_repo, stages, video_files,
        sampler.sample, llm,
    )  # fmt: skip
    sources = all_sources(
        radar=radar, studio=studio, clips=clips, queries=queries, research=research,
        trending=trending, voiceover=voiceover, workflow=workflow, reels=reels,
        lore_scripts=lore_scripts, films=films, reactions=reactions,
    )  # fmt: skip
    shorts = ShortsStudioService(
        sources, studio, queries, clips, clip_repo, review_repo, workflow, reels, films
    )

    def make_reactions(rows: list[tuple[str, str, str]]) -> None:
        shorts.submit([Pick(pid, REACTION, key) for pid, key, _ in rows],
                      [(quote, "Your reactions") for _, _, quote in rows])  # fmt: skip

    reactions.submit = make_reactions

    phone = PhoneService(
        settings.data_dir,
        jobs,
        queries,
        lambda url, body, tries: post_json(url, body, None, 15.0, tries),
    )
    events.subscribe(phone.on_job)
    screen_events.on_found = phone.fights_found
    shorts.on_failed = phone.short_failed
    boss_videos = BossVideoService(
        settings.data_dir / "boss_videos",
        queries,
        assets,
        storage,
        stages,
        video_files,
        sampler.sample,
        llm,
    )
    boss_videos.on_done = phone.video_done

    def after_analysis(project_id: str) -> None:
        automake.after_analysis(project_id)
        workflow.wake()

    analyze_handler.after = after_analysis

    if settings.workflows:

        def start_download_workflow(d: Download) -> None:
            # Import VOD -> YouTube: the download finishing is the import.
            if not d.file_path:
                raise RuntimeError("the downloaded file is missing")
            only = {"make": False} if d.workflow == 2 else None
            run = workflow.start_run(d.file_path, project_name=d.title, options=only)
            downloads.attach_project(d.id, run.project_id)

        downloads.workflow_start = start_download_workflow

    return LocalEngine(
        settings=settings,
        events=events,
        queue=queue,
        toolchain=toolchain,
        probe=probe,
        whisper=whisper,
        accel=accel,
        llm=llm,
        ingest=ingest,
        analysis=analysis,
        clips=clips,
        shortcheck=shortcheck,
        director=director,
        feedback=FeedbackService(clip_repo, candidates, feedback_repo),
        queries=queries,
        sampler=sampler,
        storage=storage,
        music=music,
        ai_music=ai_music,
        downloads=downloads,
        channel_watch=ChannelWatcher(downloads, settings.data_dir),
        reels=reels,
        studio=studio,
        radar=radar,
        films=films,
        shorts=shorts,
        publish=publish,
        analytics=AnalyticsService(publish, clips),
        automake=automake,
        phone=phone,
        workflows=workflow_repo,
        reviews=review_repo,
        workflow=workflow,
        research=research,
        viral=viral,
        stickers=stickers,
        super_res=super_res,
        screens=ScreenService(
            settings.data_dir,
            toolchain,
            llm,
            lambda uri, times: sampler.sample(uri, times, 2560),
            clips.screen_context,
        ),
        lore=lore,
        lore_scripts=lore_scripts,
        trending=trending,
        voiceover=voiceover,
        voice_qa=voice_qa,
        voice_bench=VoiceBenchService(
            voiceover,
            voice_intel,
            voice_qa,
            {"kokoro": kokoro, "qwen": qwen_voice},
            settings.data_dir / "voice_bench",
        ),
        voice_intel=voice_intel,
        boss_videos=boss_videos,
        reactions=reactions,
        storage_manager=StorageService(
            settings,
            lambda: [(p, lab) for p, lab, _ in storage_places() if p.is_dir()],
            lambda: build_references(
                queries,
                SqliteDownloadRepository(db),
                SqliteReelRepository(db),
                [(p, cat) for p, _, cat in storage_places()],
                clips.draft_file,
            ),
        ),
    )


def story_hints(projects: SqliteProjectRepository, lore: SqliteLoreRepository,
                asset: MediaAsset) -> StoryHints:  # fmt: skip
    """The episode title, the game's cast and the cutscenes Lore Studio indexed, if any."""
    p = projects.get(asset.project_id)
    title = p.name if p else ""
    game = game_of(title) or ""
    cast = frozenset(GAMES.get(game, {}).get("cast") or CAST)
    cuts = tuple((float(sc["start_s"]), float(sc["end_s"])) for sc in lore.scenes(asset_id=asset.id)
                 if sc.get("kind") == "cinematic")  # fmt: skip
    return StoryHints(title, title_terms(title), cast, cuts)


def build_llm(settings: Settings) -> LLMProvider | None:
    """Pick the AI judge. Cloud is only used when a key is configured, never implicitly."""
    choice = settings.ai_provider
    if choice in ("auto", "anthropic") and settings.anthropic_api_key:
        return AnthropicProvider(settings.anthropic_api_key, settings.anthropic_model)
    if choice in ("auto", "ollama"):
        ollama = OllamaProvider(settings.ollama_host, settings.ollama_model)
        if choice == "ollama" or ollama.available():
            return ollama
    return None
