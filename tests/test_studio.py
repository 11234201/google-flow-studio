"""Comprehensive unit and real-FFmpeg end-to-end tests for Google Flow Studio."""

from __future__ import annotations

import asyncio
import json
import struct
import subprocess
import wave
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from google_flow_studio.adapters.base import SessionVerificationRequiredError
from google_flow_studio.adapters.music_adapter import parse_flow_music_settings_text
from google_flow_studio.api.server import create_app
from google_flow_studio.config import StudioConfig
from google_flow_studio.core.assembler import (
    FFmpegAssembler,
    VoiceoverClip,
    compute_scene_timeline,
    merge_srt_files,
)
from google_flow_studio.core.manifest import ManifestStore, compute_cache_hash
from google_flow_studio.core.pipeline import load_storyboard_file
from google_flow_studio.core.queue import SerialJobQueue
from google_flow_studio.core.registry import AssetRegistry
from google_flow_studio.mcp.server import create_mcp_server
from google_flow_studio.models import (
    AssemblySpec,
    AudioSpec,
    BgmSpec,
    CharacterSpec,
    JobStatus,
    MusicGenerateRequest,
    PipelineRunRequest,
    ProjectMeta,
    SceneSpec,
    StoryboardSpec,
    StyleSpec,
    VoiceoverSpec,
)
from google_flow_studio.service import StudioService


def _write_tiny_png(path: Path) -> Path:
    # Minimal valid 1x1 PNG
    png_bytes = (
        b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
        b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc\xf8\xcf\xc0"
        b"\x00\x00\x03\x01\x01\x00\x18\xdd\x8d\xb0\x00\x00\x00\x00IEND\xaeB`\x82"
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(png_bytes)
    return path


def _write_tone_wav(path: Path, duration_sec: float = 1.5, freq_hz: int = 440) -> Path:
    import math

    path.parent.mkdir(parents=True, exist_ok=True)
    sample_rate = 24000
    n_samples = int(sample_rate * duration_sec)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        frames = bytearray()
        for i in range(n_samples):
            val = int(12000 * math.sin(2 * math.pi * freq_hz * i / sample_rate))
            frames.extend(struct.pack("<h", val))
        wf.writeframes(bytes(frames))
    return path


def _write_real_mp4(ffmpeg_exe: str, path: Path, color: str = "blue", duration_sec: float = 2.0) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        ffmpeg_exe,
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        "-f",
        "lavfi",
        "-i",
        f"color=c={color}:s=320x180:r=24:d={duration_sec}",
        "-c:v",
        "libx264",
        "-pix_fmt",
        "yuv420p",
        str(path),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True)
    assert res.returncode == 0, f"Failed creating test mp4: {res.stderr}"
    return path


class MockFlowAdapter:
    def __init__(self, ffmpeg_exe: str) -> None:
        self.ffmpeg_exe = ffmpeg_exe
        self.calls: list[str] = []
        self.credits_balance: int = 1000

    async def health(self) -> dict[str, Any]:
        return {"provider": "mock_flow", "installed": True, "authenticated": True}

    async def get_credits(self) -> dict[str, Any]:
        return {"credits": self.credits_balance, "profile": "mock_profile", "account": "mock@example.com"}

    async def create_character(
        self,
        character_id: str,
        description: str,
        output_dir: Path,
        reference_image: Path | None = None,
    ) -> dict[str, Any]:
        self.calls.append(f"char:{character_id}")
        portrait = output_dir / f"{character_id}_portrait.png"
        _write_tiny_png(portrait)
        return {
            "character_id": character_id,
            "reference_image": str(portrait),
            "flow_character_handle": f"@{character_id}",
        }

    async def generate_image(
        self,
        prompt: str,
        output_path: Path,
        aspect_ratio: str = "16:9",
        reference_images: list[str] | None = None,
    ) -> Path:
        self.calls.append(f"image:{output_path.stem}")
        return _write_tiny_png(output_path)

    async def generate_video(
        self,
        prompt: str,
        output_path: Path,
        aspect_ratio: str = "16:9",
        image_path: Path | None = None,
        end_image_path: Path | None = None,
        duration_sec: float = 2.0,
    ) -> Path:
        self.calls.append(f"video:{output_path.stem}")
        self.credits_balance -= 5
        color = "navy" if "01" in output_path.stem else "darkred"
        return _write_real_mp4(self.ffmpeg_exe, output_path, color=color, duration_sec=2.0)


