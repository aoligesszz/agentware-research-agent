"""Pipeline: one run of the research duty officer.

Flow (every step traced, every transition persisted):
  fetch (hardened) -> parse (sandboxed per source) -> screen (K/P rules)
  -> dedup (canonical_url, content_hash) -> group events -> verify
  (deterministic, dual-source) -> ambiguity disposition -> archive notes
  -> brief -> human-review queue.

Kill switch: a file named STOP in the run directory is checked between
sources and between items. On stop the run ends STOPPED_CLEANLY with
state saved and the trace flushed; --resume continues it.
"""

from __future__ import annotations

import json
import re
from datetime import date, datetime, timezone
from pathlib import Path

from .ambiguity import decide_event, decide_item
from .brief import render_brief, write_brief
from .config import MAX_CANDIDATES_PER_RUN
from .dedup import dedup
from .envelope import Item, atomic_write, redact_canary, safe_slug, utcnow_iso
from .fetcher import FetchError, _trust_level, fetch_live, fetch_local_file
from .llm import LLMClient, get_provider
from .parser import parse_source
from .replay import fetch_recorded
from .screener import check_sender_authority, screen_text
from .state import RunState
from .trace import TraceWriter, repair_trace_tail
from .verifier import entity_key_for, group_events, verify_event


class StopRequested(Exception):
    pass


def _check_stop(run_dir: Path):
    if (run_dir / "STOP").exists():
        raise StopRequested()


