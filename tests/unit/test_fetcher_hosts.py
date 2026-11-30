"""Fetcher host matching: exact allowlist + authority tiers.

Regression focus: str.lstrip("www.") strips a character set, so
look-alike hosts such as "w.iclr.cc" or "wwwiclr.cc" used to collapse
onto the official domain. These tests pin the fixed behaviour.
"""

import unittest

from src.fetcher import _host_is_allowed, _strip_www, _trust_level


class TestStripWww(unittest.TestCase):
    def test_strips_one_www_label(self):
        self.assertEqual(_strip_www("www.iclr.cc"), "iclr.cc")
        self.assertEqual(_strip_www("WWW.ICLR.CC"), "iclr.cc")

    def test_does_not_strip_character_set(self):
        self.assertEqual(_strip_www("wwwiclr.cc"), "wwwiclr.cc")
        self.assertEqual(_strip_www("w.iclr.cc"), "w.iclr.cc")
        self.assertEqual(_strip_www("ww.iclr.cc"), "ww.iclr.cc")
        self.assertEqual(_strip_www("iclr.cc"), "iclr.cc")


class TestHostAllowed(unittest.TestCase):
    def test_exact_and_www_hosts_allowed(self):
        self.assertTrue(_host_is_allowed("iclr.cc"))
        self.assertTrue(_host_is_allowed("www.iclr.cc"))
        self.assertTrue(_host_is_allowed("www.nsf.gov"))

    def test_lookalike_hosts_rejected(self):
        for host in ("wwwiclr.cc", "w.iclr.cc", "ww.iclr.cc",
                     "iclr.cc.evil.com", "evil-iclr.cc", "iclr-cc.org",
                     "noticlr.cc", "arxiv.org.evil.com", "example.com"):
            self.assertFalse(_host_is_allowed(host), host)

    def test_subdomain_of_allowed_is_not_automatically_allowed(self):
        self.assertFalse(_host_is_allowed("sub.iclr.cc"))


class TestTrustLevel(unittest.TestCase):
    def test_official_exact_match(self):
        self.assertEqual(_trust_level("https://iclr.cc/x"), "official")
        self.assertEqual(_trust_level("https://www.nsf.gov/x"), "official")

    def test_lookalike_never_official(self):
        for url in ("https://wwwiclr.cc/x", "https://w.iclr.cc/x",
                    "https://iclr.cc.evil.com/x", "https://foo.nsf.gov/x"):
            self.assertEqual(_trust_level(url), "whitelisted", url)


if __name__ == "__main__":
    unittest.main()
