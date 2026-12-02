# fb-crawler

A Facebook profile crawler built for the Contrails internship assignment.

Give it a **profile link** or a **video/reel link**. It finds the profile, collects everything public on
it (profile details, About section, every post, every reel, every video, with text, timestamps and
reaction/comment/share/view counts) and downloads the media. Output is **JSON metadata next to the
downloaded files**.

It is built around the three things the assignment evaluates:

| Goal | How |
|---|---|
| **Staying undetected** | Real installed Chrome, one persistent session logged in by hand once, human-like scrolling and mouse movement, random delays, rate limiting, regular breaks, and a hard stop on any Facebook checkpoint |
| **Complete coverage** | Reads Facebook's own JSON (not HTML), follows `has_next_page` to the true end, detects stalls, works through a 5-step recovery ladder, and **resumes from a saved cursor** after a stop or crash |
| **Scalability** | Memory stays flat on feeds of any length (cursor mode), every item is checkpointed in SQLite, media download is a separate stage, and the design maps directly onto queue + workers (see [Scaling](#scaling)) |

---

## Results

All 8 profiles from the assignment were crawled. Every section reached the real end of its feed
(`has_next_page=false`), except Johnny Valentine, which was intentionally capped (see
[Known limitations](#known-limitations)).

| # | Profile | Name | Posts | Reels | Videos | Media files | Size |
|---|---|---|---|---|---|---|---|
| 1 | TinyTrouble3 | Tiny Trouble | 16 | 15 | 15 | 33 | 48 MB |
| 2 | digitalsophiaaa | Sophia's World | 149 | 147 | 147 | 302 | 531 MB |
| 3 | 61596767847159 | จ๋อเว้ยเห้ย | 35 | 32 | 31 | 69 | 367 MB |
| 4 | Alexander.Blake5p | Alexander Blake | 77 | 55 | 55 | 133 | 208 MB |
| 5 | 61596822062123 | Grand Nova Spring | 17 | 17 | 17 | 35 | 16 MB |
| 6 | alexnazarovfilm | Alexander Nazarov Film | 359 | 351 | 351 | 714 | 1.5 GB |
| 7 | 100046911284829 | Johnny Valentine (8M followers), **since 2026-09-01** | 2,359 | 1,123 | 1,158 | 2,661 | 2.75 GB |
| 8 | 61595419017309 | VĖLIA LABS | 36 | 35 | 35 | 72 | 158 MB |
| | **Total** | | **3,048** | **1,775** | **1,809** | **4,019** | **5.6 GB** |

0 failed downloads. Per-profile details are in `output/<profile>/summary.json`, and
`python -m fbcrawler report` regenerates this table (`output/results.md`).

The crawled data is too large for git, so it is shared separately (link in the submission).

---

## Quick start

Requirements: Windows / macOS / Linux, Python 3.11+, Google Chrome (optional; it falls back to
Playwright's Chromium) and a **separate Facebook test account**.

```bash
python -m venv .venv
.venv\Scripts\activate            # macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
playwright install chromium
python -m fbcrawler check         # verifies Python, ffmpeg, browser
```

ffmpeg comes from the `imageio-ffmpeg` package, so there is nothing to install system-wide.

**Log in once, by hand:**

```bash
python -m fbcrawler login
```

A Chrome window opens. Log in with the test account and complete any verification. The session is
saved in `browser_profile/` (git-ignored). The crawler **never types a password**.

**Crawl:**

```bash
# one profile (a video/reel link works too: it finds the owner)
python -m fbcrawler crawl "https://www.facebook.com/TinyTrouble3/reels/"

# the whole assignment list
python -m fbcrawler crawl --file urls.txt

# very large profile: only items since a date, only the 300 newest videos downloaded
python -m fbcrawler crawl "https://www.facebook.com/profile.php?id=100046911284829" --since 2026-09-01 --max-videos 300
```

Stop at any time with **Ctrl+C**. Running the same command again **resumes**: finished sections are
skipped, and unfinished ones continue from the saved cursor.

### All commands

| Command | What it does |
|---|---|
| `crawl URL... [--file urls.txt]` | Everything, end to end: resolve, profile, posts, reels, videos, merge counts, media, summary |
| `login` | Open a browser to log in by hand once |
| `resolve URL...` | Show which profile a URL (profile or video link) points to |
| `crawl-profile URL` | Profile header + About only |
| `crawl-posts URL` | Timeline posts only |
| `crawl-section URL --section reels\|videos` | Reels tab or Videos tab only |
| `download PROFILE` | Download or refresh media for an already-crawled profile |
| `status` | Jobs and item counts from the state database |
| `report` | Combine all `summary.json` files into `output/results.json` and `results.md` |
| `probe URL` | Developer tool: save the raw JSON a page loads (used to build the parsers) |

Useful flags: `--max-items N` (testing), `--fresh` (forget progress), `--best` (highest-quality video,
DASH video+audio merged with ffmpeg), `--no-download`, `--sections posts,reels`.

---

## Output

```
output/
  run_summary.json  results.json  results.md  state.db
  TinyTrouble3/
    profile.json          # header + About
    posts.jsonl           # one post per line
    reels.jsonl
    videos.jsonl
    summary.json          # counts, end reason per section, what's missing and why
    media_manifest.json   # every file: path, bytes, sha256, status
    media/
      profile/   profile_picture.jpg  cover_photo.jpg
      images/    <photo_id>.jpg
      videos/    <video_id>.mp4
      thumbnails/<video_id>.jpg
```

**profile.json:** user id, username, name, URL, bio, intro (category, links), followers /
following / friends / likes (parsed number **and** the raw text, e.g. `{"value": 86000, "raw": "86K
followers"}`), verified badge, profile and cover photo (largest size), the profile's tabs, and **every
About collection** (Intro, Category, Contact info, Links, Details...) as structured fields.

**posts.jsonl / reels.jsonl / videos.jsonl** share one schema (`fbcrawler/models.py`). Values below are illustrative:

```jsonc
{
  "post_id": "122100027039564578",
  "url": "https://www.facebook.com/reel/2576651236136311/",
  "type": "reel",                                  // status | photo | video | reel | share | link
  "author": {"id": "61596937344919", "name": "Tiny Trouble"},
  "created_at": "2026-11-21T14:03:11Z", "creation_time": 1795183391,
  "text": "...", "hashtags": ["..."],
  "reactions": {"value": 7243, "raw": "7.2K"},
  "reaction_breakdown": {"Like": 6378, "Haha": 542, "Love": 286},
  "comments": {"value": 41, "raw": "41"}, "shares": {"value": 7, "raw": "7"},
  "views": {"value": 236000, "raw": "236K"},
  "media": [{"kind": "video", "id": "2576651236136311",
             "url": "https://video...fbcdn.net/...mp4",
             "local_path": "media/videos/2576651236136311.mp4", "sha256": "…",
             "extra": {"duration": 31.2, "thumbnail": "…",
                       "progressive": {"HD": "…", "SD": "…"},
                       "dash_video": {"height": 1440, "url": "…"}, "dash_audio": {"url": "…"}}}],
  "shared_post": null, "video_id": "…", "title": null, "duration": 31.2,
  "cursor": "…",                                   // feed position: used to resume
  "scraped_at": "2026-12-02T02:19:30Z"
}
```

Numbers are always stored next to the raw text Facebook displayed, timestamps are ISO-8601 UTC, and
every record has `schema_version`.

---

## Architecture

```
 URL(s) ─► Resolver ──(video link: open it, read the owner from the page JSON)──┐
             │ profile link (offline: strip /reels, sk=reels_tab, tracking)     │
             ▼                                                                  ▼
 Orchestrator (one browser session, per-profile + per-section status in SQLite)
   ├─ Profile crawler   header + each About collection
   ├─ Feed crawlers     posts │ reels │ videos  ──►  FeedScroller (shared engine)
   │                      scroll mode ─► stall detection ─► recovery ladder ─► cursor mode
   ├─ merge_counts      same video across posts/reels/videos fills in missing counts
   └─ Media downloader  separate stage, CDN only, async, dedup by id, resumable
 Storage: *.jsonl (append + fsync per item), profile.json (atomic write), state.db (seen ids, status)
```

```
fbcrawler/
  __main__.py              CLI (typer)
  config.py                every delay / limit / threshold in one place
  models.py                pydantic output schema
  resolver.py              URL → canonical profile; video → owner
  browser/session.py       persistent Chrome profile, login + checkpoint detection
  browser/human.py         delays, scrolling, mouse, rate limiter, breaks
  browser/capture.py       collects GraphQL responses + inline JSON; keeps request templates
  browser/replay.py        cursor mode: re-send the page's own "load more" request
  extract/jsonwalk.py      search JSON by __typename/key instead of fixed paths
  extract/profile.py, posts.py, videos.py, media.py, text.py
  crawl/scroller.py        the feed engine (end, stall, recovery, resume)
  crawl/feed.py, sections.py, profile_crawler.py, orchestrator.py
  storage/state.py         SQLite: jobs, sections, seen ids, cursors, events
  storage/writer.py        JSONL / atomic JSON writers
  media/downloader.py      httpx downloader + ffmpeg merge
tests/                     resolver, extractors (on real captured JSON), scroller simulations
```

---

## Key design decisions

**1. A real browser (Playwright + installed Chrome), not raw HTTP requests.**
Facebook's internal API needs short-lived tokens (`fb_dtsg`, `lsd`, `doc_id`) and a believable
browser fingerprint. A real Chrome with a persistent profile gets both for free, renders the page
exactly as a user sees it, and is far harder to tell apart from a person. Playwright was chosen over
Selenium for its network interception API, auto-waiting, persistent contexts and async support. The
cost is speed, which is acceptable because we *want* to go slowly.

**2. Read Facebook's own JSON, not the HTML.**
Facebook's HTML uses obfuscated, frequently changing class names. The same data arrives as structured
JSON in two places: GraphQL responses (`/api/graphql/`, e.g. `ProfileCometTimelineFeedRefetchQuery`)
loaded while scrolling, and `<script type="application/json">` blobs holding the first screen. The
crawler listens to the network and parses that JSON, which gives exact ids, unix timestamps and
counts. Parsers **search by `__typename` and key** (`extract/jsonwalk.py`) instead of hard-coding long
paths, so small layout changes don't break them. The parsers were built offline against real captured
responses (`probe` command, `tests/`).

**3. Write each item the moment it's seen.**
Each item is appended to JSONL and flushed to disk, then its id is recorded in SQLite. A crash can
never lose saved data, re-runs never duplicate, and resuming is trivial. SQLite needs zero setup and
is a direct stepping stone to Postgres.

**4. Two ways of loading a feed (the key coverage decision).**
- **Scroll mode** (start of every feed): human-like scrolling; the page itself requests the next batch.
  Meanwhile the crawler keeps a copy of that "load more" request.
- **Cursor mode** (long feeds, after a stall or crash, on resume): the crawler re-sends *the page's own
  request* from inside the same logged-in tab, changing only the cursor. That means the same origin,
  cookies, tokens and query as a normal "load more", at the same human pace. Nothing is added to the
  page, so **memory stays flat**, and a resume **jumps straight to the saved cursor**.

  *Why this exists:* the first version reloaded and fast-forwarded through already-saved posts. During
  the overnight run, Johnny Valentine's timeline (~1,400 posts) made the tab run out of memory
  ("Aw, Snap!") during that fast-forward. With cursor mode, the resume continued straight from post
  1,407, and the remaining ~950 posts plus 1,123 reels and 1,158 videos were collected with 0 stalls
  and no memory growth.

**5. Media is a separate stage.** Files live on the CDN (`fbcdn.net`), so downloads need no login, can
run at a different concurrency, and can be retried independently. Videos are de-duplicated by id (the
same reel shows up in posts, reels *and* videos but is downloaded once). The default is the HD MP4 with
audio (plays everywhere); `--best` merges the top DASH video and audio streams (1440p) with ffmpeg
using stream copy. Expired or missing links (the Videos tab only loads them on hover) are refreshed by
opening the video page. Results are written back into the JSON (`local_path`, `sha256`).

**6. Video links are first-class input.** The resolver classifies `/reel/`, `/watch?v=`,
`/<user>/videos/…`, `/share/v|r/` and `fb.watch` links. It opens the video and reads the owner from
the page JSON, falling back to the author link. The same person reached through different URLs
(username vs numeric id vs video) is de-duplicated by numeric user id.

---

## Staying undetected

- **Real Chrome** (`channel="chrome"`) with a **persistent profile**, so it keeps cookies, history and
  cache like a real user's browser. `navigator.webdriver` is hidden and the automation flag is removed.
- **Consistent fingerprint**: the same viewport, locale (`en-IN`) and timezone (`Asia/Kolkata`) on every
  run. Randomising them each run looks *more* suspicious.
- **Log in once, by hand**; the session is reused. Repeated automated logins are a strong bot signal.
- **Human behaviour**: mouse-wheel scrolling in uneven 80–220 px steps, occasional scroll-backs, random
  mouse movement, random pauses with a long tail (a "distracted" pause about 8% of the time).
- **Rate limiting**: at most about 6 page loads per minute (jittered); cursor requests 2.5–6.5 s apart.
- **Breaks**: 20–60 s every ~40 actions, a few seconds between sections, and 1–3 min between profiles.
- **Natural navigation**: the home feed first, then the profile, then its tabs.
- **Safety valve**: on a checkpoint or login page the **whole run stops** and saves state. It never
  tries to solve captchas or verification; a human does that, then resumes.

Across all runs the test account crawled 8 profiles (~6,600 items) without a single checkpoint or block.

---

## Complete coverage: end detection, stalls, recovery, resume

- **End of feed** means Facebook's `page_info.has_next_page = false` for *that* feed (the code checks
  page_info only on the matching connection, because posts contain comment lists with their own
  page_info), and nothing new arrives.
- **Stall** means no new items for several scrolls **and** no GraphQL response for a while, while
  `has_next_page` is still true. A browser call hanging longer than 120 s, or a crashed tab, counts as
  a stall too.
- **Recovery ladder**, each step logged and stored in `state.db`:
  1. wait 10–20 s and scroll again
  2. scroll up a few screens and back down (re-triggers the "load more" sentinel)
  3. press End
  4. reload and continue in **cursor mode** from the last saved item
  5. fresh tab and **cursor mode**

  After that, the section is marked `partial` **with the reason**, and the run moves on.
- **Resume**: every record stores its feed `cursor`. On restart the crawler opens the page, captures
  the page's own pagination request, and continues from the last saved cursor. Completed sections
  are skipped entirely.
- **Proof from the real run**: the logs show stalls on 4 profiles, all recovered automatically. A
  deliberate Ctrl+C mid-crawl resumed with 0 duplicates, and the Grand Nova Spring feed, marked
  `partial` overnight, was re-checked by cursor and confirmed complete.

`tests/test_scroller.py` simulates all of these paths: end of feed, stall then recovery, giving up
as partial, the item limit, a tab crash, and cursor pagination to the end.

---

## Scaling

The current build runs one browser and one account on one machine. Each part maps directly onto a
distributed version:

| Today | At scale (thousands of profiles, tens of thousands of posts each) |
|---|---|
| URL list + SQLite `jobs`/`sections` | A queue (Redis / RabbitMQ / SQS) of `(profile, section)` jobs with retries and a dead-letter queue |
| One browser, one account | N stateless workers (containers), each with **one browser + one account + one sticky residential proxy** |
| Manual test account | An **account pool** with health scores, cooldowns, daily request budgets per account, and automatic rotation when an account hits a checkpoint |
| JSONL files | **Postgres** (posts, reels and videos keyed by id, upserts) + **object storage (S3/GCS)** for media, dedup by sha256 |
| `seen` + cursor in SQLite | The same idea, stored centrally, so **any** worker can pick up a half-finished feed from its cursor |
| Downloader as a command | A separate **media worker fleet** (no login needed, CDN only) that scales on its own |
| Full crawl each time | **Incremental re-crawls**: stop at the first already-known post, scheduled by how active a profile is |
| Log files | Metrics and alerts: items/hour, stall rate, checkpoint rate per account, queue depth, failed downloads |

Long feeds already scale: cursor mode keeps memory flat whatever the feed length, records stream to
disk instead of being held in memory, the capture buffer is cleared periodically, and a feed can be
split into resumable chunks by cursor. Throughput is limited **by design** by the human-pace delays
(~940 posts/hour per account in cursor mode), so scaling out means **more accounts in parallel, not
faster requests**.

---

## Known limitations

- **Johnny Valentine is capped at 2026-09-01** (`--since`). He posts ~48 times a day, so the full
  history (since about 2020) is likely tens of thousands of posts, which would take well over a day at a
  safe pace. The crawler supports it (resumable, flat memory), but it couldn't finish before the
  deadline. Its posts, reels and videos sections stop at the cutoff with that reason recorded. Only his
  **300 most recent videos** were downloaded (`--max-videos 300`, about 2.75 GB); every other video
  keeps its CDN link plus a `not_downloaded` note in the JSON, and all of his images and thumbnails
  were downloaded.
- **Login required.** Facebook shows little to logged-out visitors, so a (test) account is needed.
  Anything that account can't see (private posts, hidden About fields) is not collected.
- **Comment text isn't collected**, only comment counts. It would be a further paginated query per post.
- **The Photos tab isn't crawled separately.** Photos come from posts, which covers photos that were
  posted. Profile and cover photos are collected.
- **Counts are a snapshot** at crawl time. Some reels arrive without reaction counts, which are filled
  from the matching timeline post where possible (`merge_counts`).
- **CDN links expire** (hours to days). The downloader refreshes them by reopening the video page, but
  links stored in the JSON for videos that weren't downloaded will eventually stop working.
- **Facebook changes its internals.** Parsing by `__typename`/key makes this robust to small changes;
  bigger changes need a new `probe` and parser update. Query names (e.g. `ProfileCometTimelineFeedRefetchQuery`)
  aren't hard-coded for pagination: the crawler learns which request loaded the feed.
- **One account, one machine** today; see [Scaling](#scaling).

---

## Testing

```bash
python -m unittest tests.test_resolver tests.test_profile_extract tests.test_scroller -v
```

- `test_resolver`: all 8 assignment URLs, profile/video URL shapes, video-owner detection and enrichment.
- `test_profile_extract`: count parsing and header/About extraction on **real captured JSON**
  (skipped if `tests/fixtures/raw` is absent; that folder is git-ignored because it can contain
  session tokens).
- `test_scroller`: simulated feeds for end of feed, stall → recovery, give-up, limit, tab crash, and
  cursor pagination.

---

## Ethics

Automated collection is against Facebook's Terms of Service, and these are real people's profiles, so
this was built only for the assignment, with care:

- Only **publicly visible** data; no private messages, no bypassing privacy settings.
- A **dedicated test account**; no one else's credentials. Passwords are never automated.
- A **low request rate**, so it doesn't burden Facebook. It **stops** on any verification request and
  never tries to defeat captchas.
- Data is kept only for evaluation, not shared or sold, and is easy to delete (`output/`).
- Personal-data laws (e.g. India's DPDP Act, the EU's GDPR) would apply to any real use, which would
  need a lawful basis, data minimisation and retention limits.
