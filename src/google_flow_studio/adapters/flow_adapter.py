"""Google Flow adapter powered by gflow-cli (self-contained repo-local storage)."""

from __future__ import annotations

import asyncio
import json
import re
import shutil
from pathlib import Path
from typing import Any

from google_flow_studio.adapters.base import SessionVerificationRequiredError
from google_flow_studio.config import StudioConfig

AUTH_ERROR_MARKERS = (
    "no saved session",
    "no profiles found",
    "profile not found",
    "not logged in",
    "session expired",
    "gflow auth login",
    "re-authenticate",
    "sign in",
    "authentication",
    "captcha",
    "recaptcha",
    "verify you are human",
)


def _find_produced_path(parsed: Any) -> Path | None:
    if isinstance(parsed, dict):
        for key in ("path", "file", "file_path", "output_path", "out_file", "output", "saved", "saved_path", "local_path"):
            val = parsed.get(key)
            if isinstance(val, str) and Path(val).is_file():
                return Path(val)
        for list_key in ("files", "paths", "images", "videos", "outputs"):
            vals = parsed.get(list_key)
            if isinstance(vals, list):
                for item in vals:
                    found = _find_produced_path(item)
                    if found:
                        return found
    elif isinstance(parsed, str) and Path(parsed).is_file():
        return Path(parsed)
    return None


def _find_with_alt_suffix(output_path: Path, suffixes: tuple[str, ...]) -> Path | None:
    if output_path.is_file():
        return output_path
    for ext in suffixes:
        candidate = output_path.with_suffix(ext)
        if candidate.is_file():
            return candidate
    return None


def _extract_json(text: str) -> dict[str, Any] | list[Any] | None:
    text = text.strip()
    if not text:
        return None
    try:
        return json.loads(text)
    except Exception:
        pass
    # Fallback: locate last JSON object in mixed stdout
    start = text.rfind("{")
    end = text.rfind("}")
    if start != -1 and end > start:
        try:
            return json.loads(text[start : end + 1])
        except Exception:
            return None
    return None


def _sanitize_gflow_prompt(prompt: str) -> str:
    """Strips local @character handles so gflow-cli does not look up nonexistent Flow catalog entities."""
    return re.sub(r"(?<!\w)@([\w-]+)", r"\1", prompt)


