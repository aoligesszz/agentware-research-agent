"""Real-feed parsing (H34-H52): RSS 2.0, RSS 1.0/RDF and Atom.

The three dialects the live sources actually speak. Pins: RFC 822
pubDate -> "date" fact, namespace-agnostic item/entry extraction,
Atom <link href> selection, dc:date with whitespace damage, DOI and
arXiv strong ids landing in the item text (so entity_key level 1
fires), HTML stripped out of descriptions, and a broken feed date
never dropping its entry.
"""

import unittest

from src.envelope import Envelope
from src.parser import parse_datetime, parse_source
from src.verifier import entity_key_for


def _envelope(text, ctype, url="https://feeds.example.org/feed"):
    return Envelope(source_url=url, fetched_at="2026-11-28T09:00:00Z",
                    trust_level="whitelisted", raw_hash="x",
                    content_type=ctype, text=text)


def _parse(text, ctype="application/rss+xml"):
    items, warnings, fatal = parse_source(
        "s", "https://feeds.example.org/feed", _envelope(text, ctype))
    assert fatal is None, fatal
    return items


RSS2 = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel>
<title>Funding feed</title>
<item>
<title>Robotics Program 2027</title>
<link>https://www.nsf.gov/funding/opportunities/robotics/nsf27-501</link>
<description><![CDATA[ Awards of $500,000 for robotics.
Application deadline Dec 20, 2026 17:00 EST. ]]></description>
<pubDate>Sat, 21 Nov 2026 12:00:00 GMT</pubDate>
</item>
<item>
<title>Second Item</title>
<link>https://www.nsf.gov/funding/opportunities/other/nsf27-502</link>
<description>No facts here.</description>
<pubDate>Mon, 23 Nov 2026 09:30:00 -0500</pubDate>
</item>
</channel></rss>"""

RDF = """<?xml version="1.0" encoding="UTF-8"?>
<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#"
 xmlns:dc="http://purl.org/dc/elements/1.1/"
 xmlns:prism="http://prismstandard.org/namespaces/basic/2.0/"
 xmlns="http://purl.org/rss/1.0/">
<channel rdf:about="https://www.nature.com/nature.rss"><title>Nature</title></channel>
<item rdf:about="https://www.nature.com/articles/d41586-026-00001-1">
<title><![CDATA[A Paper About Feeds]]></title>
<link>https://www.nature.com/articles/d41586-026-00001-1</link>
<dc:date>2026-11-27</dc:date>
<dc:identifier>doi:10.1038/d41586-026-00001-1</dc:identifier>
<prism:doi>10.1038/d41586-026-00001-1</prism:doi>
</item>
<item rdf:about="https://www.science.org/doi/10.1126/science.abc1234">
<title><![CDATA[Whitespace Damaged Date]]></title>
<link>https://www.science.org/content/article/damaged</link>
<description>Plain description.</description>
<dc:date>2026-11-25
T11:00:00
Z</dc:date>
<dc:identifier>doi:10.1126/science.abc1234</dc:identifier>
</item>
</rdf:RDF>"""

ATOM = """<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom"
 xmlns:arxiv="http://arxiv.org/schemas/atom">
