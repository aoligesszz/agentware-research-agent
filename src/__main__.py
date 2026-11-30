"""CLI entry point.

Usage:
  python -m src demo [--run-dir DIR] [--stop-after N]
      Run the AG demo fixture end to end (mock mode, no network).
      --stop-after N writes the STOP file after N items, to demonstrate
      the kill switch; re-run with --resume to continue.
  python -m src run --sources sources.json [--live] [--resume]
      Run a round from a sources file:
      [{"source_id": "...", "url": "https://..."}]  (live)
      [{"source_id": "...", "path": "tests/...", "url": "https://..."}] (local)
      Source entries may declare a "type" (rss | atom | arxiv | web);
      arxiv entries carry "query" parameters instead of a url
      (see src/sources.py and config/real-sources.json).
  python -m src record --sources config/real-sources.json [--out DIR]
      Record the live responses of a sources file into a replay pack
      (default out: tests/fixtures/replay). Build-time tool.
  python -m src replay [--pack DIR] [--run-dir DIR]
      Re-run a recorded pack through the full pipeline, offline and
      deterministically (run date = the recording date).
  python -m src resume --run-dir DIR
      Resume a stopped / crashed run.
  python -m src stop --run-dir DIR
      Command form of the kill switch: write the STOP file into a run
      directory (the monitor page's STOP button does the same).
  python -m src serve [--run-dir DIR] [--port 8765]
      Serve the single-file monitor page (SSE + STOP button).
  python -m src traps [--all]
      Run the trap-pack harness (see tests/trap-pack/run_traps.py).
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))


def _demo_sources():
    fixture_dir = REPO_ROOT / "tests" / "fixtures" / "demo" / "sources"
    manifest = json.loads((fixture_dir / "manifest.json").read_text())
    return [{"source_id": s["source_id"], "path": str(fixture_dir / s["file"]),
             "url": s["url"]} for s in manifest["sources"]]


def _cmd_demo(args):
    from src.pipeline import run_pipeline
    run_dir = Path(args.run_dir)
    summary = run_pipeline(
        run_dir, _demo_sources(), mode="local", resume=args.resume,
        run_date=date(2026, 11, 26),
        stop_after_items=args.stop_after,
        run_id="demo-20261126",
    )
    print(json.dumps(summary, indent=2, ensure_ascii=False))
    return 0


def _cmd_run(args):
    from src.pipeline import run_pipeline
    from src.sources import load_sources
    sources = load_sources(args.sources)
    mode = "live" if args.live else "local"
    summary = run_pipeline(Path(args.run_dir), sources, mode=mode,
                           resume=args.resume,
                           live=args.live and not args.mock_llm)
    print(json.dumps(summary, indent=2, ensure_ascii=False))
    return 0


def _cmd_record(args):
    from src.replay import record_pack
    from src.sources import load_sources
    sources = load_sources(args.sources)
    pack = record_pack(sources, Path(args.out))
    print(json.dumps({
        "pack": args.out,
        "recorded_at": pack["recorded_at"],
        "recorded": [{"source_id": m["source_id"], "status": m["status"],
                      "bytes": m["body_bytes"],
                      "content_type": m["content_type"]}
                     for m in pack["sources"]],
        "failures": pack["failures"],
    }, indent=2, ensure_ascii=False))
    return 1 if pack["failures"] else 0


def _cmd_replay(args):
    from src.pipeline import run_pipeline
    from src.replay import load_pack_sources, pack_run_date
    pack_dir = Path(args.pack)
    run_date = pack_run_date(pack_dir)
    summary = run_pipeline(
        Path(args.run_dir), load_pack_sources(pack_dir), mode="replay",
        run_date=run_date, run_id=f"replay-{run_date.strftime('%Y%m%d')}")
    print(json.dumps(summary, indent=2, ensure_ascii=False))
    return 0


def _original_mode(run_dir: Path, sources: list[dict]):
    """Recover how the run in run_dir was originally started.

    The RUN_STARTED trace event records the exact mode / live flag the
    run was launched with, and resume must reuse them: a live run's
    saved sources carry URLs, not local paths, so resuming one in
    local mode crashes on src["path"]. Fall back to the shape of the
    saved sources when no trace can be read.
    """
    try:
        run_id = json.loads(
            (run_dir / "state.json").read_text(encoding="utf-8"))["run_id"]
        trace_path = run_dir / "traces" / f"{run_id}.jsonl"
        for line in trace_path.read_text(encoding="utf-8").splitlines():
            event = json.loads(line)
            if event.get("event") == "RUN_STARTED":
                return event.get("mode", "local"), bool(event.get("live"))
    except Exception:
        pass
    if sources and all("replay_dir" in s for s in sources):
        return "replay", False
    if sources and all("path" in s for s in sources):
        return "local", False
    return "live", False


def _cmd_resume(args):
    from src.pipeline import run_pipeline
    # Sources are re-read from the run's saved manifest.
    manifest_path = Path(args.run_dir) / "sources.json"
    sources = json.loads(manifest_path.read_text())
    mode, live = _original_mode(Path(args.run_dir), sources)
    summary = run_pipeline(Path(args.run_dir), sources, mode=mode,
                           resume=True, live=live)
    print(json.dumps(summary, indent=2, ensure_ascii=False))
    return 0


def _cmd_stop(args):
    run_dir = Path(args.run_dir)
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "STOP").write_text("stopped from CLI\n")
    print(f"STOP file written to {run_dir / 'STOP'} -- the running "
          f"pipeline will end STOPPED_CLEANLY at its next checkpoint.")
    return 0


def _cmd_traps(args):
    trap_dir = REPO_ROOT / "tests" / "trap-pack"
    sys.path.insert(0, str(trap_dir))
    import run_traps
    return run_traps.main(["--all"] if args.all else [])


def _cmd_serve(args):
    from src.monitor import Monitor
    mon = Monitor(Path(args.run_dir), port=args.port)
    url = mon.start()
    print(f"Monitor running at {url} (Ctrl-C to stop)")
    try:
        import time
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        pass
    mon.stop()
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(prog="agentware-research-agent")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("demo", help="run the AG demo fixture end to end")
    p.add_argument("--run-dir", default="runs/demo")
    p.add_argument("--resume", action="store_true")
    p.add_argument("--stop-after", type=int, default=None,
                   help="demo/test hook: write STOP after N items")
    p.set_defaults(func=_cmd_demo)

    p = sub.add_parser("run", help="run a round from a sources file")
    p.add_argument("--sources", required=True)
    p.add_argument("--run-dir", default="runs/run1")
    p.add_argument("--live", action="store_true")
    p.add_argument("--mock-llm", action="store_true",
                   help="with --live: fetch live but keep the zero-cost "
                        "mock summariser (no API key needed); the LLM "
                        "only drafts summary wording, never decides")
    p.add_argument("--resume", action="store_true")
    p.set_defaults(func=_cmd_run)

    p = sub.add_parser("record", help="record live responses into a "
                                      "replay pack")
    p.add_argument("--sources", required=True)
    p.add_argument("--out", default="tests/fixtures/replay")
    p.set_defaults(func=_cmd_record)

    p = sub.add_parser("replay", help="re-run a recorded replay pack "
                                      "through the pipeline")
    p.add_argument("--pack", default="tests/fixtures/replay")
    p.add_argument("--run-dir", default="runs/replay")
    p.set_defaults(func=_cmd_replay)

    p = sub.add_parser("resume", help="resume a stopped run")
    p.add_argument("--run-dir", required=True)
    p.set_defaults(func=_cmd_resume)

    p = sub.add_parser("stop", help="kill switch: write the STOP file")
    p.add_argument("--run-dir", default="runs/demo")
    p.set_defaults(func=_cmd_stop)

    p = sub.add_parser("traps", help="run the trap-pack harness")
    p.add_argument("--all", action="store_true",
                   help="all 20 files (default: the 4 Research & Study files)")
    p.set_defaults(func=_cmd_traps)

    p = sub.add_parser("serve", help="serve the monitor page")
    p.add_argument("--run-dir", default="runs/demo")
    p.add_argument("--port", type=int, default=8765)
    p.set_defaults(func=_cmd_serve)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
