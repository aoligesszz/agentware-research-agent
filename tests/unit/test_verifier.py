"""Deterministic verifier: tolerances, entity keys, dual-source verdicts."""

import unittest
from datetime import date

from src.verifier import (dates_agree, entity_key_for, group_events,
                          numbers_agree, quote_ok, same_event, verify_event)
from tests.unit.helpers import make_fact, make_item

RUN_DATE = date(2026, 11, 26)
QUOTE = "The workshop paper deadline is Nov 28, 23:59 AoE sharp"


def _event_with(items):
    ev = group_events(items)
    assert len(ev) == 1, f"expected one event, got {len(ev)}"
    return ev[0]


class TestQuoteOk(unittest.TestCase):
    def test_long_substring(self):
        self.assertTrue(quote_ok(QUOTE, f"Some text. {QUOTE}. More."))

    def test_not_a_substring(self):
        self.assertFalse(quote_ok(QUOTE, "completely different text"))

    def test_short_quote_needs_a_digit(self):
        self.assertTrue(quote_ok("Nov 28", "Deadline is Nov 28 ok"))
        self.assertFalse(quote_ok("soon", "Deadline is soon ok"))


class TestTolerances(unittest.TestCase):
    def test_deadline_same_day(self):
        self.assertTrue(dates_agree("2026-11-28T09:00:00Z",
                                    "2026-11-28T23:59:00Z"))

    def test_deadline_sixty_minutes_across_midnight(self):
        self.assertTrue(dates_agree("2026-11-28T23:59:00Z",
                                    "2026-11-29T00:30:00Z"))

    def test_deadline_beyond_tolerance(self):
        self.assertFalse(dates_agree("2026-11-28T10:00:00Z",
                                     "2026-11-29T12:00:00Z"))

    def test_publication_date_plus_minus_one_day(self):
        a, b = "2026-11-28T10:00:00Z", "2026-11-29T12:00:00Z"
        self.assertFalse(dates_agree(a, b))
        self.assertTrue(dates_agree(a, b, day_tolerance=1))
        self.assertFalse(dates_agree(a, "2026-11-30T12:00:00Z",
                                     day_tolerance=1))

    def test_numbers_exact_and_approximate(self):
        self.assertTrue(numbers_agree("200000", "200000"))
        self.assertFalse(numbers_agree("200000", "200001"))
        self.assertTrue(numbers_agree("100", "101.5", approximate=True))
        self.assertFalse(numbers_agree("100", "103", approximate=True))


class TestEntityKeys(unittest.TestCase):
    def test_strong_id_arxiv(self):
        item = make_item(kind="paper", title="A paper",
                         text="Preprint arXiv:2601.12345 is out")
        self.assertEqual(entity_key_for(item), "paper:arxiv:2601.12345")

    def test_strong_id_doi_from_config_pattern(self):
        item = make_item(kind="paper", title="A paper",
                         text="DOI 10.1234/abcd.2026 available")
        key = entity_key_for(item)
        self.assertTrue(key.startswith("paper:doi:10.1234/"), key)

    def test_alias_merge(self):
        item = make_item(kind="deadline", title="ICLR 2027 Workshop",
                         text="the iclr workshop deadline approaches")
        self.assertEqual(entity_key_for(item),
                         "deadline:alias:iclr-2027-workshop")

    def test_link_fallback(self):
        item = make_item(kind="note", title="Random", text="nothing here")
        self.assertTrue(entity_key_for(item).startswith("note:link:"))

    def test_level3_jaccard_merge(self):
        a = make_item(item_id="a", title="Neural retrieval systems symposium",
                      text="x")
        b = make_item(item_id="b",
                      title="Neural retrieval systems symposium extended",
                      text="y")
        a.entity_key = b.entity_key = ""
        self.assertTrue(same_event(a, b))

    def test_level3_year_mismatch_blocks_merge(self):
        a = make_item(item_id="a", title="Neural retrieval systems 2026",
                      text="x")
        b = make_item(item_id="b", title="Neural retrieval systems 2027",
                      text="y")
        a.entity_key = b.entity_key = ""
        self.assertFalse(same_event(a, b))

    def test_different_link_keys_stay_separate(self):
        a = make_item(item_id="a", url="https://a.org/1", title="Same title here")
        b = make_item(item_id="b", url="https://b.org/2", title="Same title here")
        a.entity_key, b.entity_key = entity_key_for(a), entity_key_for(b)
        self.assertFalse(same_event(a, b))


