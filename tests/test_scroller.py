"""Simulated feeds to test end-of-feed, stall detection, recovery, crash handling and cursor mode
(no browser, no network).  Run with:  python -m unittest tests.test_scroller -v"""
import asyncio
import unittest
from unittest import mock

from fbcrawler.config import settings
from fbcrawler.crawl import scroller as sc


class FakeCap:
    def __init__(self):
        self.last_response_at = 0.0
        self.templates = {}

    def stop(self):
        pass


class SimScroller(sc.FeedScroller):
    """Feed that yields scripted (new, old, has_next) per scroll step."""

    def __init__(self, script, recover_fixes=None):
        super().__init__(session=mock.Mock(), url="sim://feed", process=None, label="sim")
        self.script = list(script)
        self.recover_fixes = recover_fixes  # recovery attempt number that makes items flow again
        self.recover_calls = []

    async def _open(self):
        self.cap = FakeCap()

    async def _step(self):
        if self.script:
            n_new, n_old, hn = self.script.pop(0)
        else:
            n_new, n_old, hn = 0, 0, self.has_next
        if isinstance(n_new, Exception):
            raise n_new
        if hn is not None:
            self.has_next = hn
        return n_new, n_old

    async def _recover(self, attempt, res, breaks):
        self.recover_calls.append(attempt)
        self.crashed = False
        if attempt == self.recover_fixes:
            self.script = [(3, 0, True), (2, 0, False)]
        return f"sim recovery {attempt}", False


def run(coro):
    return asyncio.run(coro)


@mock.patch.object(sc, "human_scroll", new=mock.AsyncMock())
@mock.patch.object(sc, "human_sleep", new=mock.AsyncMock())
@mock.patch.object(sc.BreakScheduler, "tick", new=mock.AsyncMock())
class TestScroller(unittest.TestCase):
    def setUp(self):
        self.p = [mock.patch.object(settings, "stall_scrolls_without_new", 2),
                  mock.patch.object(settings, "stall_seconds_without_response", 0),
                  mock.patch.object(settings, "max_recovery_attempts", 3)]
        for x in self.p:
            x.start()

    def tearDown(self):
        for x in self.p:
            x.stop()

    def test_reaches_end(self):
        s = SimScroller([(5, 0, True), (4, 0, True), (3, 0, False)])
        r = run(s.run())
        self.assertEqual((r.status, r.new_items, r.stalls), ("done", 12, 0))

    def test_stall_then_recovers_then_finishes(self):
        s = SimScroller([(5, 0, True)], recover_fixes=2)
        r = run(s.run())
        self.assertEqual(s.recover_calls, [1, 2])
        self.assertEqual((r.status, r.new_items), ("done", 10))

    def test_gives_up_as_partial(self):
        s = SimScroller([(5, 0, True)], recover_fixes=None)
        r = run(s.run())
        self.assertEqual(r.status, "partial")
        self.assertEqual(s.recover_calls, [1, 2, 3])

    def test_max_items_limit(self):
        s = SimScroller([(5, 0, True)] * 10)
        s.max_items = 8
        r = run(s.run())
        self.assertEqual(r.status, "limit")

    def test_tab_crash_goes_straight_to_heavy_recovery(self):
        # 5 items, then the tab crashes ("Aw, Snap! Out of memory") -> skip the light recoveries
        s = SimScroller([(5, 0, True), (sc.TabBroken("Target crashed"), 0, None)], recover_fixes=4)
        with mock.patch.object(settings, "max_recovery_attempts", 5):
            r = run(s.run())
        self.assertEqual(s.recover_calls[0], 4)          # attempts 1-3 skipped
        self.assertEqual((r.status, r.new_items), ("done", 10))


class TestCursorMode(unittest.TestCase):
    """Cursor mode: re-send the page's own request with the saved cursor until has_next_page=false."""

    def test_paginates_to_the_end(self):
        pages = {"c0": ("c1", True, 3), "c1": ("c2", True, 3), "c2": ("c3", False, 2)}
        seen_cursors = []

        async def fake_replay(page, tmpl, cursor):
            seen_cursors.append(cursor)
            nxt, hn, n = pages[cursor]
            return 200, '{"edges":[{"node":{},"cursor":"%s"}],"has_next":%s,"n":%d}' % (nxt, str(hn).lower(), n)

        async def process(objs):
            o = objs[0]
            return o["n"], 0, o["has_next"]

        s = sc.FeedScroller(session=mock.Mock(), url="x", process=process, label="sim",
                            edge_pred=lambda d: "cursor" in d and "node" in d)
        s.page_query, s.templates, s.last_cursor = "Q", {"Q": {}}, "c0"
        with mock.patch("fbcrawler.browser.replay.replay", new=fake_replay), \
                mock.patch.object(sc, "human_sleep", new=mock.AsyncMock()):
            res = sc.ScrollResult()
            finished = run(s._cursor_mode(res, mock.Mock(tick=mock.AsyncMock())))
        self.assertTrue(finished)
        self.assertEqual(seen_cursors, ["c0", "c1", "c2"])
        self.assertEqual((res.new_items, res.cursor_pages, res.status), (8, 3, "done"))


if __name__ == "__main__":
    unittest.main()
