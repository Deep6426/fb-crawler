"""Central settings. Everything tunable lives here so behaviour is easy to explain and change."""
from __future__ import annotations

from pathlib import Path
from pydantic import BaseModel

ROOT = Path(__file__).resolve().parent.parent


class Settings(BaseModel):
    # --- paths ---
    browser_profile_dir: Path = ROOT / "browser_profile"   # persistent login (cookies)
    output_dir: Path = ROOT / "output"
    state_db: Path = ROOT / "output" / "state.db"
    log_dir: Path = ROOT / "logs"
    fixtures_dir: Path = ROOT / "tests" / "fixtures"
    raw_capture_dir: Path = ROOT / "tests" / "fixtures" / "raw"   # gitignored: may hold tokens

    # --- browser fingerprint: keep CONSISTENT between runs ---
    headless: bool = False
    # "chrome" = use the installed Google Chrome (a real browser fingerprint).
    # Falls back to Playwright's bundled Chromium if Chrome isn't found.
    browser_channel: str | None = "chrome"
    viewport_width: int = 1366
    viewport_height: int = 768
    locale: str = "en-IN"
    timezone_id: str = "Asia/Kolkata"

    # --- human-like pacing (seconds) ---
    min_action_delay: float = 1.2
    max_action_delay: float = 3.5
    scroll_pause_min: float = 1.5
    scroll_pause_max: float = 4.0
    long_break_every_n_scrolls: int = 40       # take a longer pause now and then
    long_break_min: float = 20.0
    long_break_max: float = 60.0
    pause_between_profiles_min: float = 60.0
    pause_between_profiles_max: float = 180.0

    # --- rate limiting ---
    max_navigations_per_minute: int = 6

    # --- stall detection / recovery ---
    stall_scrolls_without_new: int = 6         # scrolls with no new items => stall
    stall_seconds_without_response: float = 45.0
    max_recovery_attempts: int = 5
    # After this many items in one tab, stop scrolling and continue by cursor (no DOM growth).
    reload_every_n_items: int = 300
    cursor_page_delay_min: float = 2.5        # pause between cursor-paginated requests (seconds)
    cursor_page_delay_max: float = 6.5
    step_timeout: float = 120.0                # a browser action taking longer than this = tab is hung

    # --- optional caps for huge profiles (set from the CLI) ---
    since: str | None = None                   # "YYYY-MM-DD": don't collect items older than this
    max_videos_per_profile: int | None = None  # download only the N most recent videos (images always)

    # --- media download ---
    download_concurrency: int = 4
    download_retries: int = 4


settings = Settings()
