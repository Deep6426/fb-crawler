"""Phase 3: crawl profile details (header + every About collection)."""
from __future__ import annotations

import logging

from ..browser.capture import NetworkCapture
from ..browser.human import RateLimiter, human_scroll, human_sleep
from ..browser.session import BrowserSession
from ..extract.profile import parse_about_collections, parse_field_sections, parse_header
from ..models import Profile
from ..resolver import ProfileRef

log = logging.getLogger(__name__)


async def _visit(session: BrowserSession, cap: NetworkCapture, url: str, limiter: RateLimiter,
                 scrolls: int = 1) -> list:
    """Open a page like a person would and return the JSON objects it loaded."""
    await limiter.wait()
    start = len(cap.items)
    await session.page.goto(url, wait_until="domcontentloaded")
    session.check_blocked()
    await human_sleep(2.5, 5)
    await cap.capture_inline()
    for _ in range(scrolls):
        await human_scroll(session.page)
    await cap.drain()
    return [c.data for c in cap.items[start:]]


async def crawl_profile_details(session: BrowserSession, ref: ProfileRef,
                                limiter: RateLimiter | None = None) -> Profile:
    limiter = limiter or RateLimiter()
    cap = NetworkCapture(session.page)
    cap.start()
    try:
        # 1) Profile page -> header
        log.info("Profile page: %s", ref.url)
        objs = await _visit(session, cap, ref.url, limiter, scrolls=0)
        profile = parse_header(objs, Profile(source_url=ref.source_url, username=ref.username,
                                             user_id=ref.user_id))
        if profile.username is None and ref.username:
            profile.username = ref.username
        log.info("Header: %s | %s | %s", profile.name, profile.followers.raw or "-", profile.bio and profile.bio[:50])

        # 2) About page -> list of collections
        about_url = ref.tab_url("about")
        log.info("About page: %s", about_url)
        objs = await _visit(session, cap, about_url, limiter, scrolls=1)
        collections = parse_about_collections(objs)
        if not collections:
            profile.missing_fields.append("about_collections")
            log.warning("No About collections found")
        # the About landing page already shows the first collection
        if collections:
            profile.about += parse_field_sections(objs, collections[0]["name"], collections[0]["url"])

        # 3) Each remaining collection
        for col in collections[1:]:
            log.info("About > %s", col["name"])
            objs = await _visit(session, cap, col["url"], limiter, scrolls=0)
            secs = parse_field_sections(objs, col["name"], col["url"])
            if not secs:
                log.info("   (no public fields)")
            profile.about += secs
    finally:
        cap.stop()

    # Some profiles show the bio only in About > Intro, not in the header.
    if not profile.bio:
        for sec in profile.about:
            for f in sec.fields:
                if f.field_type == "bio" and f.title:
                    profile.bio = f.title
                    break
            if profile.bio:
                break
    profile.missing_fields = [m for m in profile.missing_fields if getattr(profile, m, None) in (None, "", [])]
    return profile
