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
    asyncio.run(_login(timeout_min))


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
    asyncio.run(_probe(url, scrolls))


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


@app.command()
def version() -> None:
    """Show the crawler version."""
    from . import __version__
    console.print(__version__)


if __name__ == "__main__":
    app()
