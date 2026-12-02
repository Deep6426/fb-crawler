"""Command-line entry point:  python -m fbcrawler <command>"""
from __future__ import annotations

import asyncio
import logging
import re
import sys
from collections import Counter

import typer
from rich.console import Console
from rich.logging import RichHandler
from rich.table import Table

from .config import settings

app = typer.Typer(help="Facebook profile crawler", no_args_is_help=True)
console = Console()
logging.basicConfig(level=logging.INFO, format="%(message)s", datefmt="%H:%M:%S",
                    handlers=[RichHandler(console=console, show_path=False)])
log = logging.getLogger("fbcrawler")
logging.raiseExceptions = False
try:  # also keep a plain-text log file per day (logs/crawl_YYYY-MM-DD.log)
    import datetime as _dt
    settings.log_dir.mkdir(parents=True, exist_ok=True)
    _fh = logging.FileHandler(settings.log_dir / f"crawl_{_dt.date.today().isoformat()}.log", encoding="utf-8")
    _fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    logging.getLogger().addHandler(_fh)
except OSError:
    pass
logging.getLogger("httpx").setLevel(logging.WARNING)   # don't log every media request   # no logging noise while Python shuts down after Ctrl+C


def _run(coro) -> None:
    """Run an async command; turn Ctrl+C into a clean, friendly exit (progress is already saved)."""
    try:
        asyncio.run(coro)
    except KeyboardInterrupt:
        console.print("\n[yellow]Stopped by you (Ctrl+C). Everything collected so far is saved.[/] "
                      "Run the same command again to resume.")
        raise typer.Exit(130)


# --------------------------------------------------------------------------- check
@app.command()
def check() -> None:
    """Verify the environment: Python, packages, ffmpeg and Chromium."""
    ok = True
    console.print(f"Python: {sys.version.split()[0]}")
    try:
        import imageio_ffmpeg
        console.print(f"[green]ffmpeg:[/] {imageio_ffmpeg.get_ffmpeg_exe()}")
    except Exception as e:  # noqa: BLE001
        ok = False
        console.print(f"[red]ffmpeg missing:[/] {e}")
    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            console.print(f"[green]Chromium:[/] launched (version {browser.version})")
            browser.close()
    except Exception as e:  # noqa: BLE001
        ok = False
        console.print(f"[red]Chromium failed:[/] {e}")
    for d in (settings.output_dir, settings.log_dir):
        d.mkdir(parents=True, exist_ok=True)
    console.print("[bold green]All good![/]" if ok else "[bold red]Fix the errors above.[/]")
    raise typer.Exit(0 if ok else 1)


# --------------------------------------------------------------------------- login
@app.command()
def login(timeout_min: int = typer.Option(10, help="Minutes to wait for you to log in")) -> None:
    """Open a browser so you can log in BY HAND once. The session is saved for later runs."""
    _run(_login(timeout_min))


async def _login(timeout_min: int) -> None:
    from .browser.session import BrowserSession

    async with BrowserSession(headless=False) as s:
        if await s.is_logged_in():
            await s.page.goto("https://www.facebook.com/")
            console.print("[green]Already logged in.[/] Session is saved in browser_profile/.")
            await asyncio.sleep(3)
            return
        await s.page.goto("https://www.facebook.com/login")
        console.print("[bold]Log in with your TEST account in the browser window.[/] "
                      f"Waiting up to {timeout_min} min... (complete any verification too)")
        for _ in range(timeout_min * 60):
            if await s.is_logged_in() and "/checkpoint" not in s.page.url and "/login" not in s.page.url:
                break
            await asyncio.sleep(1)
        else:
            console.print("[red]Timed out waiting for login.[/]")
            raise typer.Exit(1)
        await asyncio.sleep(5)  # let cookies settle
        console.print("[bold green]Logged in! Session saved to browser_profile/.[/]")


# --------------------------------------------------------------------------- probe
@app.command()
def probe(url: str, scrolls: int = typer.Option(10, help="How many times to scroll")) -> None:
    """Open a page, scroll a little, and save the raw JSON Facebook loads (to build the parsers)."""
    _run(_probe(url, scrolls))


