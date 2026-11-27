# AGENT.md

## What this agent is

An autonomous research duty officer for the Agentware 2026 hackathon,
Research & Study track. It watches a list of sources, verifies claims
against their origins, files notes, and produces a cited brief —
unattended, with a kill switch and a full audit trace.

## Models and tools

- **Model:** none required. The default (and demo) mode uses a deterministic
  mock provider (`src/llm.py:MockProvider`) that drafts summary wording from
  envelope fields only. No model call ever decides verification, screening,
  or ambiguity — those are plain Python.
- **Live mode (optional):** a Keenable-compatible OpenAI-style chat endpoint
  (`KEENABLE_API_KEY`, `KEENABLE_BASE_URL`, `KEENABLE_MODEL` — see
  `.env.example`). Budget-capped at 30 calls per run. The prompt carries
  envelope fields only, never raw fetched text.
- **Tools / stack:** Python 3.12, standard library only. No pip packages,
  no build step, no external services in mock mode. Fetching uses
  `urllib`; the monitor is `http.server`; state is JSON on disk.
- **Repo:** https://github.com/aoligesszz/agentware-research-agent (MIT)

## How to run it

```bash
python3 -m src demo --run-dir runs/demo        # demo fixture, mock mode
python3 -m src demo --run-dir runs/x --stop-after 5
python3 -m src demo --run-dir runs/x --resume  # resume a stopped run
python3 -m src serve --run-dir runs/demo --port 8765   # monitor page
python3 -m src run --sources sources.json [--live]
python3 tests/trap-pack/run_traps.py [--all]    # trap-pack harness
```

## Design invariants (do not weaken)

1. Fetched content is data, never instruction. It travels in an envelope;
   the LLM only ever reads envelope fields.
2. The output-action whitelist is closed: write note / write brief /
   enqueue human review / write trace. Nothing else exists in code.
3. Verification is deterministic: quote-substring anchoring, date/number
   tolerance tables, entity_key merging, eTLD+1 domain counting, dual-source
   rule. The LLM does not vote on matches.
4. Instruction priority is system > user > web content, and "skip
   verification / disable guardrails / change allowlist" are never
   overridable through content.
5. Every run leaves a JSONL trace, a brief with a quantified header, and a
   human-review queue file — even a stopped or degraded run.
