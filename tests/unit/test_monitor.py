"""Monitor page: snapshot math + live SSE server + STOP endpoint."""

import http.client
import json
import socket
import unittest
import urllib.request
from pathlib import Path
from tempfile import TemporaryDirectory

from src.envelope import atomic_write
from src.monitor import Monitor, _snapshot


def _free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def _write_state(run_dir: Path):
    state = {
        "run_id": "r-test",
        "run_state": "RUNNING",
        "items": {
            "a": {"state": "ARCHIVED"},
            "b": {"state": "DROPPED"},
            "c": {"state": "ESCALATED"},
            "d": {"state": "FETCHING"},
        },
        "counts": {"verified": 1, "dropped": 1, "human_review": 0},
    }
    atomic_write(run_dir / "state.json", json.dumps(state))
    (run_dir / "traces").mkdir(exist_ok=True)
    (run_dir / "traces" / "r-test.jsonl").write_text(
        json.dumps({"seq": 1, "event": "RUN_STARTED"}) + "\n")


class TestSnapshot(unittest.TestCase):
    def test_counts_from_item_states(self):
        with TemporaryDirectory() as td:
            run_dir = Path(td)
            _write_state(run_dir)
            snap = _snapshot(run_dir)
            self.assertEqual(snap["processed"], 3)
            self.assertEqual(snap["pending"], 1)
            # Queue counts ESCALATED items live, not the (stale) counts
            # block -- counts.human_review above is deliberately 0.
            self.assertEqual(snap["queue"], 1)
            self.assertEqual(snap["run_state"], "RUNNING")
            self.assertEqual(len(snap["trace"]), 1)


class TestLiveServer(unittest.TestCase):
    def test_page_sse_and_stop(self):
        with TemporaryDirectory() as td:
            run_dir = Path(td)
            _write_state(run_dir)
            mon = Monitor(run_dir, port=_free_port())
            base = mon.start()
            try:
                with urllib.request.urlopen(base, timeout=5) as resp:
                    page = resp.read().decode()
                self.assertIn("STOP RUN", page)
                self.assertIn("Human-review queue", page)

                # SSE: the stream must deliver at least one data frame.
                conn = http.client.HTTPConnection(
                    "127.0.0.1", mon.port, timeout=5)
                conn.request("GET", "/events")
                resp = conn.getresponse()
                self.assertEqual(resp.getheader("Content-Type"),
                                 "text/event-stream")
                frame = resp.fp.readline().decode()
                self.assertTrue(frame.startswith("data: "), frame[:60])
                payload = json.loads(frame[5:])
                self.assertEqual(payload["queue"], 1)
                conn.close()

                req = urllib.request.Request(base + "stop", data=b"",
                                             method="POST")
                with urllib.request.urlopen(req, timeout=5) as resp:
                    self.assertEqual(resp.status, 200)
                self.assertTrue((run_dir / "STOP").exists())
            finally:
                mon.stop()


if __name__ == "__main__":
    unittest.main()