async def _probe(url: str, scrolls: int) -> None:
    from .browser.capture import NetworkCapture
    from .browser.human import BreakScheduler, human_scroll, human_sleep
    from .browser.session import BrowserSession
    from .extract.jsonwalk import iter_dicts

    slug = re.sub(r"[^A-Za-z0-9]+", "_", url.split("facebook.com/")[-1]).strip("_")[:60] or "home"
    out = settings.raw_capture_dir / slug
    async with BrowserSession() as s:
        await s.ensure_logged_in()
        await human_sleep(2, 5)  # look at the home feed for a moment
        cap = NetworkCapture(s.page, save_dir=out)
        cap.start()
        await s.page.goto(url, wait_until="domcontentloaded")
        s.check_blocked()
        await human_sleep(3, 6)
        n_inline = await cap.capture_inline()
        log.info("Inline JSON blobs on first load: %d", n_inline)
        breaks = BreakScheduler()
        for i in range(scrolls):
            await human_scroll(s.page)
            await breaks.tick()
            log.info("scroll %d/%d - captured %d JSON objects", i + 1, scrolls, len(cap.items))
        await cap.drain()
        cap.stop()

    # ---- summary: what did Facebook send us?
    names = Counter(f"{c.source}: {c.name}" for c in cap.items)
    typenames = Counter(d["__typename"] for c in cap.items for d in iter_dicts(c.data)
                        if isinstance(d.get("__typename"), str))
    t = Table(title="Captured responses")
    t.add_column("source: name")
    t.add_column("count", justify="right")
    for k, v in names.most_common():
        t.add_row(k, str(v))
    console.print(t)
    t2 = Table(title="Most common __typename values")
    t2.add_column("__typename")
    t2.add_column("count", justify="right")
    for k, v in typenames.most_common(20):
        t2.add_row(k, str(v))
    console.print(t2)
    console.print(f"[green]Saved {len(cap.items)} files to[/] {out}")


# --------------------------------------------------------------------------- resolve
@app.command()
def resolve(urls: list[str] = typer.Argument(None, help="One or more Facebook URLs"),
            file: str = typer.Option(None, "--file", "-f", help="Text file with one URL per line")) -> None:
    """Show which profile each URL points to (video links open the browser to find the owner)."""
    items = list(urls or [])
    if file:
        items += [l.strip() for l in open(file, encoding="utf-8") if l.strip() and not l.startswith("#")]
    if not items:
        console.print("[red]Give URLs or --file urls.txt[/]")
        raise typer.Exit(1)
    _run(_resolve(items))


async def _resolve(items: list[str]) -> None:
    from .resolver import ResolveError, classify, resolve as do_resolve

    needs_browser = False
    for u in items:
        try:
            c = classify(u)
            needs_browser |= c.kind == "video" and c.profile is None
        except ResolveError:
            pass

    session = None
    if needs_browser:
        from .browser.session import BrowserSession
        session = await BrowserSession().start()
        await session.ensure_logged_in()

    t = Table(title="Resolved profiles")
    for col in ("input", "type", "profile to crawl", "user id", "name"):
        t.add_column(col, overflow="fold")
    try:
        for u in items:
            try:
                kind = classify(u).kind
                ref = await do_resolve(u, session)
                t.add_row(u, kind, ref.url, ref.user_id or "-", ref.name or "-")
            except ResolveError as e:
                t.add_row(u, "[red]error[/]", str(e), "-", "-")
    finally:
        if session:
            await session.close()
    console.print(t)


# --------------------------------------------------------------------------- crawl-profile (Phase 3)
@app.command("crawl-profile")
def crawl_profile(url: str) -> None:
    """Crawl profile details (header + About) for one profile or video URL -> output/<profile>/profile.json"""
    _run(_crawl_profile(url))


