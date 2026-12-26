"""Command-line entry point for Google Flow Studio (`flow-studio`)."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from typing import Any

import uvicorn

from google_flow_studio.adapters.flow_adapter import GFlowAdapter
from google_flow_studio.config import StudioConfig
from google_flow_studio.mcp.server import main as run_mcp_main
from google_flow_studio.models import (
    CharacterSpec,
    ImageGenerateRequest,
    MusicGenerateRequest,
    PipelineRunRequest,
    VideoGenerateRequest,
    VoiceGenerateRequest,
)
from google_flow_studio.service import StudioService


def _print_json(data: Any) -> None:
    print(json.dumps(data, indent=2, ensure_ascii=False, default=str))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="flow-studio",
        description="Google Flow Studio — local reusable image/video/audio/FFmpeg workflow.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("health", help="Check gflow-cli, Chrome CDP, Edge TTS, and FFmpeg readiness.")
    sub.add_parser("credits", help="Show current Google Flow and Flow Music credit balances (spends 0 credits).")

    p_auth = sub.add_parser("auth", help="Manage interactive Chrome login for Flow & Flow Music.")
    p_auth.add_argument(
        "mode",
        choices=["chrome", "gflow", "login", "music"],
        help="chrome: open Chrome CDP profile; gflow/login: run gflow auth login; music: gflow auth login --music",
    )

    p_serve = sub.add_parser("serve", help="Start the local FastAPI HTTP REST server.")
    p_serve.add_argument("--host", default="127.0.0.1")
    p_serve.add_argument("--port", type=int, default=8765)

    sub.add_parser("mcp", help="Run the MCP server over stdio.")

    p_run = sub.add_parser("run", help="Execute a storyboard.yaml pipeline.")
    p_run.add_argument("storyboard", help="Path to storyboard YAML/JSON file.")
    p_run.add_argument("--only-scenes", nargs="*", default=None)
    p_run.add_argument("--force", action="store_true")

    p_img = sub.add_parser("image", help="Generate a single image via Google Flow.")
    p_img.add_argument("prompt")
    p_img.add_argument("--aspect", default="16:9")
    p_img.add_argument("--out-dir", default=None)
    p_img.add_argument("--filename", default=None)
    p_img.add_argument("--characters", nargs="*", default=[])

    p_vid = sub.add_parser("video", help="Generate a single video via Google Flow Veo.")
    p_vid.add_argument("prompt")
    p_vid.add_argument("--aspect", default="16:9")
    p_vid.add_argument("--image", default=None, help="Initial frame image path.")
    p_vid.add_argument("--end-image", default=None, help="Optional end frame image path.")
    p_vid.add_argument("--out-dir", default=None)
    p_vid.add_argument("--filename", default=None)

    p_music = sub.add_parser("music", help="Generate BGM/song via Google Flow Music CDP.")
    p_music.add_argument("prompt")
    p_music.add_argument("--lyrics", default=None)
    p_music.add_argument("--vocals", action="store_true", help="Allow vocals instead of instrumental.")
    p_music.add_argument("--duration", type=int, default=30)
    p_music.add_argument("--out-dir", default=None)

    p_voice = sub.add_parser("voice", help="Generate Edge TTS voiceover + SRT subtitles.")
    p_voice.add_argument("text")
    p_voice.add_argument("--voice", default="zh-CN-YunxiNeural")
    p_voice.add_argument("--out-dir", default=None)
    p_voice.add_argument("--filename", default=None)

    p_char = sub.add_parser("character", help="Create or list consistent characters.")
    p_char.add_argument("action", choices=["list", "create"])
    p_char.add_argument("--id", default=None)
    p_char.add_argument("--description", default=None)
    p_char.add_argument("--image", default=None)

    return parser


async def _dispatch_async(args: argparse.Namespace) -> int:
    studio = StudioService(StudioConfig())
    try:
        return await _run_command(studio, args)
    finally:
        await studio.close()


async def _run_command(studio: StudioService, args: argparse.Namespace) -> int:

    if args.command == "health":
        _print_json(await studio.health())
        return 0

    if args.command == "credits":
        _print_json(await studio.get_credits())
        return 0

    if args.command == "auth":
        if args.mode == "chrome":
            _print_json(studio.open_chrome_for_login())
            return 0
        if isinstance(studio.flow, GFlowAdapter):
            res = await studio.flow.launch_interactive_login(include_music=(args.mode == "music"))
            _print_json(res)
            return 0
        return 1

    if args.command == "run":
        job = await studio.submit_pipeline(
            PipelineRunRequest(
                storyboard_path=args.storyboard,
                only_scenes=args.only_scenes,
                force=args.force,
            ),
            wait=True,
        )
        _print_json(job.model_dump())
        return 0 if job.status.value == "completed" else 1

    if args.command == "image":
        job = await studio.submit_image(
            ImageGenerateRequest(
                prompt=args.prompt,
                aspect_ratio=args.aspect,
                output_dir=args.out_dir,
                filename=args.filename,
                characters=args.characters,
            ),
            wait=True,
        )
        _print_json(job.model_dump())
        return 0 if job.status.value == "completed" else 1

    if args.command == "video":
        job = await studio.submit_video(
            VideoGenerateRequest(
                prompt=args.prompt,
                aspect_ratio=args.aspect,
                image_path=args.image,
                end_image_path=args.end_image,
                output_dir=args.out_dir,
                filename=args.filename,
            ),
            wait=True,
        )
        _print_json(job.model_dump())
        return 0 if job.status.value == "completed" else 1

    if args.command == "music":
        job = await studio.submit_music(
            MusicGenerateRequest(
                prompt=args.prompt,
                lyrics=args.lyrics,
                instrumental=not args.vocals,
                duration_sec=args.duration,
                output_dir=args.out_dir,
            ),
            wait=True,
        )
        _print_json(job.model_dump())
        return 0 if job.status.value == "completed" else 1

    if args.command == "voice":
        job = await studio.submit_voice(
            VoiceGenerateRequest(
                text=args.text,
                voice=args.voice,
                output_dir=args.out_dir,
                filename=args.filename,
            ),
            wait=True,
        )
        _print_json(job.model_dump())
        return 0 if job.status.value == "completed" else 1

    if args.command == "character":
        if args.action == "list":
            _print_json([c.model_dump() for c in studio.list_characters()])
            return 0
        if not args.id or not args.description:
            print("Error: --id and --description are required for character create.", file=sys.stderr)
            return 2
        job = await studio.submit_create_character(
            CharacterSpec(id=args.id, description=args.description, reference_image=args.image),
            wait=True,
        )
        _print_json(job.model_dump())
        return 0 if job.status.value == "completed" else 1

    return 2


def main(argv: list[str] | None = None) -> None:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command == "serve":
        uvicorn.run(
            "google_flow_studio.api.server:create_app",
            factory=True,
            host=args.host,
            port=args.port,
            reload=False,
        )
        return

    if args.command == "mcp":
        run_mcp_main()
        return

    code = asyncio.run(_dispatch_async(args))
    raise SystemExit(code)


if __name__ == "__main__":
    main()
