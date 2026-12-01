"""URL resolver: turn any input URL into ONE canonical profile.

Inputs we handle
  Profile links : facebook.com/<username>[/reels|/videos|/about|...]
                  facebook.com/profile.php?id=<id>[&sk=reels_tab]
                  facebook.com/people/<Name>/<id>/
  Video links   : facebook.com/reel/<id>
                  facebook.com/watch/?v=<id>   facebook.com/video.php?v=<id>
                  facebook.com/<username>/videos/[<slug>/]<id>
                  facebook.com/share/v/<code>  facebook.com/share/r/<code>   fb.watch/<code>

Profile links are resolved offline (pure URL parsing). Tab suffixes like /reels/ or sk=reels_tab are
dropped on purpose: we always crawl the WHOLE profile, not just the tab the link points to.
Video links need the browser: we open the video and read its owner from Facebook's own JSON.
"""
from __future__ import annotations

import logging
import re
from collections import Counter
from dataclasses import dataclass, field
from urllib.parse import parse_qs, urlparse

log = logging.getLogger(__name__)

FB_HOSTS = {"facebook.com", "www.facebook.com", "m.facebook.com", "web.facebook.com",
            "mbasic.facebook.com", "fb.com", "www.fb.com"}
SHORT_HOSTS = {"fb.watch", "www.fb.watch"}

# First path segments that are Facebook features, never usernames.
RESERVED = {
    "reel", "reels", "watch", "video.php", "videos", "share", "story.php", "permalink.php",
    "photo.php", "photo", "photos", "groups", "events", "marketplace", "gaming", "login",
    "home.php", "search", "hashtag", "pages", "people", "profile.php", "stories", "live",
    "messages", "notifications", "friends", "bookmarks", "settings", "help", "privacy", "policies",
}
# Username rules: letters, digits and dots, at least 5 chars (Facebook's rule), so allow 2+ to be lenient.
USERNAME_RE = re.compile(r"^[A-Za-z0-9.\-_]{2,}$")


class ResolveError(ValueError):
    pass


@dataclass
class ProfileRef:
    """A canonical reference to a profile. At least one of user_id / username is set."""
    user_id: str | None = None
    username: str | None = None
    name: str | None = None
    source_url: str = ""
    via: str = "url"                       # "url" | "video_owner"
    extra: dict = field(default_factory=dict)

    @property
    def url(self) -> str:
        if self.username:
            return f"https://www.facebook.com/{self.username}"
        return f"https://www.facebook.com/profile.php?id={self.user_id}"

    def tab_url(self, tab: str) -> str:
        """URL of a profile tab, e.g. tab_url('reels'), tab_url('about'), tab_url('videos')."""
        if self.username:
            return f"https://www.facebook.com/{self.username}/{tab}"
        sk = {"reels": "reels_tab"}.get(tab, tab)
        return f"https://www.facebook.com/profile.php?id={self.user_id}&sk={sk}"

    @property
    def key(self) -> str:
        """Stable folder name for output."""
        return self.username or self.user_id or "unknown"


@dataclass
class Classified:
    kind: str                     # "profile" | "video"
    profile: ProfileRef | None = None
    video_id: str | None = None   # when known from the URL
    url: str = ""


def _clean(url: str) -> str:
    url = url.strip().strip('"').strip("'")
    if not re.match(r"^https?://", url, re.I):
        url = "https://" + url
    return url


