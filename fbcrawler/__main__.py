"""Command-line entry point:  python -m fbcrawler <command>"""
from __future__ import annotations

import sys

import typer
from rich.console import Console

from .config import settings

app = typer.Typer(help="Facebook profile crawler", no_args_is_help=True)
console = Console()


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
            page = browser.new_page()
            page.set_content("<title>ok</title>")
            console.print(f"[green]Chromium:[/] launched (version {browser.version})")
            browser.close()
    except Exception as e:  # noqa: BLE001
        ok = False
        console.print(f"[red]Chromium failed:[/] {e}")

    for d in (settings.output_dir, settings.log_dir):
        d.mkdir(parents=True, exist_ok=True)

    console.print("[bold green]All good![/]" if ok else "[bold red]Fix the errors above.[/]")
    raise typer.Exit(0 if ok else 1)


@app.command()
def version() -> None:
    """Show the crawler version."""
    from . import __version__
    console.print(__version__)


if __name__ == "__main__":
    app()
