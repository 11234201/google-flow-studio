"""FFmpeg video/audio assembler with transitions, BGM ducking, and SRT burn-in."""

from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from google_flow_studio.config import StudioConfig


DURATION_RE = re.compile(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)")
AUDIO_STREAM_RE = re.compile(r"Stream\s+#\d+:\d+.*:\s*Audio:")


@dataclass
class VoiceoverClip:
    path: Path
    start_sec: float
    subtitle_path: Path | None = None


def _parse_transition_duration(spec: str | None, prefix: str, default: float) -> float:
    if not spec or not spec.startswith(prefix):
        return 0.0
    if ":" in spec:
        try:
            return max(0.0, float(spec.split(":", 1)[1]))
        except ValueError:
            return default
    return default


def compute_scene_timeline(
    clip_durations: list[float],
    transitions: list[str | None] | None = None,
) -> tuple[list[float], list[float], float]:
    """Computes exact scene start times, crossfade durations, and total video duration.

    Shared by both FFmpegAssembler and PipelineRunner so video xfade offsets,
    voiceover adelay timings, and merged SRT subtitle timestamps stay in exact sync.

    Returns:
        (scene_starts, crossfade_durs_between_clips, total_duration)
    """
    if not clip_durations:
        return [], [], 0.0

    safe_durs = [max(0.5, float(d)) for d in clip_durations]
    trans = list(transitions or [])
    while len(trans) < len(safe_durs):
        trans.append(None)

    starts: list[float] = [0.0]
    xfades: list[float] = []
    timeline_end = safe_durs[0]

    for i in range(1, len(safe_durs)):
        raw_fade = _parse_transition_duration(trans[i - 1], "crossfade", 0.5)
        if raw_fade > 0:
            fade_dur = min(raw_fade, max(0.1, safe_durs[i - 1] * 0.4), max(0.1, safe_durs[i] * 0.4))
            start_i = max(0.0, timeline_end - fade_dur)
            xfades.append(fade_dur)
        else:
            start_i = timeline_end
            xfades.append(0.0)
        starts.append(start_i)
        timeline_end = start_i + safe_durs[i]

    return starts, xfades, timeline_end


def _escape_ffmpeg_filter_path(path: Path) -> str:
    """Escapes Windows paths for FFmpeg subtitles filter (e.g., E\\:/foo/bar.srt)."""
    normalized = str(path.resolve()).replace("\\", "/")
    return normalized.replace(":", "\\:").replace("'", "\\'")


def _shift_srt_timestamp(ts: str, offset_sec: float) -> str:
    h, m, rest = ts.split(":")
    s, ms = rest.replace(".", ",").split(",")
    total_ms = (int(h) * 3600 + int(m) * 60 + int(s)) * 1000 + int(ms) + int(round(offset_sec * 1000))
    total_ms = max(0, total_ms)
    nh, rem = divmod(total_ms, 3_600_000)
    nm, rem = divmod(rem, 60_000)
    ns, nms = divmod(rem, 1_000)
    return f"{nh:02d}:{nm:02d}:{ns:02d},{nms:03d}"


def merge_srt_files(clips: list[VoiceoverClip], merged_srt_path: Path) -> Path | None:
    """Merges per-scene SRT subtitle files into one timeline-aligned SRT."""
    blocks: list[str] = []
    cue_index = 1
    ts_pattern = re.compile(r"^(\d{2}:\d{2}:\d{2}[,.]\d{3})\s*-->\s*(\d{2}:\d{2}:\d{2}[,.]\d{3})$")

    for clip in clips:
        if not clip.subtitle_path or not clip.subtitle_path.is_file():
            continue
        raw = clip.subtitle_path.read_text(encoding="utf-8-sig", errors="replace")
        for chunk in re.split(r"\r?\n\r?\n+", raw.strip()):
            lines = [ln.strip() for ln in chunk.splitlines() if ln.strip()]
            if len(lines) < 2:
                continue
            ts_line_idx = next((i for i, ln in enumerate(lines) if ts_pattern.match(ln)), None)
            if ts_line_idx is None:
                continue
            m = ts_pattern.match(lines[ts_line_idx])
            assert m is not None
            start_ts = _shift_srt_timestamp(m.group(1), clip.start_sec)
            end_ts = _shift_srt_timestamp(m.group(2), clip.start_sec)
            text_lines = lines[ts_line_idx + 1 :]
            if not text_lines:
                continue
            blocks.append(f"{cue_index}\n{start_ts} --> {end_ts}\n" + "\n".join(text_lines))
            cue_index += 1

    if not blocks:
        return None

    merged_srt_path.parent.mkdir(parents=True, exist_ok=True)
    merged_srt_path.write_text("\n\n".join(blocks) + "\n", encoding="utf-8")
    return merged_srt_path