def classify(url: str) -> Classified:
    """Pure URL parsing: decide whether this is a profile link or a video link."""
    url = _clean(url)
    u = urlparse(url)
    host = (u.hostname or "").lower()
    parts = [p for p in u.path.split("/") if p]
    q = parse_qs(u.query)

    if host in SHORT_HOSTS:
        return Classified("video", url=url)
    if host not in FB_HOSTS:
        raise ResolveError(f"Not a Facebook URL: {url}")
    if not parts:
        raise ResolveError(f"URL has no profile or video in it: {url}")

    first = parts[0].lower()

    # ---- video links
    if first == "reel" and len(parts) >= 2 and parts[1].isdigit():
        return Classified("video", video_id=parts[1], url=url)
    if first in ("watch", "video.php") and q.get("v"):
        return Classified("video", video_id=q["v"][0], url=url)
    if first == "share" and len(parts) >= 2 and parts[1] in ("v", "r"):
        return Classified("video", url=url)
    if first == "videos" and len(parts) >= 2 and parts[-1].isdigit():
        return Classified("video", video_id=parts[-1], url=url)
    if len(parts) >= 3 and parts[1].lower() == "videos" and parts[-1].isdigit():
        # /<username>/videos/[slug/]<id> - owner is right there in the URL, but we still
        # record the video id; the username is a reliable owner for this URL shape.
        prof = _profile_from_segment(parts[0], url)
        return Classified("video", profile=prof, video_id=parts[-1], url=url)

    # ---- profile links
    if first == "profile.php":
        uid = (q.get("id") or [None])[0]
        if not uid or not uid.isdigit():
            raise ResolveError(f"profile.php link without a numeric id: {url}")
        return Classified("profile", profile=ProfileRef(user_id=uid, source_url=url), url=url)
    if first == "people" and len(parts) >= 3 and parts[2].isdigit():
        return Classified("profile", profile=ProfileRef(user_id=parts[2], source_url=url), url=url)
    if first not in RESERVED:
        return Classified("profile", profile=_profile_from_segment(parts[0], url), url=url)

    raise ResolveError(f"Unsupported Facebook URL (not a profile or video): {url}")


def _profile_from_segment(seg: str, url: str) -> ProfileRef:
    if seg.isdigit():
        return ProfileRef(user_id=seg, source_url=url)
    if not USERNAME_RE.match(seg):
        raise ResolveError(f"Doesn't look like a username: {seg!r} in {url}")
    return ProfileRef(username=seg, source_url=url)


def profile_from_fb_url(profile_url: str | None, user_id: str | None = None, name: str | None = None) -> ProfileRef | None:
    """Build a ProfileRef from an owner's profile URL (e.g. 'https://www.facebook.com/TinyTrouble3')."""
    ref = None
    if profile_url:
        try:
            c = classify(profile_url)
            if c.kind == "profile":
                ref = c.profile
        except ResolveError:
            ref = None
    if ref is None and user_id:
        ref = ProfileRef(user_id=str(user_id))
    if ref is None:
        return None
    if user_id and not ref.user_id:
        ref.user_id = str(user_id)
    if name:
        ref.name = name
    return ref


# --------------------------------------------------------------------------- video -> owner
def find_video_owner(json_objects: list, video_id: str | None) -> ProfileRef | None:
    ref = _find_video_owner(json_objects, video_id)
    return _enrich(ref, json_objects) if ref else None


def _enrich(ref: ProfileRef, json_objects: list) -> ProfileRef:
    """The owner object often carries only an id. Fill name/username from any other node with that id."""
    from .extract.jsonwalk import iter_dicts

    if ref.name and ref.username:
        return ref
    for obj in json_objects:
        for d in iter_dicts(obj):
            if str(d.get("id")) != str(ref.user_id):
                continue
            if not ref.name and isinstance(d.get("name"), str) and d["name"].strip():
                ref.name = d["name"].strip()
            if not ref.username:
                for k in ("url", "profile_url", "uri", "permalink_url"):
                    v = d.get(k)
                    if isinstance(v, str) and "facebook.com/" in v:
                        try:
                            c = classify(v)
                        except ResolveError:
                            continue
                        if c.kind == "profile" and c.profile.username:
                            ref.username = c.profile.username
                            break
                if not ref.username and isinstance(d.get("username"), str) and d["username"]:
                    ref.username = d["username"]
            if ref.name and ref.username:
                return ref
    return ref


