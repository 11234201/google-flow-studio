"""Example: calling Google Flow Studio from any external project over local HTTP API.

Start the server first:
    ./scripts/start_server.ps1   (or `flow-studio serve`)
"""

from __future__ import annotations

import time
from pathlib import Path

import httpx

BASE_URL = "http://127.0.0.1:8765"
REPO_ROOT = Path(__file__).resolve().parents[1]


def wait_for_job(client: httpx.Client, job_id: str) -> dict:
    while True:
        resp = client.get(f"{BASE_URL}/api/v1/jobs/{job_id}")
        resp.raise_for_status()
        job = resp.json()
        print(f"[{job_id}] status={job['status']} progress={job['progress']}")
        if job["status"] in ("completed", "failed", "waiting_for_user"):
            return job
        time.sleep(1.5)


def main() -> None:
    with httpx.Client(timeout=60.0) as client:
        print("Health:", client.get(f"{BASE_URL}/health").json())

        # 1. Generate voiceover + SRT subtitles into any target project folder
        resp = client.post(
            f"{BASE_URL}/api/v1/generate/voice",
            json={
                "text": "欢迎使用 Google Flow Studio，跨项目视频、音频与图片自动化工作流已就绪。",
                "output_dir": str(REPO_ROOT / "outputs" / "example_call"),
                "filename": "intro.mp3",
                "voice": "zh-CN-YunxiNeural",
                "generate_srt": True,
            },
        )
        resp.raise_for_status()
        job = wait_for_job(client, resp.json()["job_id"])
        print("Voiceover result:", job)

        # 2. Submit a full storyboard pipeline
        # resp = client.post(
        #     f"{BASE_URL}/api/v1/pipelines/run",
        #     json={"storyboard_path": str(REPO_ROOT / "templates" / "storyboard.example.yaml")},
        # )
        # print("Pipeline job:", wait_for_job(client, resp.json()["job_id"]))


if __name__ == "__main__":
    main()