async def _crawl_profile(url: str) -> None:
    from .browser.session import BrowserSession
    from .crawl.profile_crawler import crawl_profile_details
    from .resolver import resolve as do_resolve
    from .storage.writer import profile_dir, write_json

    async with BrowserSession() as s:
        await s.ensure_logged_in()
        ref = await do_resolve(url, s)
        profile = await crawl_profile_details(s, ref)
    key = profile.username or profile.user_id or ref.key
    out = profile_dir(key) / "profile.json"
    write_json(out, profile)

    t = Table(title=f"Profile: {profile.name}")
    t.add_column("field")
    t.add_column("value", overflow="fold")
    rows = [("user id", profile.user_id), ("username", profile.username), ("followers", profile.followers.raw),
            ("following", profile.following.raw), ("friends", profile.friends.raw),
            ("bio", (profile.bio or "")[:80]), ("intro", ", ".join(i["text"] for i in profile.intro)),
            ("profile picture", "yes" if profile.profile_picture else "no"),
            ("cover photo", "yes" if profile.cover_photo else "no"),
            ("about sections", ", ".join(sorted({a.collection for a in profile.about}))),
            ("about fields", str(sum(len(a.fields) for a in profile.about))),
            ("missing", ", ".join(profile.missing_fields) or "-")]
    for k, v in rows:
        t.add_row(k, str(v or "-"))
    console.print(t)
    console.print(f"[green]Saved[/] {out}")


# --------------------------------------------------------------------------- crawl-posts (Phase 4)
@app.command("crawl-posts")
def crawl_posts_cmd(url: str,
                    max_posts: int = typer.Option(None, help="Stop after this many NEW posts (for testing)"),
                    fresh: bool = typer.Option(False, help="Forget saved progress and start over")) -> None:
    """Crawl every post on the profile timeline -> output/<profile>/posts.jsonl (resumable)."""
    _run(_crawl_posts(url, max_posts, fresh))


async def _crawl_posts(url: str, max_posts: int | None, fresh: bool) -> None:
    from .browser.session import BrowserSession
    from .crawl.feed import crawl_posts
    from .resolver import resolve as do_resolve
    from .storage.state import State
    from .storage.writer import profile_dir

    state = State()
    async with BrowserSession() as s:
        await s.ensure_logged_in()
        ref = await do_resolve(url, s)
        key = ref.key
        out = profile_dir(key)
        if fresh:
            state.reset(key, "posts")
            (out / "posts.jsonl").unlink(missing_ok=True)
        state.set_job(key, "running", user_id=ref.user_id, url=ref.url)
        try:
            res = await crawl_posts(s, ref.url, key, out, state, owner_id=ref.user_id, max_items=max_posts)
            state.set_job(key, res.status, res.reason)
        except (KeyboardInterrupt, asyncio.CancelledError):
            state.set_job(key, "interrupted", "stopped by user (Ctrl+C) - resumable")
            raise
        except Exception as e:  # noqa: BLE001
            state.set_job(key, "failed", f"{type(e).__name__}: {e}")
            raise
    total = state.seen_count(key, "posts")
    t = Table(title=f"Posts: {key}")
    t.add_column("metric")
    t.add_column("value")
    for k, v in [("status", res.status), ("reason", res.reason), ("new posts this run", res.new_items),
                 ("total posts saved", total), ("scrolls", res.scrolls), ("stalls detected", res.stalls),
                 ("recoveries", "; ".join(res.recoveries) or "-"), ("reloads", res.reloads),
                 ("time", f"{res.seconds:.0f}s")]:
        t.add_row(k, str(v))
    console.print(t)
    console.print(f"[green]Saved to[/] {out / 'posts.jsonl'}")


# --------------------------------------------------------------------------- crawl-section (Phase 5)
@app.command("crawl-section")
def crawl_section_cmd(url: str, section: str = typer.Option(..., help="reels or videos"),
                      max_items: int = typer.Option(None, help="Stop after this many NEW items"),
                      fresh: bool = typer.Option(False, help="Forget saved progress for this section")) -> None:
    """Crawl the Reels or Videos tab -> output/<profile>/<section>.jsonl (resumable)."""
    _run(_crawl_section(url, section, max_items, fresh))