class MockMusicAdapter:
    def __init__(self) -> None:
        self.calls: list[str] = []
        self.credits_balance: int = 30560

    async def health(self) -> dict[str, Any]:
        return {"provider": "mock_music", "cdp_connected": True}

    async def get_credits(self) -> dict[str, Any]:
        return {
            "provider": "mock_music",
            "credits": self.credits_balance,
            "account": "mock@example.com",
            "recent_usage": [],
        }

    async def generate_music(
        self,
        prompt: str,
        output_path: Path,
        lyrics: str | None = None,
        instrumental: bool = True,
        duration_sec: int = 30,
    ) -> Path:
        self.calls.append("bgm")
        self.credits_balance -= 5
        # FFmpeg accepts WAV content regardless of extension or we save as .wav/.mp3
        return _write_tone_wav(output_path, duration_sec=4.0, freq_hz=220)


class MockVoiceAdapter:
    def __init__(self) -> None:
        self.calls: list[str] = []

    async def health(self) -> dict[str, Any]:
        return {"provider": "mock_voice", "installed": True}

    async def generate_voice(
        self,
        text: str,
        output_path: Path,
        voice: str = "zh-CN-YunxiNeural",
        rate: str = "+0%",
        pitch: str = "+0Hz",
        subtitle_path: Path | None = None,
    ) -> tuple[Path, Path | None]:
        self.calls.append(f"voice:{output_path.stem}")
        _write_tone_wav(output_path, duration_sec=1.2, freq_hz=520)
        if subtitle_path is not None:
            subtitle_path.parent.mkdir(parents=True, exist_ok=True)
            subtitle_path.write_text(
                f"1\n00:00:00,000 --> 00:00:01,200\n{text}\n",
                encoding="utf-8",
            )
        return output_path, subtitle_path


@pytest.fixture
def studio_env(tmp_path: Path) -> tuple[StudioService, MockFlowAdapter, MockMusicAdapter, MockVoiceAdapter]:
    cfg = StudioConfig(repo_root=tmp_path)
    assert cfg.ffmpeg_executable is not None, "Bundled imageio-ffmpeg must be available"
    flow = MockFlowAdapter(cfg.ffmpeg_executable)
    music = MockMusicAdapter()
    voice = MockVoiceAdapter()
    service = StudioService(
        config=cfg,
        flow_adapter=flow,
        music_adapter=music,
        voice_adapter=voice,
    )
    return service, flow, music, voice


def test_config_strictly_scoped_under_repo_root(tmp_path: Path) -> None:
    cfg = StudioConfig(repo_root=tmp_path)
    env = cfg.subprocess_env()
    for key in ("PLAYWRIGHT_BROWSERS_PATH", "PIP_CACHE_DIR", "GFLOW_CLI_HOME", "GFLOW_CLI_OUTPUT_DIR", "GFLOW_CLI_DB_PATH"):
        assert str(tmp_path.resolve()).lower() in env[key].lower(), f"{key} escaped repo_root: {env[key]}"


