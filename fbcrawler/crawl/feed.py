"""Phase 4: crawl every post on a profile timeline into output/<profile>/posts.jsonl."""
from __future__ import annotations

import logging
from pathlib import Path

from ..browser.session import BrowserSession
from ..config import settings
from ..extract.media import collect_videos
from ..extract.posts import iter_feed_edges, parse_story
from ..extract.videos import page_info_for
from ..storage.state import State
from ..storage.writer import append_jsonl, last_jsonl_record, since_ts
from .scroller import FeedScroller, ScrollResult

log = logging.getLogger(__name__)
SECTION = "posts"


def is_story_edge(d: dict) -> bool:
    node = d.get("node")
    return isinstance(node, dict) and node.get("__typename") == "Story" and "cursor" in d


async def crawl_posts(session: BrowserSession, profile_url: str, key: str, out_dir: Path, state: State,
                      owner_id: str | None = None, max_items: int | None = None) -> ScrollResult:
    posts_file = out_dir / "posts.jsonl"
    videos: dict[str, dict] = {}
    already = state.seen_count(key, SECTION)
    resume = already > 0
    cutoff = since_ts()
    older = {"n": 0}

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
                if cutoff and post.creation_time and post.creation_time < cutoff:
                    older["n"] += 1          # older than --since: don't save (a single old pinned post is ok)
                    continue
                append_jsonl(posts_file, post)          # write first...
                state.mark_seen(key, SECTION, pid)      # ...then record it (crash-safe order)
                n_new += 1
        # page_info of the TIMELINE only (posts also contain comment lists with their own page_info)
        has_next = page_info_for(objs, "timeline_list_feed_units", is_story_edge)
        if cutoff and older["n"] >= 2:
            has_next = False                  # timeline is newest-first: everything further is older
        if has_next is not None:
            state.set_cursor(key, SECTION, None, has_next)
        return n_new, n_old, has_next

    if resume:
        log.info("[posts] %d posts already saved for %s - resuming", already, key)
    last = last_jsonl_record(posts_file) if resume else None
    scroller = FeedScroller(session, profile_url, process, label="posts", edge_pred=is_story_edge,
                            max_items=max_items, resume_cursor=(last or {}).get("cursor"),
                            on_event=lambda k, d: state.log_event(key, SECTION, k, d))
    result = await scroller.run(resume=resume)
    if cutoff and older["n"] >= 2:
        result.status, result.reason = "done", f"reached the --since {settings.since} cutoff (older posts not collected)"
    state.log_event(key, SECTION, result.status, result.reason)
    return result
