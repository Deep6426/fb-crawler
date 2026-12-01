"""Phase 4: crawl every post on a profile timeline into output/<profile>/posts.jsonl."""
from __future__ import annotations

import logging
from pathlib import Path

from ..browser.session import BrowserSession
from ..extract.media import collect_videos
from ..extract.posts import iter_feed_edges, iter_page_info, parse_story
from ..storage.state import State
from ..storage.writer import append_jsonl
from .scroller import FeedScroller, ScrollResult

log = logging.getLogger(__name__)
SECTION = "posts"


async def crawl_posts(session: BrowserSession, profile_url: str, key: str, out_dir: Path, state: State,
                      owner_id: str | None = None, max_items: int | None = None) -> ScrollResult:
    posts_file = out_dir / "posts.jsonl"
    videos: dict[str, dict] = {}
    already = state.seen_count(key, SECTION)
    resume = already > 0

    async def process(objs: list) -> tuple[int, int, bool | None]:
        for o in objs:                       # learn video URLs first (some arrive in separate chunks)
            collect_videos(o, videos)
        n_new = n_old = 0
        has_next = None
        for o in objs:
            for edge in iter_feed_edges(o):
                node = edge["node"]
                # Skip feed units that aren't real posts (suggestions/ads: no post id and no author)
                if not node.get("post_id") and not node.get("actors"):
                    continue
                pid = str(node.get("post_id") or node.get("id"))
                if state.is_seen(key, SECTION, pid):
                    n_old += 1
                    continue
                post = parse_story(node, videos, edge.get("cursor"))
                append_jsonl(posts_file, post)          # write first...
                state.mark_seen(key, SECTION, pid)      # ...then record it (crash-safe order)
                n_new += 1
            for pi in iter_page_info(o):
                has_next = bool(pi.get("has_next_page"))
                state.set_cursor(key, SECTION, pi.get("end_cursor"), has_next)
        return n_new, n_old, has_next

    if resume:
        log.info("[posts] %d posts already saved for %s - resuming", already, key)
    scroller = FeedScroller(session, profile_url, process, label="posts", max_items=max_items,
                            on_event=lambda k, d: state.log_event(key, SECTION, k, d))
    result = await scroller.run(resume=resume)
    state.log_event(key, SECTION, result.status, result.reason)
    return result