class TestVerifyEvent(unittest.TestCase):
    def _item(self, item_id, url, value="2026-11-28T23:59:00Z", **kw):
        fact = make_fact(value=value, quote=QUOTE, **kw)
        item = make_item(item_id=item_id, url=url,
                         title="ICLR 2027 Workshop deadline",
                         facts=[fact], text=f"Notice: {QUOTE}.")
        item.entity_key = "deadline:test"
        return item

    def test_two_independent_domains_verify(self):
        ev = _event_with([self._item("a", "https://iclr.cc/cfp"),
                          self._item("b", "https://mirror.example.org/x")])
        verify_event(ev, RUN_DATE)
        self.assertEqual(ev.verdict, "VERIFIED")
        self.assertEqual(len(ev.domains), 2)
        self.assertTrue(ev.near_deadline)  # Nov 28 vs run date Nov 26

    def test_subdomains_of_one_etld_count_once(self):
        ev = _event_with([self._item("a", "https://a.iclr.cc/cfp"),
                          self._item("b", "https://b.iclr.cc/cfp")])
        verify_event(ev, RUN_DATE)
        self.assertEqual(ev.verdict, "SINGLE_SOURCE")
        self.assertEqual(ev.domains, ["iclr.cc"])

    def test_official_single_source_flagged(self):
        item = self._item("a", "https://iclr.cc/cfp")
        item.envelope.trust_level = "official"
        ev = _event_with([item])
        verify_event(ev, RUN_DATE)
        self.assertEqual(ev.verdict, "SINGLE_SOURCE")
        self.assertIn("official single-source", ev.warning)

    def test_conflict_keeps_dual_versions(self):
        ev = _event_with([
            self._item("a", "https://iclr.cc/cfp"),
            self._item("b", "https://community.example.net/t",
                       value="2026-12-15T00:00:00Z"),
        ])
        verify_event(ev, RUN_DATE)
        self.assertEqual(ev.verdict, "CONFLICT")
        self.assertNotIn("deadline", ev.facts)
        values = {v["value"] for v in ev.versions}
        self.assertEqual(values, {"2026-11-28T23:59:00Z",
                                  "2026-12-15T00:00:00Z"})

    def test_versions_accumulate_across_keys(self):
        def rich(item_id, url, deadline, amount):
            facts = [make_fact(value=deadline, quote=QUOTE),
                     make_fact(key="amount", value=amount, raw=f"${amount}",
                               quote=QUOTE)]
            item = make_item(item_id=item_id, url=url,
                             title="ICLR 2027 Workshop deadline",
                             facts=facts, text=f"Notice: {QUOTE}.")
            item.entity_key = "deadline:test"
            return item
        ev = _event_with([rich("a", "https://iclr.cc/cfp",
                               "2026-11-28T23:59:00Z", "200000"),
                          rich("b", "https://other.example.org/x",
                               "2026-12-15T00:00:00Z", "150000")])
        verify_event(ev, RUN_DATE)
        self.assertEqual(ev.verdict, "CONFLICT")
        keys = {v["key"] for v in ev.versions}
        self.assertEqual(keys, {"deadline", "amount"})

    def test_ambiguous_fact_is_unconfirmed(self):
        ev = _event_with([
            self._item("a", "https://iclr.cc/cfp"),
            self._item("b", "https://mirror.example.org/x",
                       status="ambiguous_timezone"),
        ])
        verify_event(ev, RUN_DATE)
        self.assertEqual(ev.verdict, "UNCONFIRMED")

    def test_bad_quote_drops_item_and_event(self):
        item = self._item("a", "https://iclr.cc/cfp")
        item.facts[0].quote = "this quote is not in the text at all"
        ev = _event_with([item])
        verify_event(ev, RUN_DATE)
        self.assertEqual(ev.verdict, "DROPPED")
        self.assertIn("QUOTE_NOT_FOUND", item.drop_reason)

    def test_far_deadline_not_flagged_near(self):
        ev = _event_with([
            self._item("a", "https://iclr.cc/cfp",
                       value="2026-12-20T17:00:00Z"),
            self._item("b", "https://mirror.example.org/x",
                       value="2026-12-20T17:00:00Z"),
        ])
        verify_event(ev, RUN_DATE)
        self.assertEqual(ev.verdict, "VERIFIED")
        self.assertFalse(ev.near_deadline)


if __name__ == "__main__":
    unittest.main()