class FFmpegAssembler:
    """Assembles clips, BGM, voiceovers, transitions, and subtitles into final MP4."""

    def __init__(self, config: StudioConfig) -> None:
        self.config = config

    def _require_ffmpeg(self) -> str:
        if not self.config.ffmpeg_executable or not Path(self.config.ffmpeg_executable).is_file():
            raise RuntimeError(
                "FFmpeg binary not found. Install imageio-ffmpeg or set FLOW_STUDIO_FFMPEG_PATH."
            )
        return self.config.ffmpeg_executable

    async def probe_media(self, media_path: Path) -> tuple[float, bool]:
        """Reads media duration and audio stream presence via `ffmpeg -i` stderr."""
        ffmpeg = self._require_ffmpeg()
        proc = await asyncio.create_subprocess_exec(
            ffmpeg,
            "-hide_banner",
            "-i",
            str(Path(media_path).resolve()),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=self.config.subprocess_env(),
        )
        _, stderr_b = await proc.communicate()
        stderr = stderr_b.decode("utf-8", errors="replace")
        has_audio = bool(AUDIO_STREAM_RE.search(stderr))
        m = DURATION_RE.search(stderr)
        if not m:
            return 0.0, has_audio
        hours, mins, secs = int(m.group(1)), int(m.group(2)), float(m.group(3))
        return hours * 3600 + mins * 60 + secs, has_audio

    async def probe_duration(self, media_path: Path) -> float:
        """Reads media duration via `ffmpeg -i` stderr (requires no separate ffprobe)."""
        dur, _ = await self.probe_media(media_path)
        return dur

    def build_command(
        self,
        video_paths: list[Path],
        output_path: Path,
        clip_durations: list[float],
        bgm_path: Path | None = None,
        bgm_volume_db: float = -14.0,
        voiceover_clips: list[VoiceoverClip] | None = None,
        duck_bgm_db: float = -20.0,
        subtitle_path: Path | None = None,
        transitions: list[str | None] | None = None,
        resolution: tuple[int, int] = (1280, 720),
        fps: int = 30,
        keep_clip_audio: bool = False,
        clip_volume_db: float = 0.0,
        clip_has_audio: list[bool] | None = None,
    ) -> list[str]:
        """Constructs a deterministic FFmpeg filter_complex command."""
        if not video_paths:
            raise ValueError("video_paths cannot be empty")
        if len(clip_durations) != len(video_paths):
            raise ValueError("clip_durations length must match video_paths length")

        ffmpeg = self._require_ffmpeg()
        voiceover_clips = voiceover_clips or []
        transitions = list(transitions or [None] * len(video_paths))
        while len(transitions) < len(video_paths):
            transitions.append(None)
        width, height = resolution

        starts, xfades, total_duration = compute_scene_timeline(clip_durations, transitions)

        cmd: list[str] = [ffmpeg, "-y", "-hide_banner", "-loglevel", "error"]
        for vp in video_paths:
            cmd.extend(["-i", str(Path(vp).resolve())])

        bgm_index: int | None = None
        if bgm_path and Path(bgm_path).is_file():
            bgm_index = len(video_paths)
            cmd.extend(["-stream_loop", "-1", "-i", str(Path(bgm_path).resolve())])

        vo_start_index = len(video_paths) + (1 if bgm_index is not None else 0)
        valid_vos = [vc for vc in voiceover_clips if Path(vc.path).is_file()]
        for vc in valid_vos:
            cmd.extend(["-i", str(Path(vc.path).resolve())])

        filters: list[str] = []

        # Normalize each video input to uniform size, SAR, fps, timebase, and pixel format
        for i in range(len(video_paths)):
            filters.append(
                f"[{i}:v]scale={width}:{height}:force_original_aspect_ratio=decrease,"
                f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2,setsar=1,fps={fps},"
                f"settb=AVTB,format=yuv420p[v{i}]"
            )

        # Chain videos: supports arbitrary mix of hard cuts and crossfades cleanly
        current_v = "v0"
        for i in range(1, len(video_paths)):
            fade_dur = xfades[i - 1]
            next_label = f"vx{i}"
            if fade_dur > 0:
                offset = starts[i]
                filters.append(
                    f"[{current_v}][v{i}]xfade=transition=fade:duration={fade_dur:.3f}:offset={offset:.3f}[{next_label}]"
                )
            else:
                filters.append(f"[{current_v}][v{i}]concat=n=2:v=1:a=0[{next_label}]")
            current_v = next_label

        # Optional fade-out to black on last clip
        last_trans = transitions[-1] if transitions else None
        fade_out_dur = _parse_transition_duration(last_trans, "fade_black", 0.8)
        if fade_out_dur > 0:
            fade_out_dur = min(fade_out_dur, max(0.1, total_duration * 0.4))
            fade_start = max(0.0, total_duration - fade_out_dur)
            filters.append(f"[{current_v}]fade=t=out:st={fade_start:.3f}:d={fade_out_dur:.3f}[vfade]")
            current_v = "vfade"

        # Optional SRT subtitle burn-in
        if subtitle_path and Path(subtitle_path).is_file():
            escaped_srt = _escape_ffmpeg_filter_path(subtitle_path)
            filters.append(f"[{current_v}]subtitles='{escaped_srt}'[vout]")
            current_v = "vout"

        # Audio mix: optional native Veo clip audio + BGM + delayed voiceovers + padded sidechain ducking
        audio_map: str | None = None
        clip_audio_label: str | None = None
        vo_mix_label: str | None = None
        audio_fade_d = fade_out_dur if fade_out_dur > 0 else min(1.0, max(0.1, total_duration * 0.4))
        audio_fade_st = max(0.0, total_duration - audio_fade_d)

        has_audio_flags = (
            list(clip_has_audio)
            if clip_has_audio is not None and len(clip_has_audio) == len(video_paths)
            else [True] * len(video_paths)
        )
        if keep_clip_audio and any(has_audio_flags):
            for i in range(len(video_paths)):
                dur_i = max(0.5, float(clip_durations[i]))
                if has_audio_flags[i]:
                    filters.append(
                        f"[{i}:a]aformat=sample_rates=48000:channel_layouts=stereo,"
                        f"atrim=0:{dur_i:.3f},asetpts=PTS-STARTPTS,volume={clip_volume_db}dB[ca{i}]"
                    )
                else:
                    filters.append(
                        f"anullsrc=r=48000:cl=stereo,atrim=0:{dur_i:.3f},asetpts=PTS-STARTPTS[ca{i}]"
                    )
            current_ca = "ca0"
            for i in range(1, len(video_paths)):
                fade_dur = xfades[i - 1]
                next_ca = f"cax{i}"
                if fade_dur > 0:
                    filters.append(
                        f"[{current_ca}][ca{i}]acrossfade=d={fade_dur:.3f}:c1=qsin:c2=qsin[{next_ca}]"
                    )
                else:
                    filters.append(f"[{current_ca}][ca{i}]concat=n=2:v=0:a=1[{next_ca}]")
                current_ca = next_ca
            clip_audio_label = current_ca

        if valid_vos:
            vo_labels: list[str] = []
            for idx, vc in enumerate(valid_vos):
                in_idx = vo_start_index + idx
                delay_ms = max(0, int(round(vc.start_sec * 1000)))
                lbl = f"vo{idx}"
                filters.append(
                    f"[{in_idx}:a]aformat=sample_rates=48000:channel_layouts=stereo,"
                    f"adelay={delay_ms}|{delay_ms}[{lbl}]"
                )
                vo_labels.append(f"[{lbl}]")
            if len(vo_labels) == 1:
                # Pad voiceover track with silence to full video duration so sidechaincompress never truncates early
                filters.append(
                    f"[vo0]apad=whole_dur={total_duration:.3f},atrim=0:{total_duration:.3f}[vomix]"
                )
            else:
                filters.append(
                    f"{''.join(vo_labels)}amix=inputs={len(vo_labels)}:duration=longest:normalize=0,"
                    f"apad=whole_dur={total_duration:.3f},atrim=0:{total_duration:.3f}[vomix]"
                )
            vo_mix_label = "vomix"

        bed_label: str | None = None
        if bgm_index is not None and clip_audio_label is not None:
            filters.append(
                f"[{bgm_index}:a]aformat=sample_rates=48000:channel_layouts=stereo,"
                f"atrim=0:{total_duration:.3f},volume={bgm_volume_db}dB[bgm_raw]"
            )
            filters.append(
                f"[{clip_audio_label}][bgm_raw]amix=inputs=2:duration=first:normalize=0[bed_mix]"
            )
            bed_label = "bed_mix"
        elif bgm_index is not None:
            filters.append(
                f"[{bgm_index}:a]aformat=sample_rates=48000:channel_layouts=stereo,"
                f"atrim=0:{total_duration:.3f},volume={bgm_volume_db}dB[bgm_base]"
            )
            bed_label = "bgm_base"
        elif clip_audio_label is not None:
            bed_label = clip_audio_label

        if bed_label is not None and vo_mix_label is not None:
            filters.append(f"[{vo_mix_label}]asplit=2[vo_sc][vo_main]")
            ref_vol = bgm_volume_db if bgm_index is not None else clip_volume_db
            duck_ratio = max(2.0, min(20.0, abs(duck_bgm_db - ref_vol) + 4.0))
            filters.append(
                f"[{bed_label}][vo_sc]sidechaincompress=threshold=0.02:ratio={duck_ratio:.1f}:attack=150:release=600[bed_ducked]"
            )
            filters.append(
                f"[bed_ducked][vo_main]amix=inputs=2:duration=first:normalize=0,"
                f"afade=t=out:st={audio_fade_st:.3f}:d={audio_fade_d:.3f}[aout]"
            )
            audio_map = "[aout]"
        elif bed_label is not None:
            filters.append(
                f"[{bed_label}]afade=t=out:st={audio_fade_st:.3f}:d={audio_fade_d:.3f}[aout]"
            )
            audio_map = "[aout]"
        elif vo_mix_label is not None:
            filters.append(f"[{vo_mix_label}]acopy[aout]")
            audio_map = "[aout]"

        cmd.extend(["-filter_complex", ";".join(filters)])
        cmd.extend(["-map", f"[{current_v}]"])
        if audio_map:
            cmd.extend(["-map", audio_map, "-c:a", "aac", "-b:a", "192k"])
        else:
            cmd.append("-an")

        cmd.extend(
            [
                "-c:v",
                "libx264",
                "-pix_fmt",
                "yuv420p",
                "-preset",
                "veryfast",
                "-crf",
                "20",
                "-movflags",
                "+faststart",
                "-shortest",
                str(Path(output_path).resolve()),
            ]
        )
        return cmd

    async def assemble(
        self,
        video_paths: list[Path],
        output_path: Path,
        bgm_path: Path | None = None,
        bgm_volume_db: float = -14.0,
        voiceover_clips: list[VoiceoverClip] | None = None,
        duck_bgm_db: float = -20.0,
        subtitle_path: Path | None = None,
        transitions: list[str | None] | None = None,
        resolution: tuple[int, int] = (1280, 720),
        fps: int = 30,
        keep_clip_audio: bool = False,
        clip_volume_db: float = 0.0,
    ) -> dict[str, Any]:
        if not video_paths:
            raise ValueError("video_paths cannot be empty")
        for vp in video_paths:
            if not Path(vp).is_file():
                raise FileNotFoundError(f"Video clip not found: {vp}")

        output_path = Path(output_path).resolve()
        output_path.parent.mkdir(parents=True, exist_ok=True)

        durations: list[float] = []
        has_audios: list[bool] = []
        for vp in video_paths:
            d, has_a = await self.probe_media(vp)
            durations.append(d if d > 0 else 4.0)
            has_audios.append(has_a)

        cmd = self.build_command(
            video_paths=video_paths,
            output_path=output_path,
            clip_durations=durations,
            bgm_path=bgm_path,
            bgm_volume_db=bgm_volume_db,
            voiceover_clips=voiceover_clips,
            duck_bgm_db=duck_bgm_db,
            subtitle_path=subtitle_path,
            transitions=transitions,
            resolution=resolution,
            fps=fps,
            keep_clip_audio=keep_clip_audio,
            clip_volume_db=clip_volume_db,
            clip_has_audio=has_audios,
        )

        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=self.config.subprocess_env(),
        )
        _, stderr_b = await proc.communicate()
        if proc.returncode != 0:
            err = stderr_b.decode("utf-8", errors="replace").strip()
            raise RuntimeError(f"FFmpeg assembly failed (exit {proc.returncode}): {err[:800]}")

        final_duration = await self.probe_duration(output_path)
        return {
            "output_path": str(output_path),
            "duration_sec": round(final_duration, 3),
            "clip_count": len(video_paths),
            "has_clip_audio": bool(keep_clip_audio and any(has_audios)),
            "has_bgm": bool(bgm_path and Path(bgm_path).is_file()),
            "has_voiceover": bool(voiceover_clips),
            "has_subtitles": bool(subtitle_path and Path(subtitle_path).is_file()),
        }