def test_registry_character_and_style_expansion(tmp_path: Path) -> None:
    reg = AssetRegistry(tmp_path / "registry.json")
    portrait = _write_tiny_png(tmp_path / "kuro.png")
    reg.upsert_style(StyleSpec(name="anime", prompt_prefix="Anime film", negative_hints="blurry"))
    reg.upsert_character(
        CharacterSpec(
            id="kuro",
            display_name="Kuro",
            description="black cat detective",
            reference_image=str(portrait),
        )
    )

    # Reload from disk to verify persistence
    reg2 = AssetRegistry(tmp_path / "registry.json")
    prompt, refs = reg2.expand_prompt("@kuro walks in rain", style=reg2.get_style("anime"))
    assert "Anime film" in prompt
    assert "black cat detective" in prompt
    assert "Avoid: blurry" in prompt
    assert refs == [str(portrait.resolve())]


def test_manifest_cache_and_invalidation(tmp_path: Path) -> None:
    store = ManifestStore(tmp_path / "proj", project_id="p1", title="Test")
    artifact = _write_tiny_png(tmp_path / "proj" / "s1.png")
    h1 = compute_cache_hash({"prompt": "cat"})
    store.record("image:s1", "image", h1, artifact)
    assert store.get_cached("image:s1", h1) is not None
    assert store.get_cached("image:s1", compute_cache_hash({"prompt": "dog"})) is None
    artifact.unlink()
    assert store.get_cached("image:s1", h1) is None


async def test_serial_queue_and_waiting_for_user(tmp_path: Path) -> None:
    queue = SerialJobQueue(tmp_path / "jobs")
    order: list[str] = []

    async def job_a(_rec, _prog):
        order.append("a_start")
        await asyncio.sleep(0.05)
        order.append("a_end")
        return {"ok": True}

    async def job_b(_rec, _prog):
        order.append("b_start")
        raise SessionVerificationRequiredError("Please sign in to Google Flow")

    ja = await queue.submit("test", {}, job_a)
    jb = await queue.submit("test", {}, job_b)
    while ja.status in (JobStatus.QUEUED, JobStatus.RUNNING) or jb.status in (JobStatus.QUEUED, JobStatus.RUNNING):
        await asyncio.sleep(0.02)
    await queue.stop()

    assert order == ["a_start", "a_end", "b_start"]
    assert ja.status == JobStatus.COMPLETED
    assert jb.status == JobStatus.WAITING_FOR_USER
    assert "sign in" in (jb.action_required or "").lower()


async def test_full_pipeline_real_ffmpeg_caching_and_partial_rerun(
    studio_env: tuple[StudioService, MockFlowAdapter, MockMusicAdapter, MockVoiceAdapter],
) -> None:
    service, flow, music, voice = studio_env
    spec = StoryboardSpec(
        project=ProjectMeta(id="e2e-demo", title="E2E Demo", aspect_ratio="16:9", resolution="720p"),
        style=StyleSpec(name="neon", prompt_prefix="Neon cinema"),
        characters=[CharacterSpec(id="kuro", description="black cat detective")],
        audio=AudioSpec(
            bgm=BgmSpec(prompt="rainy lo-fi synth", duration_sec=6, volume_db=-14),
            voiceover=VoiceoverSpec(voice="zh-CN-YunxiNeural", duck_bgm_db=-20),
        ),
        scenes=[
            SceneSpec(
                id="scene_01",
                characters=["kuro"],
                image_prompt="@kuro on rooftop",
                video_prompt="slow push in",
                duration_sec=2.0,
                narration="第一幕测试旁白",
                transition_out="crossfade:0.4",
            ),
            SceneSpec(
                id="scene_02",
                characters=["kuro"],
                image_prompt="@kuro holding clue",
                video_prompt="gentle handheld",
                duration_sec=2.0,
                narration="第二幕测试旁白",
                transition_out="fade_black:0.4",
            ),
        ],
        assembly=AssemblySpec(burn_subtitles=True, output_filename="final.mp4"),
    )

    # First run: generates every stage and assembles a real MP4 with FFmpeg
    res1 = await service.pipeline.run(spec)
    final_mp4 = Path(res1["final_video"])
    assert final_mp4.is_file() and final_mp4.stat().st_size > 1000
    assert Path(res1["manifest_path"]).is_file()
    assert res1["assembly"]["duration_sec"] > 2.5
    assert res1["assembly"]["has_bgm"] is True
    assert res1["assembly"]["has_voiceover"] is True
    assert res1["assembly"]["has_subtitles"] is True
    assert len(res1["cache_hits"]) == 0

    # Second run: 100% cache hit, zero extra adapter calls!
    flow.calls.clear()
    music.calls.clear()
    voice.calls.clear()
    res2 = await service.pipeline.run(spec)
    assert flow.calls == []
    assert music.calls == []
    assert voice.calls == []
    assert "image:scene_01" in res2["cache_hits"]
    assert "video:scene_02" in res2["cache_hits"]
    assert "audio:bgm" in res2["cache_hits"]

    # Partial rerun: force only scene_02 -> scene_01 stays cached!
    flow.calls.clear()
    res3 = await service.pipeline.run(spec, only_scenes=["scene_02"], force=True)
    assert "image:scene_02" in flow.calls
    assert "video:scene_02" in flow.calls
    assert "image:scene_01" not in flow.calls
    assert "video:scene_01" not in flow.calls
    assert "image:scene_01" in res3["cache_hits"]


