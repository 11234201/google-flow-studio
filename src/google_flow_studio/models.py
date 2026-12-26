"""Pydantic v2 data models for storyboards, assets, jobs, manifests, and API payloads."""

from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class JobStatus(str, Enum):
    QUEUED = "queued"
    RUNNING = "running"
    WAITING_FOR_USER = "waiting_for_user"
    COMPLETED = "completed"
    FAILED = "failed"


class ProjectMeta(BaseModel):
    id: str
    title: str = ""
    aspect_ratio: str = "16:9"
    resolution: str = "1080p"
    output_dir: str | None = None


class StyleSpec(BaseModel):
    name: str = "default"
    prompt_prefix: str = ""
    negative_hints: str = ""


class CharacterSpec(BaseModel):
    id: str
    display_name: str = ""
    description: str
    reference_image: str | None = None
    flow_character_handle: str | None = None
    style_name: str | None = None
    created_at: str = Field(default_factory=utc_now_iso)


class BgmSpec(BaseModel):
    provider: str = "flow_music"
    prompt: str
    lyrics: str | None = None
    instrumental: bool = True
    duration_sec: int = 30
    volume_db: float = -14.0


class VoiceoverSpec(BaseModel):
    provider: str = "edge_tts"
    voice: str = "zh-CN-YunxiNeural"
    rate: str = "+0%"
    pitch: str = "+0Hz"
    duck_bgm_db: float = -20.0


class AudioSpec(BaseModel):
    bgm: BgmSpec | None = None
    voiceover: VoiceoverSpec | None = None


class SceneSpec(BaseModel):
    id: str
    characters: list[str] = Field(default_factory=list)
    image_prompt: str
    video_prompt: str
    duration_sec: float = 8.0
    narration: str | None = None
    reference_image: str | None = None
    transition_out: str | None = None


class AssemblySpec(BaseModel):
    burn_subtitles: bool = True
    keep_intermediates: bool = True
    export_manifest: bool = True
    keep_clip_audio: bool = False
    clip_volume_db: float = 0.0
    output_filename: str = "final.mp4"


class StoryboardSpec(BaseModel):
    project: ProjectMeta
    style: StyleSpec = Field(default_factory=StyleSpec)
    characters: list[CharacterSpec] = Field(default_factory=list)
    audio: AudioSpec = Field(default_factory=AudioSpec)
    scenes: list[SceneSpec] = Field(default_factory=list)
    assembly: AssemblySpec = Field(default_factory=AssemblySpec)

    def resolve_output_dir(self, default_outputs_dir: Path) -> Path:
        if self.project.output_dir:
            p = Path(self.project.output_dir)
            if p.is_absolute():
                return p
            return (default_outputs_dir.parent / p).resolve()
        return (default_outputs_dir / self.project.id).resolve()


class ArtifactEntry(BaseModel):
    key: str
    kind: str  # image | video | music | voice | subtitle | assembled
    cache_hash: str
    path: str
    metadata: dict[str, Any] = Field(default_factory=dict)
    created_at: str = Field(default_factory=utc_now_iso)


class ProjectManifest(BaseModel):
    project_id: str
    title: str = ""
    output_dir: str
    updated_at: str = Field(default_factory=utc_now_iso)
    artifacts: dict[str, ArtifactEntry] = Field(default_factory=dict)
    final_video: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class UsageReport(BaseModel):
    elapsed_sec: float
    credits_before: int | None = None
    credits_after: int | None = None
    credits_used: int | None = None
    music_credits_before: int | None = None
    music_credits_after: int | None = None
    music_credits_used: int | None = None
    profile: str | None = None
    account: str | None = None
    generated_count: int = 0
    cache_hit_count: int = 0


class JobRecord(BaseModel):
    job_id: str
    kind: str
    status: JobStatus = JobStatus.QUEUED
    created_at: str = Field(default_factory=utc_now_iso)
    updated_at: str = Field(default_factory=utc_now_iso)
    progress: str = "Queued"
    payload: dict[str, Any] = Field(default_factory=dict)
    result: dict[str, Any] | None = None
    usage: UsageReport | None = None
    error: str | None = None
    action_required: str | None = None


# ---- Atomic generation request payloads (shared by HTTP API & MCP) ----


class ImageGenerateRequest(BaseModel):
    prompt: str
    output_dir: str | None = None
    filename: str | None = None
    aspect_ratio: str = "16:9"
    style_name: str | None = None
    characters: list[str] = Field(default_factory=list)
    reference_image: str | None = None


class VideoGenerateRequest(BaseModel):
    prompt: str
    output_dir: str | None = None
    filename: str | None = None
    aspect_ratio: str = "16:9"
    image_path: str | None = None
    end_image_path: str | None = None
    duration_sec: float = 8.0
    characters: list[str] = Field(default_factory=list)


class MusicGenerateRequest(BaseModel):
    prompt: str
    output_dir: str | None = None
    filename: str | None = None
    lyrics: str | None = None
    instrumental: bool = True
    duration_sec: int = 30


class VoiceGenerateRequest(BaseModel):
    text: str
    output_dir: str | None = None
    filename: str | None = None
    voice: str = "zh-CN-YunxiNeural"
    rate: str = "+0%"
    pitch: str = "+0Hz"
    generate_srt: bool = True


class PipelineRunRequest(BaseModel):
    storyboard: StoryboardSpec | None = None
    storyboard_path: str | None = None
    only_scenes: list[str] | None = None
    force: bool = False


class AssembleRequest(BaseModel):
    video_paths: list[str]
    output_path: str
    bgm_path: str | None = None
    bgm_volume_db: float = -14.0
    voiceover_tracks: list[dict[str, Any]] = Field(default_factory=list)
    duck_bgm_db: float = -20.0
    subtitle_path: str | None = None
    transitions: list[str | None] = Field(default_factory=list)
    keep_clip_audio: bool = False
    clip_volume_db: float = 0.0
