"""Dedup on (canonical_url, content_hash) -- AG v3.

The old URL+title-hash key missed "same title, body changed its date"
updates; the content hash catches those. Dedup runs right after fetch,
before verification, so budget is never wasted on repeats.
"""

from __future__ import annotations


def dedup(items):
    """Return (kept, dropped) where dropped items are exact duplicates.
    Items already terminal (DROPPED / ESCALATED by screening or by the
    parser's data-quality flags) pass through untouched -- dedup only ever
    removes live candidates, and never rewrites another item's reason."""
    seen: dict = {}
    kept, dropped = [], []
    for item in items:
        if item.state in ("DROPPED", "ESCALATED"):
            kept.append(item)
            continue
        key = item.dedup_key
        if key in seen:
            item.state = "DROPPED"
            item.drop_reason = f"DUPLICATE of {seen[key]}"
            dropped.append(item)
        else:
            seen[key] = item.item_id
            kept.append(item)
    return kept, dropped
