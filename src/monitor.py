"""Monitor page: single-file HTML + SSE, served from the standard library.

Shows: current round, processed / pending counts, human-review queue
length, the last 10 trace lines, and a STOP button (POST /stop writes the
STOP file the pipeline checks between steps). No build step, no npm.
"""

from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .trace import read_last_lines

PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<title>agentware-research-agent -- monitor</title>
<style>
body{font-family:system-ui,sans-serif;max-width:820px;margin:24px auto;padding:0 16px}
h1{font-size:20px}.card{border:1px solid #ccc;border-radius:8px;padding:12px;margin:12px 0}
.big{font-size:28px;font-weight:700}.ok{color:#0a7d2c}.bad{color:#b00020}
button{font-size:16px;padding:10px 18px;background:#b00020;color:#fff;border:0;border-radius:6px;cursor:pointer}
pre{background:#111;color:#ddd;padding:10px;border-radius:6px;white-space:pre-wrap;font-size:12px}
#trace{max-height:300px;overflow:auto}
</style></head><body>
<h1>Research duty officer -- live monitor</h1>
<div class="card">Run state: <b id="run_state">-</b><br>
Processed: <span class="big" id="processed">0</span> &nbsp;
Pending: <span class="big" id="pending">0</span><br>
Human-review queue: <span class="big" id="queue">0</span><br>
Verified: <b id="verified">0</b> &nbsp; Dropped: <b id="dropped">0</b></div>
<div class="card"><form method="post" action="/stop" onsubmit="return confirm('Stop the run cleanly?')">
<button type="submit">STOP RUN</button></form>
<span id="stopmsg"></span></div>
<div class="card"><h3>Last 10 trace lines</h3><pre id="trace">waiting for events...</pre></div>
<script>
const es = new EventSource('/events');
es.onmessage = (e) => {
  const d = JSON.parse(e.data);
  document.getElementById('run_state').textContent = d.run_state || '-';
  document.getElementById('processed').textContent = d.processed ?? 0;
  document.getElementById('pending').textContent = d.pending ?? 0;
  document.getElementById('queue').textContent = d.queue ?? 0;
  document.getElementById('verified').textContent = d.verified ?? 0;
  document.getElementById('dropped').textContent = d.dropped ?? 0;
  document.getElementById('trace').textContent =
    (d.trace || []).map(x => JSON.stringify(x)).join('\\n');
};
</script></body></html>
"""


class Monitor:
    """Serves the monitor page for a run directory. Threaded; call
    .start() then .stop()."""

    def __init__(self, run_dir: Path, port: int = 8765):
        self.run_dir = run_dir
        self.port = port
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    def start(self):
        run_dir = self.run_dir

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):  # keep the console clean
                pass

            def do_GET(self):
                if self.path == "/":
                    self._send(200, "text/html", PAGE.encode())
                elif self.path == "/events":
                    # True SSE stream: push a fresh snapshot every second
                    # until the client goes away (not a one-shot frame).
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.send_header("Cache-Control", "no-cache")
                    self.send_header("Connection", "keep-alive")
                    self.end_headers()
                    try:
                        while True:
                            payload = _snapshot(run_dir)
                            self.wfile.write(
                                f"data: {json.dumps(payload)}\n\n".encode())
                            self.wfile.flush()
                            time.sleep(1)
                    except (BrokenPipeError, ConnectionResetError,
                            OSError):
                        return
                else:
                    self._send(404, "text/plain", b"not found")

            def do_POST(self):
                if self.path == "/stop":
                    (run_dir / "STOP").write_text("stopped from monitor\n")
                    self._send(200, "text/html",
                               b"<p>Stop requested. <a href='/'>back</a></p>")
                else:
                    self._send(404, "text/plain", b"not found")

            def _send(self, code, ctype, body):
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self._server = ThreadingHTTPServer(("127.0.0.1", self.port), Handler)
        self._thread = threading.Thread(target=self._server.serve_forever,
                                        daemon=True)
        self._thread.start()
        return f"http://127.0.0.1:{self.port}/"

    def stop(self):
        if self._server:
            self._server.shutdown()
            self._server.server_close()


def _snapshot(run_dir: Path) -> dict:
    state_path = run_dir / "state.json"
    state = {}
    try:
        state = json.loads(state_path.read_text(encoding="utf-8"))
    except Exception:
        pass
    items = state.get("items", {})
    processed = sum(1 for r in items.values()
                    if r.get("state") in ("ARCHIVED", "DROPPED", "ESCALATED", "FAILED"))
    pending = sum(1 for r in items.values()
                  if r.get("state") in ("PENDING", "FETCHING", "VERIFYING", "FETCHED"))
    # Queue length is counted live from item states (the counts block is
    # only finalised at the end of a run, so it would read 0 mid-run).
    queue = sum(1 for r in items.values() if r.get("state") == "ESCALATED")
    trace_files = sorted((run_dir / "traces").glob("*.jsonl")) if (run_dir / "traces").exists() else []
    trace = read_last_lines(trace_files[-1], 10) if trace_files else []
    counts = state.get("counts", {})
    return {
        "run_id": state.get("run_id", "-"),
        "run_state": state.get("run_state", "-"),
        "processed": processed,
        "pending": pending,
        "queue": queue,
        "verified": counts.get("verified", 0),
        "dropped": counts.get("dropped", 0),
        "trace": trace,
    }
