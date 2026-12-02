"""The scroll engine: load an infinite feed to the very end, detect stalls, recover, resume.

Two ways of loading the next batch
  1. SCROLL (default at the start): scroll like a person; the page itself requests the next batch.
     While doing this we keep a copy of the page's own "load more" request (see browser/replay.py).
  2. CURSOR: re-send that same request from inside the same logged-in tab with a saved cursor.
     Used for long feeds (after `reload_every_n_items` items), after a stall, after a tab crash and on
     resume. No scrolling means the page never grows, so memory stays flat even for 10,000s of items,
     and a resume jumps straight to where we stopped instead of scrolling past everything again.
     Requests stay human-paced (random 2.5-6.5 s gaps + occasional longer breaks).

How "the end" is detected
  Facebook sends page_info.has_next_page with each batch. False + nothing new = feed finished.

What counts as a stall
  has_next_page is still True (or unknown), but `stall_scrolls_without_new` scrolls in a row brought no
  new items AND no GraphQL response arrived for a while. A browser call hanging for `step_timeout`
  seconds, or the tab crashing ("Aw, Snap! Out of memory"), is treated the same way.

Recovery ladder (tried in order, each logged)
  1. wait longer, then scroll again          (slow network)
  2. scroll up a few screens and back down    (re-triggers the "load more" sentinel)
  3. press End                                (jump to bottom)
  4. reload + CURSOR mode from the last saved item (or fast-forward if no request captured yet)
  5. fresh tab + CURSOR mode
  After that: give up with status "partial" and the reason.
"""
from __future__ import annotations

import asyncio
import logging
import random
import time
from dataclasses import dataclass, field
from typing import Awaitable, Callable

from ..browser.capture import NetworkCapture, parse_fb_json_text
from ..browser.human import BreakScheduler, human_scroll, human_sleep
from ..browser.session import BrowserSession, CheckpointError, NotLoggedInError
from ..config import settings
from ..extract.jsonwalk import iter_dicts

log = logging.getLogger(__name__)

# process(new_json_objects) -> (n_new_items, n_already_seen_items, has_next_page or None)
ProcessFn = Callable[[list], Awaitable[tuple[int, int, bool | None]]]
EdgePred = Callable[[dict], bool]


class TabBroken(RuntimeError):
    """The tab crashed or a browser call hung."""


@dataclass
class ScrollResult:
    status: str = "done"              # done | partial | limit
    reason: str = ""
    new_items: int = 0
    scrolls: int = 0
    cursor_pages: int = 0
    stalls: int = 0
    recoveries: list[str] = field(default_factory=list)
    reloads: int = 0
    seconds: float = 0.0


