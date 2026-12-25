"""Edge TTS voiceover adapter with synchronized SRT subtitle generation."""

from __future__ import annotations

from pathlib import Path
from typing import Any


class EdgeVoiceAdapter:
    """Keyless multilingual voiceover generator using edge-tts."""

    async def health(self) -> dict[str, Any]:
        ok = False
        try:
            import edge_tts  # noqa: F401

            ok = True
        except Exception:
            ok = False
        return {
            "provider": "edge_tts",
            "installed": ok,
            "default_voice": "zh-CN-YunxiNeural",
        }

    async def generate_voice(
        self,
        text: str,
        output_path: Path,
        voice: str = "zh-CN-YunxiNeural",
        rate: str = "+0%",
        pitch: str = "+0Hz",
        subtitle_path: Path | None = None,
    ) -> tuple[Path, Path | None]:
        cleaned = text.strip()
        if not cleaned:
            raise ValueError("Voiceover text cannot be empty.")

        import edge_tts

        output_path = Path(output_path).resolve()
        output_path.parent.mkdir(parents=True, exist_ok=True)

        communicate = edge_tts.Communicate(text=cleaned, voice=voice, rate=rate, pitch=pitch)
        submaker = edge_tts.SubMaker()

        with output_path.open("wb") as audio_fp:
            async for chunk in communicate.stream():
                chunk_type = chunk.get("type")
                if chunk_type == "audio":
                    audio_fp.write(chunk["data"])
                elif chunk_type in ("WordBoundary", "SentenceBoundary"):
                    try:
                        submaker.feed(chunk)
                    except Exception:
                        pass

        if not output_path.is_file() or output_path.stat().st_size == 0:
            raise RuntimeError(f"Edge TTS returned empty audio for voice '{voice}'.")

        written_sub: Path | None = None
        if subtitle_path is not None:
            subtitle_path = Path(subtitle_path).resolve()
            subtitle_path.parent.mkdir(parents=True, exist_ok=True)
            srt_content = ""
            if hasattr(submaker, "get_srt"):
                srt_content = submaker.get_srt() or ""
            if not srt_content.strip():
                srt_content = f"1\n00:00:00,000 --> 00:00:05,000\n{cleaned}\n"
            subtitle_path.write_text(srt_content, encoding="utf-8")
            written_sub = subtitle_path

        return output_path, written_sub
