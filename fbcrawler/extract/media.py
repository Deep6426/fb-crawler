"""Turn Facebook Photo / Video nodes into MediaRef records (with every downloadable URL we can find)."""
from __future__ import annotations

import html
import re
import xml.etree.ElementTree as ET
from typing import Any

from ..models import MediaRef
from .jsonwalk import get_path, iter_dicts

NS = {"m": "urn:mpeg:dash:schema:mpd:2011"}


def parse_dash(manifest_xml: str) -> dict:
    """Pick the best video and best audio stream from a DASH manifest."""
    out: dict[str, Any] = {}
    try:
        root = ET.fromstring(manifest_xml)
    except ET.ParseError:
        return out
    best_v, best_a = None, None
    for aset in root.iter("{urn:mpeg:dash:schema:mpd:2011}AdaptationSet"):
        ctype = aset.get("contentType", "")
        for rep in aset.findall("m:Representation", NS):
            base = rep.find("m:BaseURL", NS)
            if base is None or not base.text:
                continue
            info = {"url": html.unescape(base.text.strip()), "bandwidth": int(rep.get("bandwidth") or 0),
                    "width": int(rep.get("width") or 0) or None, "height": int(rep.get("height") or 0) or None,
                    "codecs": rep.get("codecs"), "label": rep.get("FBQualityLabel")}
            is_audio = ctype == "audio" or (rep.get("mimeType") or "").startswith("audio")
            if is_audio:
                if not best_a or info["bandwidth"] > best_a["bandwidth"]:
                    best_a = info
            else:
                key = ((info["height"] or 0) * (info["width"] or 0), info["bandwidth"])
                if not best_v or key > ((best_v["height"] or 0) * (best_v["width"] or 0), best_v["bandwidth"]):
                    best_v = info
    if best_v:
        out["dash_video"] = best_v
    if best_a:
        out["dash_audio"] = best_a
    m = re.search(r'mediaPresentationDuration="PT([\d.]+)S"', manifest_xml)
    if m:
        out["duration"] = float(m.group(1))
    return out


def video_info(v: dict) -> dict:
    """Everything downloadable/useful from a Video node (may be partial; merge several sightings)."""
    info: dict[str, Any] = {}
    vdr = get_path(v, "videoDeliveryResponseFragment", "videoDeliveryResponseResult")
    if isinstance(vdr, dict):
        prog = {}
        for p in vdr.get("progressive_urls") or []:
            if p.get("progressive_url"):
                prog[(get_path(p, "metadata", "quality") or "SD").upper()] = p["progressive_url"]
        if prog:
            info["progressive"] = prog
        for m in vdr.get("dash_manifests") or []:
            if m.get("manifest_xml"):
                info.update(parse_dash(m["manifest_xml"]))
                break
    # older / alternate field names
    for k, q in (("browser_native_hd_url", "HD"), ("playable_url_quality_hd", "HD"),
                 ("browser_native_sd_url", "SD"), ("playable_url", "SD")):
        if v.get(k):
            info.setdefault("progressive", {}).setdefault(q, v[k])
    if v.get("length_in_second"):
        info["duration"] = v["length_in_second"]
    thumb = get_path(v, "preferred_thumbnail", "image", "uri") or get_path(v, "thumbnailImage", "uri")
    if thumb:
        info["thumbnail"] = thumb
    for k in ("width", "height", "permalink_url", "captions_url"):
        if v.get(k):
            info[k] = v[k]
    for k in ("play_count", "video_view_count", "post_view_count"):
        if isinstance(v.get(k), int):
            info["views"] = v[k]
    return info


def merge_video_info(a: dict, b: dict) -> dict:
    out = dict(a)
    for k, val in b.items():
        if k == "progressive":
            out["progressive"] = {**out.get("progressive", {}), **val}
        elif val and not out.get(k):
            out[k] = val
    return out


def collect_videos(obj: Any, into: dict[str, dict]) -> None:
    """Scan any JSON for Video nodes and merge what we learn into {video_id: info}."""
    for d in iter_dicts(obj):
        if d.get("__typename") == "Video" and d.get("id"):
            info = video_info(d)
            if info:
                vid = str(d["id"])
                into[vid] = merge_video_info(into.get(vid, {}), info)


def video_ref(video_id: str, info: dict) -> MediaRef:
    prog = info.get("progressive", {})
    url = prog.get("HD") or prog.get("SD")
    return MediaRef(kind="video", id=video_id, url=url,
                    width=info.get("width") or (info.get("dash_video") or {}).get("width"),
                    height=info.get("height") or (info.get("dash_video") or {}).get("height"),
                    extra={k: v for k, v in info.items() if k not in ("width", "height")})


def photo_ref(p: dict) -> MediaRef | None:
    """Pick the largest image of a Photo node."""
    best = None
    for k in ("viewer_image", "photo_image", "image", "large_share_image", "blurred_image"):
        img = p.get(k)
        if isinstance(img, dict) and img.get("uri"):
            area = (img.get("width") or 0) * (img.get("height") or 0)
            if best is None or area > best[0]:
                best = (area, img)
    if not best:
        return None
    img = best[1]
    return MediaRef(kind="image", id=str(p.get("id")) if p.get("id") else None, url=img["uri"],
                    width=img.get("width"), height=img.get("height"),
                    extra={"accessibility_caption": p.get("accessibility_caption")} if p.get("accessibility_caption") else {})
