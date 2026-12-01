"""Run with:  python -m unittest tests.test_resolver -v"""
import unittest

from fbcrawler.resolver import ResolveError, classify, find_video_owner

ASSIGNMENT = [
    ("https://www.facebook.com/TinyTrouble3/reels/", "TinyTrouble3", None),
    ("https://www.facebook.com/digitalsophiaaa/reels/", "digitalsophiaaa", None),
    ("https://www.facebook.com/profile.php?id=61596767847159&sk=reels_tab", None, "61596767847159"),
    ("https://www.facebook.com/Alexander.Blake5p/reels/", "Alexander.Blake5p", None),
    ("https://www.facebook.com/profile.php?id=61596822062123&sk=reels_tab", None, "61596822062123"),
    ("https://www.facebook.com/alexnazarovfilm/reels/", "alexnazarovfilm", None),
    ("https://www.facebook.com/profile.php?id=100046911284829&sk=reels_tab", None, "100046911284829"),
    ("https://www.facebook.com/profile.php?id=61595419017309&sk=reels_tab", None, "61595419017309"),
]


class TestAssignmentUrls(unittest.TestCase):
    def test_all_eight_resolve_to_whole_profile(self):
        for url, username, uid in ASSIGNMENT:
            with self.subTest(url=url):
                c = classify(url)
                self.assertEqual(c.kind, "profile")
                self.assertEqual(c.profile.username, username)
                self.assertEqual(c.profile.user_id, uid)
                # the canonical URL must NOT point at the reels tab
                self.assertNotIn("reels", c.profile.url)
                self.assertNotIn("sk=", c.profile.url)


class TestOtherShapes(unittest.TestCase):
    def test_profile_variants(self):
        self.assertEqual(classify("facebook.com/TinyTrouble3").profile.username, "TinyTrouble3")
        self.assertEqual(classify("https://m.facebook.com/TinyTrouble3/about").profile.username, "TinyTrouble3")
        self.assertEqual(classify("https://www.facebook.com/people/Some-Name/100012345678901/").profile.user_id,
                         "100012345678901")
        self.assertEqual(classify("https://www.facebook.com/TinyTrouble3?ref=share&mibextid=x").profile.username,
                         "TinyTrouble3")

    def test_video_variants(self):
        self.assertEqual(classify("https://www.facebook.com/reel/2576651236136311/").video_id, "2576651236136311")
        self.assertEqual(classify("https://www.facebook.com/watch/?v=123456789").video_id, "123456789")
        self.assertEqual(classify("https://www.facebook.com/video.php?v=42").video_id, "42")
        c = classify("https://www.facebook.com/TinyTrouble3/videos/some-title/987654321/")
        self.assertEqual((c.kind, c.video_id, c.profile.username), ("video", "987654321", "TinyTrouble3"))
        self.assertEqual(classify("https://www.facebook.com/share/v/1AbCdEf/").kind, "video")
        self.assertEqual(classify("https://fb.watch/abc123/").kind, "video")

    def test_rejects(self):
        for bad in ["https://example.com/TinyTrouble3", "https://www.facebook.com/",
                    "https://www.facebook.com/profile.php?id=abc", "https://www.facebook.com/groups/123"]:
            with self.subTest(url=bad), self.assertRaises(ResolveError):
                classify(bad)


class TestVideoOwner(unittest.TestCase):
    def test_owner_by_video_id(self):
        data = [{"data": {"video": {"__typename": "Video", "id": "555",
                                    "owner": {"__typename": "User", "id": "61596937344919", "name": "Tiny Trouble",
                                              "url": "https://www.facebook.com/TinyTrouble3"}}}}]
        r = find_video_owner(data, "555")
        self.assertEqual((r.user_id, r.username, r.name), ("61596937344919", "TinyTrouble3", "Tiny Trouble"))

    def test_owner_via_story_actor(self):
        data = [{"__typename": "Story", "actors": [{"__typename": "User", "id": "777", "name": "X"}],
                 "attachments": [{"media": {"__typename": "Video", "id": "555"}}]}]
        self.assertEqual(find_video_owner(data, "555").user_id, "777")

    def test_owner_enriched_from_other_nodes(self):
        data = [{"video": {"__typename": "Video", "id": "555", "owner": {"__typename": "User", "id": "9001"}}},
                {"actor": {"__typename": "User", "id": "9001", "name": "Tiny Trouble",
                           "url": "https://www.facebook.com/TinyTrouble3"}}]
        r = find_video_owner(data, "555")
        self.assertEqual((r.user_id, r.username, r.name), ("9001", "TinyTrouble3", "Tiny Trouble"))


if __name__ == "__main__":
    unittest.main()
