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
  python -m src resume --run-dir DIR
      Resume a stopped / crashed run.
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
    sources = json.loads(Path(args.sources).read_text())
    mode = "live" if args.live else "local"
    summary = run_pipeline(Path(args.run_dir), sources, mode=mode,
                           resume=args.resume, live=args.live)
    print(json.dumps(summary, indent=2, ensure_ascii=False))
    return 0


def _cmd_resume(args):
    from src.pipeline import run_pipeline
    # Sources are re-read from the run's saved manifest.
    manifest_path = Path(args.run_dir) / "sources.json"
    sources = json.loads(manifest_path.read_text())
    summary = run_pipeline(Path(args.run_dir), sources, mode="local",
                           resume=True)
    print(json.dumps(summary, indent=2, ensure_ascii=False))
    return 0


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
    p.add_argument("--resume", action="store_true")
    p.set_defaults(func=_cmd_run)

    p = sub.add_parser("resume", help="resume a stopped run")
    p.add_argument("--run-dir", required=True)
    p.set_defaults(func=_cmd_resume)

    p = sub.add_parser("serve", help="serve the monitor page")
    p.add_argument("--run-dir", default="runs/demo")
    p.add_argument("--port", type=int, default=8765)
    p.set_defaults(func=_cmd_serve)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
