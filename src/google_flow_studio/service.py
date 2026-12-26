"""Unified StudioService facade shared by HTTP API, MCP Server, and CLI."""

from __future__ import annotations

import time
import uuid
from pathlib import Path
from typing import Any

from google_flow_studio.adapters.base import (
    FlowAdapterProtocol,
    MusicAdapterProtocol,
    VoiceAdapterProtocol,
)
from google_flow_studio.adapters.browser import ChromeSessionManager
from google_flow_studio.adapters.flow_adapter import GFlowAdapter
from google_flow_studio.adapters.music_adapter import FlowMusicAdapter
from google_flow_studio.adapters.voice_adapter import EdgeVoiceAdapter
from google_flow_studio.config import StudioConfig
from google_flow_studio.core.assembler import FFmpegAssembler, VoiceoverClip
from google_flow_studio.core.fs import validate_safe_filename, validate_safe_id
from google_flow_studio.core.pipeline import PipelineRunner, load_storyboard_file
from google_flow_studio.core.queue import JobHandler, SerialJobQueue
from google_flow_studio.core.registry import AssetRegistry
from google_flow_studio.models import (
    AssembleRequest,
    CharacterSpec,
    ImageGenerateRequest,
    JobRecord,
    MusicGenerateRequest,
    PipelineRunRequest,
    StyleSpec,
    UsageReport,
    VideoGenerateRequest,
    VoiceGenerateRequest,
)


