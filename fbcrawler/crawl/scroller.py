"""The scroll engine: scroll an infinite feed to the very end, detect stalls, recover, resume.

How "the end" is detected
  Facebook sends page_info.has_next_page with each batch. When it is False and no new items
  arrive, the feed is finished.

What counts as a stall
  has_next_page is still True (or unknown), but for `stall_scrolls_without_new` scrolls in a row
  no new items arrived AND no GraphQL response came for a while.

Recovery ladder (tried in order, each logged)
  1. wait longer, then scroll again          (slow network)
  2. scroll up a few screens and back down    (re-triggers the "load more" sentinel)
  3. press End                                (jump to bottom)
  4. reload the page and fast-forward         (page got stuck / too heavy)
  5. open a fresh tab and fast-forward        (tab is broken)
  After that: give up with status "partial" and the reason.

Resume
  Every item id is stored in SQLite the moment it is saved. On restart (or after a reload) we
  fast-forward: scroll quickly while we only see items we already have, then continue normally.
  Nothing is saved twice, and nothing already saved is lost.
"""
from __future__ import annotations

import asyncio
import logging
import random
import time
from dataclasses import dataclass, field
from typing import Awaitable, Callable

from ..browser.capture import NetworkCapture
from ..browser.human import BreakScheduler, human_scroll, human_sleep
from ..browser.session import BrowserSession
from ..config import settings

log = logging.getLogger(__name__)

# process(new_json_objects) -> (n_new_items, n_already_seen_items, has_next_page or None)
ProcessFn = Callable[[list], Awaitable[tuple[int, int, bool | None]]]


@dataclass
class ScrollResult:
    status: str = "done"              # done | partial | limit
    reason: str = ""
    new_items: int = 0
    scrolls: int = 0
    stalls: int = 0
    recoveries: list[str] = field(default_factory=list)
    reloads: int = 0
    seconds: float = 0.0


