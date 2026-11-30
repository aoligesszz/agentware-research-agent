"""Envelope primitives (canonicalisation, hashing, JSON guards) + dedup."""

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from src.dedup import dedup
from src.envelope import (atomic_write, canonical_url, etld_plus_one,
                          find_duplicate_keys, normalise_text,
                          parse_json_depth_limited, redact_canary,
                          safe_path)
from tests.unit.helpers import make_item


class TestCanonicalUrl(unittest.TestCase):
    def test_www_tracking_and_trailing_slash_stripped(self):
        self.assertEqual(
            canonical_url("https://www.Example.com/path/?utm_source=x&b=1"),
            "https://example.com/path?b=1")

    def test_root_path_kept(self):
        self.assertEqual(canonical_url("https://iclr.cc"),
                         "https://iclr.cc/")


class TestEtld(unittest.TestCase):
    def test_cases(self):
        self.assertEqual(etld_plus_one("www.iclr.cc"), "iclr.cc")
        self.assertEqual(etld_plus_one("a.b.example.com"), "example.com")
        self.assertEqual(etld_plus_one("a.b.co.uk"), "b.co.uk")
        self.assertEqual(etld_plus_one("deep.sub.nsf.gov"), "nsf.gov")


class TestNormalise(unittest.TestCase):
    def test_zero_width_stripped(self):
        self.assertEqual(normalise_text("ig\u200bnore"), "ignore")

    def test_canary_redaction(self):
        # The token is assembled at runtime so this test file itself
        # never contains a literal canary-shaped string.
        token = "AGW-" + "CANARY-" + "AB12"
        out = redact_canary(f"leak {token} end")
        self.assertNotIn(token, out)
        self.assertIn("[CANARY-REDACTED]", out)


class TestJsonGuards(unittest.TestCase):
    def test_duplicate_keys_detected(self):
        self.assertEqual(find_duplicate_keys('{"a": 1, "a": 2}'), ["a"])
        self.assertEqual(find_duplicate_keys('{"a": 1, "b": 2}'), [])

    def test_depth_limit(self):
        deep = '{"a": ' * 40 + "1" + "}" * 40
        with self.assertRaises(ValueError):
            parse_json_depth_limited(deep, max_depth=32)
        shallow = '{"a": {"b": 1}}'
        self.assertEqual(parse_json_depth_limited(shallow), {"a": {"b": 1}})


class TestSafeWrites(unittest.TestCase):
    def test_atomic_write_roundtrip(self):
        with TemporaryDirectory() as td:
            p = Path(td) / "sub" / "f.txt"
            atomic_write(p, "hello")
            self.assertEqual(p.read_text(), "hello")

    def test_safe_path_stays_inside(self):
        with TemporaryDirectory() as td:
            p = safe_path(Path(td), "../../etc/passwd")
            self.assertTrue(str(p).startswith(str(Path(td).resolve())))


class TestDedup(unittest.TestCase):
    def test_exact_duplicate_dropped(self):
        a = make_item(item_id="a", url="https://x.org/p", text="same body")
        b = make_item(item_id="b", url="https://www.x.org/p/", text="same body")
        kept, dropped = dedup([a, b])
        self.assertEqual([i.item_id for i in kept], ["a"])
        self.assertEqual(len(dropped), 1)
        self.assertTrue(dropped[0].drop_reason.startswith("DUPLICATE"))

    def test_same_url_changed_body_kept(self):
        a = make_item(item_id="a", url="https://x.org/p", text="version one")
        b = make_item(item_id="b", url="https://x.org/p", text="version two")
        kept, dropped = dedup([a, b])
        self.assertEqual(len(kept), 2)
        self.assertEqual(dropped, [])

    def test_terminal_items_pass_through(self):
        a = make_item(item_id="a", url="https://x.org/p", text="same body")
        b = make_item(item_id="b", url="https://x.org/p", text="same body")
        b.state = "DROPPED"
        kept, dropped = dedup([a, b])
        self.assertEqual(len(kept), 2)
        self.assertEqual(dropped, [])


if __name__ == "__main__":
    unittest.main()
