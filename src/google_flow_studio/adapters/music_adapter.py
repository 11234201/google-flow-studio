"""Google Flow Music (flowmusic.google) adapter over local Chrome CDP.

Connects to the user's already-authenticated visible Chrome session via CDP
(`http://127.0.0.1:9222`). If Google asks for sign-in, 2FA, or human
verification, this adapter pauses cleanly by raising
`SessionVerificationRequiredError` without attempting any bypass.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from google_flow_studio.adapters.base import SessionVerificationRequiredError
from google_flow_studio.adapters.browser import ChromeSessionManager, FLOW_MUSIC_URL
from google_flow_studio.config import StudioConfig


LOGIN_URL_MARKERS = (
    "accounts.google.com",
    "signin",
    "ServiceLogin",
    "challenge",
)

VERIFICATION_TEXT_MARKERS = (
    "verify it's you",
    "verify you are human",
    "i'm not a robot",
    "recaptcha",
    "sign in to continue",
    "sign in with google",
)


class FlowMusicAdapter:
    """Drives Google Flow Music (Lyria) via an authenticated Chrome CDP tab."""

    def __init__(
        self,
        config: StudioConfig,
        session_manager: ChromeSessionManager | None = None,
    ) -> None:
        self.config = config
        self.session_manager = session_manager or ChromeSessionManager(config)

    async def health(self) -> dict[str, Any]:
        cdp_ready = await self.session_manager.is_cdp_ready()
        playwright_ok = False
        try:
            import playwright  # noqa: F401

            playwright_ok = True
        except Exception:
            playwright_ok = False
        return {
            "provider": "flow_music_cdp",
            "url": FLOW_MUSIC_URL,
            "cdp_url": self.config.cdp_url,
            "cdp_connected": cdp_ready,
            "playwright_installed": playwright_ok,
            "profile_dir": str(self.config.chrome_profile_dir),
        }

    async def _check_page_for_auth_or_gate(self, page: Any) -> None:
        current_url = (page.url or "").lower()
        if any(marker.lower() in current_url for marker in LOGIN_URL_MARKERS):
            raise SessionVerificationRequiredError(
                f"Google Flow Music requires manual Google sign-in. Please sign in at {FLOW_MUSIC_URL} "
                f"inside the Chrome window (profile: {self.config.chrome_profile_dir}) and re-run."
            )
        try:
            body_text = (await page.inner_text("body", timeout=3000)).lower()
        except Exception:
            body_text = ""
        for marker in VERIFICATION_TEXT_MARKERS:
            if marker in body_text:
                raise SessionVerificationRequiredError(
                    f"Google Flow Music displayed a sign-in or verification prompt ('{marker}'). "
                    f"Please complete it manually in the visible Chrome window and re-run."
                )

    async def generate_music(
        self,
        prompt: str,
        output_path: Path,
        lyrics: str | None = None,
        instrumental: bool = True,
        duration_sec: int = 30,
        timeout_sec: int = 240,
    ) -> Path:
        """Generates a track on flowmusic.google and downloads it to output_path."""
        if not prompt.strip():
            raise ValueError("Music prompt cannot be empty.")
        if duration_sec <= 0:
            raise ValueError("duration_sec must be positive.")

        output_path = Path(output_path).resolve()
        output_path.parent.mkdir(parents=True, exist_ok=True)

        if not await self.session_manager.is_cdp_ready():
            raise SessionVerificationRequiredError(
                "Local Chrome CDP session is not running. Run "
                "`flow-studio auth chrome` (or scripts/open_chrome_login.ps1), "
                f"sign into {FLOW_MUSIC_URL}, and retry."
            )

        from playwright.async_api import async_playwright

        full_prompt = prompt.strip()
        if instrumental and "instrumental" not in full_prompt.lower():
            full_prompt = f"{full_prompt}, instrumental, no vocals"
        if lyrics and not instrumental:
            full_prompt = f"{full_prompt}\n\nLyrics:\n{lyrics.strip()}"
        if duration_sec:
            full_prompt = f"{full_prompt}\nTarget length: around {duration_sec} seconds."

        async with async_playwright() as p:
            browser = await p.chromium.connect_over_cdp(self.config.cdp_url)
            context = browser.contexts[0] if browser.contexts else await browser.new_context()

            # Reuse an existing Flow Music tab if open, otherwise open one
            page = None
            for existing in context.pages:
                u = existing.url or ""
                if "flowmusic.app" in u or "flowmusic.google" in u or "labs.google" in u:
                    page = existing
                    break
            if page is None:
                page = await context.new_page()

            await page.goto(FLOW_MUSIC_URL, wait_until="domcontentloaded", timeout=45000)
            await asyncio.sleep(2.5)
            await self._check_page_for_auth_or_gate(page)

            # Locate prompt input across Flow Music UI revisions
            prompt_selectors = [
                "textarea[placeholder*='Describe']",
                "textarea[placeholder*='music']",
                "textarea[placeholder*='song']",
                "textarea[placeholder*='prompt']",
                "div[contenteditable='true'][role='textbox']",
                "textarea",
            ]
            input_locator = None
            for selector in prompt_selectors:
                loc = page.locator(selector).first
                if await loc.count() > 0 and await loc.is_visible():
                    input_locator = loc
                    break

            if input_locator is None:
                await self._check_page_for_auth_or_gate(page)
                raise RuntimeError(
                    "Could not locate the prompt input on flowmusic.google. "
                    "Verify the page is signed in and ready in Chrome."
                )

            await input_locator.click()
            try:
                await input_locator.fill(full_prompt)
            except Exception:
                await page.keyboard.press("Control+A")
                await page.keyboard.type(full_prompt)

            # Capture existing audio sources and download buttons so we never grab an older track
            existing_srcs = set(
                await page.evaluate(
                    "() => Array.from(document.querySelectorAll('audio, audio source')).map(e => e.src).filter(Boolean)"
                )
            )
            download_locator = page.locator(
                "button[aria-label*='Download'], a[download], button:has-text('Download')"
            )
            initial_download_count = await download_locator.count()

            # Submit via Generate/Send button or Enter
            submit_selectors = [
                "button[aria-label*='Send']",
                "button[aria-label*='Generate']",
                "button[aria-label*='Create']",
                "button:has-text('Generate')",
                "button:has-text('Create')",
                "button[type='submit']",
            ]
            clicked = False
            for selector in submit_selectors:
                btn = page.locator(selector).first
                if await btn.count() > 0 and await btn.is_visible() and await btn.is_enabled():
                    await btn.click()
                    clicked = True
                    break
            if not clicked:
                await input_locator.press("Enter")

            # Wait for either a downloadable audio button or a new <audio src> element
            loop = asyncio.get_running_loop()
            deadline = loop.time() + timeout_sec
            downloaded = False

            while loop.time() < deadline:
                await asyncio.sleep(3.0)
                await self._check_page_for_auth_or_gate(page)

                # Strategy 1: a NEW Download button appeared after submission
                current_dl_count = await download_locator.count()
                if current_dl_count > initial_download_count:
                    download_btn = download_locator.last
                    if await download_btn.is_visible():
                        try:
                            async with page.expect_download(timeout=15000) as dl_info:
                                await download_btn.click()
                            download = await dl_info.value
                            await download.save_as(str(output_path))
                            downloaded = True
                            break
                        except Exception:
                            pass

                # Strategy 2: new <audio src="..."> rendered in page
                current_srcs = await page.evaluate(
                    "() => Array.from(document.querySelectorAll('audio, audio source')).map(e => e.src).filter(Boolean)"
                )
                new_srcs = [s for s in current_srcs if s not in existing_srcs]
                if new_srcs:
                    audio_url = new_srcs[-1]
                    try:
                        data = await page.evaluate(
                            """async (url) => {
                                const res = await fetch(url);
                                if (!res.ok) {
                                    throw new Error('HTTP ' + res.status);
                                }
                                const buf = await res.arrayBuffer();
                                return Array.from(new Uint8Array(buf));
                            }""",
                            audio_url,
                        )
                        if data:
                            output_path.write_bytes(bytes(data))
                            downloaded = True
                            break
                    except Exception:
                        pass

            if not downloaded or not output_path.is_file() or output_path.stat().st_size == 0:
                raise TimeoutError(
                    f"Timed out after {timeout_sec}s waiting for Google Flow Music audio output."
                )

            return output_path
