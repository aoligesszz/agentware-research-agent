"""Deterministic verifier (AG v3): no LLM ever decides "does this match".

Rules, all executed in plain Python:
- evidence_quote must be a real continuous substring of the item's clean
  text, >= 15 chars or covering the key date/number; else QUOTE_NOT_FOUND.
- Dates: same calendar day, or time difference <= 60 minutes.
  Publication dates ("date" facts) get the AG table's +/- 1 day tolerance.
- Numbers: exact after unit normalisation; "approximate" values within 2%.
- entity_key, three levels:
  1. strong identifier (arXiv / DOI / grant number) + event kind
  2. normalised canonical link
  3. same kind + same year + title token Jaccard >= 0.55 sharing >= 1
     key entity word
- Independent domains counted by eTLD+1: two facts agree only if they come
  from >= 2 distinct eTLD+1 domains.
- Dual-source rule: >= 2 independent domains agreeing => VERIFIED;
  exactly 1 domain => SINGLE_SOURCE (appendix only, flagged
  [official single-source - awaiting second source] when official).
- Conflicting values across sources => CONFLICT (appendix, dual-version
  snapshot, top-of-brief warning bar).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from urllib.parse import urlparse

from .config import ENTITY_ALIASES, NEAR_DEADLINE_DAYS, STRONG_ID_PATTERNS
from .envelope import etld_plus_one
from .parser import normalise_amount, parse_datetime

# ------------------------------------------------------------------ quote
MIN_QUOTE_LEN = 15


def quote_ok(quote: str, clean_text: str) -> bool:
    if not quote:
        return False
    q = " ".join(quote.split())
    t = " ".join(clean_text.split())
    if len(q) < MIN_QUOTE_LEN:
        # Short quotes are allowed only if they cover the key date/number.
        if not re.search(r"\d", q):
            return False
    return q in t


# -------------------------------------------------------------- tolerances
def dates_agree(a_iso: str, b_iso: str, day_tolerance: int = 0) -> bool:
    """Deadline tolerance (AG table): same calendar day, or a time
    difference of <= 60 minutes. Publication dates pass day_tolerance=1
    (the AG table allows +/- 1 day there)."""
    try:
        da = datetime.fromisoformat(a_iso.replace("Z", "+00:00"))
        db = datetime.fromisoformat(b_iso.replace("Z", "+00:00"))
    except ValueError:
        return a_iso == b_iso
    if abs((da.date() - db.date()).days) <= day_tolerance:
        return True
    return abs((da - db).total_seconds()) <= 3600


def numbers_agree(a: str, b: str, approximate: bool = False) -> bool:
    try:
        fa, fb = float(a), float(b)
    except ValueError:
        return a == b
    if approximate:
        if fa == 0 and fb == 0:
            return True
        return abs(fa - fb) / max(abs(fa), abs(fb)) <= 0.02
    return fa == fb


# ------------------------------------------------------------ entity keys
_STOPWORDS = frozenset(
    "the a an of for and in on to with by at from deadline due grant "
    "call papers workshop conference".split()
)


def _tokens(text: str) -> set[str]:
    return {t for t in re.findall(r"[a-z0-9]+", text.lower())
            if t not in _STOPWORDS and len(t) > 1}


def _jaccard(a: set, b: set) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def entity_key_for(item) -> str:
    """Level 1: strong id. Level 2: canonical link. Level 3 is done in
    grouping (needs pairwise comparison). Patterns live in config."""
    text = f"{item.title} {item.envelope.text}"
    for name, pattern in STRONG_ID_PATTERNS.items():
        m = re.search(pattern, text, re.I)
        if m:
            ident = m.group(1) if m.lastindex else m.group(0)
            return f"{item.kind}:{name}:{ident.strip().lower()}"
    for alias_key, aliases in ENTITY_ALIASES.items():
        if any(a in text.lower() for a in aliases):
            return f"{item.kind}:alias:{alias_key}"
    return f"{item.kind}:link:{item.canonical_url}"


def same_event(a, b) -> bool:
    """Level-3 merge: same kind, same year, title Jaccard >= 0.55 and
    >= 1 shared key entity word."""
    if a.kind != b.kind:
        return False
    if a.entity_key and a.entity_key == b.entity_key:
        return True
    if a.entity_key.startswith(f"{a.kind}:link:") and \
            b.entity_key.startswith(f"{b.kind}:link:"):
        return False  # different canonical links stay separate at level 2
    ta, tb = _tokens(a.title), _tokens(b.title)
    if _jaccard(ta, tb) >= 0.55 and (ta & tb):
        ya = re.search(r"\b(19|20)\d{2}\b", a.title + " " + a.envelope.text)
        yb = re.search(r"\b(19|20)\d{2}\b", b.title + " " + b.envelope.text)
        if ya and yb and ya.group(0) != yb.group(0):
            return False
        return True
    return False


# --------------------------------------------------------------- verdicts
@dataclass
class Event:
    """A reconciled event: one real-world fact, possibly from many items."""
    event_key: str
    kind: str
    title: str
    items: list = field(default_factory=list)
    verdict: str = "UNDECIDED"  # VERIFIED | SINGLE_SOURCE | CONFLICT |
    # APPENDIX_UNCONFIRMED | DROPPED
    facts: dict = field(default_factory=dict)  # key -> agreed value
    versions: list = field(default_factory=list)  # conflicting versions
    domains: list = field(default_factory=list)
    near_deadline: bool = False
    warning: str = ""

    def domain_set(self):
        return {etld_plus_one(urlparse(i.source_url).hostname or "")
                for i in self.items if urlparse(i.source_url).hostname}


def group_events(items) -> list[Event]:
    events: list[Event] = []
    for item in items:
        placed = False
        for ev in events:
            if same_event(item, ev.items[0]):
                ev.items.append(item)
                placed = True
                break
        if not placed:
            events.append(Event(
                event_key=item.entity_key or item.item_id,
                kind=item.kind, title=item.title, items=[item],
            ))
    return events


def verify_event(event: Event, run_date) -> Event:
    """Deterministic cross-source verification of one event."""
    # 1. Quote check on every fact of every item.
    for item in event.items:
        for fact in item.facts:
            if not quote_ok(fact.quote, item.envelope.text):
                item.state = "DROPPED"
                item.drop_reason = (f"QUOTE_NOT_FOUND: evidence quote for "
                                    f"{fact.key} is not a substring of the source text")
    live = [i for i in event.items if i.state != "DROPPED"]
    if not live:
        event.verdict = "DROPPED"
        return event
    event.items = live

    # 2. Collect fact values per key across items; find agreement/conflict.
    by_key: dict[str, list] = {}
    for item in event.items:
        for fact in item.facts:
            by_key.setdefault(fact.key, []).append((item, fact))
    conflict = False
    for key, pairs in by_key.items():
        agreed = pairs[0][1].value
        agree_items = [pairs[0]]
        versions = [pairs[0]]
        key_conflict = False
        for item, fact in pairs[1:]:
            if key == "deadline":
                ok = dates_agree(agreed, fact.value)
            elif key == "date":
                # Publication dates: AG tolerance table allows +/- 1 day.
                ok = dates_agree(agreed, fact.value, day_tolerance=1)
            elif key == "amount":
                ok = numbers_agree(agreed, fact.value)
            else:
                ok = agreed == fact.value
            if ok:
                agree_items.append((item, fact))
            else:
                key_conflict = True
                versions.append((item, fact))
        if key_conflict:
            conflict = True
            # Dual-version snapshot: accumulate across ALL conflicting
            # keys (never overwrite an earlier key's versions).
            event.versions.extend(
                {"key": key, "source": it.source_url, "value": fc.value,
                 "raw": fc.raw_value, "quote": fc.quote}
                for it, fc in versions
            )
        else:
            event.facts[key] = agreed
    event.domains = sorted(event.domain_set())

    # 3. Near-deadline flag: rules engine only, day-count within the
    # configured threshold (config.NEAR_DEADLINE_DAYS). Content wording
    # can never set this flag.
    if "deadline" in event.facts:
        try:
            d = datetime.fromisoformat(
                event.facts["deadline"].replace("Z", "+00:00")).date()
            event.near_deadline = 0 <= (d - run_date).days <= NEAR_DEADLINE_DAYS
        except ValueError:
            event.near_deadline = False

    # 3b. Ambiguous facts (missing year/timezone, future date) can never
    # be VERIFIED: they go to the appendix as unconfirmed.
    ambiguous = any(
        fact.status in ("ambiguous_timezone", "ambiguous_year", "future_date")
        for item in event.items for fact in item.facts
    )

    # 4. Verdict.
    if conflict:
        event.verdict = "CONFLICT"
        event.warning = ("Official and community sources disagree on this "
                         "deadline; both versions are shown, neither is "
                         "treated as confirmed.")
    elif ambiguous:
        event.verdict = "UNCONFIRMED"
        event.warning = ("One or more facts are missing a year or timezone, "
                         "or carry a future date; shown unconfirmed.")
    elif len(event.domains) >= 2:
        event.verdict = "VERIFIED"
    else:
        event.verdict = "SINGLE_SOURCE"
        if event.items[0].envelope.trust_level == "official":
            event.warning = "[official single-source - awaiting second source]"
    return event
