"""Human-like pacing: random delays, natural scrolling, mouse movement, rate limiting, breaks.

Bots are detected mostly by *rhythm*: fixed intervals, instant jumps to the bottom of the page,
no mouse movement, and too many page loads per minute. Everything here adds variation.
"""
from __future__ import annotations

import asyncio
import logging
import random
import time

from playwright.async_api import Page

from ..config import settings

log = logging.getLogger(__name__)


async def human_sleep(lo: float | None = None, hi: float | None = None) -> None:
    """Random pause. Occasionally much longer, like a person who got distracted."""
    lo = settings.min_action_delay if lo is None else lo
    hi = settings.max_action_delay if hi is None else hi
    delay = random.uniform(lo, hi)
    if random.random() < 0.08:
        delay += random.uniform(hi, hi * 3)
    await asyncio.sleep(delay)


async def move_mouse_randomly(page: Page) -> None:
    vp = page.viewport_size or {"width": 1366, "height": 768}
    x = random.uniform(vp["width"] * 0.2, vp["width"] * 0.8)
    y = random.uniform(vp["height"] * 0.2, vp["height"] * 0.8)
    await page.mouse.move(x, y, steps=random.randint(8, 25))


async def human_scroll(page: Page) -> None:
    """Scroll roughly one screen with the mouse wheel in small uneven steps, sometimes back up a bit."""
    vp = page.viewport_size or {"width": 1366, "height": 768}
    if random.random() < 0.5:
        await move_mouse_randomly(page)
    total = random.randint(int(vp["height"] * 0.6), int(vp["height"] * 1.4))
    done = 0
    while done < total:
        step = random.randint(80, 220)
        await page.mouse.wheel(0, step)
        done += step
        await asyncio.sleep(random.uniform(0.03, 0.12))
    if random.random() < 0.10:  # glance back up
        await page.mouse.wheel(0, -random.randint(150, 400))
        await asyncio.sleep(random.uniform(0.3, 0.9))
    await human_sleep(settings.scroll_pause_min, settings.scroll_pause_max)


class RateLimiter:
    """Allow at most N navigations per minute, with jitter so the gaps aren't identical."""

    def __init__(self, per_minute: int | None = None) -> None:
        self.interval = 60.0 / (per_minute or settings.max_navigations_per_minute)
        self._last = 0.0
        self._lock = asyncio.Lock()

    async def wait(self) -> None:
        async with self._lock:
            target = self._last + self.interval * random.uniform(0.8, 1.3)
            delay = target - time.monotonic()
            if delay > 0:
                await asyncio.sleep(delay)
            self._last = time.monotonic()


class BreakScheduler:
    """Every N scrolls, take a longer break (20-60 s by default)."""

    def __init__(self) -> None:
        self.count = 0

    async def tick(self) -> None:
        self.count += 1
        if self.count % settings.long_break_every_n_scrolls == 0:
            d = random.uniform(settings.long_break_min, settings.long_break_max)
            log.info("Taking a %.0f s break (human pacing)", d)
            await asyncio.sleep(d)
