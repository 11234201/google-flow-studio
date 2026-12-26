"""Central configuration for Google Flow Studio.

All runtime state, caches, browser profiles, and generated media stay
self-contained inside the repository root (or FLOW_STUDIO_ROOT).
"""

from __future__ import annotations

import os
import shutil
from dataclasses import dataclass, field
from pathlib import Path


def default_repo_root() -> Path:
    env_root = os.environ.get("FLOW_STUDIO_ROOT")
    if env_root:
        return Path(env_root).resolve()
    # src/google_flow_studio/config.py -> repo root
    return Path(__file__).resolve().parents[2]


def find_chrome_executable() -> str | None:
    env_chrome = os.environ.get("FLOW_STUDIO_CHROME_PATH")
    if env_chrome and Path(env_chrome).is_file():
        return env_chrome
    candidates = [
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        os.path.expandvars(r"%LocalAppData%\Google\Chrome\Application\chrome.exe"),
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        "/usr/bin/google-chrome",
        "/usr/bin/chromium",
    ]
    for path in candidates:
        if path and Path(path).is_file():
            return path
    return shutil.which("chrome") or shutil.which("google-chrome")


def find_ffmpeg_executable() -> str | None:
    env_ffmpeg = os.environ.get("FLOW_STUDIO_FFMPEG_PATH")
    if env_ffmpeg and Path(env_ffmpeg).is_file():
        return env_ffmpeg
    system_ffmpeg = shutil.which("ffmpeg")
    if system_ffmpeg:
        return system_ffmpeg
    try:
        import imageio_ffmpeg

        exe = imageio_ffmpeg.get_ffmpeg_exe()
        if exe and Path(exe).is_file():
            return exe
    except Exception:
        pass
    return None


def find_gflow_executable(repo_root: Path) -> str | None:
    env_gflow = os.environ.get("FLOW_STUDIO_GFLOW_PATH")
    if env_gflow and Path(env_gflow).is_file():
        return env_gflow
    venv_candidate = repo_root / ".venv" / "Scripts" / "gflow.exe"
    if venv_candidate.is_file():
        return str(venv_candidate)
    venv_unix = repo_root / ".venv" / "bin" / "gflow"
    if venv_unix.is_file():
        return str(venv_unix)
    return shutil.which("gflow")


@dataclass
class StudioConfig:
    repo_root: Path = field(default_factory=default_repo_root)
    api_host: str = field(default_factory=lambda: os.environ.get("FLOW_STUDIO_HOST", "127.0.0.1"))
    api_port: int = field(default_factory=lambda: int(os.environ.get("FLOW_STUDIO_PORT", "8765")))
    cdp_host: str = field(default_factory=lambda: os.environ.get("FLOW_STUDIO_CDP_HOST", "127.0.0.1"))
    cdp_port: int = field(default_factory=lambda: int(os.environ.get("FLOW_STUDIO_CDP_PORT", "9222")))
    chrome_executable: str | None = field(default_factory=find_chrome_executable)
    ffmpeg_executable: str | None = field(default_factory=find_ffmpeg_executable)
    gflow_executable: str | None = None

    def __post_init__(self) -> None:
        self.repo_root = Path(self.repo_root).resolve()
        if self.gflow_executable is None:
            self.gflow_executable = find_gflow_executable(self.repo_root)

    @property
    def runtime_dir(self) -> Path:
        return self.repo_root / ".runtime"

    @property
    def cache_dir(self) -> Path:
        return self.repo_root / ".cache"

    @property
    def chrome_profile_dir(self) -> Path:
        return self.runtime_dir / "chrome-profile"

    @property
    def gflow_home_dir(self) -> Path:
        return self.runtime_dir / "gflow-home"

    @property
    def registry_path(self) -> Path:
        return self.runtime_dir / "registry.json"

    @property
    def jobs_dir(self) -> Path:
        return self.runtime_dir / "jobs"

    @property
    def outputs_dir(self) -> Path:
        return self.repo_root / "outputs"

    @property
    def cdp_url(self) -> str:
        return f"http://{self.cdp_host}:{self.cdp_port}"

    def ensure_dirs(self) -> None:
        for directory in (
            self.runtime_dir,
            self.cache_dir,
            self.chrome_profile_dir,
            self.gflow_home_dir,
            self.jobs_dir,
            self.outputs_dir,
        ):
            directory.mkdir(parents=True, exist_ok=True)

    def subprocess_env(self) -> dict[str, str]:
        """Environment dict keeping caches, gflow-cli state, and browsers inside repo_root."""
        env = os.environ.copy()
        self.ensure_dirs()
        (self.cache_dir / "tmp").mkdir(parents=True, exist_ok=True)
        (self.outputs_dir / "gflow-raw").mkdir(parents=True, exist_ok=True)
        env["PLAYWRIGHT_BROWSERS_PATH"] = str(self.cache_dir / "ms-playwright")
        env["PIP_CACHE_DIR"] = str(self.cache_dir / "pip")
        env["FLOW_STUDIO_ROOT"] = str(self.repo_root)
        env["GFLOW_CLI_HOME"] = str(self.gflow_home_dir)
        env["GFLOW_CLI_OUTPUT_DIR"] = str(self.outputs_dir / "gflow-raw")
        env["GFLOW_CLI_DB_PATH"] = str(self.gflow_home_dir / "gflow.db")
        env["TEMP"] = str(self.cache_dir / "tmp")
        env["TMP"] = str(self.cache_dir / "tmp")
        if not env.get("GFLOW_CLI_BROWSER_PROXY"):
            proxy = (
                env.get("HTTPS_PROXY")
                or env.get("https_proxy")
                or env.get("HTTP_PROXY")
                or env.get("http_proxy")
            )
            if proxy and "@" not in proxy:
                env["GFLOW_CLI_BROWSER_PROXY"] = proxy.strip()
        env.setdefault("GFLOW_CLI_AGENT_CENTRIC_COMPOSER", "1")
        return env
