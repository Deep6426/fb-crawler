"""Extract items from the Reels tab and the Videos tab."""
from __future__ import annotations

from typing import Any, Callable, Iterator

from ..models import Author, Count, MediaRef, Post
from .jsonwalk import get_path, iter_dicts
from .media import collect_videos, video_ref
from .posts import _iso
from .text import parse_count, text_of


# --------------------------------------------------------------------------- shared helpers
def collect_post_stats(obj: Any, into: dict[str, dict]) -> None:
    """Reaction/comment/share counts often arrive in a separate chunk keyed by post_id. Merge them."""
    for d in iter_dicts(obj):
        pid = d.get("post_id")
        if not pid:
            continue
        st = into.setdefault(str(pid), {})
        for sub in iter_dicts({k: v for k, v in d.items() if k in ("feedback", "fb_reel_react_button")}):
            ur = sub.get("unified_reactors")
            rc = sub.get("reaction_count")
            if isinstance(ur, dict) and isinstance(ur.get("count"), int):
                st.setdefault("reactions", ur["count"])
            if isinstance(rc, dict) and isinstance(rc.get("count"), int):
                st.setdefault("reactions", rc["count"])
            if isinstance(sub.get("total_comment_count"), int):
                st.setdefault("comments", sub["total_comment_count"])
            sc = sub.get("share_count")
            if isinstance(sc, dict) and isinstance(sc.get("count"), int):
                st.setdefault("shares", sc["count"])


def apply_stats(p: Post, st: dict | None) -> None:
    if not st:
        return
    if p.reactions.value is None and "reactions" in st:
        p.reactions = Count(value=st["reactions"], raw=str(st["reactions"]))
    if p.comments.value is None and "comments" in st:
        p.comments = Count(value=st["comments"], raw=str(st["comments"]))
    if p.shares.value is None and "shares" in st:
        p.shares = Count(value=st["shares"], raw=str(st["shares"]))


def page_info_for(objs: list, keyword: str, edge_pred: Callable[[dict], bool]) -> bool | None:
    """has_next_page for THIS section only (pages contain other connections, e.g. a photos strip)."""
    result = None
    for o in objs:
        if isinstance(o, dict) and "label" in o and isinstance(o.get("data"), dict) \
                and isinstance(o["data"].get("page_info"), dict) and keyword in (str(o.get("label")) + str(o.get("path"))):
            result = bool(o["data"]["page_info"].get("has_next_page"))
        for d in iter_dicts(o):
            if isinstance(d.get("page_info"), dict) and isinstance(d.get("edges"), list) \
                    and any(isinstance(e, dict) and edge_pred(e) for e in d["edges"]):
                result = bool(d["page_info"].get("has_next_page"))
    return result


# --------------------------------------------------------------------------- Reels tab
def is_reel_edge(e: dict) -> bool:
    return isinstance(e.get("profile_reel_node"), dict)


def iter_reel_edges(obj: Any) -> Iterator[dict]:
    for d in iter_dicts(obj):
        if is_reel_edge(d) and isinstance(get_path(d, "profile_reel_node", "node"), dict):
            yield d


def parse_reel(edge: dict, videos: dict, stats: dict) -> Post | None:
    s = edge["profile_reel_node"]["node"]
    media = None
    for d in iter_dicts(s.get("attachments") or []):
        if d.get("__typename") == "Video" and d.get("id"):
            media = d
            break
    if media is None and isinstance(s.get("video"), dict):
        media = s["video"]
    if media is None:
        return None
    vid = str(media["id"])
    collect_videos(media, videos)
    owner = media.get("owner") or ((s.get("actors") or [{}])[0])
    p = Post(section="reels", type="reel", post_id=str(s["post_id"]) if s.get("post_id") else None,
             story_id=s.get("id"), video_id=vid, cursor=edge.get("cursor"),
             url=media.get("shareable_url") or media.get("permalink_url") or f"https://www.facebook.com/reel/{vid}/",
             creation_time=s.get("creation_time"), text=text_of(s.get("message")),
             duration=media.get("length_in_second"),
             author=Author(id=str(owner.get("id")) if owner.get("id") else None, name=owner.get("name"),
                           url=owner.get("url")))
    p.created_at = _iso(p.creation_time)
    if p.text:
        p.hashtags = [w.strip("#.,!?") for w in p.text.split() if w.startswith("#") and len(w) > 1]
    raw_views = media.get("play_count_reduced")
    if isinstance(media.get("play_count"), int):
        p.views = Count(value=media["play_count"], raw=raw_views or str(media["play_count"]))
    elif raw_views:
        p.views = Count(value=parse_count(raw_views), raw=raw_views)
    p.media.append(video_ref(vid, videos.get(vid, {})))
    apply_stats(p, stats.get(p.post_id or ""))
    return p


# --------------------------------------------------------------------------- Videos tab
def is_video_tab_edge(e: dict) -> bool:
    return get_path(e, "node", "__typename") == "Video" and isinstance(
        get_path(e, "node", "channel_tab_thumbnail_renderer"), dict)


def iter_video_tab_items(obj: Any) -> Iterator[tuple[dict, str | None]]:
    for d in iter_dicts(obj):
        if is_video_tab_edge(d):
            v = get_path(d, "node", "channel_tab_thumbnail_renderer", "video")
            if isinstance(v, dict):
                yield v, d.get("cursor")


def parse_tab_video(v: dict, cursor: str | None, videos: dict) -> Post:
    vid = str(v["id"])
    url = v.get("canonical_uri_with_fallback") or v.get("permalink_url") or f"https://www.facebook.com/watch/?v={vid}"
    owner = v.get("owner") or {}
    cs = v.get("creation_story") or {}
    p = Post(section="videos", type="reel" if "/reel/" in url else "video", video_id=vid, url=url, cursor=cursor,
             story_id=cs.get("id"), title=text_of(v.get("savable_title")), text=text_of(cs.get("message")),
             creation_time=v.get("publish_time") or cs.get("creation_time"),
             duration=(get_path(v, "video_thumbnail_overlays_renderer", "video", "playable_duration_in_ms") or 0) / 1000 or None,
             author=Author(id=str(owner.get("id")) if owner.get("id") else None, name=owner.get("name")))
    p.created_at = _iso(p.creation_time)
    if isinstance(v.get("play_count"), int):
        p.views = Count(value=v["play_count"], raw=str(v["play_count"]))
    fb = v.get("feedback") or {}
    if isinstance(get_path(fb, "reaction_count", "count"), int):
        p.reactions = Count(value=fb["reaction_count"]["count"], raw=fb.get("i18n_reaction_count"))
    for e in get_path(fb, "top_reactions", "edges", default=[]) or []:
        name, cnt = get_path(e, "node", "localized_name"), e.get("reaction_count")
        if name and isinstance(cnt, int):
            p.reaction_breakdown[name] = cnt
    info = videos.get(vid, {})
    ref = video_ref(vid, info)
    thumb = get_path(v, "image", "uri")
    if thumb and not ref.extra.get("thumbnail"):
        ref.extra["thumbnail"] = thumb
    if not ref.url:
        ref.extra["needs_url"] = True       # link only loads on hover; the downloader fetches it later
    p.media.append(ref)
    if p.text:
        p.hashtags = [w.strip("#.,!?") for w in p.text.split() if w.startswith("#") and len(w) > 1]
    return p
