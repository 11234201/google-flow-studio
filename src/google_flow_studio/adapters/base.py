"""Adapter interfaces and common exceptions."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Protocol


class SessionVerificationRequiredError(RuntimeError):
    """Raised when Google requires manual sign-in, 2FA, or human verification.

    Google Flow Studio never attempts to bypass login or verification gates;
    instead, it pauses the job in `waiting_for_user` state and instructs the
    user to complete sign-in in the visible Chrome window.
    """


class FlowAdapterProtocol(Protocol):
    async def health(self) -> dict[str, Any]: ...

    async def create_character(
        self,
        character_id: str,
        description: str,
        output_dir: Path,
        reference_image: Path | None = None,
    ) -> dict[str, Any]: ...

    async def generate_image(
        self,
        prompt: str,
        output_path: Path,
        aspect_ratio: str = "16:9",
        reference_images: list[str] | None = None,
    ) -> Path: ...

    async def generate_video(
        self,
        prompt: str,
        output_path: Path,
        aspect_ratio: str = "16:9",
        image_path: Path | None = None,
        end_image_path: Path | None = None,
        duration_sec: float = 8.0,
    ) -> Path: ...


class MusicAdapterProtocol(Protocol):
    async def health(self) -> dict[str, Any]: ...

    async def generate_music(
        self,
        prompt: str,
        output_path: Path,
        lyrics: str | None = None,
        instrumental: bool = True,
        duration_sec: int = 30,
    ) -> Path: ...


class VoiceAdapterProtocol(Protocol):
    async def health(self) -> dict[str, Any]: ...

    async def generate_voice(
        self,
        text: str,
        output_path: Path,
        voice: str = "zh-CN-YunxiNeural",
        rate: str = "+0%",
        pitch: str = "+0Hz",
        subtitle_path: Path | None = None,
    ) -> tuple[Path, Path | None]: ...
