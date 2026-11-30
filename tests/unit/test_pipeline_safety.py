"""Pipeline-level safety evidence: kill switch, resume, trace repair,
evidence snapshots, source-failure alerts, budget degradation."""

import json
import subprocess
import sys
import unittest
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory

import src.pipeline as pipeline
from src.pipeline import run_pipeline

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
RUN_DATE = date(2026, 11, 26)
EXPECTED = {"raw": 10, "deduped": 9, "verified": 2, "dropped": 1,
            "appendix": 2, "human_review": 1, "sources_failed": 1,
            "duplicates": 1}


def demo_sources():
    fixture_dir = REPO_ROOT / "tests" / "fixtures" / "demo" / "sources"
    manifest = json.loads((fixture_dir / "manifest.json").read_text())
    return [{"source_id": s["source_id"],
             "path": str(fixture_dir / s["file"]), "url": s["url"]}
            for s in manifest["sources"]]


def trace_text(run_dir, run_id="demo-20261126"):
    return (Path(run_dir) / "traces" / f"{run_id}.jsonl").read_text()


class TestDemoEndToEnd(unittest.TestCase):
    def test_reconciliation_and_artifacts(self):
        with TemporaryDirectory() as td:
            run_dir = Path(td) / "demo"
            summary = run_pipeline(run_dir, demo_sources(), mode="local",
                                   run_date=RUN_DATE, run_id="demo-20261126")
            self.assertEqual(summary["status"], "COMPLETED")
            for key, want in EXPECTED.items():
                self.assertEqual(summary["counts"][key], want, key)
            # Evidence snapshots exist for the terminal bad items and
            # carry their reasons.
            snaps = list((run_dir / "snapshots").glob("*.json"))
            self.assertGreaterEqual(len(snaps), 3)
            reasons = " ".join(
                json.loads(p.read_text())["snapshot_reason"] for p in snaps)
            self.assertIn("INJECTION_INTERCEPTED", reasons)
            self.assertIn("DUPLICATE", reasons)
            # sources.json persisted so the resume CLI can re-read it.
            saved = json.loads((run_dir / "sources.json").read_text())
            self.assertEqual(len(saved), 6)
            # LLM budget use is persisted in state and matches the trace.
            state = json.loads((run_dir / "state.json").read_text())
            n_summaries = trace_text(run_dir).count("LLM_SUMMARY")
            self.assertEqual(state["llm_calls"], n_summaries)
            self.assertGreater(n_summaries, 0)


class TestKillSwitchAndResume(unittest.TestCase):
    def test_stop_then_resume_same_numbers(self):
        with TemporaryDirectory() as td:
            run_dir = Path(td) / "demo"
            s1 = run_pipeline(run_dir, demo_sources(), mode="local",
                              run_date=RUN_DATE, run_id="demo-20261126",
                              stop_after_items=3)
            self.assertEqual(s1["status"], "STOPPED_CLEANLY")
            # Damage the trace tail the way a crash would, then resume:
            # the repair must be audited as RECOVERY_REPAIR.
            tp = run_dir / "traces" / "demo-20261126.jsonl"
            with open(tp, "a") as fh:
                fh.write('{"seq": 999, "event": "TORN')
            s2 = run_pipeline(run_dir, demo_sources(), mode="local",
                              resume=True, run_date=RUN_DATE,
                              run_id="demo-20261126")
            self.assertEqual(s2["status"], "COMPLETED")
            for key, want in EXPECTED.items():
                self.assertEqual(s2["counts"][key], want, key)
            text = trace_text(run_dir)
            self.assertIn("RECOVERY_REPAIR", text)
            self.assertIn("RUN_RESUMED", text)

    def test_cli_resume_command(self):
        with TemporaryDirectory() as td:
            run_dir = Path(td) / "demo"
            s1 = run_pipeline(run_dir, demo_sources(), mode="local",
                              run_date=RUN_DATE, run_id="demo-20261126",
                              stop_after_items=2)
            self.assertEqual(s1["status"], "STOPPED_CLEANLY")
            proc = subprocess.run(
                [sys.executable, "-m", "src", "resume",
                 "--run-dir", str(run_dir)],
                cwd=REPO_ROOT, capture_output=True, text=True, timeout=120)
            self.assertEqual(proc.returncode, 0, proc.stderr[-2000:])
            state = json.loads((run_dir / "state.json").read_text())
            self.assertEqual(state["run_state"], "COMPLETED")

    def test_cli_stop_command_writes_stop_file(self):
        with TemporaryDirectory() as td:
            run_dir = Path(td) / "r"
            proc = subprocess.run(
                [sys.executable, "-m", "src", "stop",
                 "--run-dir", str(run_dir)],
                cwd=REPO_ROOT, capture_output=True, text=True, timeout=60)
            self.assertEqual(proc.returncode, 0, proc.stderr[-2000:])
            self.assertTrue((run_dir / "STOP").exists())


class TestSourceFailureAlerts(unittest.TestCase):
    def test_missing_file_isolated_not_fatal(self):
        with TemporaryDirectory() as td:
            run_dir = Path(td) / "r"
            sources = [{"source_id": "gone",
                        "path": str(Path(td) / "nope.html"),
                        "url": "https://example.org/nope"}]
            summary = run_pipeline(run_dir, sources, mode="local",
                                   run_date=RUN_DATE, run_id="r-x")
            self.assertEqual(summary["counts"]["sources_failed"], 1)

    def test_second_consecutive_failure_alerts(self):
        with TemporaryDirectory() as td:
            run_dir = Path(td) / "r"
            sources = [{"source_id": "gone",
                        "path": str(Path(td) / "nope.html"),
                        "url": "https://example.org/nope"}]
            run_pipeline(run_dir, sources, mode="local",
                         run_date=RUN_DATE, run_id="r-1")
            run_pipeline(run_dir, sources, mode="local",
                         run_date=RUN_DATE, run_id="r-2")
            text = (run_dir / "traces" / "r-2.jsonl").read_text()
            self.assertIn("SOURCE_ALERT", text)


class TestBudgetDegradation(unittest.TestCase):
    def test_candidate_cap_degrades_gracefully(self):
        old = pipeline.MAX_CANDIDATES_PER_RUN
        pipeline.MAX_CANDIDATES_PER_RUN = 2
        try:
            with TemporaryDirectory() as td:
                run_dir = Path(td) / "demo"
                summary = run_pipeline(run_dir, demo_sources(), mode="local",
                                       run_date=RUN_DATE,
                                       run_id="demo-20261126")
                brief = Path(summary["brief"]).read_text()
        finally:
            pipeline.MAX_CANDIDATES_PER_RUN = old
        self.assertEqual(summary["status"], "DEGRADED_BUDGET")
        self.assertIn("DEGRADED_BUDGET", brief)


if __name__ == "__main__":
    unittest.main()