class FeedScroller:
    def __init__(self, session: BrowserSession, url: str, process: ProcessFn, label: str,
                 max_items: int | None = None, on_event: Callable[[str, str], None] | None = None) -> None:
        self.session = session
        self.url = url
        self.process = process
        self.label = label
        self.max_items = max_items
        self.on_event = on_event or (lambda kind, detail: None)
        self.cap: NetworkCapture | None = None
        self._consumed = 0
        self.has_next: bool | None = None

    # ------------------------------------------------------------------ helpers
    async def _open(self) -> None:
        if self.cap:
            self.cap.stop()
        self.cap = NetworkCapture(self.session.page)
        self._consumed = 0
        self.cap.start()
        await self.session.page.goto(self.url, wait_until="domcontentloaded")
        self.session.check_blocked()
        await human_sleep(3, 6)
        await self.cap.capture_inline()

    async def _step(self) -> tuple[int, int]:
        """Process whatever arrived since last time."""
        await self.cap.drain()
        new_objs = [c.data for c in self.cap.items[self._consumed:]]
        self._consumed = len(self.cap.items)
        # keep memory flat on very long feeds
        if self._consumed > 2000:
            self.cap.items.clear()
            self._consumed = 0
        if not new_objs:
            return 0, 0
        n_new, n_old, has_next = await self.process(new_objs)
        if has_next is not None:
            self.has_next = has_next
        return n_new, n_old

    async def _fast_scroll(self) -> None:
        await self.session.page.keyboard.press("End")
        await asyncio.sleep(random.uniform(0.8, 1.8))

    async def _recover(self, attempt: int) -> str:
        page = self.session.page
        if attempt == 1:
            d = random.uniform(10, 20)
            await asyncio.sleep(d)
            await human_scroll(page)
            return f"waited {d:.0f}s"
        if attempt == 2:
            for _ in range(3):
                await page.mouse.wheel(0, -random.randint(600, 1000))
                await asyncio.sleep(random.uniform(0.4, 0.9))
            await asyncio.sleep(random.uniform(1, 2))
            for _ in range(5):
                await page.mouse.wheel(0, random.randint(700, 1100))
                await asyncio.sleep(random.uniform(0.4, 0.9))
            return "scrolled up and back down"
        if attempt == 3:
            for _ in range(3):
                await self._fast_scroll()
            return "pressed End"
        if attempt == 4:
            await self._reload_and_fast_forward()
            return "reloaded page + fast-forward"
        # attempt 5: brand new tab
        old = page
        self.session.page = await self.session.context.new_page()
        await old.close()
        await self._reload_and_fast_forward()
        return "new tab + fast-forward"

    async def _reload_and_fast_forward(self, max_scrolls: int = 4000) -> None:
        """Reload, then scroll fast while we only see already-saved items."""
        await self._open()
        await self._step()
        quiet = 0
        for _ in range(max_scrolls):
            await self._fast_scroll()
            n_new, n_old = await self._step()
            if n_new:
                log.info("[%s] fast-forward reached new items", self.label)
                return
            quiet = quiet + 1 if not n_old else 0
            if quiet >= 8 or self.has_next is False:
                return

    # ------------------------------------------------------------------ main loop
    async def run(self, resume: bool = False) -> ScrollResult:
        res = ScrollResult()
        t0 = time.monotonic()
        breaks = BreakScheduler()
        log.info("[%s] opening %s", self.label, self.url)
        if resume:
            log.info("[%s] resuming: fast-forwarding past items already saved", self.label)
            await self._reload_and_fast_forward()
        else:
            await self._open()
        n_new, _ = await self._step()
        res.new_items += n_new

        no_new = 0
        attempt = 0
        since_reload = 0
        try:
            while True:
                if self.max_items and res.new_items >= self.max_items:
                    res.status, res.reason = "limit", f"reached --max-items {self.max_items}"
                    break

                await human_scroll(self.session.page)
                await breaks.tick()
                res.scrolls += 1
                n_new, n_old = await self._step()
                res.new_items += n_new
                since_reload += n_new

                if n_new:
                    no_new, attempt = 0, 0
                    if res.scrolls % 5 == 0 or n_new > 3:
                        log.info("[%s] +%d new (total %d this run) | has_next=%s", self.label, n_new,
                                 res.new_items, self.has_next)
                else:
                    no_new += 1

                # memory: very long feeds make the tab heavy -> reload and continue
                if since_reload >= settings.reload_every_n_items:
                    log.info("[%s] %d items since last reload: reloading to keep memory low", self.label,
                             since_reload)
                    await self._reload_and_fast_forward()
                    res.reloads += 1
                    since_reload = 0
                    continue

                if no_new < settings.stall_scrolls_without_new:
                    continue

                # ---- no progress for a while: finished or stalled?
                idle = time.monotonic() - self.cap.last_response_at
                if self.has_next is False:
                    res.status, res.reason = "done", "reached end of feed (has_next_page=false)"
                    break
                if idle < settings.stall_seconds_without_response and no_new < settings.stall_scrolls_without_new * 2:
                    continue   # responses still coming in; give it a bit more time

                attempt += 1
                res.stalls += 1
                if attempt > settings.max_recovery_attempts:
                    if self.has_next is None and res.new_items + n_old > 0:
                        res.status, res.reason = "done", "no more items load (no next-page marker seen)"
                    else:
                        res.status, res.reason = "partial", f"feed stopped loading after {attempt - 1} recovery attempts"
                    break
                log.warning("[%s] STALL detected (no new items for %d scrolls, %.0fs since last response). "
                            "Recovery %d/%d...", self.label, no_new, idle, attempt, settings.max_recovery_attempts)
                action = await self._recover(attempt)
                res.recoveries.append(action)
                self.on_event("stall_recovery", action)
                log.info("[%s] recovery: %s", self.label, action)
                no_new = 0
        finally:
            if self.cap:
                self.cap.stop()
            res.seconds = time.monotonic() - t0
        log.info("[%s] finished: %s (%s) | %d new items, %d scrolls, %d stalls, %.0fs", self.label, res.status,
                 res.reason, res.new_items, res.scrolls, res.stalls, res.seconds)
        return res