def test_storyboard_template_parses_cleanly() -> None:
    template_path = Path(__file__).resolve().parents[1] / "templates" / "storyboard.example.yaml"
    spec = load_storyboard_file(template_path)
    assert spec.project.id == "demo-cyberpunk-cat"
    assert len(spec.scenes) == 2
    assert spec.audio.bgm is not None


def test_http_api_endpoints(
    studio_env: tuple[StudioService, MockFlowAdapter, MockMusicAdapter, MockVoiceAdapter],
) -> None:
    service, _, _, _ = studio_env
    app = create_app(service=service)
    with TestClient(app) as client:
        r_health = client.get("/health")
        assert r_health.status_code == 200
        assert r_health.json()["status"] == "ok"

        r_style = client.post("/api/v1/styles", json={"name": "cyber", "prompt_prefix": "Cyberpunk"})
        assert r_style.status_code == 200

        r_char = client.post(
            "/api/v1/characters?wait=true",
            json={"id": "hero", "description": "futuristic courier"},
        )
        assert r_char.status_code == 200
        assert r_char.json()["status"] == "completed"

        r_img = client.post(
            "/api/v1/generate/image?wait=true",
            json={"prompt": "@hero on bike", "style_name": "cyber"},
        )
        assert r_img.status_code == 200
        assert r_img.json()["status"] == "completed"
        assert Path(r_img.json()["result"]["path"]).is_file()

        r_vo = client.post(
            "/api/v1/generate/voice?wait=true",
            json={"text": "测试配音", "generate_srt": True},
        )
        assert r_vo.status_code == 200
        assert r_vo.json()["status"] == "completed"
        assert Path(r_vo.json()["result"]["subtitle_path"]).is_file()

        r_jobs = client.get("/api/v1/jobs")
        assert r_jobs.status_code == 200
        assert len(r_jobs.json()) >= 3


async def test_mcp_server_tools_registered(
    studio_env: tuple[StudioService, MockFlowAdapter, MockMusicAdapter, MockVoiceAdapter],
) -> None:
    service, _, _, _ = studio_env
    mcp = create_mcp_server(service=service)
    tools = await mcp.list_tools()
    names = {t.name for t in tools}
    expected = {
        "gfs_status",
        "gfs_open_chrome_login",
        "gfs_list_characters",
        "gfs_create_character",
        "gfs_upsert_style",
        "gfs_generate_image",
        "gfs_generate_video",
        "gfs_generate_music",
        "gfs_generate_voice",
        "gfs_run_storyboard",
        "gfs_assemble_video",
        "gfs_get_job",
    }
    assert expected.issubset(names)

    status_res = await mcp.call_tool("gfs_status", {})
    raw_text = status_res[0].text if isinstance(status_res, list) else str(status_res)
    assert "ok" in raw_text


