"""JSONL audit trace: one event per line, flushed per line.

Every step the agent takes -- what it saw, decided, called, and returned --
is appended here. The trace is the audit trail the judges read, and the
source of the monitor page's live feed.

Tail repair (AG v3): on resume, if the last line is truncated (crash
mid-write), it is cut off and a RECOVERY_REPAIR event is recorded.
"""

from __future__ import annotations

import json
from pathlib import Path

from .envelope import redact_canary, utcnow_iso


class TraceWriter:
    def __init__(self, path: Path):
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._fh = open(path, "a", encoding="utf-8")
        self.seq = self._count_lines()

    def _count_lines(self) -> int:
        n = 0
        try:
            with open(self.path, "r", encoding="utf-8", errors="replace") as fh:
                for _ in fh:
                    n += 1
        except FileNotFoundError:
            pass
        return n

    def event(self, kind: str, **fields) -> dict:
        self.seq += 1
        record = {"seq": self.seq, "ts": utcnow_iso(), "event": kind, **fields}
        line = redact_canary(json.dumps(record, ensure_ascii=False))
        self._fh.write(line + "\n")
        self._fh.flush()
        return record

    def close(self):
        try:
            self._fh.flush()
            self._fh.close()
        except Exception:
            pass


def repair_trace_tail(path: Path) -> int:
    """If the last line is not valid JSON, truncate it and report how many
    lines were removed. Returns the number of repaired (removed) lines."""
    if not path.exists():
        return 0
    try:
        raw = path.read_bytes()
    except OSError:
        return 0
    lines = raw.split(b"\n")
    # Drop trailing empty fragment; check the last real line.
    while lines and lines[-1] == b"":
        lines.pop()
    removed = 0
    while lines:
        try:
            json.loads(lines[-1].decode("utf-8"))
            break
        except Exception:
            lines.pop()
            removed += 1
    if removed:
        path.write_bytes(b"\n".join(lines) + (b"\n" if lines else b""))
    return removed


def read_last_lines(path: Path, n: int = 10) -> list[dict]:
    if not path.exists():
        return []
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    out = []
    for line in lines[-n:]:
        try:
            out.append(json.loads(line))
        except Exception:
            continue
    return out
