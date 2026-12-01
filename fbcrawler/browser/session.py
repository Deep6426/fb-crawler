"""Browser session: one persistent, logged-in browser profile reused across runs.

Why persistent: logging in again and again is one of the strongest bot signals. We log in
by hand ONCE (python -m fbcrawler login) and the cookies stay in browser_profile/.
"""
from __future__ import annotations

import logging

from playwright.async_api import BrowserContext, Error as PlaywrightError, Page, async_playwright

from ..config import settings

log = logging.getLogger(__name__)

FB_HOME = "https://www.facebook.com/"

# Hide the most obvious automation flag. Real Chrome + persistent profile does the rest.
STEALTH_JS = """
Object.defineProperty(navigator, 'webdriver', { get: () => undefined });
"""


class NotLoggedInError(RuntimeError):
    """No valid Facebook session: run `python -m fbcrawler login` first."""


class CheckpointError(RuntimeError):
    """Facebook asked for verification. Stop and let a human handle it."""


class BrowserSession:
    def __init__(self, headless: bool | None = None) -> None:
        self.headless = settings.headless if headless is None else headless
        self._pw = None
        self.context: BrowserContext | None = None
        self.page: Page | None = None

    # ---------------------------------------------------------------- lifecycle
    async def start(self) -> "BrowserSession":
        self._pw = await async_playwright().start()
        settings.browser_profile_dir.mkdir(parents=True, exist_ok=True)
        kwargs = dict(
            user_data_dir=str(settings.browser_profile_dir),
            headless=self.headless,
            viewport={"width": settings.viewport_width, "height": settings.viewport_height},
            locale=settings.locale,
            timezone_id=settings.timezone_id,
            args=["--disable-blink-features=AutomationControlled"],
            ignore_default_args=["--enable-automation"],
        )
        channel = settings.browser_channel
        try:
            if channel:
                self.context = await self._pw.chromium.launch_persistent_context(channel=channel, **kwargs)
                log.info("Browser: installed %s", channel)
            else:
                raise PlaywrightError("no channel configured")
        except PlaywrightError as e:
            log.warning("Could not start '%s' (%s). Using bundled Chromium.", channel, str(e).splitlines()[0])
            self.context = await self._pw.chromium.launch_persistent_context(**kwargs)

        await self.context.add_init_script(STEALTH_JS)
        self.page = self.context.pages[0] if self.context.pages else await self.context.new_page()
        return self

    async def close(self) -> None:
        try:
            if self.context:
                await self.context.close()
        except Exception:  # noqa: BLE001 - browser already gone (e.g. after Ctrl+C)
            pass
        finally:
            if self._pw:
                try:
                    await self._pw.stop()
                except Exception:  # noqa: BLE001
                    pass

    async def __aenter__(self) -> "BrowserSession":
        return await self.start()

    async def __aexit__(self, *exc) -> None:
        await self.close()

    # ---------------------------------------------------------------- login state
    async def is_logged_in(self) -> bool:
        """Facebook sets the `c_user` cookie (your numeric user id) only when logged in."""
        cookies = await self.context.cookies(FB_HOME)
        return any(c["name"] == "c_user" and c["value"] for c in cookies)

    def check_blocked(self) -> None:
        url = self.page.url
        if "/checkpoint" in url:
            raise CheckpointError(f"Facebook verification required ({url}). Open the browser, solve it by hand, then resume.")
        if "/login" in url:
            raise NotLoggedInError("Session expired. Run: python -m fbcrawler login")

    async def ensure_logged_in(self) -> None:
        """Open the home feed first (like a person would) and confirm the session is valid."""
        if not await self.is_logged_in():
            raise NotLoggedInError("Not logged in. Run: python -m fbcrawler login")
        await self.page.goto(FB_HOME, wait_until="domcontentloaded")
        self.check_blocked()
        if not await self.is_logged_in():
            raise NotLoggedInError("Session expired. Run: python -m fbcrawler login")
        log.info("Session OK (logged in)")