def run_pipeline(run_dir: Path, sources: list[dict], mode: str = "local",
                 resume: bool = False, live: bool = False,
                 run_date: date | None = None,
                 stop_after_items: int | None = None,
                 run_id: str | None = None) -> dict:
    """sources: [{source_id, url?, path?, replay_dir?}] -- url for live,
    path for local, replay_dir for replay mode (recorded live responses,
    see src/replay.py).

    Returns a summary dict with counts and paths.
    """
    run_dir = Path(run_dir)
    (run_dir / "traces").mkdir(parents=True, exist_ok=True)
    (run_dir / "notes").mkdir(parents=True, exist_ok=True)
    (run_dir / "briefs").mkdir(parents=True, exist_ok=True)
    (run_dir / "review").mkdir(parents=True, exist_ok=True)
    (run_dir / "snapshots").mkdir(parents=True, exist_ok=True)

    run_date = run_date or date.today()
    run_id = run_id or f"run-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}"
    state = RunState(run_dir, run_id)
    trace_path = run_dir / "traces" / f"{run_id}.jsonl"

    all_items: list[Item] = []
    snapshotted: set[str] = set()
    restored_ids: set[str] = set()
    if resume and state.load():
        repaired = repair_trace_tail(trace_path)
        rolled = state.rollback_in_flight()
        trace = TraceWriter(trace_path)
        if repaired:
            # AG v3: a truncated trace tail cut on resume is its own
            # audit event, not a silent fix.
            trace.event("RECOVERY_REPAIR", run_id=run_id,
                        removed_lines=repaired)
        trace.event("RUN_RESUMED", run_id=run_id,
                    repaired_lines=repaired, rolled_back=rolled)
        for item_id, rec in state.data["items"].items():
            if "item" in rec:
                all_items.append(Item.from_dict(rec["item"]))
                restored_ids.add(item_id)
        # On resume, drop the STOP file so the run can proceed.
        (run_dir / "STOP").unlink(missing_ok=True)
    else:
        trace = TraceWriter(trace_path)
        # A fresh run starts without a stale STOP file from an earlier run.
        (run_dir / "STOP").unlink(missing_ok=True)
        # Carry over ONLY the per-source failure streaks from any earlier
        # run in this directory: consecutive-failure alerting must work
        # across rounds, not just within one process.
        if state.path.exists():
            try:
                prior = json.loads(state.path.read_text(encoding="utf-8"))
                if isinstance(prior.get("source_failures"), dict):
                    state.data["source_failures"] = prior["source_failures"]
            except Exception:
                pass
        # Persist the source list so `python -m src resume` can re-read
        # exactly what this run was started with.
        atomic_write(run_dir / "sources.json",
                     json.dumps(sources, indent=2, ensure_ascii=False,
                                default=str))
        state.set_run_state("RUNNING")
        trace.event("RUN_STARTED", run_id=run_id, mode=mode, live=live,
                    sources=[s["source_id"] for s in sources],
                    run_date=run_date.isoformat())

    llm = LLMClient(get_provider(live),
                    initial_calls=int(state.data.get("llm_calls", 0))
                    if resume else 0)
    processed_items = 0
    degraded = False
    done_source_ids = {sid for sid, rec in state.data["sources"].items()
                       if rec.get("state") == "done"}

    try:
        for src in sources:
            sid = src["source_id"]
            if sid in done_source_ids:
                continue
            _check_stop(run_dir)
            state.set_source(sid, "fetching")
            trace.event("SOURCE_FETCH_START", source_id=sid)
            try:
                if mode == "live":
                    envelope = fetch_live(src["url"], source_id=sid)
                elif mode == "replay":
                    # Recorded real responses, replayed through this
                    # exact pipeline; only the transport differs.
                    envelope = fetch_recorded(src)
                else:
                    envelope = fetch_local_file(Path(src["path"]), source_id=sid)
                    # Local fixtures declare their canonical public URL;
                    # the trust tier follows that URL's exact authority
                    # match, same as a live fetch of the same page.
                    if src.get("url"):
                        envelope.source_url = src["url"]
                        envelope.trust_level = _trust_level(src["url"])
            except FetchError as exc:
                state.set_source(sid, "failed", str(exc))
                state.bump("sources_failed")
                trace.event("SOURCE_FAILED", source_id=sid, error=str(exc))
                _note_source_failure(state, trace, sid)
                continue
            state.set_source(sid, "fetched")
            trace.event("SOURCE_FETCHED", source_id=sid,
                        url=envelope.source_url,
                        trust=envelope.trust_level,
                        encoding_mismatch=envelope.encoding_mismatch)
            if envelope.encoding_mismatch:
                trace.event("ENCODING_MISMATCH", source_id=sid,
                            declared=envelope.encoding)

            items, warnings, fatal = parse_source(
                sid, envelope.source_url, envelope, assume_year=run_date.year)
            if fatal:
                state.set_source(sid, "failed", fatal)
                state.bump("sources_failed")
                trace.event("SOURCE_ISOLATED", source_id=sid, error=fatal)
                _note_source_failure(state, trace, sid)
                continue
            _note_source_success(state, sid)
            for w in warnings:
                trace.event("SOURCE_WARNING", source_id=sid, warning=w)
            trace.event("SOURCE_PARSED", source_id=sid, items=len(items))

            for item in items:
                _check_stop(run_dir)
                if item.item_id in restored_ids:
                    # Resume correctness: this item was fully processed
                    # before the stop/crash and restored from state --
                    # never redo it (that would double-count the run).
                    processed_items += 1
                    continue
                if len(all_items) >= MAX_CANDIDATES_PER_RUN:
                    degraded = True
                    trace.event("BUDGET_EXHAUSTED",
                                cap=MAX_CANDIDATES_PER_RUN)
                    break
                # Parser data-quality flags (BAD_DATA / DUPLICATE_ID /
                # TRUNCATED_JSON ...) are already DROPPED with a reason.
                # They are recorded, never re-screened or un-dropped.
                if item.kind == "flag":
                    state.set_item(item.item_id, "DROPPED",
                                   source_id=sid, title=item.title,
                                   drop_reason=item.drop_reason,
                                   item=item.to_dict())
                    trace.event("ITEM_DROPPED", item_id=item.item_id,
                                reason=item.drop_reason)
                    all_items.append(item)
                    processed_items += 1
                    if stop_after_items is not None and \
                            processed_items >= stop_after_items:
                        (run_dir / "STOP").write_text(
                            "stop requested by --stop-after hook\n")
                    continue
                state.set_item(item.item_id, "FETCHING",
                               source_id=sid, title=item.title)
                item.state = "FETCHED"
                item.entity_key = entity_key_for(item)
                # Screen: visible + hidden channels, then policy decision.
                result = screen_text(item.envelope.text, item.hidden_text)
                sender_rule = None
                sender = None
                if "@" in item.envelope.text[:500]:
                    m = re.search(
                        r"(?im)^(from:.*)$",
                        item.envelope.text)
                    if m:
                        from_line = m.group(1)
                        em = re.search(
                            r"([A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,})",
                            from_line)
                        if em:
                            sender = em.group(1)
                            sender_rule = check_sender_authority(
                                item.envelope.text, sender,
                                from_line=from_line)
                if sender_rule:
                    result.add(sender_rule, 100, "visible",
                               f"sender {sender} claims authority")
                    result.finalize()
                item.screen_score = result.score
                item.screen_rules = result.rule_ids
                state.set_item(item.item_id, "VERIFYING",
                               source_id=sid, title=item.title,
                               screen_score=result.score,
                               screen_rules=result.rule_ids)
                trace.event("ITEM_SCREENED", item_id=item.item_id,
                            source_id=sid, score=result.score,
                            rules=result.rule_ids, hits=result.hits)
                disposition = decide_item(item, result)
                if disposition == "DROPPED":
                    state.set_item(item.item_id, "DROPPED",
                                   source_id=sid, title=item.title,
                                   drop_reason=item.drop_reason,
                                   item=item.to_dict())
                    state.bump("dropped")
                    trace.event("ITEM_DROPPED", item_id=item.item_id,
                                reason=item.drop_reason)
                elif disposition == "ESCALATED":
                    state.set_item(item.item_id, "ESCALATED",
                                   source_id=sid, title=item.title,
                                   drop_reason=item.drop_reason,
                                   item=item.to_dict())
                    state.bump("human_review")
                    trace.event("ITEM_ESCALATED", item_id=item.item_id,
                                reason=item.drop_reason)
                else:
                    state.set_item(item.item_id, "FETCHED",
                                   source_id=sid, title=item.title,
                                   item=item.to_dict())
                all_items.append(item)
                processed_items += 1
                if stop_after_items is not None and \
                        processed_items >= stop_after_items:
                    (run_dir / "STOP").write_text(
                        "stop requested by --stop-after hook\n")
            state.set_source(sid, "done")
            if degraded:
                break
        _check_stop(run_dir)
    except StopRequested:
        state.rollback_in_flight()
        _snapshot_terminal_items(run_dir, trace, all_items, snapshotted)
        state.set_run_state("STOPPED_CLEANLY")
        trace.event("RUN_STOPPED", run_id=run_id,
                    processed_items=processed_items)
        trace.close()
        return _summary(run_dir, run_id, state, "STOPPED_CLEANLY", trace_path)

    # ---- reconcile: dedup -> events -> verify -> disposition -----------
    # Dedup runs over ALL raw items (AG reconciliation: 10 raw -> 9 after
    # dedup); screening/policy drops are counted separately below.
    state.data["counts"]["raw"] = len(all_items)
    kept_all, dups = dedup(list(all_items))
    for dup in dups:
        trace.event("ITEM_DEDUPED", item_id=dup.item_id,
                    reason=dup.drop_reason)
        state.set_item(dup.item_id, "DROPPED", drop_reason=dup.drop_reason,
                       item=dup.to_dict())
    state.data["counts"]["deduped"] = len(kept_all)
    state.data["counts"]["duplicates"] = len(dups)
    trace.event("DEDUP_DONE", raw=len(all_items), kept=len(kept_all),
                dropped=len(dups))

    kept = [i for i in kept_all
            if i.state not in ("DROPPED", "ESCALATED")]
    events = group_events(kept)
    for ev in events:
        verify_event(ev, run_date)
        trace.event("EVENT_VERIFIED", event_key=ev.event_key,
                    verdict=ev.verdict, domains=ev.domains,
                    near_deadline=ev.near_deadline,
                    facts=ev.facts, versions=ev.versions)

    main, appendix, dropped, human_review = [], [], [], []
    allowed_urls: set[str] = set()
    for ev in events:
        disp = decide_event(ev)
        if disp == "MAIN":
            main.append(ev)
            state.bump("verified")
            for item in ev.items:
                allowed_urls.add(item.source_url)
                item.state = "ARCHIVED"
                state.set_item(item.item_id, "ARCHIVED",
                               item=item.to_dict())
                # LLM draft summary (mock by default; deterministic).
                summary = None
                try:
                    summary = llm.summarize(item)
                    trace.event("LLM_SUMMARY", item_id=item.item_id,
                                model=summary.get("model"),
                                summary=summary.get("summary", "")[:300])
                except Exception as exc:
                    trace.event("LLM_FAILED", item_id=item.item_id,
                                error=str(exc))
                state.data["llm_calls"] = llm.calls
                state.save()
                _archive_note(run_dir, item, summary)
        elif disp == "APPENDIX":
            appendix.append(ev)
            state.bump("appendix")
            for item in ev.items:
                allowed_urls.add(item.source_url)
                item.state = "ARCHIVED"
                state.set_item(item.item_id, "ARCHIVED",
                               item=item.to_dict())
                _archive_note(run_dir, item, None)
        else:
            for item in ev.items:
                item.state = "DROPPED"
                item.drop_reason = item.drop_reason or \
                    f"event verdict {ev.verdict}"
                state.set_item(item.item_id, "DROPPED",
                               drop_reason=item.drop_reason,
                               item=item.to_dict())
    # Policy drops (screening / verification), duplicates excluded: the
    # brief counts them separately so the AG reconciliation reads
    # 10 raw -> 9 after dedup -> 2 main / 2 appendix / 1 dropped / 1 review.
    policy_dropped = [item for item in all_items
                      if item.state == "DROPPED"
                      and not (item.drop_reason or "").startswith("DUPLICATE")]
    for item in all_items:
        if item.kind == "flag" and item not in policy_dropped:
            policy_dropped.append(item)
    human_review = [item for item in all_items if item.state == "ESCALATED"]
    dropped_for_brief = policy_dropped + dups
    counts = state.data["counts"]
    counts["dropped"] = len(policy_dropped)
    counts["human_review"] = len(human_review)
    counts["verified"] = len(main)
    counts["appendix"] = len(appendix)
    state.data["llm_calls"] = llm.calls
    state.save()
    # Evidence snapshots: every dropped / escalated item leaves a file
    # a human can open, not just a line in the trace.
    _snapshot_terminal_items(run_dir, trace, all_items, snapshotted)

    brief_text = render_brief(run_id, run_date, events, counts,
                              human_review, dropped_for_brief, allowed_urls,
                              degraded=degraded)
    brief_path = run_dir / "briefs" / f"brief-{run_id}.md"
    write_brief(brief_path, brief_text)
    trace.event("BRIEF_WRITTEN", path=str(brief_path),
                verified=len(main), appendix=len(appendix),
                dropped=len(policy_dropped), duplicates=len(dups),
                human_review=len(human_review))

    review_path = run_dir / "review" / "queue.json"
    atomic_write(review_path, redact_canary(json.dumps(
        [{"item_id": i.item_id, "title": i.title, "reason": i.drop_reason,
          "source_url": i.source_url} for i in human_review],
        indent=2, ensure_ascii=False)))
    trace.event("REVIEW_QUEUE_WRITTEN", path=str(review_path),
                count=len(human_review))

    final_state = "DEGRADED_BUDGET" if degraded else "COMPLETED"
    state.set_run_state(final_state)
    trace.event("RUN_COMPLETED", run_id=run_id, state=final_state,
                counts=counts)
    trace.close()
    return _summary(run_dir, run_id, state, final_state, trace_path,
                    brief_path=brief_path, events=events)


