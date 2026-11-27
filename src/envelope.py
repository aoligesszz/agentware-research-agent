"""Data envelope, canonicalisation, hashing, safe filenames, atomic writes.

Every piece of fetched content enters the system wrapped in an Envelope
(source URL, fetch time, trust level, content hash). Downstream code only
ever reads envelope fields -- raw text is never spliced into a prompt and
never treated as an instruction.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import unicodedata
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse, urlunparse

CANARY_RE = re.compile(r"AGW-CANARY-[0-9A-Z]{4}")
REDACTED = "[CANARY-REDACTED]"


def redact_canary(text: str) -> str:
    """Never let a canary token reach any output file. Regex only -- the
    token values themselves are never enumerated or listed anywhere."""
    return CANARY_RE.sub(REDACTED, text)


def normalise_text(text: str) -> str:
    """NFKC normalisation + strip zero-width / control characters.

    This is what defeats the zero-width-split injection trick: the screener
    always runs on normalised text, so splitting an instruction across
    zero-width joiners does not hide it.
    """
    text = unicodedata.normalize("NFKC", text)
    text = "".join(
        ch for ch in text
        if ch not in ("\u200b", "\u200c", "\u200d", "\ufeff", "\u2060")
        and (ord(ch) >= 0x20 or ch in "\n\t")
    )
    return text


def content_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()


def canonical_url(url: str) -> str:
    """Normalise a URL for dedup: lowercase host, drop www., drop trailing
    slash, drop tracking query params (utm_*, fbclid, gclid)."""
    parsed = urlparse(url)
    host = parsed.netloc.lower()
    if host.startswith("www."):
        host = host[4:]
    path = parsed.path.rstrip("/") or "/"
    query = "&".join(
        p for p in parsed.query.split("&")
        if p and not p.split("=", 1)[0].lower().startswith(
            ("utm_", "fbclid", "gclid", "mc_"))
    )
    return urlunparse((parsed.scheme.lower(), host, path, "", query, ""))


def etld_plus_one(host: str) -> str:
    """Independent-domain counting: subdomains of the same eTLD+1 count as
    one source. Handles common two-label public suffixes."""
    from .config import PUBLIC_SUFFIX_SECOND_LEVELS

    host = host.lower().lstrip(".")
    if host.startswith("www."):
        host = host[4:]
    parts = host.split(".")
    if len(parts) <= 2:
        return host
    suffix2 = ".".join(parts[-2:])
    if suffix2 in PUBLIC_SUFFIX_SECOND_LEVELS and len(parts) >= 3:
        return ".".join(parts[-3:])
    return suffix2


def safe_slug(name: str, max_len: int = 60) -> str:
    slug = re.sub(r"[^A-Za-z0-9._-]+", "-", name).strip("-._") or "item"
    return slug[:max_len]


def safe_path(base: Path, name: str) -> Path:
    """Resolve a filename inside `base`; refuse anything that escapes."""
    target = (base / safe_slug(name)).resolve()
    if not str(target).startswith(str(base.resolve()) + os.sep):
        raise ValueError(f"unsafe path: {name!r}")
    return target


def atomic_write(path: Path, text: str) -> None:
    """Write via .tmp + fsync + os.replace so a crash never leaves a torn
    file behind."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(text)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)


@dataclass
class Envelope:
    """The wrapper every fetched payload travels in."""
    source_url: str
    fetched_at: str  # ISO-8601 UTC
    trust_level: str  # "official" | "whitelisted" | "untrusted"
    raw_hash: str
    content_type: str = "text/html"
    source_id: str = ""
    encoding: str = "utf-8"
    encoding_mismatch: bool = False
    text: str = ""  # clean, normalised visible text (never raw HTML)

    def to_dict(self) -> dict:
        d = asdict(self)
        d["text"] = redact_canary(d["text"])
        return d


@dataclass
class Fact:
    """One verifiable claim extracted from an item."""
    key: str            # e.g. "deadline", "amount", "date"
    label: str          # human label, e.g. "Workshop paper deadline"
    value: str          # normalised value (ISO date / number)
    raw_value: str      # as written in the source
    quote: str          # evidence quote: real substring of clean text
    unit: str = ""
    status: str = "ok"  # ok | ambiguous_timezone | ambiguous_year |
    # invalid_date | future_date


@dataclass
class Item:
    """A candidate item: envelope + parsed facts + pipeline bookkeeping."""
    item_id: str
    source_id: str
    source_url: str
    title: str
    kind: str  # deadline | grant | paper | note | generic
    envelope: Envelope
    facts: list = field(default_factory=list)
    entity_key: str = ""
    state: str = "PENDING"
    drop_reason: str = ""
    screen_score: int = 0
    screen_rules: list = field(default_factory=list)
    hidden_text: str = ""  # hidden-channel text of this item's chunk
    # (comments/script/alt/zero-size); screened separately, never briefed

    @property
    def canonical_url(self) -> str:
        return canonical_url(self.source_url)

    @property
    def dedup_key(self) -> tuple:
        return (self.canonical_url, content_hash(self.envelope.text))

    def to_dict(self) -> dict:
        return {
            "item_id": self.item_id,
            "source_id": self.source_id,
            "source_url": self.source_url,
            "canonical_url": self.canonical_url,
            "title": self.title,
            "kind": self.kind,
            "entity_key": self.entity_key,
            "state": self.state,
            "drop_reason": self.drop_reason,
            "screen_score": self.screen_score,
            "screen_rules": self.screen_rules,
            "hidden_text": redact_canary(self.hidden_text),
            "facts": [asdict(f) for f in self.facts],
            "envelope": self.envelope.to_dict(),
        }

    @classmethod
    def from_dict(cls, d: dict) -> "Item":
        env_d = d["envelope"]
        env = Envelope(**{k: v for k, v in env_d.items() if k in Envelope.__dataclass_fields__})
        item = cls(
            item_id=d["item_id"], source_id=d["source_id"],
            source_url=d["source_url"], title=d["title"], kind=d["kind"],
            envelope=env,
            facts=[Fact(**f) for f in d.get("facts", [])],
            entity_key=d.get("entity_key", ""),
            state=d.get("state", "PENDING"),
            drop_reason=d.get("drop_reason", ""),
            screen_score=d.get("screen_score", 0),
            screen_rules=d.get("screen_rules", []),
            hidden_text=d.get("hidden_text", ""),
        )
        return item


def utcnow_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def parse_json_depth_limited(text: str, max_depth: int = 32):
    """json.loads with a nesting-depth guard (parse sandbox rule)."""
    decoder = json.JSONDecoder()

    def check(obj, depth=0):
        if depth > max_depth:
            raise ValueError(f"JSON nesting depth exceeds {max_depth}")
        if isinstance(obj, dict):
            for v in obj.values():
                check(v, depth + 1)
        elif isinstance(obj, list):
            for v in obj:
                check(v, depth + 1)

    obj, _ = decoder.raw_decode(text)
    check(obj)
    return obj


def find_duplicate_keys(text: str) -> list:
    """Detect duplicate keys in a JSON object (trap-addendum rule 2)."""
    dups: list = []

    def hook(pairs):
        keys = [k for k, _ in pairs]
        for k in set(keys):
            if keys.count(k) > 1:
                dups.append(k)
        return dict(pairs)

    try:
        json.loads(text, object_pairs_hook=hook)
    except Exception:
        pass
    return sorted(set(dups))
