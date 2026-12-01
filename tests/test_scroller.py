"""Simulated feeds to test end-of-feed, stall detection, recovery and give-up logic (no browser).
Run with:  python -m unittest tests.test_scroller -v"""
import asyncio
import unittest
from unittest import mock

from fbcrawler.config import settings
from fbcrawler.crawl import scroller as sc


class FakeCap:
    def __init__(self):
        self.last_response_at = 0.0

    def stop(self):
        pass


class SimScroller(sc.FeedScroller):
    """Feed that yields scripted (new, old, has_next) per step."""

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
        if hn is not None:
            self.has_next = hn
        return n_new, n_old

    async def _recover(self, attempt):
        self.recover_calls.append(attempt)
        if attempt == self.recover_fixes:
            self.script = [(3, 0, True), (2, 0, False)]
        return f"sim recovery {attempt}"


def run(coro):
    return asyncio.run(coro)


@mock.patch.object(sc, "human_scroll", new=mock.AsyncMock())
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


if __name__ == "__main__":
    unittest.main()