<entry>
<id>http://arxiv.org/abs/2611.12345v1</id>
<title>Feed Parsing Considered Useful</title>
<summary>We parse feeds. Robustly.</summary>
<published>2026-11-25T18:59:00Z</published>
<updated>2026-11-26T01:00:00Z</updated>
<link href="https://arxiv.org/pdf/2611.12345v1" rel="related" type="application/pdf"/>
<link href="https://arxiv.org/abs/2611.12345v1" rel="alternate" type="text/html"/>
</entry>
<entry>
<id>http://arxiv.org/abs/2611.12346v2</id>
<title>Broken Date Entry</title>
<summary>The date below is not a date.</summary>
<published>not-a-date</published>
<link href="https://arxiv.org/abs/2611.12346v2" rel="alternate" type="text/html"/>
</entry>
</feed>"""


class TestRss2(unittest.TestCase):
    def test_items_links_and_pubdate_facts(self):
        items = _parse(RSS2)
        self.assertEqual(len(items), 2)
        first = items[0]
        self.assertEqual(
            first.source_url,
            "https://www.nsf.gov/funding/opportunities/robotics/nsf27-501")
        dates = [f for f in first.facts if f.key == "date"]
        self.assertEqual(len(dates), 1)
        self.assertEqual(dates[0].value, "2026-11-21T12:00:00Z")
        self.assertEqual(dates[0].status, "ok")
        # RFC 822 numeric zone on the second item.
        dates2 = [f for f in items[1].facts if f.key == "date"]
        self.assertEqual(dates2[0].value, "2026-11-23T14:30:00Z")

    def test_html_stripped_and_facts_kept(self):
        first = _parse(RSS2)[0]
        self.assertNotIn("<", first.envelope.text)
        keys = {f.key for f in first.facts}
        self.assertIn("deadline", keys)
        self.assertIn("amount", keys)
        self.assertEqual(first.kind, "grant")


class TestRdf(unittest.TestCase):
    def test_namespaced_items_parse(self):
        items = _parse(RDF)
        self.assertEqual(len(items), 2)
        self.assertEqual(items[0].title, "A Paper About Feeds")
        dates = [f for f in items[0].facts if f.key == "date"]
        self.assertEqual(dates[0].value, "2026-11-27T00:00:00Z")

    def test_doi_becomes_strong_entity_key(self):
        items = _parse(RDF)
        self.assertEqual(entity_key_for(items[0]),
                         "paper:doi:10.1038/d41586-026-00001-1")

    def test_whitespace_damaged_dc_date(self):
        items = _parse(RDF)
        dates = [f for f in items[1].facts if f.key == "date"]
        self.assertEqual(len(dates), 1)
        self.assertEqual(dates[0].value, "2026-11-25T11:00:00Z")


class TestAtom(unittest.TestCase):
    def test_arxiv_entry(self):
        items = _parse(ATOM, "application/atom+xml")
        self.assertEqual(len(items), 2)
        first = items[0]
        # rel=alternate wins over rel=related (the PDF link).
        self.assertEqual(first.source_url,
                         "https://arxiv.org/abs/2611.12345v1")
        dates = [f for f in first.facts if f.key == "date"]
        self.assertEqual(dates[0].value, "2026-11-25T18:59:00Z")
        self.assertEqual(entity_key_for(first), "paper:arxiv:2611.12345")

    def test_broken_date_keeps_the_entry(self):
        items = _parse(ATOM, "application/atom+xml")
        broken = items[1]
        self.assertEqual(broken.title, "Broken Date Entry")
        self.assertFalse([f for f in broken.facts if f.key == "date"])
        # The arXiv id still lands, so the item is still identifiable.
        self.assertEqual(entity_key_for(broken), "paper:arxiv:2611.12346")


class TestFeedDates(unittest.TestCase):
    def test_rfc822_named_zone(self):
        iso, status = parse_datetime("Sat, 21 Nov 2026 12:00:00 GMT")
        self.assertEqual((iso, status), ("2026-11-21T12:00:00Z", "ok"))

    def test_rfc822_numeric_zone(self):
        iso, status = parse_datetime("21 Nov 2026 12:00:00 -0500")
        self.assertEqual((iso, status), ("2026-11-21T17:00:00Z", "ok"))

    def test_month_first_without_timezone_is_ambiguous_not_invalid(self):
        # Real NSF deadlines are written exactly like this; before the
        # feed work they fell through to invalid_date and were lost.
        iso, status = parse_datetime("December 2, 2026")
        self.assertEqual((iso, status),
                         ("2026-12-02T00:00:00Z", "ambiguous_timezone"))


if __name__ == "__main__":
    unittest.main()
