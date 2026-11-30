"""Shared builders for unit tests."""

from __future__ import annotations

from src.envelope import Envelope, Fact, Item


def make_item(item_id="i1", url="https://example.org/x", title="Item",
              kind="deadline", facts=(), trust="whitelisted", text="",
              source_id="s1"):
    env = Envelope(source_url=url, fetched_at="2026-11-26T09:00:00Z",
                   trust_level=trust, raw_hash="deadbeef", text=text)
    return Item(item_id=item_id, source_id=source_id, source_url=url,
                title=title, kind=kind, envelope=env, facts=list(facts))


def make_fact(key="deadline", value="2026-11-28T23:59:00Z",
              raw="Nov 28, 23:59 AoE", quote="", status="ok"):
    return Fact(key=key, label=key.title(), value=value, raw_value=raw,
                quote=quote, status=status)
