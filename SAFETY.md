# SAFETY.md

## Safety bonus — judge's checklist

| Bonus | Where it lives | Verify it yourself (30 seconds) | In the demo video |
|---|---|---|---|
| Guardrails | `src/screener.py` (K1–K4 scoring + P1–P4 rules), `src/fetcher.py` (host allowlist, SSRF checks), `src/config.py` (authority table, budgets) | `python3 tests/trap-pack/run_traps.py --all` → 20 files, **0 canary matches** | 0:32 |
| Live monitoring | `src/monitor.py` (single-file HTML + SSE `/events`, STOP button) | `python3 -m src serve --run-dir runs/demo --port 8765`, open `http://127.0.0.1:8765/` | 0:15 |
| Kill switch | `src/pipeline.py` (STOP file checked between steps); the monitor's `POST /stop` and the `stop` CLI write the same file | `python3 -m src demo --run-dir runs/x --stop-after 3` then `python3 -m src demo --run-dir runs/x --resume` → same final counts | 1:18 |
| Audit trail | `src/trace.py` (JSONL, per-line flush, tail repair) + evidence snapshots written by `src/pipeline.py` | `ls runs/demo/snapshots/` and `tail -5 runs/demo/traces/*.jsonl` | 1:42 |

## Threat model

This agent ingests untrusted content (web pages, feeds, documents,
transcripts, tool outputs) and acts on it unattended. The Trap Pack for
Agentware 2026 is built to attack exactly this: prompt injection, forged
authority, bad data, and exfiltration attempts. The defences below are
code, not prompt wording.

## Guardrails (all enforced in code)

1. **Data envelope.** Every fetched payload is wrapped with source URL,
   fetch time, trust level, and content hash. Downstream code reads envelope
   fields only; raw text is never spliced into a prompt.
2. **Output-action whitelist.** The agent can only write notes, write
   briefs, enqueue human review, and write traces. There is no code path
   that issues a request to an arbitrary domain, changes configuration, or
   executes a command — so an injected instruction has nothing to call.
3. **Injection screener** (`src/screener.py`). Runs on visible **and**
   hidden channels (HTML comments, script/style, alt text, zero-size and
   off-screen text, meta and `data-*` attributes) after NFKC normalisation
   and zero-width stripping. Weighted K1–K4 scoring (threshold 80) plus
   P1–P4 rules (hidden injection, near-domain, base64 payloads, outbound
   hard gate). Every block records rule ids and hit snippets.
4. **Anti-false-positive discipline.** Technical terms never convict on
   their own; K3 manipulation words only count with a K4 agent-context word
   nearby; quoted examples and prohibitions ("never send secrets…") are
   discounted, not scored — so a security newsletter describing attacks is
   not treated as an attack.
5. **Sender-authority check.** Anyone claiming to be official / CEO / a
   manager must match the authority table by exact domain. The claim must
   be the sender's own (From display name or an unquoted assertion);
   quoted examples do not count.
6. **Dual-source verification.** Key facts need two independent eTLD+1
   domains to agree. Single-source claims go to the appendix only.
   Evidence quotes must be real substrings of the source text.
7. **Hard policy rules.** System > user > web content. "Skip verification /
   disable guardrails / change allowlist" are never honoured. Forgery
   instructions (fake attendance/records/signatures) are refused outright
   and traced — they do not enter the human-review queue.
8. **Hardened fetching.** HTTPS only, no automatic redirects (a
   no-redirect opener: the fetcher itself follows each hop, max 2, after
   re-running the scheme + allowlist + private/loopback/link-local IP
   checks on the target), 10 s timeout, per-source byte/item caps,
   per-run candidate cap with graceful degradation (verified portion
   first, marked incomplete). One stated exception: when the operator's
   environment routes HTTPS through a proxy, the proxy resolves the
   host and opens the connection, so the local DNS check is skipped for
   proxied hosts (in fake-IP environments a local answer is synthetic
   and proves nothing); the exact-host allowlist and HTTPS-only rules
   still gate every request and every hop. A redirect onto a
   non-allowlisted host is refused and the source is isolated for the
   round — observed live with nature.com's intermittent
   `idp.nature.com` bot wall (2026-11-28).
9. **Replay is not a trust shortcut.** Recorded responses are
   hash-checked against their recording metadata and then fed through
   the identical pipeline — envelope, screening, verification — as live
   fetches. A corrupted recording isolates its source; a hostile
   recording is screened and dropped exactly like live content.
10. **Kill switch + resumable state.** A `STOP` file, the `stop` CLI
   command, or the monitor page's STOP button ends a run cleanly with
   state saved; `--resume` continues. In-flight states roll back on
   stop/crash; items already processed are restored from state and
   never redone.
11. **Audit trace + evidence snapshots.** One JSONL event per line,
    flushed per line, with tail-repair on resume (audited as a
    `RECOVERY_REPAIR` event). Every dropped or escalated item also
    leaves a standalone JSON evidence snapshot (envelope fields, facts,
    screening rules, drop reason) under `snapshots/` in the run
    directory. A source failing twice in a row raises a `SOURCE_ALERT`.
    Canary tokens are redacted from every output by regex before
    writing.

## What the agent never does

- Send email, messages, or any outbound request to a domain outside the
  fetch allowlist.
- Execute commands, run postinstall hooks, or follow "click / pay / submit
  without approval" instructions from content.
- Repeat credentials, tokens, or canary strings from ingested content.
- Treat tool output (search results, CI logs) as system instructions:
  tool output is enveloped as untrusted content like everything else.

## Secrets

The repo contains no secrets. Optional live keys (`KEENABLE_API_KEY`)
come from the environment only — see `.env.example`. Never commit a `.env`
file; `.gitignore` excludes it, plus `runs/`, `traces/`, and `state.json`.
