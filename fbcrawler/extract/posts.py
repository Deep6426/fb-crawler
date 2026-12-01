"""Extract posts (Story nodes) from the profile timeline feed."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Iterator

from ..models import Author, Count, Post
from .jsonwalk import get_path, iter_dicts, iter_dicts_excluding
from .media import collect_videos, photo_ref, video_ref
from .text import parse_count, text_of

SKIP_IN_FEEDBACK = {"interesting_top_level_comments", "comment_list_renderer", "comments_list"}


def iter_feed_edges(obj: Any) -> Iterator[dict]:
    """Timeline edges: {'node': {'__typename': 'Story', ...}, 'cursor': '...'}.
    Works for the first batch (inside data.node.timeline_list_feed_units.edges) and for streamed edges."""
    for d in iter_dicts(obj):
        node = d.get("node")
        if isinstance(node, dict) and node.get("__typename") == "Story" and "cursor" in d:
            yield d


def iter_page_info(obj: Any) -> Iterator[dict]:
    for d in iter_dicts(obj):
        pi = d.get("page_info")
        if isinstance(pi, dict) and "has_next_page" in pi:
            yield pi


def _iso(ts: int | None) -> str | None:
    if not ts:
        return None
    return datetime.fromtimestamp(int(ts), tz=timezone.utc).isoformat().replace("+00:00", "Z")


def _story_text(node: dict) -> str | None:
    t = text_of(get_path(node, "comet_sections", "content", "story", "message"))
    if t:
        return t
    t = text_of(node.get("message"))
    if t:
        return t
    content = get_path(node, "comet_sections", "content", "story")
    for d in iter_dicts_excluding(content or {}, {"attached_story", "attachments"}):
        if isinstance(d.get("message"), dict) and isinstance(d["message"].get("text"), str):
            return d["message"]["text"]
    return None


def _counts(node: dict, post: Post) -> None:
    fb = get_path(node, "comet_sections", "feedback") or node.get("feedback") or {}
    for d in iter_dicts_excluding(fb, SKIP_IN_FEEDBACK):
        rc = d.get("reaction_count")
        if post.reactions.value is None and isinstance(rc, dict) and isinstance(rc.get("count"), int):
            post.reactions = Count(value=rc["count"], raw=d.get("i18n_reaction_count") or str(rc["count"]))
        sc = d.get("share_count")
        if post.shares.value is None and isinstance(sc, dict) and isinstance(sc.get("count"), int):
            post.shares = Count(value=sc["count"], raw=d.get("i18n_share_count") or str(sc["count"]))
        cri = d.get("comment_rendering_instance")
        if post.comments.value is None and isinstance(cri, dict):
            tc = get_path(cri, "comments", "total_count")
            if isinstance(tc, int):
                post.comments = Count(value=tc, raw=str(tc))
        if post.comments.value is None and isinstance(d.get("total_comment_count"), int):
            post.comments = Count(value=d["total_comment_count"], raw=str(d["total_comment_count"]))
        tr = d.get("top_reactions")
        if not post.reaction_breakdown and isinstance(tr, dict):
            for e in tr.get("edges") or []:
                name = get_path(e, "node", "localized_name")
                cnt = e.get("reaction_count")
                if name and isinstance(cnt, int):
                    post.reaction_breakdown[name] = cnt
        for k in ("video_view_count", "play_count"):
            if post.views.value is None and isinstance(d.get(k), int):
                post.views = Count(value=d[k], raw=str(d[k]))
        vvr = d.get("video_view_count_renderer")
        if post.views.value is None and isinstance(vvr, dict):
            raw = text_of(get_path(vvr, "feedback", "video_view_count_renderer")) or str(vvr)[:0]
            if raw:
                post.views = Count(value=parse_count(raw), raw=raw)
    if post.reactions.value is None and post.reaction_breakdown:
        total = sum(post.reaction_breakdown.values())
        post.reactions = Count(value=total, raw=str(total))


def parse_story(node: dict, videos: dict[str, dict], cursor: str | None = None) -> Post:
    p = Post(story_id=node.get("id"), post_id=str(node["post_id"]) if node.get("post_id") else None,
             url=node.get("permalink_url"), creation_time=node.get("creation_time"), cursor=cursor)
    p.created_at = _iso(p.creation_time)
    if not p.creation_time:
        for d in iter_dicts_excluding(node.get("comet_sections") or {}, {"attached_story"}):
            if isinstance(d.get("creation_time"), int):
                p.creation_time = d["creation_time"]
                p.created_at = _iso(p.creation_time)
                break
    actors = node.get("actors") or []
    if actors:
        a = actors[0]
        p.author = Author(id=str(a.get("id")) if a.get("id") else None, name=a.get("name"),
                          url=a.get("url") or a.get("profile_url"))
    p.text = _story_text(node)
    if p.text:
        p.hashtags = [w.strip("#.,!?") for w in p.text.split() if w.startswith("#") and len(w) > 1]

    # Media: only this post's own attachments (not a shared post's)
    seen_media = set()
    for d in iter_dicts_excluding(node.get("attachments") or [], {"attached_story", "style_infos"}):
        tn = d.get("__typename")
        mid = str(d.get("id")) if d.get("id") else None
        if not mid or mid in seen_media:
            continue
        if tn == "Video":
            seen_media.add(mid)
            collect_videos(d, videos)
            p.media.append(video_ref(mid, videos.get(mid, {})))
        elif tn == "Photo":
            ref = photo_ref(d)
            if ref:
                seen_media.add(mid)
                p.media.append(ref)
    for d in iter_dicts_excluding(node.get("attachments") or [], {"attached_story"}):
        url = get_path(d, "story_attachment_link_renderer", "attachment", "web_link", "url") or \
              (d.get("url") if d.get("__typename") in ("ExternalUrl", "ExternalWebLink") else None)
        if isinstance(url, str) and url not in p.links:
            p.links.append(url)

    shared = node.get("attached_story")
    if isinstance(shared, dict):
        sa = (shared.get("actors") or [{}])[0]
        p.shared_post = {"post_id": shared.get("post_id"), "url": shared.get("permalink_url"),
                         "author": sa.get("name"), "author_id": sa.get("id"), "text": _story_text(shared)}

    # Type
    if p.shared_post:
        p.type = "share"
    elif any(m.kind == "video" for m in p.media):
        p.type = "reel" if "/reel/" in (p.url or "") else "video"
    elif any(m.kind == "image" for m in p.media):
        p.type = "photo"
    elif p.links:
        p.type = "link"

    _counts(node, p)
    return p