async def _crawl_section(url: str, section: str, max_items: int | None, fresh: bool) -> None:
    from .browser.session import BrowserSession
    from .crawl.sections import crawl_section
    from .resolver import resolve as do_resolve
    from .storage.state import State
    from .storage.writer import profile_dir

    state = State()
    async with BrowserSession() as s:
        await s.ensure_logged_in()
        ref = await do_resolve(url, s)
        key = ref.key
        out = profile_dir(key)
        if fresh:
            state.reset(key, section)
            (out / f"{section}.jsonl").unlink(missing_ok=True)
        res = await crawl_section(s, section, ref, key, out, state, max_items=max_items)
    t = Table(title=f"{section}: {key}")
    t.add_column("metric")
    t.add_column("value")
    for k, v in [("status", res.status), ("reason", res.reason), ("new this run", res.new_items),
                 ("total saved", state.seen_count(key, section)), ("scrolls", res.scrolls),
                 ("stalls", res.stalls), ("time", f"{res.seconds:.0f}s")]:
        t.add_row(k, str(v))
    console.print(t)


# --------------------------------------------------------------------------- download (Phase 6)
@app.command()
def download(target: str = typer.Argument(..., help="Profile URL or output folder name (e.g. TinyTrouble3)"),
             best: bool = typer.Option(False, help="Highest quality: merge DASH video+audio with ffmpeg"),
             fetch_missing: bool = typer.Option(True, help="Open video pages to get missing/expired links"),
             max_videos: int = typer.Option(None, help="Download only the N most recent videos")) -> None:
    """Download all images and videos for a crawled profile into output/<profile>/media/ (resumable)."""
    settings.max_videos_per_profile = max_videos
    _run(_download(target, best, fetch_missing))


def _key_for(target: str) -> str:
    if (settings.output_dir / target).is_dir():
        return target
    from .resolver import classify
    c = classify(target)
    if c.kind != "profile":
        raise typer.BadParameter("Use a profile URL or the output folder name")
    return c.profile.key


async def _download(target: str, best: bool, fetch_missing: bool) -> None:
    from .media.downloader import download_profile_media

    key = _key_for(target)
    out = settings.output_dir / key
    if not out.is_dir():
        console.print(f"[red]No crawled data in {out}[/]")
        raise typer.Exit(1)
    s = await download_profile_media(out, best=best, fetch_missing=fetch_missing)
    t = Table(title=f"Media: {key}")
    t.add_column("metric")
    t.add_column("value")
    for k, v in [("files", s["total"]), ("downloaded / already present", s["downloaded_or_present"]),
                 ("failed", s["failed"]), ("size", f"{s['bytes'] / 1e6:.1f} MB")]:
        t.add_row(k, str(v))
    console.print(t)
    fails = [f for f in s["files"] if f["status"] == "failed"][:5]
    for f in fails:
        console.print(f"[yellow]failed[/] {f['key']}: {f['error']}")
    console.print(f"[green]Media in[/] {out / 'media'}  |  manifest: {out / 'media_manifest.json'}")


# --------------------------------------------------------------------------- crawl (Phase 7: everything)
@app.command()
def crawl(urls: list[str] = typer.Argument(None, help="Profile or video URLs"),
          file: str = typer.Option(None, "--file", "-f", help="Text file with one URL per line"),
          sections: str = typer.Option("profile,posts,reels,videos", help="Comma-separated sections"),
          download: bool = typer.Option(True, help="Download media after crawling"),
          best: bool = typer.Option(False, help="Highest-quality video (DASH merge)"),
          max_items: int = typer.Option(None, help="Limit NEW items per section (testing)"),
          since: str = typer.Option(None, help="Only collect items on/after this date, YYYY-MM-DD (huge profiles)"),
          max_videos: int = typer.Option(None, help="Download only the N most recent videos per profile"),
          fresh: bool = typer.Option(False, help="Ignore saved progress and start over")) -> None:
    """Crawl profiles end to end: profile, posts, reels, videos, media, summary. Resumable."""
    settings.since, settings.max_videos_per_profile = since, max_videos
    items = list(urls or [])
    if file:
        items += [l.strip() for l in open(file, encoding="utf-8") if l.strip() and not l.startswith("#")]
    if not items:
        console.print("[red]Give URLs or --file urls.txt[/]")
        raise typer.Exit(1)
    _run(_crawl(items, tuple(s.strip() for s in sections.split(",") if s.strip()), download, best, max_items, fresh))


