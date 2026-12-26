"""Official MCP Server (stdio) exposing Google Flow Studio tools (`gfs_*`)."""

from __future__ import annotations

import json
from typing import Any

from mcp.server.mcpserver import MCPServer

from google_flow_studio.models import (
    AssembleRequest,
    CharacterSpec,
    ImageGenerateRequest,
    MusicGenerateRequest,
    PipelineRunRequest,
    StyleSpec,
    VideoGenerateRequest,
    VoiceGenerateRequest,
)
from google_flow_studio.service import StudioService


def _dump(obj: Any) -> str:
    return json.dumps(obj, indent=2, ensure_ascii=False, default=str)


def create_mcp_server(service: StudioService | None = None) -> MCPServer:
    studio = service or StudioService()
    mcp = MCPServer(
        name="google-flow-studio",
        title="Google Flow Studio",
        description=(
            "Local reusable media workflow backed by Google Flow, Google Flow Music, "
            "Edge TTS, and FFmpeg (images, characters, Veo videos, music, voiceover, and assembly)."
        ),
        version="0.1.0",
    )

    @mcp.tool()
    async def gfs_status() -> str:
        """Check Google Flow Studio health, Chrome CDP, gflow-cli login status, and FFmpeg."""
        return _dump(await studio.health())

    @mcp.tool()
    async def gfs_credits() -> str:
        """Check current Google Flow and Flow Music credit balances (spends 0 credits)."""
        return _dump(await studio.get_credits())

    @mcp.tool()
    async def gfs_open_chrome_login() -> str:
        """Open visible Chrome with the isolated E-drive profile to sign into Flow & Flow Music."""
        return _dump(studio.open_chrome_for_login())

    @mcp.tool()
    async def gfs_list_characters() -> str:
        """List all registered consistent characters (@id) available across projects."""
        return _dump([c.model_dump() for c in studio.list_characters()])

    @mcp.tool()
    async def gfs_create_character(
        character_id: str,
        description: str,
        display_name: str = "",
        reference_image: str | None = None,
    ) -> str:
        """Create and register a consistent character portrait and @id anchor."""
        try:
            spec = CharacterSpec(
                id=character_id,
                display_name=display_name or character_id,
                description=description,
                reference_image=reference_image,
            )
            job = await studio.submit_create_character(spec, wait=True)
            return _dump(job.model_dump())
        except (ValueError, FileNotFoundError) as exc:
            return _dump({"status": "failed", "error": str(exc)})

    @mcp.tool()
    async def gfs_upsert_style(
        name: str,
        prompt_prefix: str,
        negative_hints: str = "",
    ) -> str:
        """Register or update a reusable visual style preset."""
        try:
            saved = studio.upsert_style(
                StyleSpec(name=name, prompt_prefix=prompt_prefix, negative_hints=negative_hints)
            )
            return _dump(saved.model_dump())
        except ValueError as exc:
            return _dump({"status": "failed", "error": str(exc)})

    @mcp.tool()
    async def gfs_generate_image(
        prompt: str,
        output_dir: str | None = None,
        filename: str | None = None,
        aspect_ratio: str = "16:9",
        style_name: str | None = None,
        characters: list[str] | None = None,
        reference_image: str | None = None,
    ) -> str:
        """Generate an image via Google Flow Imagen/Nano Banana with optional style & @character refs."""
        try:
            req = ImageGenerateRequest(
                prompt=prompt,
                output_dir=output_dir,
                filename=filename,
                aspect_ratio=aspect_ratio,
                style_name=style_name,
                characters=characters or [],
                reference_image=reference_image,
            )
            job = await studio.submit_image(req, wait=True)
            return _dump(job.model_dump())
        except (ValueError, FileNotFoundError) as exc:
            return _dump({"status": "failed", "error": str(exc)})

    @mcp.tool()
    async def gfs_generate_video(
        prompt: str,
        output_dir: str | None = None,
        filename: str | None = None,
        aspect_ratio: str = "16:9",
        image_path: str | None = None,
        end_image_path: str | None = None,
        duration_sec: float = 8.0,
        characters: list[str] | None = None,
    ) -> str:
        """Generate a Veo video via Google Flow (text-to-video, image-to-video, or start/end frame)."""
        try:
            req = VideoGenerateRequest(
                prompt=prompt,
                output_dir=output_dir,
                filename=filename,
                aspect_ratio=aspect_ratio,
                image_path=image_path,
                end_image_path=end_image_path,
                duration_sec=duration_sec,
                characters=characters or [],
            )
            job = await studio.submit_video(req, wait=True)
            return _dump(job.model_dump())
        except (ValueError, FileNotFoundError) as exc:
            return _dump({"status": "failed", "error": str(exc)})

    @mcp.tool()
    async def gfs_generate_music(
        prompt: str,
        output_dir: str | None = None,
        filename: str | None = None,
        lyrics: str | None = None,
        instrumental: bool = True,
        duration_sec: int = 30,
    ) -> str:
        """Generate original BGM or song audio using Google Flow Music (Lyria) via Chrome CDP."""
        try:
            req = MusicGenerateRequest(
                prompt=prompt,
                output_dir=output_dir,
                filename=filename,
                lyrics=lyrics,
                instrumental=instrumental,
                duration_sec=duration_sec,
            )
            job = await studio.submit_music(req, wait=True)
            return _dump(job.model_dump())
        except ValueError as exc:
            return _dump({"status": "failed", "error": str(exc)})

    @mcp.tool()
    async def gfs_generate_voice(
        text: str,
        output_dir: str | None = None,
        filename: str | None = None,
        voice: str = "zh-CN-YunxiNeural",
        rate: str = "+0%",
        pitch: str = "+0Hz",
        generate_srt: bool = True,
    ) -> str:
        """Generate multilingual voiceover audio and synchronized SRT subtitles using Edge TTS."""
        try:
            req = VoiceGenerateRequest(
                text=text,
                output_dir=output_dir,
                filename=filename,
                voice=voice,
                rate=rate,
                pitch=pitch,
                generate_srt=generate_srt,
            )
            job = await studio.submit_voice(req, wait=True)
            return _dump(job.model_dump())
        except ValueError as exc:
            return _dump({"status": "failed", "error": str(exc)})

    @mcp.tool()
    async def gfs_run_storyboard(
        storyboard_path: str,
        only_scenes: list[str] | None = None,
        force: bool = False,
    ) -> str:
        """Execute or resume a full 5-stage storyboard.yaml pipeline (images -> videos -> audio -> MP4)."""
        try:
            req = PipelineRunRequest(
                storyboard_path=storyboard_path,
                only_scenes=only_scenes,
                force=force,
            )
            job = await studio.submit_pipeline(req, wait=True)
            return _dump(job.model_dump())
        except (ValueError, FileNotFoundError) as exc:
            return _dump({"status": "failed", "error": str(exc)})

    @mcp.tool()
    async def gfs_assemble_video(
        video_paths: list[str],
        output_path: str,
        bgm_path: str | None = None,
        bgm_volume_db: float = -14.0,
        voiceover_tracks: list[dict[str, Any]] | None = None,
        duck_bgm_db: float = -20.0,
        subtitle_path: str | None = None,
        transitions: list[str | None] | None = None,
        keep_clip_audio: bool = False,
        clip_volume_db: float = 0.0,
    ) -> str:
        """Assemble existing video clips, optional native clip audio, BGM (with ducking), voiceovers, transitions, and SRT subtitles into one MP4."""
        try:
            req = AssembleRequest(
                video_paths=video_paths,
                output_path=output_path,
                bgm_path=bgm_path,
                bgm_volume_db=bgm_volume_db,
                voiceover_tracks=voiceover_tracks or [],
                duck_bgm_db=duck_bgm_db,
                subtitle_path=subtitle_path,
                transitions=transitions or [],
                keep_clip_audio=keep_clip_audio,
                clip_volume_db=clip_volume_db,
            )
            job = await studio.submit_assemble(req, wait=True)
            return _dump(job.model_dump())
        except (ValueError, FileNotFoundError) as exc:
            return _dump({"status": "failed", "error": str(exc)})

    @mcp.tool()
    async def gfs_get_job(job_id: str) -> str:
        """Inspect status, progress, action_required, and outputs of a job."""
        rec = studio.queue.get(job_id)
        if rec is None:
            return _dump({"error": f"Job not found: {job_id}"})
        return _dump(rec.model_dump())

    return mcp


def main() -> None:
    server = create_mcp_server()
    server.run(transport="stdio")


if __name__ == "__main__":
    main()
