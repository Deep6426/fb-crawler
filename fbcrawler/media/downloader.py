"""Phase 6: download all media referenced in the JSON output.

Design
  * Runs AFTER crawling, as a separate step: media lives on Facebook's CDN (fbcdn.net), so no login
    or browser is needed for most files, and it can be scaled/retried independently.
  * Resumable: files already on disk are skipped; downloads go to *.part then are renamed.
  * De-duplicated: a video that appears in posts, reels and videos is downloaded ONCE (by video id).
  * Videos: default = progressive HD MP4 (has audio, plays everywhere). With --best, the highest-quality
    DASH video + audio streams are downloaded and merged with ffmpeg (stream copy, no re-encoding).
  * Missing / expired links (Videos tab only loads links on hover; CDN links expire): the video page is
    opened in the logged-in browser to get fresh links, then the download is retried.
  * Afterwards every JSON record is rewritten with local_path, size and sha256 of its files.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import random
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

import httpx

from ..config import settings

log = logging.getLogger(__name__)

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/131.0.0.0 Safari/537.36")
HEADERS = {"User-Agent": UA, "Referer": "https://www.facebook.com/", "Accept": "*/*"}
SECTIONS = ("posts", "reels", "videos")


@dataclass
class Job:
    key: str                       # dedupe key, e.g. "video:123" or "image:456"
    kind: str                      # image | video
    dest: Path
    urls: dict = field(default_factory=dict)   # {"url": ...} or {"video": ..., "audio": ...}
    page_url: str | None = None    # where to get fresh links if needed
    status: str = "pending"        # pending | done | skipped | failed
    error: str | None = None
    bytes: int = 0
    sha256: str | None = None


def _ext(url: str, default: str) -> str:
    path = url.split("?")[0].lower()
    for e in (".jpg", ".jpeg", ".png", ".webp", ".gif", ".mp4"):
        if path.endswith(e):
            return e
    return default


def _short(s: str) -> str:
    return hashlib.sha1(s.encode()).hexdigest()[:16]


def _sha256(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def load_jsonl(p: Path) -> list[dict]:
    if not p.exists():
        return []
    return [json.loads(l) for l in p.read_text(encoding="utf-8").splitlines() if l.strip()]


class MediaDownloader:
    def __init__(self, out_dir: Path, best: bool = False, max_videos: int | None = None) -> None:
        self.out = out_dir
        self.media = out_dir / "media"
        self.best = best
        self.max_videos = max_videos if max_videos is not None else settings.max_videos_per_profile
        self.allowed_videos: set[str] | None = None
        self.jobs: dict[str, Job] = {}

    # ------------------------------------------------------------------ planning
    def _add(self, job: Job) -> Job:
        if job.key in self.jobs:                      # dedupe; keep any extra links we learned
            existing = self.jobs[job.key]
            for k, v in job.urls.items():
                existing.urls.setdefault(k, v)
            existing.page_url = existing.page_url or job.page_url
            return existing
        self.jobs[job.key] = job
        return job

    def _plan_video(self, m: dict, page_url: str | None) -> list[str]:
        vid = m.get("id") or _short(m.get("url") or page_url or "")
        ex = m.get("extra") or {}
        if self.allowed_videos is not None and vid not in self.allowed_videos:
            # over the per-profile video cap: keep the thumbnail, leave the video link in the JSON
            if ex.get("thumbnail"):
                self._add(Job(f"thumb:{vid}", "image", self.media / "thumbnails" / f"{vid}.jpg", {"url": ex["thumbnail"]}))
            return []
        urls = {}
        if self.best and ex.get("dash_video"):
            urls["video"] = ex["dash_video"]["url"]
            if ex.get("dash_audio"):
                urls["audio"] = ex["dash_audio"]["url"]
        prog = ex.get("progressive") or {}
        if prog.get("HD") or prog.get("SD") or m.get("url"):
            urls["url"] = prog.get("HD") or prog.get("SD") or m.get("url")
        keys = [self._add(Job(f"video:{vid}", "video", self.media / "videos" / f"{vid}.mp4", urls,
                              page_url=ex.get("permalink_url") or page_url)).key]
        if ex.get("thumbnail"):
            keys.append(self._add(Job(f"thumb:{vid}", "image", self.media / "thumbnails" / f"{vid}.jpg",
                                      {"url": ex["thumbnail"]})).key)
        return keys

    def _plan_image(self, m: dict, folder: str, name: str | None = None) -> list[str]:
        url = m.get("url")
        if not url:
            return []
        iid = m.get("id") or _short(url)
        dest = self.media / folder / f"{name or iid}{_ext(url, '.jpg')}"
        return [self._add(Job(f"image:{folder}:{name or iid}", "image", dest, {"url": url})).key]

    def plan(self) -> dict:
        """Build the download list from profile.json + *.jsonl. Returns the loaded records."""
        data = {"profile": None}
        pf = self.out / "profile.json"
        if pf.exists():
            data["profile"] = json.loads(pf.read_text(encoding="utf-8"))
            for fld, name in (("profile_picture", "profile_picture"), ("cover_photo", "cover_photo")):
                if data["profile"].get(fld):
                    self._plan_image(data["profile"][fld], "profile", name)
        for sec in SECTIONS:
            data[sec] = load_jsonl(self.out / f"{sec}.jsonl")
        if self.max_videos:
            newest = sorted((r for sec in SECTIONS for r in data[sec]), key=lambda r: r.get("creation_time") or 0,
                            reverse=True)
            allowed: list[str] = []
            for r in newest:
                for m in r.get("media") or []:
                    vid = m.get("id") if m.get("kind") == "video" else None
                    if vid and vid not in allowed and len(allowed) < self.max_videos:
                        allowed.append(vid)
            self.allowed_videos = set(allowed)
        for sec in SECTIONS:
            for rec in data[sec]:
                for m in rec.get("media") or []:
                    if m.get("kind") == "video":
                        self._plan_video(m, rec.get("url"))
                    elif m.get("kind") == "image":
                        self._plan_image(m, "images")
        return data

    # ------------------------------------------------------------------ downloading
    async def _fetch(self, client: httpx.AsyncClient, url: str, dest: Path) -> int:
        dest.parent.mkdir(parents=True, exist_ok=True)
        part = dest.with_suffix(dest.suffix + ".part")
        last = None
        for attempt in range(1, settings.download_retries + 1):
            try:
                async with client.stream("GET", url) as r:
                    if r.status_code in (403, 404, 410):
                        raise PermissionError(f"HTTP {r.status_code} (link expired or not allowed)")
                    r.raise_for_status()
                    with part.open("wb") as f:
                        async for chunk in r.aiter_bytes(1 << 16):
                            f.write(chunk)
                os.replace(part, dest)
                return dest.stat().st_size
            except PermissionError:
                raise
            except Exception as e:  # noqa: BLE001 - network hiccup: back off and retry
                last = e
                await asyncio.sleep(min(30, 2 ** attempt) + random.random())
        raise RuntimeError(f"failed after {settings.download_retries} tries: {last}")

    def _merge(self, v: Path, a: Path, dest: Path) -> None:
        import imageio_ffmpeg
        ff = imageio_ffmpeg.get_ffmpeg_exe()
        tmp = dest.with_suffix(".merging.mp4")
        subprocess.run([ff, "-y", "-loglevel", "error", "-i", str(v), "-i", str(a), "-c", "copy", str(tmp)],
                       check=True)
        os.replace(tmp, dest)
        v.unlink(missing_ok=True)
        a.unlink(missing_ok=True)

    async def _run_job(self, client: httpx.AsyncClient, job: Job, sem: asyncio.Semaphore) -> None:
        if job.dest.exists() and job.dest.stat().st_size > 0:
            job.status, job.bytes = "skipped", job.dest.stat().st_size
            return
        if not job.urls:
            job.status, job.error = "failed", "no download link"
            return
        async with sem:
            try:
                merged = False
                if "video" in job.urls and "audio" in job.urls:
                    v = job.dest.with_suffix(".video.part.mp4")
                    a = job.dest.with_suffix(".audio.part.mp4")
                    try:
                        await self._fetch(client, job.urls["video"], v)
                        await self._fetch(client, job.urls["audio"], a)
                        await asyncio.to_thread(self._merge, v, a, job.dest)
                        job.bytes, merged = job.dest.stat().st_size, True
                    except Exception as e:  # noqa: BLE001 - fall back to the progressive MP4
                        if "url" not in job.urls:
                            raise
                        log.warning("[media] DASH merge failed for %s (%s); using progressive MP4", job.key, e)
                if not merged:
                    job.bytes = await self._fetch(client, job.urls.get("url") or job.urls.get("video"), job.dest)
                job.status, job.error = "done", None
            except Exception as e:  # noqa: BLE001
                job.status, job.error = "failed", str(e)[:200]

    async def download_all(self) -> None:
        sem = asyncio.Semaphore(settings.download_concurrency)
        limits = httpx.Limits(max_connections=settings.download_concurrency * 2)
        async with httpx.AsyncClient(headers=HEADERS, timeout=httpx.Timeout(60, read=120),
                                     follow_redirects=True, limits=limits) as client:
            todo = [j for j in self.jobs.values() if j.status in ("pending", "failed")]
            done = 0
            for chunk_start in range(0, len(todo), 20):
                batch = todo[chunk_start:chunk_start + 20]
                await asyncio.gather(*(self._run_job(client, j, sem) for j in batch))
                done += len(batch)
                log.info("[media] %d/%d processed", done, len(todo))

    # ------------------------------------------------------------------ fresh links via browser
    def needs_fresh_links(self) -> list[Job]:
        return [j for j in self.jobs.values() if j.kind == "video" and j.page_url and (
            not j.urls or (j.status == "failed" and "expired" in (j.error or "")))]

    async def refresh_links(self, session, jobs: list[Job]) -> int:
        """Open each video page (slowly, logged in) and read fresh download links from its JSON."""
        from ..browser.capture import NetworkCapture
        from ..browser.human import RateLimiter, human_sleep
        from ..extract.media import collect_videos

        limiter = RateLimiter()
        fixed = 0
        for i, job in enumerate(jobs, 1):
            vid = job.key.split(":", 1)[1]
            await limiter.wait()
            cap = NetworkCapture(session.page)
            cap.start()
            try:
                await session.page.goto(job.page_url, wait_until="domcontentloaded")
                session.check_blocked()
                await human_sleep(3, 6)
                await cap.capture_inline()
                await cap.drain()
            finally:
                cap.stop()
            info: dict[str, dict] = {}
            for c in cap.items:
                collect_videos(c.data, info)
            v = info.get(vid, {})
            prog = v.get("progressive") or {}
            urls = {}
            if self.best and v.get("dash_video"):
                urls["video"] = v["dash_video"]["url"]
                if v.get("dash_audio"):
                    urls["audio"] = v["dash_audio"]["url"]
            if prog.get("HD") or prog.get("SD"):
                urls["url"] = prog.get("HD") or prog.get("SD")
            if urls:
                job.urls, job.status, job.error = urls, "pending", None
                fixed += 1
            log.info("[media] fresh links %d/%d for video %s: %s", i, len(jobs), vid, "ok" if urls else "not found")
        return fixed

    # ------------------------------------------------------------------ write-back
    def write_back(self, data: dict) -> dict:
        """Fill local_path/sha256 into every MediaRef and write media_manifest.json."""
        from ..storage.writer import write_json

        for j in self.jobs.values():
            if j.status in ("done", "skipped") and j.dest.exists() and not j.sha256:
                j.sha256 = _sha256(j.dest)
                j.bytes = j.dest.stat().st_size

        by_dest = {}
        for j in self.jobs.values():
            by_dest[j.key] = j

        def fill(m: dict, key: str) -> None:
            j = by_dest.get(key)
            if j and j.status in ("done", "skipped"):
                m["local_path"] = j.dest.relative_to(self.out).as_posix()
                m["sha256"] = j.sha256
                m.setdefault("extra", {})["bytes"] = j.bytes
            elif j:
                m.setdefault("extra", {})["download_error"] = j.error
            elif key.startswith("video:") and self.allowed_videos is not None:
                m.setdefault("extra", {})["not_downloaded"] = f"over the {self.max_videos}-video cap (link kept)"

        prof = data.get("profile")
        if prof:
            for fld in ("profile_picture", "cover_photo"):
                if prof.get(fld):
                    fill(prof[fld], f"image:profile:{fld}")
            write_json(self.out / "profile.json", prof)
        for sec in SECTIONS:
            recs = data.get(sec) or []
            if not recs:
                continue
            for rec in recs:
                for m in rec.get("media") or []:
                    if m.get("kind") == "video":
                        vid = m.get("id") or _short(m.get("url") or rec.get("url") or "")
                        fill(m, f"video:{vid}")
                        if (m.get("extra") or {}).get("thumbnail"):
                            tj = by_dest.get(f"thumb:{vid}")
                            if tj and tj.status in ("done", "skipped"):
                                m["extra"]["thumbnail_local_path"] = tj.dest.relative_to(self.out).as_posix()
                    elif m.get("kind") == "image" and m.get("url"):
                        fill(m, f"image:images:{m.get('id') or _short(m['url'])}")
            path = self.out / f"{sec}.jsonl"
            tmp = path.with_suffix(".jsonl.tmp")
            tmp.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in recs), encoding="utf-8")
            os.replace(tmp, path)

        summary = {"total": len(self.jobs),
                   "downloaded_or_present": sum(j.status in ("done", "skipped") for j in self.jobs.values()),
                   "failed": sum(j.status == "failed" for j in self.jobs.values()),
                   "bytes": sum(j.bytes for j in self.jobs.values()),
                   "files": [{"key": j.key, "kind": j.kind, "status": j.status, "path": j.dest.relative_to(self.out).as_posix(),
                              "bytes": j.bytes, "sha256": j.sha256, "error": j.error} for j in self.jobs.values()]}
        write_json(self.out / "media_manifest.json", summary)
        return summary


async def download_profile_media(out_dir: Path, best: bool = False, fetch_missing: bool = True) -> dict:
    d = MediaDownloader(out_dir, best=best)
    data = d.plan()
    log.info("[media] %d files to get for %s (videos: %d, images: %d)", len(d.jobs), out_dir.name,
             sum(j.kind == "video" for j in d.jobs.values()), sum(j.kind == "image" for j in d.jobs.values()))
    await d.download_all()
    if fetch_missing:
        missing = d.needs_fresh_links()
        if missing:
            from ..browser.session import BrowserSession
            log.info("[media] %d videos need fresh links - opening their pages in the browser", len(missing))
            async with BrowserSession() as s:
                await s.ensure_logged_in()
                await d.refresh_links(s, missing)
            await d.download_all()
    return d.write_back(data)