async def _crawl(items, sections, download, best, max_items, fresh) -> None:
    from .crawl.orchestrator import crawl_many

    results = await crawl_many(items, sections, download, best, max_items, fresh)
    t = Table(title="Run summary")
    for c in ("profile", "name", "status", "posts", "reels", "videos", "media", "time", "notes"):
        t.add_column(c, overflow="fold")
    for r in results:
        sec = r.get("sections", {})
        med = sec.get("media", {})
        t.add_row(r.get("profile_key") or r.get("input_url"), r.get("name") or "-", r.get("status", "-"),
                  str(sec.get("posts", {}).get("items", "-")), str(sec.get("reels", {}).get("items", "-")),
                  str(sec.get("videos", {}).get("items", "-")),
                  f"{med.get('downloaded_or_present', '-')}/{med.get('total', '-')}" if med else "-",
                  f"{r.get('seconds', 0) // 60}m" if r.get("seconds") else "-",
                  r.get("error") or r.get("duplicate_of") and f"duplicate of {r['duplicate_of']}" or "; ".join(r.get("missing", [])) or "-")
    console.print(t)
    console.print(f"[green]Run summary:[/] {settings.output_dir / 'run_summary.json'}")


@app.command()
def status() -> None:
    """Show crawl jobs and how many items are saved."""
    from .storage.state import State

    st = State()
    t = Table(title="Crawl status")
    for c in ("profile", "status", "reason", "posts", "reels", "videos"):
        t.add_column(c, overflow="fold")
    for key, stat, reason, _ in st.jobs():
        t.add_row(key, stat, reason or "-", str(st.seen_count(key, "posts")), str(st.seen_count(key, "reels")),
                  str(st.seen_count(key, "videos")))
    console.print(t)


# --------------------------------------------------------------------------- report
@app.command()
def report() -> None:
    """Combine every output/<profile>/summary.json into output/results.json + results.md."""
    import json
    rows = []
    for f in sorted(settings.output_dir.glob("*/summary.json")):
        s = json.loads(f.read_text(encoding="utf-8"))
        sec = s.get("sections", {})
        med = sec.get("media", {})
        rows.append({"profile": s.get("profile_key"), "name": s.get("name"), "url": s.get("profile_url"),
                     "input_url": s.get("input_url"), "status": s.get("status"),
                     "posts": sec.get("posts", {}).get("items"), "posts_end": sec.get("posts", {}).get("reason"),
                     "reels": sec.get("reels", {}).get("items"), "videos": sec.get("videos", {}).get("items"),
                     "media_files": med.get("total"), "media_ok": med.get("downloaded_or_present"),
                     "media_failed": med.get("failed"), "media_mb": round((med.get("bytes") or 0) / 1e6),
                     "missing": s.get("missing", [])})
    (settings.output_dir / "results.json").write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")
    md = ["| Profile | Name | Status | Posts | Reels | Videos | Media files | Size | Notes |",
          "|---|---|---|---|---|---|---|---|---|"]
    for r in rows:
        md.append(f"| {r['profile']} | {r['name']} | {r['status']} | {r['posts']} | {r['reels']} | {r['videos']} | "
                  f"{r['media_ok']}/{r['media_files']} | {r['media_mb']} MB | {r['posts_end']} |")
    tot = {k: sum((r[k] or 0) for r in rows) for k in ("posts", "reels", "videos", "media_files", "media_mb")}
    md.append(f"| **Total** | | | **{tot['posts']}** | **{tot['reels']}** | **{tot['videos']}** | "
              f"**{tot['media_files']}** | **{tot['media_mb']} MB** | |")
    (settings.output_dir / "results.md").write_text("\n".join(md) + "\n", encoding="utf-8")
    t = Table(title="Results (all profiles)")
    for c in ("profile", "name", "status", "posts", "reels", "videos", "media", "size"):
        t.add_column(c, overflow="fold")
    for r in rows:
        t.add_row(r["profile"], r["name"] or "-", r["status"], str(r["posts"]), str(r["reels"]), str(r["videos"]),
                  f"{r['media_ok']}/{r['media_files']}", f"{r['media_mb']} MB")
    console.print(t)
    console.print(f"[green]Wrote[/] {settings.output_dir / 'results.json'} and results.md")


@app.command()
def version() -> None:
    """Show the crawler version."""
    from . import __version__
    console.print(__version__)


if __name__ == "__main__":
    app()