class FeedScroller:
    def __init__(self, session: BrowserSession, url: str, process: ProcessFn, label: str,
                 edge_pred: EdgePred | None = None, max_items: int | None = None,
                 on_event: Callable[[str, str], None] | None = None, resume_cursor: str | None = None) -> None:
        self.session = session
        self.url = url
        self.process = process
        self.label = label
        self.edge_pred = edge_pred
        self.max_items = max_items
        self.on_event = on_event or (lambda kind, detail: None)
        self.resume_cursor = resume_cursor
        self.cap: NetworkCapture | None = None
        self._consumed = 0
        self.has_next: bool | None = None
        self.last_cursor: str | None = resume_cursor
        self.page_query: str | None = None     # friendly name of the request that paginates this feed
        self.templates: dict[str, dict] = {}
        self.crashed = False

    # ------------------------------------------------------------------ browser helpers
    async def _guard(self, coro, what: str):
        """Run a browser action with a timeout; a hung/crashed tab raises TabBroken."""
        if self.crashed:
            if asyncio.iscoroutine(coro):
                coro.close()
            raise TabBroken("tab crashed")
        try:
            return await asyncio.wait_for(coro, timeout=settings.step_timeout)
        except asyncio.TimeoutError as e:
            raise TabBroken(f"{what} hung for {settings.step_timeout:.0f}s") from e
        except (CheckpointError, NotLoggedInError):
            raise
        except Exception as e:  # noqa: BLE001 - "Target crashed", "Target closed", ...
            msg = str(e).lower()
            if self.crashed or "crash" in msg or "closed" in msg:
                raise TabBroken(str(e).splitlines()[0] if str(e) else what) from e
            raise

    async def _open(self) -> None:
        if self.cap:
            self.templates.update(self.cap.templates)
            self.cap.stop()
        page = self.session.page
        self.crashed = False
        page.on("crash", lambda *_: setattr(self, "crashed", True))
        self.cap = NetworkCapture(page)
        self._consumed = 0
        self.cap.start()
        await self._guard(page.goto(self.url, wait_until="domcontentloaded"), "page load")
        self.session.check_blocked()
        await human_sleep(3, 6)
        await self._guard(self.cap.capture_inline(), "reading page data")

    async def _new_tab(self) -> None:
        old = self.session.page
        self.session.page = await self.session.context.new_page()
        try:
            await old.close()
        except Exception:  # noqa: BLE001 - already dead
            pass

    def _track(self, objs: list, names: list[str] | None = None) -> None:
        """Remember the furthest edge cursor seen and which request paginates this feed."""
        if not self.edge_pred:
            return
        for i, o in enumerate(objs):
            found = False
            for d in iter_dicts(o):
                if self.edge_pred(d):
                    found = True
                    if d.get("cursor"):
                        self.last_cursor = d["cursor"]
            if found and names and names[i] not in ("inline", "unknown"):
                self.page_query = names[i]

    async def _step(self) -> tuple[int, int]:
        """Process whatever arrived since last time."""
        await self._guard(self.cap.drain(), "reading responses")
        new = self.cap.items[self._consumed:]
        self._consumed = len(self.cap.items)
        self.templates.update(self.cap.templates)
        if self._consumed > 2000:                       # keep memory flat on very long feeds
            self.cap.items.clear()
            self._consumed = 0
        if not new:
            return 0, 0
        objs = [c.data for c in new]
        self._track(objs, [c.name for c in new])
        n_new, n_old, has_next = await self.process(objs)
        if has_next is not None:
            self.has_next = has_next
        return n_new, n_old

    async def _fast_scroll(self) -> None:
        await self._guard(self.session.page.keyboard.press("End"), "scroll")
        await asyncio.sleep(random.uniform(0.8, 1.8))

    def _can_use_cursor(self) -> bool:
        return bool(self.page_query and self.page_query in self.templates and self.last_cursor)

    # ------------------------------------------------------------------ cursor mode
    async def _cursor_mode(self, res: ScrollResult, breaks: BreakScheduler) -> bool:
        """Paginate by re-sending the page's own request with the saved cursor. Returns True if the
        feed was finished (or limit reached), False if it stopped working (caller recovers)."""
        from ..browser.replay import replay

        tmpl = self.templates[self.page_query]
        cursor = self.last_cursor
        log.info("[%s] continuing by cursor (%s) - no scrolling, memory stays flat", self.label, self.page_query)
        fails = 0
        while True:
            if self.max_items and res.new_items >= self.max_items:
                res.status, res.reason = "limit", f"reached --max-items {self.max_items}"
                return True
            await human_sleep(settings.cursor_page_delay_min, settings.cursor_page_delay_max)
            await breaks.tick()
            try:
                status, text = await self._guard(replay(self.session.page, tmpl, cursor), "cursor request")
            except TabBroken:
                raise
            except Exception as e:  # noqa: BLE001
                status, text = 0, str(e)
            objs = parse_fb_json_text(text) if status == 200 else []
            if not objs or (isinstance(objs[0], dict) and objs[0].get("errors") and not objs[0].get("data")):
                fails += 1
                log.warning("[%s] cursor request failed (HTTP %s, attempt %d/3)", self.label, status, fails)
                if fails >= 3:
                    return False
                await asyncio.sleep(random.uniform(15, 40))
                continue
            fails = 0
            before = self.last_cursor
            self._track(objs)
            n_new, n_old, has_next = await self.process(objs)
            if has_next is not None:
                self.has_next = has_next
            res.new_items += n_new
            res.cursor_pages += 1
            if res.cursor_pages % 5 == 0 or n_new:
                log.info("[%s] cursor page %d: +%d new (total %d this run) | has_next=%s", self.label,
                         res.cursor_pages, n_new, res.new_items, self.has_next)
            if self.has_next is False:
                res.status, res.reason = "done", "reached end of feed (has_next_page=false)"
                return True
            if self.last_cursor == before:
                res.status, res.reason = "done", "no further items returned for the last cursor"
                return True
            cursor = self.last_cursor

    # ------------------------------------------------------------------ recovery
    async def _reload_and_fast_forward(self, max_scrolls: int = 4000) -> None:
        """Fallback when no pagination request was captured yet: reload and scroll past saved items."""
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

    async def _recover(self, attempt: int, res: ScrollResult, breaks: BreakScheduler) -> tuple[str, bool]:
        """Returns (description, finished)."""
        page = self.session.page
        if attempt == 1 and not self.crashed:
            d = random.uniform(10, 20)
            await asyncio.sleep(d)
            await self._guard(human_scroll(page), "scroll")
            return f"waited {d:.0f}s", False
        if attempt == 2 and not self.crashed:
            for _ in range(3):
                await self._guard(page.mouse.wheel(0, -random.randint(600, 1000)), "scroll")
                await asyncio.sleep(random.uniform(0.4, 0.9))
            await asyncio.sleep(random.uniform(1, 2))
            for _ in range(5):
                await self._guard(page.mouse.wheel(0, random.randint(700, 1100)), "scroll")
                await asyncio.sleep(random.uniform(0.4, 0.9))
            return "scrolled up and back down", False
        if attempt == 3 and not self.crashed:
            for _ in range(3):
                await self._fast_scroll()
            return "pressed End", False
        # attempts 4-5 (or any crash): fresh page/tab, then cursor mode if possible
        fresh_tab = attempt >= 5 or self.crashed
        if fresh_tab:
            await self._new_tab()
        await self._open()
        if self._can_use_cursor():
            finished = await self._cursor_mode(res, breaks)
            return ("fresh tab + " if fresh_tab else "reloaded + ") + "cursor mode", finished
        await self._reload_and_fast_forward()
        res.reloads += 1
        return "reloaded page + fast-forward", False

    # ------------------------------------------------------------------ main loop
    async def run(self, resume: bool = False) -> ScrollResult:
        res = ScrollResult()
        t0 = time.monotonic()
        breaks = BreakScheduler()
        log.info("[%s] opening %s", self.label, self.url)
        try:
            await self._open()
            n_new, _ = await self._step()
            res.new_items += n_new
            if resume:
                # scroll a little so the page sends its own "load more" request (we copy it), then jump
                # straight to the saved cursor instead of scrolling past everything again
                for _ in range(8):
                    if (self.page_query in self.templates) or self.has_next is False:
                        break
                    await self._guard(human_scroll(self.session.page), "scroll")
                    n_new, _ = await self._step()
                    res.new_items += n_new
                    res.scrolls += 1
                if self.resume_cursor and self.page_query in self.templates and self.has_next is not False:
                    self.last_cursor = self.resume_cursor
                    log.info("[%s] resuming from the saved cursor (no re-scrolling)", self.label)
                    if await self._cursor_mode(res, breaks):
                        res.seconds = time.monotonic() - t0
                        log.info("[%s] finished: %s (%s) | %d new items, %d cursor pages, %.0fs", self.label,
                                 res.status, res.reason, res.new_items, res.cursor_pages, res.seconds)
                        return res
                elif self.has_next is not False:
                    log.info("[%s] resuming: fast-forwarding past items already saved", self.label)
                    await self._reload_and_fast_forward()
        except TabBroken as e:
            log.warning("[%s] tab problem while opening (%s) - recovering", self.label, e)
            self.crashed = True

        no_new = 0
        attempt = 0
        since_reload = 0
        n_old = 0
        try:
            while True:
                if self.max_items and res.new_items >= self.max_items:
                    res.status, res.reason = "limit", f"reached --max-items {self.max_items}"
                    break
                try:
                    if self.crashed:
                        raise TabBroken("tab crashed")
                    await self._guard(human_scroll(self.session.page), "scroll")
                    await breaks.tick()
                    res.scrolls += 1
                    n_new, n_old = await self._step()
                except TabBroken as e:
                    log.warning("[%s] TAB BROKEN (%s) - fresh tab, then continue from the last cursor", self.label, e)
                    self.crashed = True
                    attempt = max(attempt, 3)
                    n_new, n_old = 0, 0
                    no_new = settings.stall_scrolls_without_new * 2   # go straight to recovery
                res.new_items += n_new
                since_reload += n_new

                if n_new:
                    no_new, attempt = 0, 0
                    if res.scrolls % 5 == 0 or n_new > 3:
                        log.info("[%s] +%d new (total %d this run) | has_next=%s", self.label, n_new,
                                 res.new_items, self.has_next)
                elif not self.crashed:
                    no_new += 1

                # long feeds: stop growing the page and continue by cursor
                if since_reload >= settings.reload_every_n_items and self.has_next is not False:
                    log.info("[%s] %d items in this tab: switching to cursor mode to keep memory low",
                             self.label, since_reload)
                    since_reload = 0
                    if self._can_use_cursor():
                        try:
                            if await self._cursor_mode(res, breaks):
                                break
                        except TabBroken:
                            self.crashed = True
                        no_new = settings.stall_scrolls_without_new * 2  # cursor stopped working -> recover
                    else:
                        await self._reload_and_fast_forward()
                        res.reloads += 1
                        continue

                if no_new < settings.stall_scrolls_without_new:
                    continue

                # ---- no progress for a while: finished or stalled?
                idle = time.monotonic() - (self.cap.last_response_at if self.cap else 0)
                if self.has_next is False and not self.crashed:
                    res.status, res.reason = "done", "reached end of feed (has_next_page=false)"
                    break
                if (not self.crashed and idle < settings.stall_seconds_without_response
                        and no_new < settings.stall_scrolls_without_new * 2):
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
                try:
                    action, finished = await self._recover(attempt, res, breaks)
                except TabBroken as e:
                    self.crashed = True
                    action, finished = f"recovery hit a broken tab ({e})", False
                res.recoveries.append(action)
                self.on_event("stall_recovery", action)
                log.info("[%s] recovery: %s", self.label, action)
                if finished:
                    break
                no_new = 0
        finally:
            if self.cap:
                self.cap.stop()
            res.seconds = time.monotonic() - t0
        log.info("[%s] finished: %s (%s) | %d new items, %d scrolls, %d cursor pages, %d stalls, %.0fs", self.label,
                 res.status, res.reason, res.new_items, res.scrolls, res.cursor_pages, res.stalls, res.seconds)
        return res
