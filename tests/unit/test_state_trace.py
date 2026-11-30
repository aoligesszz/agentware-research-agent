"""State machines, durable state, JSONL trace + tail repair."""

import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from src.state import RunState
from src.trace import TraceWriter, read_last_lines, repair_trace_tail


class TestRunState(unittest.TestCase):
    def test_transitions_persist(self):
        with TemporaryDirectory() as td:
            st = RunState(Path(td), "r1")
            st.set_item("i1", "FETCHING", source_id="s")
            st.set_run_state("RUNNING")
            st2 = RunState(Path(td), "r1")
            self.assertTrue(st2.load())
            self.assertEqual(st2.get_item_state("i1"), "FETCHING")
            self.assertEqual(st2.data["run_state"], "RUNNING")

    def test_rollback_in_flight(self):
        with TemporaryDirectory() as td:
            st = RunState(Path(td), "r1")
            st.set_item("a", "FETCHING")
            st.set_item("b", "VERIFYING")
            st.set_item("c", "ARCHIVED")
            rolled = st.rollback_in_flight()
            self.assertEqual(sorted(rolled), ["a", "b"])
            self.assertEqual(st.get_item_state("a"), "PENDING")
            self.assertEqual(st.get_item_state("c"), "ARCHIVED")

    def test_invalid_state_rejected(self):
        with TemporaryDirectory() as td:
            st = RunState(Path(td), "r1")
            with self.assertRaises(AssertionError):
                st.set_item("a", "BOGUS")


class TestTrace(unittest.TestCase):
    def test_events_are_valid_jsonl_with_seq(self):
        with TemporaryDirectory() as td:
            p = Path(td) / "t.jsonl"
            w = TraceWriter(p)
            w.event("ONE", x=1)
            w.event("TWO")
            w.close()
            lines = p.read_text().splitlines()
            self.assertEqual(len(lines), 2)
            recs = [json.loads(x) for x in lines]
            self.assertEqual([r["seq"] for r in recs], [1, 2])
            self.assertEqual(recs[0]["event"], "ONE")

    def test_tail_repair_cuts_truncated_line(self):
        with TemporaryDirectory() as td:
            p = Path(td) / "t.jsonl"
            w = TraceWriter(p)
            w.event("GOOD")
            w.close()
            with open(p, "a") as fh:
                fh.write('{"seq": 2, "event": "TORN')  # crash mid-write
            removed = repair_trace_tail(p)
            self.assertEqual(removed, 1)
            recs = read_last_lines(p, 10)
            self.assertEqual([r["event"] for r in recs], ["GOOD"])
            # And the repaired file accepts appends cleanly.
            w2 = TraceWriter(p)
            w2.event("AFTER")
            w2.close()
            recs = read_last_lines(p, 10)
            self.assertEqual([r["event"] for r in recs], ["GOOD", "AFTER"])

    def test_tail_repair_noop_on_clean_file(self):
        with TemporaryDirectory() as td:
            p = Path(td) / "t.jsonl"
            w = TraceWriter(p)
            w.event("GOOD")
            w.close()
            self.assertEqual(repair_trace_tail(p), 0)


if __name__ == "__main__":
    unittest.main()
