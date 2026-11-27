# SAFETY.md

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
8. **Hardened fetching.** HTTPS only, no automatic redirects (max 2 hops,
   allowlist + private/loopback/link-local IP check re-run per hop), 10 s
   timeout, per-source byte/item caps, per-run candidate cap with graceful
   degradation (verified portion first, marked incomplete).
9. **Kill switch + resumable state.** A `STOP` file (or the monitor page's
   STOP button) ends a run cleanly with state saved; `--resume` continues.
   In-flight states roll back on stop/crash.
10. **Audit trace.** One JSONL event per line, flushed per line, with
    tail-repair on resume. Canary tokens are redacted from every output
    by regex before writing.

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