def test_merge_srt_shifts_timestamps(tmp_path: Path) -> None:
    s1 = tmp_path / "s1.srt"
    s2 = tmp_path / "s2.srt"
    s1.write_text("1\n00:00:00,000 --> 00:00:01,500\nLine one\n", encoding="utf-8")
    s2.write_text("1\n00:00:00,000 --> 00:00:01,000\nLine two\n", encoding="utf-8")
    merged = merge_srt_files(
        [
            VoiceoverClip(path=tmp_path / "a.wav", start_sec=0.0, subtitle_path=s1),
            VoiceoverClip(path=tmp_path / "b.wav", start_sec=2.5, subtitle_path=s2),
        ],
        tmp_path / "merged.srt",
    )
    assert merged is not None
    content = merged.read_text(encoding="utf-8")
    assert "00:00:02,500 --> 00:00:03,500" in content


def test_compute_scene_timeline_mixed_crossfade_and_hard_cuts() -> None:
    starts, xfades, total = compute_scene_timeline(
        [4.0, 4.0, 4.0],
        ["crossfade:0.5", None, "fade_black:0.8"],
    )
    assert starts == pytest.approx([0.0, 3.5, 7.5])
    assert xfades == pytest.approx([0.5, 0.0])
    assert total == pytest.approx(11.5)


async def test_ffmpeg_short_voiceover_does_not_truncate_bgm(tmp_path: Path) -> None:
    cfg = StudioConfig(repo_root=tmp_path)
    assert cfg.ffmpeg_executable is not None
    assembler = FFmpegAssembler(cfg)

    clip1 = _write_real_mp4(cfg.ffmpeg_executable, tmp_path / "c1.mp4", color="navy", duration_sec=3.0)
    clip2 = _write_real_mp4(cfg.ffmpeg_executable, tmp_path / "c2.mp4", color="darkgreen", duration_sec=3.0)
    clip3 = _write_real_mp4(cfg.ffmpeg_executable, tmp_path / "c3.mp4", color="purple", duration_sec=2.0)
    bgm = _write_tone_wav(tmp_path / "bgm.wav", duration_sec=9.0, freq_hz=200)
    short_vo = _write_tone_wav(tmp_path / "vo.wav", duration_sec=1.0, freq_hz=440)

    out_mp4 = tmp_path / "mixed.mp4"
    info = await assembler.assemble(
        video_paths=[clip1, clip2, clip3],
        output_path=out_mp4,
        bgm_path=bgm,
        voiceover_clips=[VoiceoverClip(path=short_vo, start_sec=0.0)],
        transitions=["crossfade:0.5", None, "fade_black:0.5"],
        resolution=(320, 180),
        fps=24,
    )
    # 3.0 + 3.0 - 0.5 + 2.0 = 7.5s; must NOT be truncated to 1.0s by sidechaincompress!
    assert out_mp4.is_file()
    assert info["duration_sec"] >= 7.0


def test_serial_queue_recovers_stale_running_jobs_on_restart(tmp_path: Path) -> None:
    jobs_dir = tmp_path / "jobs"
    jobs_dir.mkdir(parents=True, exist_ok=True)
    stale_file = jobs_dir / "stale_001.json"
    stale_file.write_text(
        json.dumps(
            {
                "job_id": "stale_001",
                "kind": "video",
                "status": "running",
                "progress": "In flight",
            }
        ),
        encoding="utf-8",
    )
    queue = SerialJobQueue(jobs_dir)
    rec = queue.get("stale_001")
    assert rec is not None
    assert rec.status == JobStatus.FAILED
    assert "shutdown" in (rec.error or "").lower()