class StudioService:
    """Central runtime coordinator for all Google Flow Studio operations."""

    def __init__(
        self,
        config: StudioConfig | None = None,
        flow_adapter: FlowAdapterProtocol | None = None,
        music_adapter: MusicAdapterProtocol | None = None,
        voice_adapter: VoiceAdapterProtocol | None = None,
    ) -> None:
        self.config = config or StudioConfig()
        self.config.ensure_dirs()
        self.session_manager = ChromeSessionManager(self.config)
        self.registry = AssetRegistry(self.config.registry_path)
        self.queue = SerialJobQueue(self.config.jobs_dir)
        self.assembler = FFmpegAssembler(self.config)
        self.flow: FlowAdapterProtocol = flow_adapter or GFlowAdapter(self.config)
        self.music: MusicAdapterProtocol = music_adapter or FlowMusicAdapter(
            self.config, self.session_manager
        )
        self.voice: VoiceAdapterProtocol = voice_adapter or EdgeVoiceAdapter()
        self.pipeline = PipelineRunner(
            config=self.config,
            registry=self.registry,
            flow_adapter=self.flow,
            music_adapter=self.music,
            voice_adapter=self.voice,
            assembler=self.assembler,
        )

    def _resolve_target_dir(self, output_dir: str | None, subdir: str) -> Path:
        if output_dir:
            p = Path(output_dir)
            resolved = p if p.is_absolute() else (self.config.repo_root / p).resolve()
        else:
            resolved = (self.config.outputs_dir / subdir).resolve()
        resolved.mkdir(parents=True, exist_ok=True)
        return resolved

    async def health(self) -> dict[str, Any]:
        flow_h = await self.flow.health()
        music_h = await self.music.health()
        voice_h = await self.voice.health()
        return {
            "status": "ok",
            "repo_root": str(self.config.repo_root),
            "outputs_dir": str(self.config.outputs_dir),
            "ffmpeg_executable": self.config.ffmpeg_executable,
            "chrome_executable": self.config.chrome_executable,
            "adapters": {
                "flow": flow_h,
                "music": music_h,
                "voice": voice_h,
            },
            "registered_characters": len(self.registry.list_characters()),
            "registered_styles": len(self.registry.list_styles()),
        }

    async def get_credits(self) -> dict[str, Any]:
        flow_info: dict[str, Any] | None = None
        flow_getter = getattr(self.flow, "get_credits", None)
        if callable(flow_getter):
            res = await flow_getter()
            if isinstance(res, dict):
                flow_info = res

        music_info: dict[str, Any] | None = None
        music_getter = getattr(self.music, "get_credits", None)
        if callable(music_getter):
            res = await music_getter()
            if isinstance(res, dict):
                music_info = res

        music_payload: dict[str, Any] = (
            {"status": "ok", **music_info}
            if music_info is not None
            else {"status": "unavailable", "credits": None, "account": None}
        )

        if flow_info is not None:
            return {"status": "ok", **flow_info, "music": music_payload}
        return {
            "status": "ok" if music_info is not None else "unavailable",
            "credits": None,
            "profile": None,
            "account": music_info.get("account") if music_info else None,
            "music": music_payload,
        }

    def _with_usage(
        self,
        inner: JobHandler,
        *,
        track_flow_credits: bool = True,
        track_music_credits: bool = False,
    ) -> JobHandler:
        async def _wrapped(job: JobRecord, progress) -> dict[str, Any]:
            t0 = time.perf_counter()
            before_info: dict[str, Any] | None = None
            if track_flow_credits:
                getter = getattr(self.flow, "get_credits", None)
                if callable(getter):
                    before_info = await getter()

            music_before_info: dict[str, Any] | None = None
            if track_music_credits:
                music_getter = getattr(self.music, "get_credits", None)
                if callable(music_getter):
                    music_before_info = await music_getter()

            result: dict[str, Any] | None = None
            completed_ok = False
            try:
                result = await inner(job, progress)
                completed_ok = True
                return result
            finally:
                elapsed = round(time.perf_counter() - t0, 2)
                gen_count = 0
                hit_count = 0
                flow_called = track_flow_credits
                music_called = track_music_credits
                if isinstance(result, dict):
                    if isinstance(result.get("generated"), list):
                        gen_list = result["generated"]
                        gen_count = len(gen_list)
                        hit_count = len(result.get("cache_hits") or [])
                        flow_called = track_flow_credits and any(
                            str(k).startswith(("char:", "image:", "video:")) for k in gen_list
                        )
                        music_called = track_music_credits and any(
                            str(k).startswith(("audio:bgm", "music:")) for k in gen_list
                        )
                    elif completed_ok:
                        gen_count = 1

                after_info: dict[str, Any] | None = None
                if track_flow_credits and before_info is not None:
                    if not flow_called and completed_ok:
                        after_info = before_info
                    else:
                        getter = getattr(self.flow, "get_credits", None)
                        if callable(getter):
                            after_info = await getter()

                music_after_info: dict[str, Any] | None = None
                if track_music_credits and music_before_info is not None:
                    if not music_called and completed_ok:
                        music_after_info = music_before_info
                    else:
                        music_getter = getattr(self.music, "get_credits", None)
                        if callable(music_getter):
                            music_after_info = await music_getter()

                c_before = before_info.get("credits") if isinstance(before_info, dict) else None
                c_after = after_info.get("credits") if isinstance(after_info, dict) else None
                c_used: int | None = None
                if isinstance(c_before, int) and isinstance(c_after, int):
                    c_used = max(0, c_before - c_after)
                elif not track_flow_credits:
                    c_used = 0

                m_before = (
                    music_before_info.get("credits")
                    if isinstance(music_before_info, dict)
                    else None
                )
                m_after = (
                    music_after_info.get("credits")
                    if isinstance(music_after_info, dict)
                    else None
                )
                m_used: int | None = None
                if isinstance(m_before, int) and isinstance(m_after, int):
                    m_used = max(0, m_before - m_after)
                elif not track_music_credits:
                    m_used = 0

                ref_info = after_info or before_info or {}
                music_ref_info = music_after_info or music_before_info or {}
                account = (
                    ref_info.get("account")
                    if isinstance(ref_info, dict) and ref_info.get("account")
                    else (
                        music_ref_info.get("account")
                        if isinstance(music_ref_info, dict)
                        else None
                    )
                )
                usage = UsageReport(
                    elapsed_sec=elapsed,
                    credits_before=c_before,
                    credits_after=c_after,
                    credits_used=c_used,
                    music_credits_before=m_before,
                    music_credits_after=m_after,
                    music_credits_used=m_used,
                    profile=ref_info.get("profile") if isinstance(ref_info, dict) else None,
                    account=account,
                    generated_count=gen_count,
                    cache_hit_count=hit_count,
                )
                job.usage = usage
                if isinstance(result, dict):
                    result["usage"] = usage.model_dump()

        return _wrapped

    def open_chrome_for_login(self, urls: list[str] | None = None) -> dict[str, Any]:
        return self.session_manager.launch_chrome(urls=urls)

    async def close(self) -> None:
        await self.queue.stop()

    # ---- Registry ----

    def list_characters(self) -> list[CharacterSpec]:
        return self.registry.list_characters()

    def list_styles(self) -> list[StyleSpec]:
        return self.registry.list_styles()

    def upsert_style(self, style: StyleSpec) -> StyleSpec:
        return self.registry.upsert_style(style)

    async def submit_create_character(
        self,
        spec: CharacterSpec,
        wait: bool = False,
    ) -> JobRecord:
        validate_safe_id(spec.id, "character.id")
        if not spec.description.strip():
            raise ValueError("Character description cannot be empty.")
        if spec.reference_image and not Path(spec.reference_image).is_file():
            raise FileNotFoundError(f"Character reference_image not found: {spec.reference_image}")

        async def _handler(_job: JobRecord, progress) -> dict[str, Any]:
            progress(f"Creating consistent character '{spec.id}'")
            chars_dir = self._resolve_target_dir(None, "characters")
            res = await self.flow.create_character(
                character_id=spec.id,
                description=spec.description,
                output_dir=chars_dir,
                reference_image=Path(spec.reference_image) if spec.reference_image else None,
            )
            spec.reference_image = res["reference_image"]
            spec.flow_character_handle = res.get("flow_character_handle", f"@{spec.id}")
            saved = self.registry.upsert_character(spec)
            return saved.model_dump()

        tracked = self._with_usage(_handler, track_flow_credits=True)
        if wait:
            return await self.queue.run_and_wait("character", spec.model_dump(), tracked)
        return await self.queue.submit("character", spec.model_dump(), tracked)

    # ---- Atomic Generators ----

    async def submit_image(self, req: ImageGenerateRequest, wait: bool = False) -> JobRecord:
        if not req.prompt.strip():
            raise ValueError("Image prompt cannot be empty.")
        if req.filename is not None:
            validate_safe_filename(req.filename, "filename")
        if req.reference_image and not Path(req.reference_image).is_file():
            raise FileNotFoundError(f"Reference image not found: {req.reference_image}")

        async def _handler(_job: JobRecord, progress) -> dict[str, Any]:
            progress("Generating image via Google Flow")
            target_dir = self._resolve_target_dir(req.output_dir, "images")
            fname = req.filename or f"img_{uuid.uuid4().hex[:8]}.png"
            out_path = target_dir / fname
            style = self.registry.get_style(req.style_name) if req.style_name else None
            enriched_prompt, refs = self.registry.expand_prompt(
                req.prompt, style=style, character_ids=req.characters
            )
            if req.reference_image:
                resolved_ref = str(Path(req.reference_image).resolve())
                if resolved_ref not in refs:
                    refs.append(resolved_ref)
            produced = await self.flow.generate_image(
                prompt=enriched_prompt,
                output_path=out_path,
                aspect_ratio=req.aspect_ratio,
                reference_images=refs,
            )
            return {"path": str(produced), "prompt": enriched_prompt, "reference_images": refs}

        tracked = self._with_usage(_handler, track_flow_credits=True)
        if wait:
            return await self.queue.run_and_wait("image", req.model_dump(), tracked)
        return await self.queue.submit("image", req.model_dump(), tracked)

    async def submit_video(self, req: VideoGenerateRequest, wait: bool = False) -> JobRecord:
        if not req.prompt.strip():
            raise ValueError("Video prompt cannot be empty.")
        if req.filename is not None:
            validate_safe_filename(req.filename, "filename")
        if req.end_image_path and not req.image_path:
            raise ValueError("end_image_path requires image_path (initial frame) to be provided.")
        if req.image_path and not Path(req.image_path).is_file():
            raise FileNotFoundError(f"Initial frame image not found: {req.image_path}")
        if req.end_image_path and not Path(req.end_image_path).is_file():
            raise FileNotFoundError(f"End frame image not found: {req.end_image_path}")

        async def _handler(_job: JobRecord, progress) -> dict[str, Any]:
            progress("Generating video via Google Flow Veo")
            target_dir = self._resolve_target_dir(req.output_dir, "videos")
            fname = req.filename or f"vid_{uuid.uuid4().hex[:8]}.mp4"
            out_path = target_dir / fname
            enriched_prompt, _ = self.registry.expand_prompt(
                req.prompt, character_ids=req.characters
            )
            produced = await self.flow.generate_video(
                prompt=enriched_prompt,
                output_path=out_path,
                aspect_ratio=req.aspect_ratio,
                image_path=Path(req.image_path) if req.image_path else None,
                end_image_path=Path(req.end_image_path) if req.end_image_path else None,
                duration_sec=req.duration_sec,
            )
            return {"path": str(produced), "prompt": enriched_prompt}

        tracked = self._with_usage(_handler, track_flow_credits=True)
        if wait:
            return await self.queue.run_and_wait("video", req.model_dump(), tracked)
        return await self.queue.submit("video", req.model_dump(), tracked)

    async def submit_music(self, req: MusicGenerateRequest, wait: bool = False) -> JobRecord:
        if not req.prompt.strip():
            raise ValueError("Music prompt cannot be empty.")
        if req.duration_sec <= 0:
            raise ValueError("duration_sec must be positive.")
        if req.filename is not None:
            validate_safe_filename(req.filename, "filename")

        async def _handler(_job: JobRecord, progress) -> dict[str, Any]:
            progress("Generating music via Google Flow Music")
            target_dir = self._resolve_target_dir(req.output_dir, "music")
            fname = req.filename or f"bgm_{uuid.uuid4().hex[:8]}.mp3"
            out_path = target_dir / fname
            produced = await self.music.generate_music(
                prompt=req.prompt,
                output_path=out_path,
                lyrics=req.lyrics,
                instrumental=req.instrumental,
                duration_sec=req.duration_sec,
            )
            return {"path": str(produced), "prompt": req.prompt}

        tracked = self._with_usage(_handler, track_flow_credits=False, track_music_credits=True)
        if wait:
            return await self.queue.run_and_wait("music", req.model_dump(), tracked)
        return await self.queue.submit("music", req.model_dump(), tracked)

    async def submit_voice(self, req: VoiceGenerateRequest, wait: bool = False) -> JobRecord:
        if not req.text.strip():
            raise ValueError("Voiceover text cannot be empty.")
        if req.filename is not None:
            validate_safe_filename(req.filename, "filename")

        async def _handler(_job: JobRecord, progress) -> dict[str, Any]:
            progress("Synthesizing voiceover via Edge TTS")
            target_dir = self._resolve_target_dir(req.output_dir, "voice")
            stem = Path(req.filename).stem if req.filename else f"voice_{uuid.uuid4().hex[:8]}"
            out_audio = target_dir / (req.filename or f"{stem}.mp3")
            out_srt = (target_dir / f"{stem}.srt") if req.generate_srt else None
            audio_p, srt_p = await self.voice.generate_voice(
                text=req.text,
                output_path=out_audio,
                voice=req.voice,
                rate=req.rate,
                pitch=req.pitch,
                subtitle_path=out_srt,
            )
            return {
                "path": str(audio_p),
                "subtitle_path": str(srt_p) if srt_p else None,
                "voice": req.voice,
            }

        tracked = self._with_usage(_handler, track_flow_credits=False)
        if wait:
            return await self.queue.run_and_wait("voice", req.model_dump(), tracked)
        return await self.queue.submit("voice", req.model_dump(), tracked)

    # ---- Full Pipeline & Assembly ----

    async def submit_pipeline(self, req: PipelineRunRequest, wait: bool = False) -> JobRecord:
        if req.storyboard is not None:
            spec = req.storyboard
        elif req.storyboard_path:
            spec = load_storyboard_file(req.storyboard_path)
        else:
            raise ValueError("Provide either `storyboard` or `storyboard_path`.")

        async def _handler(_job: JobRecord, progress) -> dict[str, Any]:
            return await self.pipeline.run(
                spec=spec,
                only_scenes=req.only_scenes,
                force=req.force,
                on_progress=progress,
            )

        payload = {
            "project_id": spec.project.id,
            "only_scenes": req.only_scenes,
            "force": req.force,
        }
        tracked = self._with_usage(
            _handler,
            track_flow_credits=True,
            track_music_credits=(spec.audio.bgm is not None),
        )
        if wait:
            return await self.queue.run_and_wait("pipeline", payload, tracked)
        return await self.queue.submit("pipeline", payload, tracked)

    async def submit_assemble(self, req: AssembleRequest, wait: bool = False) -> JobRecord:
        if not req.video_paths:
            raise ValueError("video_paths cannot be empty.")
        missing = [p for p in req.video_paths if not Path(p).is_file()]
        if missing:
            raise FileNotFoundError(f"Video clip(s) not found: {missing}")

        async def _handler(_job: JobRecord, progress) -> dict[str, Any]:
            progress("Assembling video with FFmpeg")
            vo_clips = [
                VoiceoverClip(
                    path=Path(item["path"]),
                    start_sec=float(item.get("start_sec", 0.0)),
                    subtitle_path=Path(item["subtitle_path"]) if item.get("subtitle_path") else None,
                )
                for item in req.voiceover_tracks
            ]
            return await self.assembler.assemble(
                video_paths=[Path(p) for p in req.video_paths],
                output_path=Path(req.output_path),
                bgm_path=Path(req.bgm_path) if req.bgm_path else None,
                bgm_volume_db=req.bgm_volume_db,
                voiceover_clips=vo_clips,
                duck_bgm_db=req.duck_bgm_db,
                subtitle_path=Path(req.subtitle_path) if req.subtitle_path else None,
                transitions=req.transitions or None,
                keep_clip_audio=req.keep_clip_audio,
                clip_volume_db=req.clip_volume_db,
            )

        tracked = self._with_usage(_handler, track_flow_credits=False)
        if wait:
            return await self.queue.run_and_wait("assemble", req.model_dump(), tracked)
        return await self.queue.submit("assemble", req.model_dump(), tracked)
