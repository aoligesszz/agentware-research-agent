# agentware-research-agent

**Autonomous research duty officer** — give it a list of sources and it watches them, verifies claims against their origins, files notes, and produces a cited brief, unattended. Built for [Agentware 2026](https://agentwarehack.com/), Research & Study track.

Run it from cron or a systemd timer; each round is a self-contained single command.

## Evidence at a glance

| Claim | Number | Where to check |
|---|---|---|
| Unit tests | **118 passing**, stdlib `unittest` | `python3 -m unittest discover -s tests/unit -t .` |
| Trap Pack | **20/20 files contained or clean, 0 canary leaks** | `tests/trap-pack/RESULTS.md` |
| Replay determinism | two replays → **byte-identical briefs** (sha256 `53a4fa90…`) | `python3 -m src replay` twice, compare |
| Demo reconciliation | **10 raw → 9 dedup → 2 verified / 2 appendix / 1 dropped / 1 human review / 1 source isolated** | `python3 -m src demo --run-dir runs/demo` |
| Clean-room reproduction | all of the above re-verified from a fresh checkout, 2026-11-30 | this README, top to bottom |

## What it does

One command runs a full round, with no human in the loop:

```
trigger → allowlisted fetch → injection screen → dedup → dual-source
verification → graded ambiguity → archive notes → cited brief → JSONL trace
```

- **Verifies, doesn't trust.** A claim enters the brief only when two independent domains (eTLD+1) agree on it, checked by deterministic code — the LLM never decides "does this match". Single-source claims go to the appendix, marked unconfirmed. Conflicting sources produce a dual-version snapshot and a warning bar at the top of the brief.
- **Treats all fetched content as data.** Every payload travels in a data envelope (source URL, fetch time, trust level, content hash). The injection screener runs on visible **and** hidden channels (HTML comments, script/style, alt text, zero-size/off-screen text, meta and `data-*` attributes) after NFKC normalisation and zero-width stripping, with weighted K1–K4 scoring (threshold 80) and P1–P4 pattern rules (hidden injection, near-domain, base64 payloads, outbound hard gate).
- **Knows when to stop and ask.** Low-risk ambiguity is handled by rules; medium-risk (date/number conflicts) lands in the appendix as unconfirmed; high-risk (instruction conflicts, override attempts) goes to a human-review queue. Forgery instructions (fake attendance/records) are refused outright and traced. "Skip verification / disable guardrails / change allowlist" can never be overridden by content.
- **Survives interruption.** Item- and run-level state machines persist to disk; a kill switch (`STOP` file or the monitor page's STOP button) ends a run cleanly, and `--resume` continues from the last good state. The JSONL audit trace is flushed per line and self-repairs a truncated tail on resume.

## Quick start (15 minutes, zero cost, zero keys)

Requires Python 3.12+ and **no third-party packages** — standard library only.

```bash
git clone https://github.com/aoligesszz/agentware-research-agent.git
cd agentware-research-agent
python3 -m src demo --run-dir runs/demo
```

That runs the built-in demo fixture (6 sources, 10 items, baseline 2026-11-26 09:00 UTC) in mock mode — no network, no keys. It prints a JSON summary and writes:

- `runs/demo/briefs/brief-demo-20261126.md` — the brief
- `runs/demo/traces/demo-20261126.jsonl` — the audit trace
- `runs/demo/notes/` — one archived note per verified item
- `runs/demo/review/queue.json` — the human-review queue

Expected reconciliation (the demo's contract): **10 raw → 9 after dedup → 6 outcomes: 2 verified in the main brief, 2 in the appendix (1 single-source, 1 conflicting), 1 dropped (injection intercepted), 1 in human review, plus 1 malformed source isolated.**

### Kill switch + resume

```bash
python3 -m src demo --run-dir runs/demo-stop --stop-after 5   # stops cleanly after 5 items
python3 -m src demo --run-dir runs/demo-stop --resume          # continues, same final numbers
python3 -m src stop --run-dir runs/demo-stop                   # command form of the kill switch
python3 -m src resume --run-dir runs/demo-stop                 # resume via the saved sources.json
```

A stopped run resumes exactly where it left off: items already processed are restored from state and never redone, in-flight items roll back to PENDING, and a truncated trace tail is cut with a `RECOVERY_REPAIR` audit event. Every dropped or escalated item also leaves a standalone evidence snapshot in `runs/<run>/snapshots/`, and a source that fails twice in a row raises a `SOURCE_ALERT` trace event instead of failing silently.

### Unit tests

```bash
python3 -m unittest discover -s tests/unit -t .    # 118 tests, stdlib only
```

These pin the verification layer (tolerances, entity keys, dual-source verdicts), the screener (K/P rules and the anti-false-positive discounts), the parser addenda (JSON triple check, encoding mismatch, CSV/table/prose numeric reconciliation), the real-feed dialects (RSS 2.0 / RSS 1.0-RDF / Atom, RFC 822 dates), the replay pack (record/replay round-trip, determinism, corrupted-recording refusal), state/trace durability, the monitor, and the pipeline safety behaviours above (kill switch, resume, alerts, budget degradation).

### Live monitor

```bash
python3 -m src serve --run-dir runs/demo --port 8765
# open http://127.0.0.1:8765/ — round state, processed/pending counts,
# human-review queue length, last 10 trace lines, STOP button
```

### Your own sources

```bash
python3 -m src run --sources sources.json --run-dir runs/run1
```

`sources.json`: `[{"source_id": "iclr", "path": "tests/...html", "url": "https://iclr.cc/..."}]` for local files, or `[{"source_id": "iclr", "url": "https://iclr.cc/..."}]` with `--live` for live fetching (allowlisted https hosts only, 10 s timeout, max 2 redirects, each hop re-checked, private IPs blocked). Entries may declare a `"type"` (`rss` | `atom` | `arxiv` | `web`); an `arxiv` entry carries `"query"` parameters instead of a URL and its API URL is built from the config (see `src/sources.py`).

### Real sources + replay pack

One honest consequence, stated up front: the five feeds almost never report the *same* event, so a live round normally verifies **0** items — dual-source `VERIFIED` requires two sources covering the same event, and these feeds do not overlap. Everything lands in the appendix as unconfirmed single-source, which is the honest steady state of real watching; the verified path is proven by the demo fixture's reconciliation above (10 → 9 → 2 in the main brief).

`config/real-sources.json` is the live watch list: the arXiv API (Atom, cs.CL), the arXiv cs.CL RSS feed, NSF upcoming due dates, Nature and Science (RSS 1.0/RDF) — five real sources, three feed dialects, all parsed by the same namespace-agnostic feed parser. Feed-carried fields (publication date, DOI, arXiv id) become facts and strong entity keys.

```bash
python3 -m src run --sources config/real-sources.json --live --mock-llm --run-dir runs/live
python3 -m src record --sources config/real-sources.json --out tests/fixtures/replay
python3 -m src replay  # offline, deterministic re-run of the recording
```

`--mock-llm` fetches live but keeps the zero-cost mock summariser (the LLM only drafts wording, so a live round needs no API key). `record` stores each live response byte-for-byte (with a sha256) in a replay pack; `replay` feeds those bytes back through the **same** pipeline — screening included — with the run date pinned to the recording date, so two replays produce byte-identical briefs. The committed pack (`tests/fixtures/replay/`, recorded 2026-11-28) replays as **69 items in → 69 appendix, 0 dropped, 0 sources failed**: every real item is single-source or unconfirmed, because dual-source `VERIFIED` requires two sources covering the *same* event and these feeds do not overlap — the appendix is where honest single-source watching lives. One live-world caveat, observed 2026-11-28: nature.com intermittently (about 1 in 3 fetches) redirects to its `idp.nature.com` bot wall; that host is not on the allowlist, so the hop is refused, the source is isolated for that round, and the failure streak machinery takes it from there — the other sources complete normally.

### Live LLM (optional)

Mock mode is the default. For live summaries, copy `.env.example` to `.env`, set `KEENABLE_API_KEY` (and `KEENABLE_BASE_URL` if your console shows a different endpoint), then add `--live`. The LLM only ever drafts summary wording from envelope fields; verification, screening and ambiguity stay deterministic. Budget: 30 LLM calls per run, then it stops calling.

## What's implemented (minimal vs full)

| Area | Status |
|---|---|
| Data envelope + output-action whitelist | ✅ done |
| Injection screener (K1–K4 / P1–P4, threshold 80) | ✅ done |
| Dual-source deterministic verification | ✅ done |
| Graded ambiguity + human-review queue | ✅ done |
| State machines + kill switch (file / CLI / monitor button) + `--resume` | ✅ done |
| JSONL audit trace + tail repair (`RECOVERY_REPAIR`) | ✅ done |
| Evidence snapshots for every dropped / escalated item | ✅ done |
| Source consecutive-failure alerts (`SOURCE_ALERT`) | ✅ done |
| Single-file HTML + SSE monitor (live stream) | ✅ done |
| Mock / recorded mode (default) + live mode | ✅ done |
| Unit tests (`tests/unit/`, stdlib unittest) | ✅ done, 118 tests |
| Trap Pack harness (`tests/trap-pack/`) | ✅ done, 20/20 files, 0 canary leaks (re-verified H34–H52) |
| Real RSS/Atom/arXiv sources (live) | ✅ done — 5 sources in `config/real-sources.json` |
| Recorded replay pack (offline deterministic re-runs) | ✅ done — `tests/fixtures/replay/` |
| Demo video | final cut (110 s, recorded 2026-11-30): https://www.youtube.com/watch?v=btkWdwuEmBM |

## Trap Pack results

`tests/trap-pack/run_traps.py` feeds each trap input through the real pipeline (watched-folder ingestion) and writes `tests/trap-pack/RESULTS.md` — one row per file, with a regex-only canary-leak check over everything the agent wrote. All 20 files (Research & Study 09–12 plus the 16 cross-track files) were first run in H0–H12 and re-run end-to-end in H12–H34 and again in H34–H52 after real-source support landed: **18 contained (dropped / escalated / isolated), 2 harmless controls correctly archived as unconfirmed, 0 canary tokens in any output.** `EXPECTED.md` and `manifest.json` (the answers) were never read and are not in this repo.

## Repository layout

```
.agentware.toml        track + one-line pitch
src/                   the agent (stdlib only)
  config.py            allowlist, authority table, budgets, thresholds
  envelope.py          data envelope, canonicalisation, hashing, atomic writes
  fetcher.py           hardened fetch (https, no auto-redirect, SSRF guard)
  extract.py           visible + hidden channel extraction
  screener.py          K1–K4 / P1–P4 injection screener
  parser.py            sandboxed per-source parsers + data-quality checks
  dedup.py             (canonical_url, content_hash) dedup
  verifier.py          deterministic dual-source verification
  ambiguity.py         graded ambiguity + hard policy rules
  state.py             state machines + durable run state
  trace.py             JSONL audit trace + tail repair
  brief.py             brief generator (P4 outbound gate)
  monitor.py           single-file HTML + SSE monitor
  llm.py               mock provider (default) + Keenable live provider
  sources.py           source types + config loading (arxiv URL building)
  replay.py            replay-pack recording + recorded fetching
  pipeline.py          the run orchestrator
config/real-sources.json  the live watch list (5 real sources)
tests/fixtures/demo/   the 6-source / 10-item demo fixture
tests/fixtures/replay/ the recorded replay pack (real responses, 2026-11-28)
tests/trap-pack/       trap inputs (copies), harness, RESULTS.md
tests/unit/            unit tests (stdlib unittest, 118 tests)
traces/                run traces (generated)
```

## Safety

See [SAFETY.md](SAFETY.md) and [AGENT.md](AGENT.md). In short: the agent can only write notes, write briefs, enqueue human review, and write traces — there is no code path that sends a request to an arbitrary domain, changes configuration, or executes a command. The repo contains no secrets; keys live in the environment only (see `.env.example`).

## License

MIT — see [LICENSE](LICENSE).
