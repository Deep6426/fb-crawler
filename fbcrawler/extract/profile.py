"""Extract profile details from captured JSON (header on the profile page + About collections)."""
from __future__ import annotations

from typing import Any

from ..models import AboutField, AboutSection, Count, MediaRef, Profile
from .jsonwalk import get_path, iter_dicts
from .text import parse_count, text_of


def _find_header_user(objs: list) -> dict | None:
    for o in objs:
        for d in iter_dicts(o):
            r = d.get("profile_header_renderer")
            if isinstance(r, dict) and isinstance(r.get("user"), dict):
                return r["user"]
    return None


def _first_dict_with(objs: list, key: str, user_id: str | None = None) -> dict | None:
    for o in objs:
        for d in iter_dicts(o):
            if key in d and (user_id is None or str(d.get("id", user_id)) == str(user_id)):
                return d
    return None


def _image(obj: Any, kind: str = "image") -> MediaRef | None:
    if not isinstance(obj, dict):
        return None
    uri = obj.get("uri") or get_path(obj, "image", "uri")
    if not uri:
        return None
    return MediaRef(kind=kind, url=uri, width=obj.get("width") or get_path(obj, "image", "width"),
                    height=obj.get("height") or get_path(obj, "image", "height"))


def parse_header(objs: list, profile: Profile | None = None) -> Profile:
    """Fill a Profile from the profile page's JSON."""
    p = profile or Profile()
    u = _find_header_user(objs)
    if not u:
        p.missing_fields.append("header")
        return p

    p.user_id = str(u.get("id")) if u.get("id") else p.user_id
    p.name = u.get("name") or p.name
    p.url = u.get("url") or p.url
    p.gender = u.get("gender")
    p.alternate_name = u.get("alternate_name") or None
    p.is_verified = bool(u.get("show_verified_badge_on_profile"))
    p.is_professional_mode = bool(u.get("is_additional_profile_plus")) or bool(get_path(u, "delegate_page", "id"))
    if u.get("username_for_profile"):
        p.username = u["username_for_profile"]

    # Profile picture: prefer the largest variant
    for key in ("profilePicLarge", "profilePicMedium", "profilePicNormal", "profile_picture"):
        img = _image(u.get(key))
        if img:
            img.id = get_path(u, "profilePhoto", "id")
            img.extra["variant"] = key
            p.profile_picture = img
            break

    cover = get_path(u, "cover_photo", "photo")
    if isinstance(cover, dict):
        img = _image(cover.get("image"))
        if img:
            img.id = cover.get("id")
            vw = get_path(cover, "viewer_image", "width")
            vh = get_path(cover, "viewer_image", "height")
            if vw and vh:
                img.extra["full_size"] = [vw, vh]
            p.cover_photo = img

    # Followers / following / friends / likes
    for item in get_path(u, "profile_social_context", "content", default=[]) or []:
        raw = text_of(item.get("text"))
        if not raw:
            continue
        p.social_context.append(raw)
        low = raw.lower()
        target = ("followers" if "follower" in low else "following" if "following" in low
                  else "friends" if "friend" in low else "likes" if "like" in low else None)
        if target:
            setattr(p, target, Count(value=parse_count(raw), raw=raw))

    # Bio + intro items live in the header "top row" profile_user
    top = get_path(u, "header_top_row", "profile_user") or _first_dict_with(objs, "profile_status_text")
    if isinstance(top, dict):
        holder = _first_dict_with([top], "profile_status_text")
        if holder:
            p.bio = text_of(holder.get("profile_status_text")) or p.bio
        for e in get_path(top, "profile_intro_card", "context_items", "edges", default=[]) or []:
            n = e.get("node") or {}
            t = text_of(n.get("short_title")) or text_of(n.get("title"))
            if t:
                p.intro.append({"type": n.get("profile_field_type"), "text": t, "url": n.get("page_uri")})

    # Tabs (About, Reels, Photos, Videos, ...)
    tabs_holder = _first_dict_with([u], "timeline_nav_app_sections")
    for e in get_path(tabs_holder or {}, "timeline_nav_app_sections", "edges", default=[]) or []:
        n = e.get("node") or {}
        if n.get("name"):
            p.tabs.append({"name": n.get("name"), "tab_key": n.get("tab_key"), "url": n.get("url"),
                           "count": n.get("displayable_count")})

    for f in ("name", "user_id", "profile_picture", "cover_photo", "bio"):
        if getattr(p, f) in (None, "") and f not in p.missing_fields:
            p.missing_fields.append(f)
    return p


def parse_about_collections(objs: list) -> list[dict]:
    """[{name, url}] for every About collection (Intro, Category, Contact info, ...)."""
    out, seen = [], set()
    for o in objs:
        for d in iter_dicts(o):
            secs = d.get("about_app_sections")
            if not isinstance(secs, dict):
                continue
            for n in secs.get("nodes") or []:
                for c in get_path(n, "all_collections", "nodes", default=[]) or []:
                    if c.get("url") and c["url"] not in seen:
                        seen.add(c["url"])
                        out.append({"name": c.get("name"), "url": c["url"]})
    return out


def parse_field_sections(objs: list, collection: str, collection_url: str | None = None) -> list[AboutSection]:
    out = []
    for o in objs:
        for d in iter_dicts(o):
            secs = d.get("profile_field_sections")
            if not isinstance(secs, list):
                continue
            for s in secs:
                sec = AboutSection(collection=collection, collection_url=collection_url,
                                   section_type=s.get("field_section_type"), title=text_of(s.get("title")))
                for f in get_path(s, "profile_fields", "nodes", default=[]) or []:
                    items = []
                    for g in f.get("list_item_groups") or []:
                        for li in g.get("list_items") or []:
                            t = text_of(li.get("text"))
                            if t:
                                items.append(t)
                    sec.fields.append(AboutField(field_type=f.get("field_type"), title=text_of(f.get("title")),
                                                 items=items, link_url=f.get("link_url")))
                if sec.fields or sec.title:
                    out.append(sec)
            if out:
                return out
    return out
