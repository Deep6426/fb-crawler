"""Phase 7: crawl one or many profiles end to end.

For each URL:  resolve -> profile details -> posts -> reels -> videos -> merge counts -> media -> summary.json
* One browser session for the whole run (consistent fingerprint, one login).
* Each section has a status in SQLite; completed sections are skipped on re-run, unfinished ones resume.
* The same person reached through two URLs (username vs id, or a video link) is crawled once.
* A Facebook checkpoint / logout stops the WHOLE run immediately (protects the account); any other
  error fails only that profile and the run continues with the next one.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import random
import time
from pathlib import Path

from ..browser.human import RateLimiter
from ..browser.session import BrowserSession, CheckpointError, NotLoggedInError
from ..config import settings
from ..models import now_iso
from ..resolver import ProfileRef, resolve
from ..storage.state import State
from ..storage.writer import profile_dir, write_json
from .feed import crawl_posts
from .profile_crawler import crawl_profile_details
from .sections import crawl_section

log = logging.getLogger(__name__)
ALL_SECTIONS = ("profile", "posts", "reels", "videos")


def merge_counts(out: Path) -> int:
    """Reels/videos often lack reaction/comment/share counts that the timeline post of the SAME video has
    (and vice versa for views). Copy whatever is missing, matched by video id / post id."""
    def load(name):
        p = out / f"{name}.jsonl"
        return [json.loads(l) for l in p.read_text(encoding="utf-8").splitlines() if l.strip()] if p.exists() else []

    data = {s: load(s) for s in ("posts", "reels", "videos")}
    index: dict[str, dict] = {}
    for sec, recs in data.items():
        for r in recs:
            keys = [r.get("post_id")] + [m.get("id") for m in r.get("media") or [] if m.get("kind") == "video"] + [r.get("video_id")]
            for k in filter(None, keys):
                index.setdefault(str(k), {})
                for f in ("reactions", "comments", "shares", "views"):
                    if (r.get(f) or {}).get("value") is not None and f not in index[str(k)]:
                        index[str(k)][f] = r[f]
                if r.get("reaction_breakdown") and "reaction_breakdown" not in index[str(k)]:
                    index[str(k)]["reaction_breakdown"] = r["reaction_breakdown"]
    filled = 0
    for sec, recs in data.items():
        changed = False
        for r in recs:
            keys = [r.get("post_id"), r.get("video_id")] + [m.get("id") for m in r.get("media") or [] if m.get("kind") == "video"]
            for k in filter(None, keys):
                src = index.get(str(k), {})
                for f in ("reactions", "comments", "shares", "views"):
                    if (r.get(f) or {}).get("value") is None and f in src:
                        r[f] = src[f]
                        filled += 1
                        changed = True
                if not r.get("reaction_breakdown") and src.get("reaction_breakdown"):
                    r["reaction_breakdown"] = src["reaction_breakdown"]
                    changed = True
        if changed:
            p = out / f"{sec}.jsonl"
            tmp = p.with_suffix(".jsonl.tmp")
            tmp.write_text("".join(json.dumps(x, ensure_ascii=False) + "\n" for x in recs), encoding="utf-8")
            os.replace(tmp, p)
    return filled


def _count_lines(p: Path) -> int:
    return sum(1 for l in p.read_text(encoding="utf-8").splitlines() if l.strip()) if p.exists() else 0


async def crawl_one(session: BrowserSession, url: str, state: State, sections: tuple[str, ...],
                    download: bool, best: bool, max_items: int | None, fresh: bool,
                    seen_users: dict[str, str]) -> dict:
    t0 = time.monotonic()
    ref: ProfileRef = await resolve(url, session)
    key = ref.key
    out = profile_dir(key)
    if fresh:
        state.reset(key)
        for f in ("posts.jsonl", "reels.jsonl", "videos.jsonl"):
            (out / f).unlink(missing_ok=True)
    state.set_job(key, "running", user_id=ref.user_id, url=ref.url)
    summary = {"input_url": url, "profile_key": key, "profile_url": ref.url, "resolved_via": ref.via,
               "started_at": now_iso(), "sections": {}, "missing": []}
    limiter = RateLimiter()

    # ---- profile details
    owner_id = ref.user_id
    if "profile" in sections:
        st, _ = state.get_section(key, "profile")
        if st == "done" and (out / "profile.json").exists():
            prof = json.loads((out / "profile.json").read_text(encoding="utf-8"))
            log.info("[profile] already done for %s - skipping", key)
        else:
            p = await crawl_profile_details(session, ref, limiter)
            write_json(out / "profile.json", p)
            state.set_section(key, "profile", "done")
            prof = p.model_dump(mode="json")
        owner_id = prof.get("user_id") or owner_id
        summary["name"] = prof.get("name")
        summary["user_id"] = owner_id
        summary["sections"]["profile"] = {"status": "done", "missing_fields": prof.get("missing_fields", []),
                                          "about_fields": sum(len(a.get("fields", [])) for a in prof.get("about", []))}
        if owner_id and owner_id in seen_users and seen_users[owner_id] != key:
            log.warning("%s is the same profile as %s (user id %s) - not crawling it twice", key, seen_users[owner_id], owner_id)
            summary["duplicate_of"] = seen_users[owner_id]
            state.set_job(key, "done", f"duplicate of {seen_users[owner_id]}")
            return summary
        if owner_id:
            seen_users[owner_id] = key

    # ---- feeds
    for sec in ("posts", "reels", "videos"):
        if sec not in sections:
            continue
        st, reason = state.get_section(key, sec)
        if st == "done" and not fresh:
            log.info("[%s] already complete for %s (%s) - skipping", sec, key, reason)
            summary["sections"][sec] = {"status": "done", "reason": reason, "items": _count_lines(out / f"{sec}.jsonl")}
            continue
        if sec == "posts":
            res = await crawl_posts(session, ref.url, key, out, state, owner_id=owner_id, max_items=max_items)
        else:
            res = await crawl_section(session, sec, ref, key, out, state, owner_id=owner_id, max_items=max_items)
        state.set_section(key, sec, res.status, res.reason)
        summary["sections"][sec] = {"status": res.status, "reason": res.reason, "items": _count_lines(out / f"{sec}.jsonl"),
                                    "new_this_run": res.new_items, "scrolls": res.scrolls, "stalls": res.stalls,
                                    "recoveries": res.recoveries, "seconds": round(res.seconds)}
        if res.status == "partial":
            summary["missing"].append(f"{sec}: {res.reason}")
        await asyncio.sleep(random.uniform(5, 15))          # pause between sections like a person would

    filled = merge_counts(out)
    if filled:
        log.info("Filled %d missing counts by matching the same video across posts/reels/videos", filled)

    # ---- media
    if download:
        from ..media.downloader import MediaDownloader
        d = MediaDownloader(out, best=best)
        data = d.plan()
        await d.download_all()
        missing = d.needs_fresh_links()
        if missing:
            log.info("[media] %d videos need fresh links - opening their pages", len(missing))
            await d.refresh_links(session, missing)
            await d.download_all()
        ms = d.write_back(data)
        summary["sections"]["media"] = {k: ms[k] for k in ("total", "downloaded_or_present", "failed", "bytes")}
        state.set_section(key, "media", "done" if not ms["failed"] else "partial", f"{ms['failed']} failed")
        if ms["failed"]:
            summary["missing"].append(f"media: {ms['failed']} files failed (see media_manifest.json)")

    statuses = [v.get("status") for k, v in summary["sections"].items() if k in ("posts", "reels", "videos")]
    final = "done" if all(s in ("done", "limit") for s in statuses) else "partial"
    summary.update(status=final, finished_at=now_iso(), seconds=round(time.monotonic() - t0))
    write_json(out / "summary.json", summary)
    state.set_job(key, final, "; ".join(summary["missing"]) or "complete")
    return summary


async def crawl_many(urls: list[str], sections=ALL_SECTIONS, download=True, best=False, max_items=None,
                     fresh=False) -> list[dict]:
    state = State()
    results, seen_users = [], {}
    async with BrowserSession() as session:
        await session.ensure_logged_in()
        for i, url in enumerate(urls, 1):
            log.info("=" * 70)
            log.info("PROFILE %d/%d: %s", i, len(urls), url)
            started = time.monotonic()
            try:
                results.append(await crawl_one(session, url, state, tuple(sections), download, best,
                                               max_items, fresh, seen_users))
            except (CheckpointError, NotLoggedInError) as e:
                log.error("STOPPING THE WHOLE RUN: %s", e)
                results.append({"input_url": url, "status": "stopped", "error": str(e)})
                break
            except (KeyboardInterrupt, asyncio.CancelledError):
                raise
            except Exception as e:  # noqa: BLE001 - fail this profile, continue with the next
                log.exception("Profile failed: %s", url)
                results.append({"input_url": url, "status": "failed", "error": f"{type(e).__name__}: {e}"})
            if i < len(urls):
                quick = time.monotonic() - started < 90      # profile was already complete: no long pause
                d = random.uniform(5, 15) if quick else random.uniform(settings.pause_between_profiles_min,
                                                                        settings.pause_between_profiles_max)
                log.info("Pausing %.0f s before the next profile (human pacing)", d)
                await asyncio.sleep(d)
    write_json(settings.output_dir / "run_summary.json", {"finished_at": now_iso(), "profiles": results})
    return results