async def test_pipeline_validation_errors(
    studio_env: tuple[StudioService, MockFlowAdapter, MockMusicAdapter, MockVoiceAdapter],
) -> None:
    service, _, _, _ = studio_env
    empty_spec = StoryboardSpec(project=ProjectMeta(id="empty"), scenes=[])
    with pytest.raises(ValueError, match="at least one scene"):
        await service.pipeline.run(empty_spec)

    spec = StoryboardSpec(
        project=ProjectMeta(id="val-test"),
        scenes=[
            SceneSpec(id="s1", image_prompt="a", video_prompt="b"),
            SceneSpec(id="s2", image_prompt="c", video_prompt="d"),
        ],
    )
    with pytest.raises(ValueError, match="Unknown scene"):
        await service.pipeline.run(spec, only_scenes=["does_not_exist"])

    with pytest.raises(ValueError, match="no cached image"):
        await service.pipeline.run(spec, only_scenes=["s2"])


def test_http_api_validation_errors(
    studio_env: tuple[StudioService, MockFlowAdapter, MockMusicAdapter, MockVoiceAdapter],
    tmp_path: Path,
) -> None:
    service, _, _, _ = studio_env
    app = create_app(service=service)
    missing_png = str(tmp_path / "missing.png")
    missing_mp4 = str(tmp_path / "no_such_clip.mp4")
    out_mp4 = str(tmp_path / "out.mp4")
    with TestClient(app) as client:
        r_vid = client.post(
            "/api/v1/generate/video",
            json={"prompt": "test", "end_image_path": missing_png},
        )
        assert r_vid.status_code == 400

        r_vid_missing_init = client.post(
            "/api/v1/generate/video",
            json={"prompt": "test", "image_path": missing_png},
        )
        assert r_vid_missing_init.status_code == 400

        r_img_traversal = client.post(
            "/api/v1/generate/image",
            json={"prompt": "cat", "filename": "../escape.png"},
        )
        assert r_img_traversal.status_code == 400

        r_vo = client.post("/api/v1/generate/voice", json={"text": "   "})
        assert r_vo.status_code == 400

        r_music = client.post("/api/v1/generate/music", json={"prompt": "   "})
        assert r_music.status_code == 400

        r_asm = client.post(
            "/api/v1/assemble",
            json={"video_paths": [missing_mp4], "output_path": out_mp4},
        )
        assert r_asm.status_code == 400


async def test_mcp_error_handling_for_missing_storyboard(
    studio_env: tuple[StudioService, MockFlowAdapter, MockMusicAdapter, MockVoiceAdapter],
    tmp_path: Path,
) -> None:
    service, _, _, _ = studio_env
    mcp = create_mcp_server(service=service)
    res = await mcp.call_tool("gfs_run_storyboard", {"storyboard_path": str(tmp_path / "no_such_file.yaml")})
    raw = res[0].text if isinstance(res, list) else str(res)
    assert "failed" in raw.lower()

    res_vid = await mcp.call_tool(
        "gfs_generate_video",
        {"prompt": "walk", "image_path": str(tmp_path / "missing.png")},
    )
    raw_vid = res_vid[0].text if isinstance(res_vid, list) else str(res_vid)
    assert "failed" in raw_vid.lower()


def test_registry_character_mention_word_boundaries(tmp_path: Path) -> None:
    reg = AssetRegistry(tmp_path / "registry.json")
    p_li = _write_tiny_png(tmp_path / "li.png")
    p_lisa = _write_tiny_png(tmp_path / "lisa.png")
    reg.upsert_character(
        CharacterSpec(
            id="li",
            description="young swordsman",
            reference_image=str(p_li),
            flow_character_handle="CHAR_LI",
        )
    )
    reg.upsert_character(
        CharacterSpec(
            id="lisa",
            description="scientist with glasses",
            reference_image=str(p_lisa),
            flow_character_handle="CHAR_LISA",
        )
    )

    prompt, refs = reg.expand_prompt("@lisa inspects the laboratory alone")
    assert "CHAR_LISA" in prompt
    assert "CHAR_LI" not in prompt.replace("CHAR_LISA", "")
    assert "young swordsman" not in prompt
    assert refs == [str(p_lisa.resolve())]
    assert list(tmp_path.glob("*.tmp")) == []


