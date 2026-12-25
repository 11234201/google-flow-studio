"""Persistent local Chrome CDP session manager (profile stored inside repo .runtime/)."""

from __future__ import annotations

import subprocess
from typing import Any

import httpx

from google_flow_studio.config import StudioConfig


FLOW_URL = "https://flow.google"
FLOW_MUSIC_URL = "https://flowmusic.google"


class ChromeSessionManager:
    """Manages a visible local Chrome instance with remote debugging enabled."""

    def __init__(self, config: StudioConfig) -> None:
        self.config = config
        self.config.ensure_dirs()

    async def is_cdp_ready(self, timeout: float = 2.0) -> bool:
        try:
            async with httpx.AsyncClient(timeout=timeout) as client:
                resp = await client.get(f"{self.config.cdp_url}/json/version")
                return resp.status_code == 200
        except Exception:
            return False

    async def cdp_info(self, timeout: float = 2.0) -> dict[str, Any] | None:
        try:
            async with httpx.AsyncClient(timeout=timeout) as client:
                resp = await client.get(f"{self.config.cdp_url}/json/version")
                if resp.status_code == 200:
                    return resp.json()
        except Exception:
            return None
        return None

    def launch_chrome(
        self,
        urls: list[str] | None = None,
    ) -> dict[str, Any]:
        """Launches real Chrome using the isolated repo-local profile for manual sign-in."""
        # If CDP is already active on this profile, report it cleanly instead of failing on lock
        try:
            resp = httpx.get(f"{self.config.cdp_url}/json/version", timeout=1.5)
            if resp.status_code == 200:
                return {
                    "already_running": True,
                    "cdp_url": self.config.cdp_url,
                    "profile_dir": str(self.config.chrome_profile_dir),
                    "urls": urls or [FLOW_URL, FLOW_MUSIC_URL],
                }
        except Exception:
            pass

        chrome = self.config.chrome_executable
        if not chrome:
            raise RuntimeError(
                "Google Chrome executable not found. Set FLOW_STUDIO_CHROME_PATH or install Chrome."
            )
        self.config.chrome_profile_dir.mkdir(parents=True, exist_ok=True)
        cmd = [
            chrome,
            f"--remote-debugging-port={self.config.cdp_port}",
            f"--user-data-dir={self.config.chrome_profile_dir}",
            "--no-first-run",
            "--no-default-browser-check",
        ]
        if urls:
            cmd.extend(urls)
        else:
            cmd.extend([FLOW_URL, FLOW_MUSIC_URL])

        proc = subprocess.Popen(
            cmd,
            env=self.config.subprocess_env(),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "DETACHED_PROCESS", 0)
            | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
        )
        return {
            "already_running": False,
            "pid": proc.pid,
            "cdp_url": self.config.cdp_url,
            "profile_dir": str(self.config.chrome_profile_dir),
            "urls": urls or [FLOW_URL, FLOW_MUSIC_URL],
        }
