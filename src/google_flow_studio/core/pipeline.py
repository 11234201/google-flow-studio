"""End-to-end 5-stage storyboard pipeline runner with caching and partial reruns."""

from __future__ import annotations

import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any

import yaml

from google_flow_studio.adapters.base import (
    FlowAdapterProtocol,
    MusicAdapterProtocol,
    VoiceAdapterProtocol,
)
from google_flow_studio.config import StudioConfig
from google_flow_studio.core.assembler import (
    FFmpegAssembler,
    VoiceoverClip,
    compute_scene_timeline,
    merge_srt_files,
)
from google_flow_studio.core.fs import validate_safe_filename, validate_safe_id
from google_flow_studio.core.manifest import ManifestStore, compute_cache_hash
from google_flow_studio.core.registry import AssetRegistry
from google_flow_studio.models import StoryboardSpec


def load_storyboard_file(path: Path | str) -> StoryboardSpec:
    p = Path(path).resolve()
    if not p.is_file():
        raise FileNotFoundError(f"Storyboard file not found: {p}")
    raw = yaml.safe_load(p.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"Storyboard file must parse to a YAML/JSON object: {p}")
    return StoryboardSpec.model_validate(raw)


def _resolution_from_spec(aspect_ratio: str, resolution: str) -> tuple[int, int]:
    is_portrait = aspect_ratio.strip() == "9:16"
    is_square = aspect_ratio.strip() == "1:1"
    if is_square:
        return (1080, 1080) if "1080" in resolution else (720, 720)
    if is_portrait:
        return (1080, 1920) if "1080" in resolution else (720, 1280)
    return (1920, 1080) if "1080" in resolution else (1280, 720)