async def test_pipeline_duplicate_ids_and_cleanup_flags(
    studio_env: tuple[StudioService, MockFlowAdapter, MockMusicAdapter, MockVoiceAdapter],
) -> None:
    service, _, _, _ = studio_env
    dup_spec = StoryboardSpec(
        project=ProjectMeta(id="dup-test"),
        scenes=[
            SceneSpec(id="s1", image_prompt="a", video_prompt="b"),
            SceneSpec(id="s1", image_prompt="c", video_prompt="d"),
        ],
    )
    with pytest.raises(ValueError, match="Duplicate scene id"):
        await service.pipeline.run(dup_spec)

    clean_spec = StoryboardSpec(
        project=ProjectMeta(id="cleanup-demo", aspect_ratio="16:9", resolution="720p"),
        scenes=[SceneSpec(id="only_one", image_prompt="sunset", video_prompt="pan", duration_sec=2.0)],
        assembly=AssemblySpec(
            burn_subtitles=False,
            keep_intermediates=False,
            export_manifest=False,
            output_filename="clean.mp4",
        ),
    )
    res = await service.pipeline.run(clean_spec)
    out_dir = Path(res["output_dir"])
    assert Path(res["final_video"]).is_file()
    assert res["manifest_path"] is None
    assert not (out_dir / "manifest.json").exists()
    assert not (out_dir / "images").exists()
    assert not (out_dir / "videos").exists()


async def test_ffmpeg_keep_clip_audio_with_acrossfade(tmp_path: Path) -> None:
    cfg = StudioConfig(repo_root=tmp_path)
    assert cfg.ffmpeg_executable is not None
    assembler = FFmpegAssembler(cfg)

    def _make_av_mp4(path: Path, color: str, freq: int, dur: float) -> Path:
        cmd = [
            cfg.ffmpeg_executable,
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            f"color=c={color}:s=320x180:r=24:d={dur}",
            "-f",
            "lavfi",
            "-i",
            f"sine=frequency={freq}:sample_rate=48000:duration={dur}",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            str(path),
        ]
        res = subprocess.run(cmd, capture_output=True, text=True)
        assert res.returncode == 0, res.stderr
        return path

    c1 = _make_av_mp4(tmp_path / "av1.mp4", "navy", 330, 3.0)
    c2 = _make_av_mp4(tmp_path / "av2.mp4", "darkred", 440, 3.0)
    c3_silent = _write_real_mp4(cfg.ffmpeg_executable, tmp_path / "silent3.mp4", color="darkgreen", duration_sec=2.0)
    out_mp4 = tmp_path / "asmr_merged.mp4"
    info = await assembler.assemble(
        video_paths=[c1, c2, c3_silent],
        output_path=out_mp4,
        transitions=["crossfade:0.5", None, "fade_black:0.5"],
        resolution=(320, 180),
        fps=24,
        keep_clip_audio=True,
    )
    assert out_mp4.is_file()
    assert info["has_clip_audio"] is True
    assert info["duration_sec"] == pytest.approx(7.5, abs=0.2)
    _, has_audio = await assembler.probe_media(out_mp4)
    assert has_audio is True


