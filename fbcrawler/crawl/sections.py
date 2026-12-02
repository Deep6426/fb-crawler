"""Phase 5: crawl the Reels tab and the Videos tab (same scroll engine as posts, different extractor)."""
from __future__ import annotations

import logging
from pathlib import Path

from ..browser.session import BrowserSession
from ..extract.media import collect_videos
from ..extract.profile import _find_header_user
from ..extract.videos import (collect_post_stats, is_reel_edge, is_video_tab_edge, iter_reel_edges,
                              iter_video_tab_items, page_info_for, parse_reel, parse_tab_video)
from ..resolver import ProfileRef
from ..storage.state import State
from ..config import settings
from ..storage.writer import append_jsonl, last_jsonl_record, since_ts
from .scroller import FeedScroller, ScrollResult

log = logging.getLogger(__name__)


async def crawl_section(session: BrowserSession, section: str, ref: ProfileRef, key: str, out_dir: Path,
                        state: State, owner_id: str | None = None, max_items: int | None = None) -> ScrollResult:
    assert section in ("reels", "videos")
    out_file = out_dir / f"{section}.jsonl"
    videos: dict[str, dict] = {}
    stats: dict[str, dict] = {}
    owner = {"id": owner_id or ref.user_id}
    skipped_other = {"n": 0}
    cutoff = since_ts()
    older = {"n": 0}

    def items(objs):
        if section == "reels":
            for o in objs:
                for e in iter_reel_edges(o):
                    p = parse_reel(e, videos, stats)
                    if p:
                        yield p
        else:
            for o in objs:
                for v, cur in iter_video_tab_items(o):
                    yield parse_tab_video(v, cur, videos)

    async def process(objs: list):
        if not owner["id"]:                     # learn the profile's numeric id from the page header
            u = _find_header_user(objs)
            if u and u.get("id"):
                owner["id"] = str(u["id"])
        for o in objs:
            collect_videos(o, videos)
            collect_post_stats(o, stats)
        n_new = n_old = 0
        for p in items(objs):
            # opening reels preloads OTHER creators' reels: keep only this profile's own
            if owner["id"] and p.author and p.author.id and p.author.id != owner["id"]:
                skipped_other["n"] += 1
                continue
            item_id = p.video_id or p.post_id
            if not item_id:
                continue
            if cutoff and p.creation_time and p.creation_time < cutoff:
                older["n"] += 1
                continue
            if state.is_seen(key, section, item_id):
                n_old += 1
                continue
            append_jsonl(out_file, p)
            state.mark_seen(key, section, item_id)
            n_new += 1
        pred = is_reel_edge if section == "reels" else is_video_tab_edge
        has_next = page_info_for(objs, "aggregated_fb_shorts" if section == "reels" else "all_videos", pred)
        if cutoff and older["n"] >= 2:
            has_next = False
        if has_next is not None:
            state.set_cursor(key, section, None, has_next)
        return n_new, n_old, has_next

    url = ref.tab_url("reels" if section == "reels" else "videos")
    resume = state.seen_count(key, section) > 0
    if resume:
        log.info("[%s] %d already saved for %s - resuming", section, state.seen_count(key, section), key)
    last = last_jsonl_record(out_file) if resume else None
    scroller = FeedScroller(session, url, process, label=section,
                            edge_pred=is_reel_edge if section == "reels" else is_video_tab_edge,
                            max_items=max_items, resume_cursor=(last or {}).get("cursor"),
                            on_event=lambda k, d: state.log_event(key, section, k, d))
    result = await scroller.run(resume=resume)
    if cutoff and older["n"] >= 2:
        result.status, result.reason = "done", f"reached the --since {settings.since} cutoff (older items not collected)"
    if skipped_other["n"]:
        log.info("[%s] skipped %d items from other creators", section, skipped_other["n"])
    state.log_event(key, section, result.status, result.reason)
    return result
