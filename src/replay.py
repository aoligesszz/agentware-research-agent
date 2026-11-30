"""Replay pack: record real responses once, replay them forever.

A recording is the exact byte stream the hardened live fetcher
returned (status, content type, body), stored per source under a pack
directory with a sha256 of the body. Replaying feeds those bytes back
through the SAME pipeline -- parse, screen, dedup, verify, brief --
with the envelope rebuilt exactly as fetch_live builds it (same
decoder, same trust rule), except fetched_at is the recording time.
That makes a live run reproducible offline, deterministically, which
is what the demo and the integration tests run against.

Recording is a build-time tool (the `record` CLI command), never
something the agent does on its own initiative during a run.
"""

from __future__ import annotations

import hashlib
import json
from datetime import date, datetime
from pathlib import Path

from .config import MAX_KB_PER_SOURCE
from .envelope import Envelope, atomic_write, content_hash, utcnow_iso
from .fetcher import FetchError, _decode, _fetch_follow, _trust_level

BODY_NAME = "body.bin"
META_NAME = "meta.json"
PACK_NAME = "pack.json"


def record_source(source: dict, pack_dir: Path) -> dict:
    """Fetch one source live and store the raw response in the pack."""
    final_url, status, ctype, raw = _fetch_follow(source["url"])
    dest = Path(pack_dir) / source["source_id"]
    dest.mkdir(parents=True, exist_ok=True)
    (dest / BODY_NAME).write_bytes(raw)
    meta = {
        "source_id": source["source_id"],
        "type": source.get("type", "web"),
        "requested_url": source["url"],
        "final_url": final_url,
        "status": status,
        "content_type": ctype,
        "recorded_at": utcnow_iso(),
        "body_sha256": hashlib.sha256(raw).hexdigest(),
        "body_bytes": len(raw),
    }
    atomic_write(dest / META_NAME,
                 json.dumps(meta, indent=2, ensure_ascii=False))
    return meta


def record_pack(sources: list[dict], pack_dir) -> dict:
    """Record every source; a source that fails to record is listed in
    the pack's failures, never silently dropped."""
    pack_dir = Path(pack_dir)
    pack_dir.mkdir(parents=True, exist_ok=True)
    metas, failures = [], []
    for src in sources:
        try:
            metas.append(record_source(src, pack_dir))
        except FetchError as exc:
            failures.append({"source_id": src["source_id"],
                             "error": str(exc)})
    pack = {"recorded_at": utcnow_iso(), "sources": metas,
            "failures": failures}
    atomic_write(pack_dir / PACK_NAME,
                 json.dumps(pack, indent=2, ensure_ascii=False))
    return pack


def load_pack(pack_dir) -> dict:
    return json.loads((Path(pack_dir) / PACK_NAME).read_text(
        encoding="utf-8"))


def load_pack_sources(pack_dir) -> list[dict]:
    """Source dicts for a replay run: the recorded final URL (trust and
    dedup see the real URL) plus the recording's directory."""
    pack_dir = Path(pack_dir)
    pack = load_pack(pack_dir)
    return [{"source_id": m["source_id"], "type": m.get("type", "web"),
             "url": m["final_url"],
             "replay_dir": str(pack_dir / m["source_id"])}
            for m in pack["sources"]]


def pack_run_date(pack_dir) -> date:
    """The replay run is dated by the recording, so near-deadline
    judgements reproduce exactly."""
    pack = load_pack(pack_dir)
    return datetime.fromisoformat(
        pack["recorded_at"].replace("Z", "+00:00")).date()


def fetch_recorded(source: dict) -> Envelope:
    """Rebuild the envelope for one recorded source. The body is
    hash-checked against the recording metadata first: a corrupted or
    edited recording is a FetchError (the source is isolated), never
    silently replayed."""
    dest = Path(source["replay_dir"])
    try:
        meta = json.loads((dest / META_NAME).read_text(encoding="utf-8"))
        raw = (dest / BODY_NAME).read_bytes()
    except OSError as exc:
        raise FetchError(f"recording unreadable for "
                         f"{source.get('source_id')}: {exc}") from exc
    if hashlib.sha256(raw).hexdigest() != meta["body_sha256"]:
        raise FetchError(f"recorded body for {meta['source_id']} fails "
                         f"its sha256 check; refusing to replay it")
    if len(raw) > MAX_KB_PER_SOURCE * 1024:
        raise FetchError(f"recorded body for {meta['source_id']} exceeds "
                         f"the {MAX_KB_PER_SOURCE} KB cap")
    text, encoding, mismatch = _decode(raw, meta["content_type"])
    return Envelope(
        source_url=meta["final_url"],
        fetched_at=meta["recorded_at"],
        trust_level=_trust_level(meta["final_url"]),
        raw_hash=content_hash(text),
        content_type=meta["content_type"].split(";")[0].strip(),
        source_id=source["source_id"],
        encoding=encoding,
        encoding_mismatch=mismatch,
        text=text,
    )