class GFlowAdapter:
    """Wraps gflow-cli commands for Google Flow Imagen, Veo, and Characters."""

    def __init__(self, config: StudioConfig, profile: str | None = None) -> None:
        self.config = config
        self.profile = profile

    def _require_gflow(self) -> str:
        if not self.config.gflow_executable or not Path(self.config.gflow_executable).is_file():
            raise RuntimeError(
                "gflow executable not found. Install gflow-cli into the project virtual environment (.venv)."
            )
        return self.config.gflow_executable

    async def _run_gflow(
        self,
        args: list[str],
        timeout_sec: int = 360,
    ) -> tuple[int, str, str]:
        exe = self._require_gflow()
        cmd = [exe, *args]
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=self.config.subprocess_env(),
            cwd=str(self.config.repo_root),
        )
        try:
            stdout_b, stderr_b = await asyncio.wait_for(proc.communicate(), timeout=timeout_sec)
        except asyncio.TimeoutError:
            proc.kill()
            try:
                await proc.communicate()
            except Exception:
                await proc.wait()
            raise TimeoutError(f"gflow command timed out after {timeout_sec}s: {' '.join(args)}")

        stdout = stdout_b.decode("utf-8", errors="replace").strip()
        stderr = stderr_b.decode("utf-8", errors="replace").strip()
        return proc.returncode or 0, stdout, stderr

    def _raise_for_gflow_error(self, action: str, code: int, stdout: str, stderr: str) -> None:
        combined = f"{stdout}\n{stderr}".strip()
        lower = combined.lower()
        if any(marker in lower for marker in AUTH_ERROR_MARKERS):
            raise SessionVerificationRequiredError(
                f"Google Flow session requires manual login/verification while running `{action}`. "
                f"Run `flow-studio auth gflow` (uses real Chrome with an isolated local profile) and retry.\nDetails: {combined[:400]}"
            )
        raise RuntimeError(f"gflow `{action}` failed (exit {code}): {combined[:600]}")

    async def health(self) -> dict[str, Any]:
        installed = bool(self.config.gflow_executable and Path(self.config.gflow_executable).is_file())
        if not installed:
            return {
                "provider": "gflow_cli",
                "installed": False,
                "authenticated": False,
                "gflow_home": str(self.config.gflow_home_dir),
            }
        args = ["auth", "status"]
        if self.profile:
            args.extend(["--profile", self.profile])
        code, stdout, stderr = await self._run_gflow(args, timeout_sec=30)
        return {
            "provider": "gflow_cli",
            "installed": True,
            "executable": self.config.gflow_executable,
            "authenticated": code == 0,
            "gflow_home": str(self.config.gflow_home_dir),
            "detail": (stdout or stderr)[:300],
        }

    async def get_credits(self) -> dict[str, Any] | None:
        """Reads current Google Flow credit balance via `gflow credits list --json` (spends 0 credits)."""
        installed = bool(self.config.gflow_executable and Path(self.config.gflow_executable).is_file())
        if not installed:
            return None
        args = ["credits", "list", "--json"]
        if self.profile:
            args.extend(["--profile", self.profile])
        try:
            code, stdout, _ = await self._run_gflow(args, timeout_sec=25)
        except Exception:
            return None
        if code != 0:
            return None
        parsed = _extract_json(stdout)
        if not isinstance(parsed, dict):
            return None
        profiles = parsed.get("profiles")
        active: dict[str, Any] = {}
        if isinstance(profiles, list):
            for p in profiles:
                if isinstance(p, dict) and (p.get("is_default") or not active):
                    active = p
        total = active.get("credits") if "credits" in active else parsed.get("total_credits")
        if not isinstance(total, (int, float)):
            return None
        return {
            "credits": int(total),
            "profile": active.get("profile") or self.profile,
            "account": active.get("email"),
            "profiles": profiles if isinstance(profiles, list) else [],
        }

    async def launch_interactive_login(self, include_music: bool = False) -> dict[str, Any]:
        """Opens Chrome via gflow auth login so the user can sign in interactively."""
        args = ["auth", "login", "--browser", "chrome"]
        if include_music:
            args.append("--music")
        if self.profile:
            args.extend(["--profile", self.profile])
        code, stdout, stderr = await self._run_gflow(args, timeout_sec=300)
        if code != 0:
            raise RuntimeError(f"gflow auth login failed (exit {code}): {(stdout + ' ' + stderr).strip()[:500]}")
        return {"authenticated": True, "detail": stdout[:300]}

    async def create_character(
        self,
        character_id: str,
        description: str,
        output_dir: Path,
        reference_image: Path | None = None,
        flow_project_id: str | None = None,
    ) -> dict[str, Any]:
        """Creates a consistent character portrait and optionally registers a Flow Character entity."""
        output_dir = Path(output_dir).resolve()
        output_dir.mkdir(parents=True, exist_ok=True)
        portrait_path = output_dir / f"{character_id}_portrait.png"

        if reference_image is not None:
            ref_path = Path(reference_image)
            if not ref_path.is_file():
                raise FileNotFoundError(f"Character reference_image not found: {reference_image}")
            portrait_path = output_dir / f"{character_id}_portrait{ref_path.suffix or '.png'}"
            if ref_path.resolve() != portrait_path:
                shutil.copy2(ref_path, portrait_path)
        else:
            portrait_prompt = (
                f"Character reference sheet portrait, clean neutral lighting, sharp facial details, "
                f"front and 3/4 view consistency anchor: {description}"
            )
            portrait_path = await self.generate_image(
                prompt=portrait_prompt,
                output_path=portrait_path,
                aspect_ratio="1:1",
            )

        entity_id: str | None = None
        if flow_project_id:
            args = [
                "character",
                "create",
                "--project",
                flow_project_id,
                "--name",
                character_id,
                "--image",
                str(portrait_path),
                "--json",
            ]
            if self.profile:
                args.extend(["--profile", self.profile])
            code, stdout, stderr = await self._run_gflow(args, timeout_sec=240)
            if code != 0:
                self._raise_for_gflow_error("character create", code, stdout, stderr)
            parsed = _extract_json(stdout)
            if isinstance(parsed, dict):
                entity_id = str(parsed.get("id") or parsed.get("character_id") or "")

        return {
            "character_id": character_id,
            "reference_image": str(portrait_path),
            "flow_character_handle": entity_id or f"@{character_id}",
        }

    async def generate_image(
        self,
        prompt: str,
        output_path: Path,
        aspect_ratio: str = "16:9",
        reference_images: list[str] | None = None,
    ) -> Path:
        output_path = Path(output_path).resolve()
        output_path.parent.mkdir(parents=True, exist_ok=True)

        args = [
            "image",
            "gen",
            "--provider",
            "flow",
            "--aspect",
            aspect_ratio,
            "--out-file",
            str(output_path),
            "--json",
        ]
        for ref in reference_images or []:
            ref_path = Path(ref)
            if not ref_path.is_file():
                raise FileNotFoundError(f"Reference image not found: {ref}")
            args.extend(["--ref", str(ref_path.resolve())])
        if self.profile:
            args.extend(["--profile", self.profile])
        args.extend(["--", _sanitize_gflow_prompt(prompt)])

        code, stdout, stderr = await self._run_gflow(args, timeout_sec=300)
        if code != 0:
            self._raise_for_gflow_error("image gen", code, stdout, stderr)

        if not output_path.is_file():
            found = _find_with_alt_suffix(output_path, (".jpg", ".jpeg", ".png", ".webp")) or _find_produced_path(
                _extract_json(stdout)
            )
            if found:
                if found.parent.resolve() == output_path.parent.resolve() and found.stem == output_path.stem:
                    return found
                target = output_path.with_suffix(found.suffix) if found.suffix else output_path
                if found.resolve() != target.resolve():
                    shutil.copy2(found, target)
                return target

        if not output_path.is_file():
            raise RuntimeError(f"gflow image gen finished without writing {output_path}. stdout={stdout[:300]}")
        return output_path

    async def generate_video(
        self,
        prompt: str,
        output_path: Path,
        aspect_ratio: str = "16:9",
        image_path: Path | None = None,
        end_image_path: Path | None = None,
        duration_sec: float = 8.0,
    ) -> Path:
        if end_image_path and not image_path:
            raise ValueError("end_image_path requires image_path (initial frame) to be set.")

        output_path = Path(output_path).resolve()
        output_path.parent.mkdir(parents=True, exist_ok=True)

        video_aspect = "9:16" if aspect_ratio == "9:16" else "16:9"
        args = [
            "video",
            "gen",
            "--aspect",
            video_aspect,
            "--out-file",
            str(output_path),
            "--json",
        ]
        if image_path is not None:
            init_path = Path(image_path)
            if not init_path.is_file():
                raise FileNotFoundError(f"Initial frame image not found: {image_path}")
            args.extend(["--initial-frame", str(init_path.resolve())])
            if end_image_path is not None:
                end_path = Path(end_image_path)
                if not end_path.is_file():
                    raise FileNotFoundError(f"End frame image not found: {end_image_path}")
                args.extend(["--end-frame", str(end_path.resolve())])
        if self.profile:
            args.extend(["--profile", self.profile])
        args.extend(["--", _sanitize_gflow_prompt(prompt)])

        code, stdout, stderr = await self._run_gflow(args, timeout_sec=600)
        if code != 0:
            self._raise_for_gflow_error("video gen", code, stdout, stderr)

        if not output_path.is_file():
            found = _find_with_alt_suffix(output_path, (".mp4", ".webm", ".mov")) or _find_produced_path(
                _extract_json(stdout)
            )
            if found:
                if found.parent.resolve() == output_path.parent.resolve() and found.stem == output_path.stem:
                    return found
                target = output_path.with_suffix(found.suffix) if found.suffix else output_path
                if found.resolve() != target.resolve():
                    shutil.copy2(found, target)
                return target

        if not output_path.is_file():
            raise RuntimeError(f"gflow video gen finished without writing {output_path}. stdout={stdout[:300]}")
        return output_path