class PipelineRunner:
    """Executes all 5 stages: Plan/Registry -> Images -> Videos -> Audio -> FFmpeg Assembly."""

    def __init__(
        self,
        config: StudioConfig,
        registry: AssetRegistry,
        flow_adapter: FlowAdapterProtocol,
        music_adapter: MusicAdapterProtocol,
        voice_adapter: VoiceAdapterProtocol,
        assembler: FFmpegAssembler | None = None,
    ) -> None:
        self.config = config
        self.registry = registry
        self.flow = flow_adapter
        self.music = music_adapter
        self.voice = voice_adapter
        self.assembler = assembler or FFmpegAssembler(config)

    async def run(
        self,
        spec: StoryboardSpec,
        only_scenes: list[str] | None = None,
        force: bool = False,
        on_progress: Callable[[str], None] | None = None,
    ) -> dict[str, Any]:
        if not spec.scenes:
            raise ValueError("Storyboard must contain at least one scene.")

        validate_safe_id(spec.project.id, "project.id")
        validate_safe_filename(spec.assembly.output_filename, "assembly.output_filename")

        seen_char_ids: set[str] = set()
        for c in spec.characters:
            validate_safe_id(c.id, "character.id")
            if c.id in seen_char_ids:
                raise ValueError(f"Duplicate character id in storyboard: {c.id!r}")
            seen_char_ids.add(c.id)

        scene_ids: set[str] = set()
        for s in spec.scenes:
            validate_safe_id(s.id, "scene.id")
            if s.id in scene_ids:
                raise ValueError(f"Duplicate scene id in storyboard: {s.id!r}")
            scene_ids.add(s.id)

        target_scene_ids: set[str] | None = None
        if only_scenes is not None:
            unknown = [sid for sid in only_scenes if sid not in scene_ids]
            if unknown:
                raise ValueError(f"Unknown scene id(s) in only_scenes: {unknown}")
            target_scene_ids = set(only_scenes)

        progress = on_progress or (lambda _msg: None)
        output_dir = spec.resolve_output_dir(self.config.outputs_dir)
        manifest = ManifestStore(output_dir, project_id=spec.project.id, title=spec.project.title)

        chars_dir = output_dir / "characters"
        images_dir = output_dir / "images"
        videos_dir = output_dir / "videos"
        audio_dir = output_dir / "audio"
        for d in (chars_dir, images_dir, videos_dir, audio_dir):
            d.mkdir(parents=True, exist_ok=True)

        cache_hits: list[str] = []
        generated: list[str] = []

        # ---- Stage 1: Style & Character Consistency Registry ----
        progress("Stage 1/5: Registering style and character consistency anchors")
        self.registry.upsert_style(spec.style)
        for char in spec.characters:
            char_key = f"char:{char.id}"
            declared_ref = char.reference_image
            if declared_ref and Path(declared_ref).resolve().parent == chars_dir.resolve():
                declared_ref = None
            char_hash = compute_cache_hash(
                {
                    "id": char.id,
                    "description": char.description,
                    "declared_reference_image": declared_ref,
                    "style": spec.style.model_dump(),
                }
            )
            cached = None if (force and target_scene_ids is None) else manifest.get_cached(char_key, char_hash)
            if cached:
                portrait_path = cached.path
                handle = cached.metadata.get("flow_character_handle", f"@{char.id}")
                cache_hits.append(char_key)
            else:
                res = await self.flow.create_character(
                    character_id=char.id,
                    description=char.description,
                    output_dir=chars_dir,
                    reference_image=Path(declared_ref) if declared_ref else None,
                )
                portrait_path = res["reference_image"]
                handle = res.get("flow_character_handle", f"@{char.id}")
                manifest.record(
                    key=char_key,
                    kind="image",
                    cache_hash=char_hash,
                    path=portrait_path,
                    metadata={"flow_character_handle": handle},
                )
                generated.append(char_key)
            self.registry.upsert_character(
                char.model_copy(
                    update={
                        "reference_image": portrait_path,
                        "flow_character_handle": handle,
                    }
                )
            )

        # ---- Stage 2: Keyframe Image Generation ----
        progress("Stage 2/5: Generating scene keyframe images")
        scene_image_paths: dict[str, Path] = {}
        for scene in spec.scenes:
            img_key = f"image:{scene.id}"
            enriched_prompt, ref_images = self.registry.expand_prompt(
                scene.image_prompt,
                style=spec.style,
                character_ids=scene.characters,
            )
            if scene.reference_image is not None:
                ref_p = Path(scene.reference_image)
                if not ref_p.is_file():
                    raise FileNotFoundError(
                        f"Scene '{scene.id}' reference_image not found: {scene.reference_image}"
                    )
                resolved_ref = str(ref_p.resolve())
                if resolved_ref not in ref_images:
                    ref_images.append(resolved_ref)

            img_hash = compute_cache_hash(
                {
                    "prompt": enriched_prompt,
                    "aspect_ratio": spec.project.aspect_ratio,
                    "ref_images": ref_images,
                }
            )
            should_skip = target_scene_ids is not None and scene.id not in target_scene_ids
            cached = None if (force and not should_skip) else manifest.get_cached(img_key, img_hash)
            if cached:
                scene_image_paths[scene.id] = Path(cached.path)
                cache_hits.append(img_key)
            elif should_skip:
                existing_entry = manifest.manifest.artifacts.get(img_key)
                if existing_entry and Path(existing_entry.path).is_file():
                    scene_image_paths[scene.id] = Path(existing_entry.path)
                    cache_hits.append(img_key)
                else:
                    raise ValueError(
                        f"Cannot skip scene '{scene.id}' via only_scenes because no cached image exists yet. "
                        "Run the full storyboard once before using only_scenes."
                    )
            else:
                out_img = images_dir / f"{scene.id}.png"
                produced = await self.flow.generate_image(
                    prompt=enriched_prompt,
                    output_path=out_img,
                    aspect_ratio=spec.project.aspect_ratio,
                    reference_images=ref_images,
                )
                manifest.record(
                    key=img_key,
                    kind="image",
                    cache_hash=img_hash,
                    path=produced,
                    metadata={"prompt": enriched_prompt},
                )
                scene_image_paths[scene.id] = produced
                generated.append(img_key)

        # ---- Stage 3: Veo Video Generation ----
        progress("Stage 3/5: Generating Veo scene videos")
        scene_video_paths: list[Path] = []
        transitions: list[str | None] = []
        for scene in spec.scenes:
            vid_key = f"video:{scene.id}"
            enriched_vprompt, _ = self.registry.expand_prompt(
                scene.video_prompt,
                style=spec.style,
                character_ids=scene.characters,
            )
            initial_img = scene_image_paths[scene.id]
            vid_hash = compute_cache_hash(
                {
                    "prompt": enriched_vprompt,
                    "aspect_ratio": spec.project.aspect_ratio,
                    "duration_sec": scene.duration_sec,
                    "initial_image_hash": manifest.manifest.artifacts[f"image:{scene.id}"].cache_hash
                    if f"image:{scene.id}" in manifest.manifest.artifacts
                    else str(initial_img),
                }
            )
            should_skip = target_scene_ids is not None and scene.id not in target_scene_ids
            cached = None if (force and not should_skip) else manifest.get_cached(vid_key, vid_hash)
            if cached:
                vpath = Path(cached.path)
                cache_hits.append(vid_key)
            elif should_skip:
                existing_entry = manifest.manifest.artifacts.get(vid_key)
                if existing_entry and Path(existing_entry.path).is_file():
                    vpath = Path(existing_entry.path)
                    cache_hits.append(vid_key)
                else:
                    raise ValueError(
                        f"Cannot skip scene '{scene.id}' via only_scenes because no cached video exists yet. "
                        "Run the full storyboard once before using only_scenes."
                    )
            else:
                out_vid = videos_dir / f"{scene.id}.mp4"
                vpath = await self.flow.generate_video(
                    prompt=enriched_vprompt,
                    output_path=out_vid,
                    aspect_ratio=spec.project.aspect_ratio,
                    image_path=initial_img,
                    duration_sec=scene.duration_sec,
                )
                manifest.record(
                    key=vid_key,
                    kind="video",
                    cache_hash=vid_hash,
                    path=vpath,
                    metadata={"prompt": enriched_vprompt, "duration_sec": scene.duration_sec},
                )
                generated.append(vid_key)
            scene_video_paths.append(vpath)
            transitions.append(scene.transition_out)

        # ---- Stage 4: Audio Generation (Flow Music BGM + Edge TTS Voiceover) ----
        progress("Stage 4/5: Generating BGM and voiceover audio tracks")
        bgm_path: Path | None = None
        if spec.audio.bgm:
            bgm_key = "audio:bgm"
            bgm_hash = compute_cache_hash(spec.audio.bgm.model_dump())
            cached = None if (force and target_scene_ids is None) else manifest.get_cached(bgm_key, bgm_hash)
            if cached:
                bgm_path = Path(cached.path)
                cache_hits.append(bgm_key)
            else:
                out_bgm = audio_dir / "bgm.mp3"
                bgm_path = await self.music.generate_music(
                    prompt=spec.audio.bgm.prompt,
                    output_path=out_bgm,
                    lyrics=spec.audio.bgm.lyrics,
                    instrumental=spec.audio.bgm.instrumental,
                    duration_sec=spec.audio.bgm.duration_sec,
                )
                manifest.record(
                    key=bgm_key,
                    kind="music",
                    cache_hash=bgm_hash,
                    path=bgm_path,
                    metadata={"prompt": spec.audio.bgm.prompt},
                )
                generated.append(bgm_key)

        # Probe actual clip durations and compute exact xfade-aware start offsets
        probed_durations: list[float] = []
        for idx, scene in enumerate(spec.scenes):
            clip_dur = await self.assembler.probe_duration(scene_video_paths[idx])
            probed_durations.append(clip_dur if clip_dur > 0 else scene.duration_sec)
        scene_starts, _, _ = compute_scene_timeline(probed_durations, transitions)

        voiceover_clips: list[VoiceoverClip] = []
        vo_cfg = spec.audio.voiceover
        for idx, scene in enumerate(spec.scenes):
            if vo_cfg and scene.narration and scene.narration.strip():
                vo_key = f"voice:{scene.id}"
                vo_hash = compute_cache_hash(
                    {
                        "text": scene.narration.strip(),
                        "voice": vo_cfg.voice,
                        "rate": vo_cfg.rate,
                        "pitch": vo_cfg.pitch,
                    }
                )
                should_skip = target_scene_ids is not None and scene.id not in target_scene_ids
                cached = None if (force and not should_skip) else manifest.get_cached(vo_key, vo_hash)
                if cached:
                    vo_path = Path(cached.path)
                    sub_path_str = cached.metadata.get("subtitle_path")
                    sub_path = Path(sub_path_str) if sub_path_str and Path(sub_path_str).is_file() else None
                    cache_hits.append(vo_key)
                else:
                    out_vo = audio_dir / f"{scene.id}_voice.mp3"
                    out_srt = audio_dir / f"{scene.id}_voice.srt"
                    vo_path, sub_path = await self.voice.generate_voice(
                        text=scene.narration.strip(),
                        output_path=out_vo,
                        voice=vo_cfg.voice,
                        rate=vo_cfg.rate,
                        pitch=vo_cfg.pitch,
                        subtitle_path=out_srt,
                    )
                    manifest.record(
                        key=vo_key,
                        kind="voice",
                        cache_hash=vo_hash,
                        path=vo_path,
                        metadata={
                            "text": scene.narration.strip(),
                            "subtitle_path": str(sub_path) if sub_path else None,
                        },
                    )
                    generated.append(vo_key)
                voiceover_clips.append(
                    VoiceoverClip(
                        path=vo_path,
                        start_sec=scene_starts[idx],
                        subtitle_path=sub_path,
                    )
                )

        merged_srt: Path | None = None
        if spec.assembly.burn_subtitles and voiceover_clips:
            merged_srt = merge_srt_files(voiceover_clips, audio_dir / "merged_subtitles.srt")

        # ---- Stage 5: FFmpeg Assembly ----
        progress("Stage 5/5: Assembling final video with FFmpeg")
        final_video_path = output_dir / spec.assembly.output_filename
        resolution = _resolution_from_spec(spec.project.aspect_ratio, spec.project.resolution)
        assembly_info = await self.assembler.assemble(
            video_paths=scene_video_paths,
            output_path=final_video_path,
            bgm_path=bgm_path,
            bgm_volume_db=spec.audio.bgm.volume_db if spec.audio.bgm else -14.0,
            voiceover_clips=voiceover_clips,
            duck_bgm_db=vo_cfg.duck_bgm_db if vo_cfg else -20.0,
            subtitle_path=merged_srt if spec.assembly.burn_subtitles else None,
            transitions=transitions,
            resolution=resolution,
            keep_clip_audio=spec.assembly.keep_clip_audio,
            clip_volume_db=spec.assembly.clip_volume_db,
        )

        manifest.set_final_video(final_video_path)
        manifest.record(
            key="assembled:final",
            kind="assembled",
            cache_hash=compute_cache_hash(assembly_info),
            path=final_video_path,
            metadata=assembly_info,
        )

        if not spec.assembly.keep_intermediates:
            for temp_dir in (images_dir, videos_dir, audio_dir):
                shutil.rmtree(temp_dir, ignore_errors=True)

        manifest_out: str | None = str(manifest.manifest_path)
        if not spec.assembly.export_manifest and manifest.manifest_path.is_file():
            manifest.manifest_path.unlink(missing_ok=True)
            manifest_out = None

        return {
            "project_id": spec.project.id,
            "output_dir": str(output_dir),
            "final_video": str(final_video_path),
            "manifest_path": manifest_out,
            "assembly": assembly_info,
            "cache_hits": cache_hits,
            "generated": generated,
        }
