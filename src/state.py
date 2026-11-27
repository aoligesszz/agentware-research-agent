"""State machines + durable run state (AG v3).

Item-level:  PENDING -> FETCHING -> FETCHED -> VERIFYING ->
             ARCHIVED / DROPPED / ESCALATED / FAILED
Run-level:   INIT -> RUNNING -> COMPLETED / DEGRADED_BUDGET /
             STOPPED_CLEANLY (-> resume -> RUNNING) / FAILED

State is persisted to disk (JSON, atomic write) after every transition.
In-flight states (FETCHING / VERIFYING) roll back to PENDING on stop or
crash, so a resumed run redoes exactly the unfinished work -- nothing is
lost, nothing is double-counted.
"""

from __future__ import annotations

import json
from pathlib import Path

from .envelope import atomic_write, utcnow_iso

ITEM_STATES = ("PENDING", "FETCHING", "FETCHED", "VERIFYING",
               "ARCHIVED", "DROPPED", "ESCALATED", "FAILED")
RUN_STATES = ("INIT", "RUNNING", "COMPLETED", "DEGRADED_BUDGET",
              "STOPPED_CLEANLY", "FAILED")
IN_FLIGHT = ("FETCHING", "VERIFYING")


class RunState:
    def __init__(self, run_dir: Path, run_id: str):
        self.run_dir = run_dir
        self.run_id = run_id
        self.path = run_dir / "state.json"
        self.data: dict = {
            "run_id": run_id,
            "run_state": "INIT",
            "started_at": utcnow_iso(),
            "updated_at": utcnow_iso(),
            "items": {},      # item_id -> {state, source_id, title, ...}
            "sources": {},    # source_id -> {state, error}
            "counts": {"raw": 0, "deduped": 0, "verified": 0, "dropped": 0,
                       "appendix": 0, "human_review": 0, "sources_failed": 0},
            "stop_requested": False,
            "llm_calls": 0,
        }

    # ------------------------------------------------------------ lifecycle
    def load(self) -> bool:
        if not self.path.exists():
            return False
        self.data = json.loads(self.path.read_text(encoding="utf-8"))
        return True

    def save(self):
        self.data["updated_at"] = utcnow_iso()
        atomic_write(self.path, json.dumps(self.data, indent=2, ensure_ascii=False))

    def set_run_state(self, state: str):
        assert state in RUN_STATES, state
        self.data["run_state"] = state
        self.save()

    def rollback_in_flight(self) -> list[str]:
        """Roll FETCHING/VERIFYING items back to PENDING. Returns the ids."""
        rolled = []
        for item_id, rec in self.data["items"].items():
            if rec.get("state") in IN_FLIGHT:
                rec["state"] = "PENDING"
                rolled.append(item_id)
        if rolled:
            self.save()
        return rolled

    # ------------------------------------------------------------ items
    def set_item(self, item_id: str, state: str, **extra):
        assert state in ITEM_STATES, state
        rec = self.data["items"].setdefault(item_id, {})
        rec.update({"state": state, **extra})
        self.save()

    def get_item_state(self, item_id: str) -> str:
        return self.data["items"].get(item_id, {}).get("state", "PENDING")

    def set_source(self, source_id: str, state: str, error: str = ""):
        self.data["sources"][source_id] = {"state": state, "error": error}
        self.save()

    def bump(self, key: str, n: int = 1):
        self.data["counts"][key] = self.data["counts"].get(key, 0) + n
        self.save()