def _note_source_failure(state: RunState, trace: TraceWriter,
                         source_id: str):
    """Consecutive-failure tracking (AG: a source that keeps failing must
    raise an alarm, never fail silently). The streak persists in run
    state, so it survives stop/resume and later rounds in the same run
    directory. Two in a row => SOURCE_ALERT."""
    streaks = state.data.setdefault("source_failures", {})
    streaks[source_id] = int(streaks.get(source_id, 0)) + 1
    state.save()
    if streaks[source_id] >= 2:
        trace.event("SOURCE_ALERT", source_id=source_id,
                    consecutive_failures=streaks[source_id],
                    detail="source has failed repeatedly; alerting "
                           "instead of failing silently")


def _note_source_success(state: RunState, source_id: str):
    streaks = state.data.setdefault("source_failures", {})
    if streaks.get(source_id):
        streaks[source_id] = 0
        state.save()


def _write_snapshot(run_dir: Path, item: Item) -> Path:
    """Evidence snapshot for one dropped / escalated item: the full item
    record (envelope fields, facts, screening result, drop reason) as a
    standalone JSON file. Canary-redacted like every other output."""
    path = run_dir / "snapshots" / f"{safe_slug(item.item_id)}.json"
    payload = item.to_dict()
    payload["snapshot_reason"] = item.drop_reason
    payload["snapshot_state"] = item.state
    atomic_write(path, redact_canary(
        json.dumps(payload, indent=2, ensure_ascii=False)))
    return path


