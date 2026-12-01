"""Run with:  python -m unittest tests.test_profile_extract -v
Uses raw captures in tests/fixtures/raw (created by `probe`); skipped if they are missing."""
import json
import unittest
from pathlib import Path

from fbcrawler.extract.profile import parse_about_collections, parse_field_sections, parse_header
from fbcrawler.extract.text import parse_count

RAW = Path(__file__).parent / "fixtures" / "raw"


def load_dir(name):
    d = RAW / name
    if not d.exists():
        raise unittest.SkipTest(f"no fixtures in {d}")
    return [json.loads(p.read_text(encoding="utf-8")) for p in sorted(d.glob("*inline*.json"))]


class TestCounts(unittest.TestCase):
    def test_parse_count(self):
        for raw, want in [("86K followers", 86000), ("8M followers", 8_000_000), ("1.2K", 1200),
                          ("3,456 friends", 3456), ("0 following", 0), ("2.5 lakh", 250000), ("", None)]:
            self.assertEqual(parse_count(raw), want, raw)


class TestHeader(unittest.TestCase):
    def test_tinytrouble(self):
        p = parse_header(load_dir("TinyTrouble3"))
        self.assertEqual(p.name, "Tiny Trouble")
        self.assertEqual(p.user_id, "61596937344919")
        self.assertEqual(p.followers.value, 86000)
        self.assertTrue(p.bio)
        self.assertTrue(p.profile_picture and p.profile_picture.url)
        self.assertTrue(p.cover_photo and p.cover_photo.url)

    def test_about_collections_and_bio(self):
        objs = load_dir("TinyTrouble3_about")
        cols = parse_about_collections(objs)
        self.assertIn("Contact info", [c["name"] for c in cols])
        secs = parse_field_sections(objs, cols[0]["name"])
        self.assertTrue(any(f.field_type == "bio" for s in secs for f in s.fields))


if __name__ == "__main__":
    unittest.main()
