"""Google Flow Music (flowmusic.google) adapter over local Chrome CDP.

Connects to the user's already-authenticated visible Chrome session via CDP
(`http://127.0.0.1:9222`). If Google asks for sign-in, 2FA, or human
verification, this adapter pauses cleanly by raising
`SessionVerificationRequiredError` without attempting any bypass.
"""

from __future__ import annotations

import asyncio
import re
from pathlib import Path
from typing import Any

from google_flow_studio.adapters.base import SessionVerificationRequiredError
from google_flow_studio.adapters.browser import ChromeSessionManager, FLOW_MUSIC_URL
from google_flow_studio.config import StudioConfig

FLOW_MUSIC_SETTINGS_URL = "https://www.flowmusic.app/settings"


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
    "免费注册",
)

_CREDITS_PATTERNS = (
    re.compile(r"([\d,]+)\s*可用", re.IGNORECASE),
    re.compile(r"([\d,]+)\s*available", re.IGNORECASE),
    re.compile(r"(?:积分|Credits)\s*\n\s*([\d,]+)", re.IGNORECASE),
)
_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_USAGE_ROW_RE = re.compile(
    r"^(?P<date>[A-Z][a-z]{2}\s+\d{1,2},\s+\d{4}|\d{4}[-/年]\d{1,2}[-/月]\d{1,2}日?)\t(?P<details>[^\t]+)\t(?P<delta>[+-]?\d+)$"
)


def parse_flow_music_settings_text(body_text: str) -> dict[str, Any]:
    """Parse available Flow Music credits, account email, and recent usage rows from /settings text."""
    credits_val: int | None = None
    for pat in _CREDITS_PATTERNS:
        m = pat.search(body_text)
        if m:
            try:
                credits_val = int(m.group(1).replace(",", ""))
                break
            except ValueError:
                pass

    email_match = _EMAIL_RE.search(body_text)
    account = email_match.group(0) if email_match else None

    recent_usage: list[dict[str, Any]] = []
    for line in body_text.splitlines():
        m = _USAGE_ROW_RE.match(line.strip())
        if m:
            recent_usage.append(
                {
                    "date": m.group("date"),
                    "details": m.group("details").strip(),
                    "credits_change": int(m.group("delta")),
                }
            )

    return {
        "credits": credits_val,
        "account": account,
        "recent_usage": recent_usage,
    }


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

    async def get_credits(self, timeout_sec: float = 15.0) -> dict[str, Any] | None:
        """Query Flow Music available credits from https://www.flowmusic.app/settings via Chrome CDP.

        Spends 0 credits. Returns None if Chrome CDP is unavailable or the user is not signed in.
        """
        if not await self.session_manager.is_cdp_ready():
            return None

        try:
            from playwright.async_api import async_playwright
        except Exception:
            return None

        try:
            async with async_playwright() as p:
                browser = await p.chromium.connect_over_cdp(self.config.cdp_url)
                context = browser.contexts[0] if browser.contexts else await browser.new_context()
                page = await context.new_page()
                try:
                    await page.goto(
                        FLOW_MUSIC_SETTINGS_URL,
                        wait_until="domcontentloaded",
                        timeout=int(timeout_sec * 1000),
                    )
                    loop = asyncio.get_running_loop()
                    deadline = loop.time() + min(timeout_sec, 8.0)
                    parsed: dict[str, Any] = {"credits": None, "account": None, "recent_usage": []}
                    while loop.time() < deadline:
                        current_url = (page.url or "").lower()
                        if any(marker.lower() in current_url for marker in LOGIN_URL_MARKERS):
                            return None
                        try:
                            body_text = await page.inner_text("body", timeout=3000)
                        except Exception:
                            body_text = ""
                        lower_body = body_text.lower()
                        if any(marker in lower_body for marker in VERIFICATION_TEXT_MARKERS):
                            return None
                        parsed = parse_flow_music_settings_text(body_text)
                        if parsed["credits"] is not None:
                            break
                        await asyncio.sleep(0.5)

                    if parsed["credits"] is None:
                        return None
                    return {
                        "provider": "flow_music_cdp",
                        "url": FLOW_MUSIC_SETTINGS_URL,
                        **parsed,
                    }
                finally:
                    await page.close()
        except Exception:
            return None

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
                "textarea[placeholder*='Message Producer']",
                "textarea[aria-label*='Chat message']",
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

            # Capture existing songs, audio sources, and download buttons so we never grab an older track
            existing_song_hrefs = set(
                await page.evaluate(
                    "() => Array.from(document.querySelectorAll('a[href^=\"/song/\"]')).map(a => a.getAttribute('href')).filter(Boolean)"
                )
            )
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

                # Strategy 0: new Flow Music chat-card song with "More options for <title>" -> Download -> MP3/WAV/M4A
                current_songs = await page.evaluate(
                    """() => Array.from(document.querySelectorAll('a[href^="/song/"]')).map(a => ({
                        href: a.getAttribute('href'),
                        title: a.getAttribute('aria-label') || (a.innerText || '').trim()
                    })).filter(x => x.href && x.title)"""
                )
                new_songs = [s for s in current_songs if s["href"] not in existing_song_hrefs]
                if new_songs:
                    title = new_songs[-1]["title"]
                    more_btn = page.get_by_role("button", name=f"More options for {title}", exact=True).first
                    if await more_btn.count() > 0 and await more_btn.is_visible():
                        try:
                            await page.keyboard.press("Escape")
                            await asyncio.sleep(0.3)
                            await more_btn.scroll_into_view_if_needed()
                            await more_btn.click()
                            await asyncio.sleep(0.5)
                            dl_item = page.locator(
                                '[role="menuitem"]:has-text("Download"), [role="menuitem"]:has-text("下载")'
                            ).first
                            await dl_item.wait_for(state="visible", timeout=8000)
                            await dl_item.click()
                            await asyncio.sleep(0.5)
                            fmt = output_path.suffix.lstrip(".").upper()
                            if fmt not in ("MP3", "WAV", "M4A"):
                                fmt = "MP3"
                            fmt_item = page.locator(f'[role="menuitem"]:has-text("{fmt}")').first
                            await fmt_item.wait_for(state="visible", timeout=8000)
                            async with page.expect_download(timeout=45000) as dl_info:
                                await fmt_item.click()
                            download = await dl_info.value
                            await download.save_as(str(output_path))
                            downloaded = True
                            break
                        except Exception:
                            await page.keyboard.press("Escape")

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
