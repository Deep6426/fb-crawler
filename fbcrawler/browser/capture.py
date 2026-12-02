"""Network capture: collect the JSON Facebook's own page loads.

Two sources:
  * GraphQL responses (POST /api/graphql/) - loaded while scrolling.
  * Inline JSON in <script type="application/json"> - the FIRST screen of data is embedded in the HTML.
Reading this structured data is far more reliable than scraping Facebook's obfuscated HTML.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable
from urllib.parse import parse_qs

from playwright.async_api import Page, Response

log = logging.getLogger(__name__)


@dataclass
class Captured:
    source: str          # "graphql" | "inline"
    name: str            # GraphQL friendly name, e.g. ProfileCometTimelineFeedRefetchQuery
    data: Any
    ts: float


def parse_fb_json_text(text: str) -> list[Any]:
    """Facebook often returns several JSON objects separated by newlines, sometimes prefixed with 'for (;;);'."""
    text = (text or "").strip()
    if text.startswith("for (;;);"):
        text = text[len("for (;;);"):]
    if not text:
        return []
    try:
        return [json.loads(text)]
    except json.JSONDecodeError:
        pass
    out = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return out


def friendly_name(response: Response) -> str:
    req = response.request
    name = req.headers.get("x-fb-friendly-name")
    if name:
        return name
    try:
        post = req.post_data or ""
    except Exception:  # noqa: BLE001 - binary bodies raise
        post = ""
    return (parse_qs(post).get("fb_api_req_friendly_name") or ["unknown"])[0]


def _safe(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", name)[:80]


class NetworkCapture:
    def __init__(self, page: Page, save_dir: Path | None = None) -> None:
        self.page = page
        self.save_dir = save_dir
        self.items: list[Captured] = []
        # friendly name -> the last request the page itself sent (url, headers, form body).
        # Used to continue pagination from a saved cursor without re-scrolling (see browser/replay.py).
        self.templates: dict[str, dict] = {}
        self.last_response_at = time.monotonic()
        self._listeners: list[Callable[[Captured], None]] = []
        self._tasks: set[asyncio.Task] = set()
        if save_dir:
            save_dir.mkdir(parents=True, exist_ok=True)

    # ------------------------------------------------------------ wiring
    def start(self) -> None:
        self.page.on("response", self._on_response)

    def stop(self) -> None:
        self.page.remove_listener("response", self._on_response)

    def add_listener(self, fn: Callable[[Captured], None]) -> None:
        self._listeners.append(fn)

    async def drain(self) -> None:
        """Wait until every response that already arrived has been parsed."""
        if self._tasks:
            await asyncio.gather(*list(self._tasks), return_exceptions=True)

    # ------------------------------------------------------------ handlers
    def _on_response(self, response: Response) -> None:
        if "/api/graphql" not in response.url:
            return
        try:
            req = response.request
            if req.method == "POST" and req.post_data:
                self.templates[friendly_name(response)] = {"url": req.url, "headers": dict(req.headers),
                                                           "post_data": req.post_data}
        except Exception:  # noqa: BLE001 - binary body etc.
            pass
        task = asyncio.ensure_future(self._handle(response))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _handle(self, response: Response) -> None:
        try:
            text = await response.text()
        except Exception:  # noqa: BLE001 - page navigated away, body gone, etc.
            return
        name = friendly_name(response)
        self.last_response_at = time.monotonic()
        for obj in parse_fb_json_text(text):
            self._add(Captured("graphql", name, obj, time.time()))

    async def capture_inline(self) -> int:
        """Grab the JSON embedded in the current page's HTML."""
        texts = await self.page.evaluate(
            """() => Array.from(document.querySelectorAll('script[type="application/json"]'))
                       .map(s => s.textContent || '')
                       .filter(t => t.includes('__typename'))"""
        )
        n = 0
        for t in texts:
            for obj in parse_fb_json_text(t):
                self._add(Captured("inline", "inline", obj, time.time()))
                n += 1
        return n

    def _add(self, item: Captured) -> None:
        self.items.append(item)
        if self.save_dir:
            path = self.save_dir / f"{len(self.items):04d}_{item.source}_{_safe(item.name)}.json"
            path.write_text(json.dumps(item.data, ensure_ascii=False, indent=1), encoding="utf-8")
        for fn in self._listeners:
            try:
                fn(item)
            except Exception:  # noqa: BLE001
                log.exception("capture listener failed")