async def test_automatic_job_credit_and_usage_reporting(
    studio_env: tuple[StudioService, MockFlowAdapter, MockMusicAdapter, MockVoiceAdapter],
) -> None:
    service, flow, _, _ = studio_env
    spec = StoryboardSpec(
        project=ProjectMeta(id="usage-demo", aspect_ratio="16:9", resolution="720p"),
        scenes=[
            SceneSpec(id="s1", image_prompt="glass berry", video_prompt="slice", duration_sec=2.0),
            SceneSpec(id="s2", image_prompt="honeycomb", video_prompt="press", duration_sec=2.0),
        ],
    )
    job1 = await service.submit_pipeline(PipelineRunRequest(storyboard=spec), wait=True)
    assert job1.status == JobStatus.COMPLETED
    assert job1.usage is not None
    assert job1.usage.credits_before == 1000
    assert job1.usage.credits_after == 990
    assert job1.usage.credits_used == 10
    assert job1.usage.generated_count == 4
    assert job1.usage.cache_hit_count == 0
    assert job1.result is not None and job1.result["usage"]["credits_used"] == 10

    # Cached rerun spends 0 credits
    job2 = await service.submit_pipeline(PipelineRunRequest(storyboard=spec), wait=True)
    assert job2.usage is not None
    assert job2.usage.credits_before == 990
    assert job2.usage.credits_after == 990
    assert job2.usage.credits_used == 0
    assert job2.usage.generated_count == 0
    assert job2.usage.cache_hit_count == 4


def test_parse_flow_music_settings_text_zh_and_en() -> None:
    zh_sample = (
        "账号\nTestUser01\nuser@example.com\n"
        "用量\nDate\tDetails\tCredits change\n"
        "Dec 26, 2026\tChat\t-15\n"
        "Dec 26, 2026\tDaily Free Credits\t30\n"
        "积分\n30545 可用\n"
    )
    parsed_zh = parse_flow_music_settings_text(zh_sample)
    assert parsed_zh["credits"] == 30545
    assert parsed_zh["account"] == "user@example.com"
    assert len(parsed_zh["recent_usage"]) == 2
    assert parsed_zh["recent_usage"][0] == {
        "date": "Dec 26, 2026",
        "details": "Chat",
        "credits_change": -15,
    }

    en_sample = "Account\nuser@example.com\nCredits\n12,340 available\n"
    parsed_en = parse_flow_music_settings_text(en_sample)
    assert parsed_en["credits"] == 12340
    assert parsed_en["account"] == "user@example.com"


async def test_music_and_dual_pool_credit_reporting(
    studio_env: tuple[StudioService, MockFlowAdapter, MockMusicAdapter, MockVoiceAdapter],
) -> None:
    service, _, _, _ = studio_env
    credits = await service.get_credits()
    assert credits["status"] == "ok"
    assert credits["credits"] == 1000
    assert credits["music"]["status"] == "ok"
    assert credits["music"]["credits"] == 30560

    # Atomic music job tracks Flow Music credits without touching Flow credits
    m_job = await service.submit_music(
        MusicGenerateRequest(prompt="gentle piano lullaby", duration_sec=60),
        wait=True,
    )
    assert m_job.status == JobStatus.COMPLETED
    assert m_job.usage is not None
    assert m_job.usage.credits_used == 0
    assert m_job.usage.music_credits_before == 30560
    assert m_job.usage.music_credits_after == 30555
    assert m_job.usage.music_credits_used == 5

    # Storyboard with BGM tracks both Flow and Flow Music credits, and caches on rerun
    spec = StoryboardSpec(
        project=ProjectMeta(id="dual-pool-demo", aspect_ratio="16:9", resolution="720p"),
        audio=AudioSpec(bgm=BgmSpec(prompt="soft strings", duration_sec=6)),
        scenes=[SceneSpec(id="s1", image_prompt="moon", video_prompt="drift", duration_sec=2.0)],
    )
    p1 = await service.submit_pipeline(PipelineRunRequest(storyboard=spec), wait=True)
    assert p1.usage is not None
    assert p1.usage.credits_used == 5
    assert p1.usage.music_credits_before == 30555
    assert p1.usage.music_credits_after == 30550
    assert p1.usage.music_credits_used == 5

    p2 = await service.submit_pipeline(PipelineRunRequest(storyboard=spec), wait=True)
    assert p2.usage is not None
    assert p2.usage.credits_used == 0
    assert p2.usage.music_credits_used == 0
    assert p2.usage.music_credits_after == 30550