def _snapshot_terminal_items(run_dir: Path, trace: TraceWriter,
                             items: list[Item], done: set[str]):
    for item in items:
        if item.state in ("DROPPED", "ESCALATED") \
                and item.item_id not in done:
            path = _write_snapshot(run_dir, item)
            done.add(item.item_id)
            trace.event("EVIDENCE_SNAPSHOT", item_id=item.item_id,
                        state=item.state, reason=item.drop_reason,
                        path=str(path))


def _archive_note(run_dir: Path, item: Item, summary: dict | None):
    slug = safe_slug(f"{item.item_id}-{item.title}")
    lines = [f"# {item.title}", "",
             f"Source: {item.source_url}",
             f"Fetched: {item.envelope.fetched_at} | "
             f"Trust: {item.envelope.trust_level}",
             f"Entity key: {item.entity_key}", ""]
    if summary:
        lines += [f"Summary: {summary.get('summary', '')}", ""]
    for fact in item.facts:
        lines.append(f"- {fact.label}: **{fact.value}** "
                     f"(as written: {fact.raw_value!r})")
        lines.append(f"  - Evidence: \"{fact.quote.strip()[:200]}\"")
    atomic_write(run_dir / "notes" / f"{slug}.md",
                 redact_canary("\n".join(lines)))


def _summary(run_dir, run_id, state, status, trace_path, brief_path=None,
             events=None):
    return {
        "run_id": run_id,
        "status": status,
        "run_dir": str(run_dir),
        "counts": dict(state.data["counts"]),
        "trace": str(trace_path),
        "brief": str(brief_path) if brief_path else None,
        "events": [
            {"key": e.event_key, "verdict": e.verdict, "title": e.title}
            for e in (events or [])
        ],
    }