def _find_video_owner(json_objects: list, video_id: str | None) -> ProfileRef | None:
    """Search captured JSON for the owner of a video.

    Strategy (most to least specific):
      1. A Video node whose id == video_id and that has an 'owner' object.
      2. A Story whose attachment media id == video_id -> its first actor.
      3. The most common 'owner' among all Video nodes on the page.
    """
    from .extract.jsonwalk import iter_dicts

    def owner_ref(o: dict | None) -> ProfileRef | None:
        if not isinstance(o, dict) or not o.get("id"):
            return None
        url = o.get("url") or o.get("profile_url") or o.get("uri")
        return profile_from_fb_url(url, o.get("id"), o.get("name"))

    owners: Counter = Counter()
    refs: dict[str, ProfileRef] = {}
    for obj in json_objects:
        for d in iter_dicts(obj):
            tn = d.get("__typename")
            if tn == "Video" and isinstance(d.get("owner"), dict):
                r = owner_ref(d["owner"])
                if r:
                    if video_id and str(d.get("id")) == str(video_id):
                        return _merge_best(r, refs.get(r.user_id))
                    owners[r.user_id] += 1
                    refs[r.user_id] = _merge_best(r, refs.get(r.user_id))
            if tn == "Story" and video_id and isinstance(d.get("actors"), list) and d["actors"]:
                media_ids = {str(m.get("id")) for m in iter_dicts(d.get("attachments") or [])
                             if m.get("__typename") == "Video"}
                if str(video_id) in media_ids:
                    r = owner_ref(d["actors"][0])
                    if r:
                        return r
    if owners:
        best = owners.most_common(1)[0][0]
        return refs[best]
    return None


def _merge_best(a: ProfileRef, b: ProfileRef | None) -> ProfileRef:
    if b is None:
        return a
    return ProfileRef(user_id=a.user_id or b.user_id, username=a.username or b.username,
                      name=a.name or b.name, source_url=a.source_url or b.source_url)


async def resolve(url: str, session=None) -> ProfileRef:
    """Resolve any supported URL to a ProfileRef. Video links need a logged-in BrowserSession."""
    c = classify(url)
    if c.kind == "profile":
        return c.profile
    if c.profile is not None:            # /<username>/videos/<id>: owner known from the URL
        c.profile.via = "video_owner"
        c.profile.extra["video_id"] = c.video_id
        return c.profile
    if session is None:
        raise ResolveError("Video links need the browser to find the owner")
    return await _resolve_video_in_browser(c, session)


async def _resolve_video_in_browser(c: Classified, session) -> ProfileRef:
    from .browser.capture import NetworkCapture
    from .browser.human import human_sleep

    cap = NetworkCapture(session.page)
    cap.start()
    try:
        await session.page.goto(c.url, wait_until="domcontentloaded")
        session.check_blocked()
        await human_sleep(3, 6)
        await cap.capture_inline()
        await cap.drain()
    finally:
        cap.stop()

    final_url = session.page.url
    video_id = c.video_id
    if not video_id:                    # share/fb.watch links redirect to the real video URL
        try:
            video_id = classify(final_url).video_id
        except ResolveError:
            video_id = None
    log.info("Video page: %s (video id %s)", final_url, video_id or "?")

    ref = find_video_owner([i.data for i in cap.items], video_id)
    if ref is None:
        ref = await _owner_from_dom(session.page)
    if ref is None:
        raise ResolveError(f"Could not find who posted this video: {c.url}")
    ref.via = "video_owner"
    ref.source_url = c.url
    ref.extra["video_id"] = video_id
    return ref


async def _owner_from_dom(page) -> ProfileRef | None:
    """Last resort: the first profile link inside the video's header/author area."""
    hrefs = await page.evaluate(
        """() => Array.from(document.querySelectorAll('a[href*="facebook.com/"]'))
                 .map(a => a.href).slice(0, 200)"""
    )
    for h in hrefs:
        try:
            c = classify(h)
        except ResolveError:
            continue
        if c.kind == "profile":
            return c.profile
    return None
