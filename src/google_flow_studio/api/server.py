"""Local FastAPI HTTP service for cross-project integration (web, scripts, n8n, Dify)."""

from __future__ import annotations

from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, HTTPException, Query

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


def create_app(service: StudioService | None = None) -> FastAPI:
    studio = service or StudioService()

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        studio.queue.start()
        try:
            yield
        finally:
            await studio.queue.stop()

    app = FastAPI(
        title="Google Flow Studio API",
        version="0.1.0",
        description=(
            "Local reusable media pipeline backed by Google Flow, Google Flow Music, "
            "Edge TTS, and FFmpeg (self-contained runtime state and outputs)."
        ),
        lifespan=lifespan,
    )
    app.state.studio = studio

    @app.get("/health")
    async def health() -> dict[str, Any]:
        return await studio.health()

    @app.get("/api/v1/credits")
    async def get_credits() -> dict[str, Any]:
        return await studio.get_credits()

    @app.post("/api/v1/auth/chrome")
    async def open_chrome_login() -> dict[str, Any]:
        try:
            return studio.open_chrome_for_login()
        except Exception as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc

    # ---- Characters & Styles ----

    @app.get("/api/v1/characters")
    async def list_characters() -> list[dict[str, Any]]:
        return [c.model_dump() for c in studio.list_characters()]

    @app.post("/api/v1/characters")
    async def create_character(
        spec: CharacterSpec,
        wait: bool = Query(default=False, description="Wait for job completion before returning."),
    ) -> dict[str, Any]:
        try:
            job = await studio.submit_create_character(spec, wait=wait)
        except (ValueError, FileNotFoundError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return job.model_dump()

    @app.get("/api/v1/styles")
    async def list_styles() -> list[dict[str, Any]]:
        return [s.model_dump() for s in studio.list_styles()]

    @app.post("/api/v1/styles")
    async def upsert_style(style: StyleSpec) -> dict[str, Any]:
        try:
            return studio.upsert_style(style).model_dump()
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    # ---- Atomic Generators ----

    @app.post("/api/v1/generate/image")
    async def generate_image(
        req: ImageGenerateRequest,
        wait: bool = Query(default=False),
    ) -> dict[str, Any]:
        try:
            job = await studio.submit_image(req, wait=wait)
        except (ValueError, FileNotFoundError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return job.model_dump()

    @app.post("/api/v1/generate/video")
    async def generate_video(
        req: VideoGenerateRequest,
        wait: bool = Query(default=False),
    ) -> dict[str, Any]:
        try:
            job = await studio.submit_video(req, wait=wait)
        except (ValueError, FileNotFoundError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return job.model_dump()

    @app.post("/api/v1/generate/music")
    async def generate_music(
        req: MusicGenerateRequest,
        wait: bool = Query(default=False),
    ) -> dict[str, Any]:
        try:
            job = await studio.submit_music(req, wait=wait)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return job.model_dump()

    @app.post("/api/v1/generate/voice")
    async def generate_voice(
        req: VoiceGenerateRequest,
        wait: bool = Query(default=False),
    ) -> dict[str, Any]:
        try:
            job = await studio.submit_voice(req, wait=wait)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return job.model_dump()

    # ---- Full Pipeline & Assembly ----

    @app.post("/api/v1/pipelines/run")
    async def run_pipeline(
        req: PipelineRunRequest,
        wait: bool = Query(default=False),
    ) -> dict[str, Any]:
        try:
            job = await studio.submit_pipeline(req, wait=wait)
        except (ValueError, FileNotFoundError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return job.model_dump()

    @app.post("/api/v1/assemble")
    async def assemble_video(
        req: AssembleRequest,
        wait: bool = Query(default=False),
    ) -> dict[str, Any]:
        try:
            job = await studio.submit_assemble(req, wait=wait)
        except (ValueError, FileNotFoundError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return job.model_dump()

    # ---- Jobs ----

    @app.get("/api/v1/jobs")
    async def list_jobs(limit: int = Query(default=50, ge=1, le=200)) -> list[dict[str, Any]]:
        return [j.model_dump() for j in studio.queue.list_jobs(limit=limit)]

    @app.get("/api/v1/jobs/{job_id}")
    async def get_job(job_id: str) -> dict[str, Any]:
        rec = studio.queue.get(job_id)
        if rec is None:
            raise HTTPException(status_code=404, detail=f"Job not found: {job_id}")
        return rec.model_dump()

    return app

