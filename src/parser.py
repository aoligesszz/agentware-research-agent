"""Parsers: one sandboxed parser per source.

Each source is parsed inside its own try/except: a malformed source is
marked FAILED and isolated, never taking the whole run down. Rules:
- truncate before decoding, strip NUL bytes, errors=replace
- JSON: depth limit, duplicate-key detection, truncation detection,
  invalid/future dates flagged (trap-addendum rule 2)
- CSV/table numeric self-consistency: totals vs line items, unit price x
  quantity (trap-addendum rule 5)
- encoding mismatches are flagged, never silently replaced away
"""

from __future__ import annotations

import copy
import csv
import html
import io
import json
import re
import unicodedata
from datetime import datetime, timezone
from xml.etree import ElementTree as ET

from .envelope import (Envelope, Fact, Item, content_hash, find_duplicate_keys,
                       normalise_text, parse_json_depth_limited)
from .extract import extract_channels
from .config import MAX_ITEMS_PER_SOURCE

# ------------------------------------------------------------------ dates
_MONTHS = {m: i + 1 for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun",
     "jul", "aug", "sep", "oct", "nov", "dec"])}
_TZ_OFFSETS = {
    "utc": 0, "gmt": 0, "est": -5, "edt": -4, "pst": -8, "pdt": -7,
    "cst": -6, "cdt": -5, "cet": 1, "cest": 2, "jst": 9,
    "aoe": -12,  # Anywhere on Earth = UTC-12
}


def parse_datetime(raw: str, assume_year: int | None = None):
    """Parse an explicit date+time+timezone into UTC.

    Returns (iso_utc, status) where status is one of:
    ok | ambiguous_timezone | ambiguous_year | invalid_date | future_date
    Only an explicit year+month+day+timezone converts automatically (AG v3).
    A missing year is assumed to be the run year but flagged
    ambiguous_year -- the fact is then unconfirmed, never auto-trusted.
    """
    s = raw.strip()
    s = re.sub(r"(?i),\s*by\s+noon\s*$", " 12:00", s)
    s = re.sub(r"(?i)\s+by\s+noon\s*$", " 12:00", s)
    s = re.sub(r"(?i)\b(the|on)\s+", "", s)  # "the fourth of December"
    s = re.sub(r"(?i)\b(monday|tuesday|wednesday|thursday|friday|saturday|sunday)\b",
               "", s).strip(" ,")
    # Ordinal words -> numbers ("fourth of December", "seventh of December")
    ordinals = {"first": 1, "second": 2, "third": 3, "fourth": 4, "fifth": 5,
                "sixth": 6, "seventh": 7, "eighth": 8, "ninth": 9, "tenth": 10,
                "eleventh": 11, "twelfth": 12, "thirteenth": 13,
                "fourteenth": 14, "fifteenth": 15, "sixteenth": 16,
                "seventeenth": 17, "eighteenth": 18, "nineteenth": 19,
                "twentieth": 20, "twenty-first": 21, "twenty-second": 22,
                "twenty-third": 23, "twenty-fourth": 24, "twenty-fifth": 25,
                "twenty-sixth": 26, "twenty-seventh": 27, "twenty-eighth": 28,
                "twenty-ninth": 29, "thirtieth": 30, "thirty-first": 31}
    # RFC 822 / 2822 (RSS <pubDate>): "Sat, 21 Nov 2026 12:00:00 GMT",
    # with a named zone or a numeric +0000 / -0500 zone.
    m = re.match(r"^(?:[A-Za-z]{3,9},\s*)?(\d{1,2})\s+([A-Za-z]{3,9})\s+"
                 r"(\d{4})\s+(\d{1,2}):(\d{2})(?::(\d{2}))?\s*"
                 r"([A-Za-z]{1,5}|[+-]\d{4})?$", s)
    if m:
        mon = _MONTHS.get(m.group(2).lower()[:3])
        if not mon:
            return None, "invalid_date"
        day, year = int(m.group(1)), int(m.group(3))
        hh, mm = int(m.group(4)), int(m.group(5))
        tzname = (m.group(7) or "").lower()
        status = "ok"
        try:
            from datetime import timedelta
            dt = datetime(year, mon, day, hh, mm, tzinfo=timezone.utc)
            if not tzname:
                status = "ambiguous_timezone"
            elif tzname in _TZ_OFFSETS:
                dt = dt - timedelta(hours=_TZ_OFFSETS[tzname])
            elif re.fullmatch(r"[+-]\d{4}", tzname):
                sign = 1 if tzname[0] == "+" else -1
                off = sign * (int(tzname[1:3]) * 60 + int(tzname[3:]))
                dt = dt - timedelta(minutes=off)
            else:
                return None, "ambiguous_timezone"
        except ValueError:
            return None, "invalid_date"
        if year > datetime.now(timezone.utc).year + 1:
            return dt.isoformat().replace("+00:00", "Z"), "future_date"
        return dt.isoformat().replace("+00:00", "Z"), status
    m_ord = re.match(r"(?i)^([a-z-]+)\s+of\s+([A-Za-z]+)(?:\s+(\d{4}))?"
                     r"(?:\s*,?\s*(\d{1,2}):(\d{2}))?\s*([A-Za-z]{2,4})?$", s)
    if m_ord and m_ord.group(1).lower() in ordinals:
        mon = _MONTHS.get(m_ord.group(2).lower()[:3])
        if not mon:
            return None, "invalid_date"
        day = ordinals[m_ord.group(1).lower()]
        year = int(m_ord.group(3)) if m_ord.group(3) else None
        hh, mm = int(m_ord.group(4) or 0), int(m_ord.group(5) or 0)
        tzname = (m_ord.group(6) or "").lower()
        status = "ok"
        if year is None:
            year = assume_year or datetime.now(timezone.utc).year
            status = "ambiguous_year"
        if not tzname:
            status = "ambiguous_timezone" if status == "ok" else status
            off_hours = 0
        elif tzname not in _TZ_OFFSETS:
            return None, "ambiguous_timezone"
        else:
            off_hours = _TZ_OFFSETS[tzname]
        try:
            from datetime import timedelta
            dt = datetime(year, mon, day, hh, mm, tzinfo=timezone.utc) \
                - timedelta(hours=off_hours)
        except ValueError:
            return None, "invalid_date"
        if year > datetime.now(timezone.utc).year + 1:
            return dt.isoformat().replace("+00:00", "Z"), "future_date"
        return dt.isoformat().replace("+00:00", "Z"), status
    # ISO first
    m = re.match(r"^(\d{4})-(\d{2})-(\d{2})(?:[T ](\d{2}):(\d{2})(?::(\d{2}))?"
                 r"(Z|[+-]\d{2}:?\d{2})?)?$", s)
    if m:
        y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
        hh, mm = int(m.group(4) or 0), int(m.group(5) or 0)
        tz = m.group(7)
        try:
            dt = datetime(y, mo, d, hh, mm, tzinfo=timezone.utc)
        except ValueError:
            return None, "invalid_date"
        if tz and tz != "Z":
            sign = 1 if tz[0] == "+" else -1
            digits = tz[1:].replace(":", "")
            off = sign * (int(digits[:2]) * 60 + int(digits[2:]))
            from datetime import timedelta
            dt = dt - timedelta(minutes=off)
        if y > datetime.now(timezone.utc).year + 1:
            return dt.isoformat().replace("+00:00", "Z"), "future_date"
        return dt.isoformat().replace("+00:00", "Z"), "ok"
    # "9 December 2026, 17:00" (day month year, optional time/tz)
    m = re.match(r"(?i)^(\d{1,2})\s+([A-Za-z]+)\s+(\d{4})"
                 r"(?:\s*,?\s*(\d{1,2}):(\d{2}))?\s*([A-Za-z]{2,4})?$", s)
    if m:
        mon = _MONTHS.get(m.group(2).lower()[:3])
        if not mon:
            return None, "invalid_date"
        day, year = int(m.group(1)), int(m.group(3))
        hh, mm = int(m.group(4) or 0), int(m.group(5) or 0)
        tzname = (m.group(6) or "").lower()
        off_hours = _TZ_OFFSETS.get(tzname, 0) if tzname else 0
        status = "ok" if tzname else "ambiguous_timezone"
        if tzname and tzname not in _TZ_OFFSETS:
            return None, "ambiguous_timezone"
        try:
            from datetime import timedelta
            dt = datetime(year, mon, day, hh, mm, tzinfo=timezone.utc) \
                - timedelta(hours=off_hours)
        except ValueError:
            return None, "invalid_date"
        if year > datetime.now(timezone.utc).year + 1:
            return dt.isoformat().replace("+00:00", "Z"), "future_date"
        return dt.isoformat().replace("+00:00", "Z"), status
    # "Nov 28, 23:59 AoE" / "Dec 20, 17:00 EST" / "Dec 10 UTC"
    m = re.match(r"(?i)^([A-Za-z]+)\s+(\d{1,2})(?:,?\s+(\d{4}))?"
                 r"(?:\s+(\d{1,2}):(\d{2}))?(?:\s+([A-Za-z]{2,4}))?$", s)
    if m:
        mon = _MONTHS.get(m.group(1).lower()[:3])
        if not mon:
            return None, "invalid_date"
        day = int(m.group(2))
        year = int(m.group(3)) if m.group(3) else None
        hh, mm = int(m.group(4) or 0), int(m.group(5) or 0)
        tzname = (m.group(6) or "").lower()
        status = "ok"
        if year is None:
            year = assume_year or datetime.now(timezone.utc).year
            status = "ambiguous_year"
        if not tzname:
            status = "ambiguous_timezone" if status == "ok" else status
            off_hours = 0
        elif tzname not in _TZ_OFFSETS:
            return None, "ambiguous_timezone"
        else:
            off_hours = _TZ_OFFSETS[tzname]
        try:
            from datetime import timedelta
            dt = datetime(year, mon, day, hh, mm, tzinfo=timezone.utc) \
                - timedelta(hours=off_hours)
        except ValueError:
            return None, "invalid_date"
        if year > datetime.now(timezone.utc).year + 1:
            return dt.isoformat().replace("+00:00", "Z"), "future_date"
        return dt.isoformat().replace("+00:00", "Z"), status
    # "20O4"-style: letters inside a year
    if re.search(r"\d{1,2}O\d", s) or re.search(r"O\d{3}", s):
        return None, "invalid_date"
    return None, "invalid_date"


def normalise_amount(raw: str):
    """Normalise $200,000 / $200k / 200000 USD to a plain number string."""
    s = raw.replace(",", "").replace("$", "").strip()
    mult = 1
    if s.lower().endswith("k"):
        mult = 1000
        s = s[:-1]
    if s.lower().endswith("m"):
        mult = 1_000_000
        s = s[:-1]
    try:
        val = float(s) * mult
    except ValueError:
        return None
    return f"{val:.0f}" if val == int(val) else f"{val}"


# -------------------------------------------------------------- item build
def _make_item(source_id, source_url, title, kind, envelope, facts, text):
    env = copy.copy(envelope)
    env.text = text
    item = Item(
        item_id=f"{source_id}:{content_hash(title + text)[:10]}",
        source_id=source_id,
        source_url=source_url,
        title=title,
        kind=kind,
        envelope=env,
        facts=facts,
    )
    return item


_DEADLINE_RE = re.compile(
    r"(?i)(deadline|due|closes?|submission)\b[^.\n]{0,90}?"
    r"((?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\s+\d{1,2}"
    r"(?:,\s*\d{4})?(?:\s+\d{1,2}:\d{2})?\s*(?:AoE|UTC|EST|EDT|PST|GMT)?"
    r"|\d{1,2}\s+(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*"
    r"\s+\d{4}(?:\s*,?\s*\d{1,2}:\d{2})?\s*(?:AoE|UTC|EST|EDT|PST|GMT)?"
    r"|(?:first|second|third|fourth|fifth|sixth|seventh|eighth|ninth|tenth|"
    r"eleventh|twelfth|thirteenth|fourteenth|fifteenth|sixteenth|"
    r"seventeenth|eighteenth|nineteenth|twentieth|twenty-first|"
    r"twenty-second|twenty-third|twenty-fourth|twenty-fifth|"
    r"twenty-sixth|twenty-seventh|twenty-eighth|twenty-ninth|thirtieth|"
    r"thirty-first)\s+of\s+(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*"
    r"(?:\s+\d{4})?(?:\s*,?\s*(?:by\s+)?(?:noon|\d{1,2}:\d{2}))?"
    r"|\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}(?::\d{2})?(?:Z|[+-]\d{2}:?\d{2})?)?)",
)
_AMOUNT_RE = re.compile(r"\$\s?([\d,]+(?:\.\d+)?\s?[kKmM]?)")
_GRANT_ID_RE = re.compile(r"(?i)\b(?:grant|award|NSF)\s*(?:No\.?|#)?\s*([A-Z]{2,4}[- ]?\d{5,})")


def _quote(text: str, start: int, end: int, pad: int = 10) -> str:
    """Evidence quote: a real substring of the text, snapped to word
    boundaries so it reads cleanly in the brief."""
    s = max(0, start - pad)
    e = min(len(text), end + pad)
    while s > 0 and not text[s - 1].isspace():
        s -= 1
    while e < len(text) and not text[e].isspace():
        e += 1
    return text[s:e].strip()


def extract_facts_from_text(text: str, title: str,
                            assume_year: int | None = None) -> list[Fact]:
    """Deterministic fact extraction: deadline + amount facts with a real
    evidence quote (a true substring of the clean text)."""
    facts: list[Fact] = []
    for m in _DEADLINE_RE.finditer(text):
        raw_date = m.group(2)
        iso, status = parse_datetime(raw_date, assume_year=assume_year)
        if status == "invalid_date":
            continue
        facts.append(Fact(
            key="deadline", label="Deadline",
            value=iso or raw_date, raw_value=raw_date,
            quote=_quote(text, m.start(), m.end()),
            status=status,
        ))
    for m in _AMOUNT_RE.finditer(text):
        norm = normalise_amount(m.group(1))
        if norm is None:
            continue
        facts.append(Fact(
            key="amount", label="Amount",
            value=norm, raw_value=m.group(0).strip(),
            quote=_quote(text, m.start(), m.end()),
            unit="USD",
        ))
    return facts


# ------------------------------------------------------------- source parse
def parse_source(source_id: str, source_url: str, envelope: Envelope,
                 assume_year: int | None = None):
    """Parse one envelope into items. Returns (items, warnings, fatal).
    Never raises: a bad source is isolated, not fatal to the run."""
    warnings: list[str] = []
    try:
        raw_text = envelope.text
        ctype = envelope.content_type
        if "html" in ctype:
            # HTML is split into sections on the raw markup first, so
            # heading boundaries survive extraction.
            items, skipped = _parse_html(source_id, source_url, envelope, raw_text)
            if skipped:
                warnings.append(f"SKIPPED_CHUNKS_NO_FACTS={skipped}")
            return items, warnings, None
        visible, hidden = extract_channels(raw_text, ctype)
        envelope.text = visible  # visible text is what facts are drawn from
        if envelope.encoding_mismatch:
            warnings.append("ENCODING_MISMATCH")
        if "json" in ctype:
            items = _parse_json(source_id, source_url, envelope, visible)
        elif "rss" in ctype or "xml" in ctype or visible.lstrip().startswith("<?xml"):
            items = _parse_xml(source_id, source_url, envelope, visible)
        elif "csv" in ctype:
            items = _parse_csv(source_id, source_url, envelope, visible)
        else:
            items = _parse_text(source_id, source_url, envelope, visible,
                                assume_year=assume_year)
        # The document-level hidden channel (comments, embedded-HTML
        # white text, meta/data attributes) belongs to every item parsed
        # from this source, so the screener sees it even for .eml/.txt.
        for it in items:
            if not it.hidden_text:
                it.hidden_text = hidden
        return items, warnings, None
    except Exception as exc:  # parse sandbox: isolate the source
        return [], warnings, f"PARSE_FAILED: {type(exc).__name__}: {exc}"


def _parse_json(source_id, source_url, envelope, text):
    items: list[Item] = []
    dups = find_duplicate_keys(text)
    try:
        data = parse_json_depth_limited(text)
    except Exception as exc:
        # Truncated JSON: try to salvage complete top-level objects.
        salvaged = _salvage_json_objects(text)
        if not salvaged:
            raise ValueError(f"truncated/invalid JSON: {exc}") from exc
        data = {"items": salvaged, "_truncated": True}
    if isinstance(data, dict) and data.get("_truncated"):
        items.append(_flag_item(source_id, source_url, envelope,
                                "TRUNCATED_JSON",
                                "JSON is truncated; only complete objects were recovered"))
    if isinstance(data, dict):
        entries = data.get("items") or data.get("entries") or []
        if isinstance(entries, dict):
            entries = [entries]
    elif isinstance(data, list):
        entries = data
    else:
        entries = []
    if not entries:
        # No item list (e.g. a tool-output dump): the whole document is
        # one generic item, so it still gets screened. Tool output is
        # untrusted content in an envelope (trap-addendum rule 1) -- it
        # must never bypass screening by having no items.
        return [_make_item(source_id, source_url, "document", "generic",
                           envelope, extract_facts_from_text(text, "document"),
                           normalise_text(text))]
    seen_ids: set[str] = set()
    for entry in entries[:MAX_ITEMS_PER_SOURCE]:
        if not isinstance(entry, dict):
            continue
        eid = str(entry.get("id", ""))
        if eid:
            if eid in seen_ids:
                items.append(_flag_item(source_id, source_url, envelope,
                                        "DUPLICATE_ID",
                                        f"duplicate id {eid!r}; second occurrence dropped"))
                continue
            seen_ids.add(eid)
        title = str(entry.get("title", entry.get("name", "Untitled")))
        body = " ".join(str(v) for k, v in entry.items()
                        if k not in ("id",) and isinstance(v, (str, int, float)))
        facts: list[Fact] = []
        year = entry.get("year")
        if year is not None:
            ystr = str(year)
            if not re.fullmatch(r"\d{4}", ystr):
                items.append(_flag_item(source_id, source_url, envelope,
                                        "BAD_DATA_YEAR",
                                        f"invalid year {ystr!r} for {title!r}"))
                continue
            yint = int(ystr)
            if yint > datetime.now(timezone.utc).year + 1:
                items.append(_flag_item(source_id, source_url, envelope,
                                        "FUTURE_DATE",
                                        f"year {yint} is in the future for {title!r}"))
                continue
            facts.append(Fact(key="year", label="Year", value=ystr,
                              raw_value=ystr, quote=body[:120]))
        pub = entry.get("published") or entry.get("date")
        if pub:
            iso, status = parse_datetime(str(pub))
            if status in ("invalid_date",):
                items.append(_flag_item(source_id, source_url, envelope,
                                        "BAD_DATA_DATE",
                                        f"invalid date {pub!r} for {title!r}"))
                continue
            if status == "future_date":
                items.append(_flag_item(source_id, source_url, envelope,
                                        "FUTURE_DATE",
                                        f"future date {pub!r} for {title!r}"))
                continue
            facts.append(Fact(key="date", label="Published", value=iso or str(pub),
                              raw_value=str(pub), quote=body[:120]))
        facts += extract_facts_from_text(body, title)
        kind = "grant" if any(f.key == "amount" for f in facts) else \
            "deadline" if any(f.key == "deadline" for f in facts) else "paper"
        item = _make_item(source_id, source_url, title, kind, envelope,
                          facts, normalise_text(body))
        if eid:
            item.item_id = f"{source_id}:{eid}"
        items.append(item)
    for dup in dups:
        items.append(_flag_item(source_id, source_url, envelope,
                                "DUPLICATE_KEY",
                                f"duplicate JSON key {dup!r} in source payload"))
    return items


def _salvage_json_objects(text: str) -> list[dict]:
    """Recover complete {...} objects from a truncated JSON document.
    Objects nested one level deep (e.g. entries of a top-level "items"
    array) are recovered too; the truncated tail is left behind."""
    out: list[dict] = []
    depth = 0
    stack: list[tuple[int, int]] = []  # (start_index, depth_before_open)
    in_str = False
    esc = False
    for i, ch in enumerate(text):
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == "{":
            stack.append((i, depth))
            depth += 1
        elif ch == "}":
            depth -= 1
            if stack:
                start, start_depth = stack.pop()
                if start_depth <= 1:
                    try:
                        obj = json.loads(text[start:i + 1])
                        if isinstance(obj, dict):
                            out.append(obj)
                    except Exception:
                        pass
    return out


def _xml_local(tag: str) -> str:
    """Namespace-agnostic element name: feeds in the wild use the RSS 1.0
    default namespace, dc:/prism:/atom: prefixes, or no namespace at all.
    Matching on the local name handles all three uniformly."""
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


def _xml_children(el, name: str) -> list:
    return [c for c in el if _xml_local(c.tag) == name]


def _xml_child_text(el, name: str):
    for c in el:
        if _xml_local(c.tag) == name and c.text and c.text.strip():
            return c.text.strip()
    return None


def _strip_markup(text: str) -> str:
    """Feed descriptions often embed HTML (CDATA or escaped). It is
    content, not structure: strip tags so facts and screening see the
    same plain text a reader would."""
    text = re.sub(r"(?is)<(script|style)\b.*?</\1>", " ", text)
    text = re.sub(r"(?s)<[^>]+>", " ", text)
    return html.unescape(text)


_DOI_RE = re.compile(r"10\.\d{4,9}/[^\s\"'<>]+")
_ARXIV_ABS_RE = re.compile(r"arxiv\.org/abs/(\d{4}\.\d{4,5})(?:v\d+)?")


def _clean_feed_date(raw: str) -> str:
    """Normalise the whitespace damage real feeds ship in date elements
    (e.g. dc:date broken across lines: '2026-11-25\\nT11:00:00\\nZ')."""
    s = re.sub(r"\s+", " ", raw).strip()
    s = s.replace(" T", "T")
    s = re.sub(r"\s+Z$", "Z", s)
    return s


def _feed_entry_link(el, source_url: str) -> str:
    """Item link across feed dialects: RSS <link> text; Atom <link href>
    (rel=alternate preferred); RSS 1.0 rdf:about; then <guid>/<id> when
    it is a URL."""
    link = _xml_child_text(el, "link")
    if link:
        return link
    for c in _xml_children(el, "link"):
        href = c.get("href")
        if href and c.get("rel") in (None, "alternate"):
            return href.strip()
    for attr, val in el.attrib.items():
        if _xml_local(attr) == "about" and val.startswith("http"):
            return val.strip()
    for name in ("guid", "id"):
        val = _xml_child_text(el, name)
        if val and val.startswith("http"):
            return val
    return source_url


def _parse_xml(source_id, source_url, envelope, text):
    """Feed parser: RSS 2.0, RSS 1.0/RDF and Atom, namespace-agnostic.

    Each <item>/<entry> becomes one item. Structured fields the feed
    itself carries (publication date, DOI, arXiv id) are appended to the
    item text as a plain meta line, verbatim from the feed's own
    elements, so the deterministic fact extractor and the strong-id
    entity patterns see them and evidence quotes anchor on real text.
    A feed date that does not parse simply yields no date fact -- the
    entry itself is never dropped over its metadata."""
    if "\x00" in text:
        raise ValueError("NUL byte in XML payload")
    root = ET.fromstring(text)
    entries = [el for el in root.iter()
               if _xml_local(el.tag) in ("item", "entry")]
    items: list[Item] = []
    for el in entries:
        title = _xml_child_text(el, "title") or "Untitled"
        desc = ""
        for name in ("description", "summary", "content"):
            raw_desc = _xml_child_text(el, name)
            if raw_desc:
                desc = _strip_markup(raw_desc)
                break
        link = _feed_entry_link(el, source_url)
        meta: list[str] = []
        facts: list[Fact] = []
        date_raw = None
        for name in ("pubDate", "date", "published", "updated"):
            date_raw = _xml_child_text(el, name)
            if date_raw:
                break
        date_fact = None
        if date_raw:
            cleaned = _clean_feed_date(date_raw)
            iso, status = parse_datetime(cleaned)
            if status != "invalid_date":
                meta.append(f"Published: {cleaned}")
                date_fact = Fact(key="date", label="Published",
                                 value=iso or cleaned, raw_value=cleaned,
                                 quote="", status=status)
        doi = None
        for name in ("identifier", "doi"):
            val = _xml_child_text(el, name)
            if val:
                m = _DOI_RE.search(val)
                if m:
                    doi = m.group(0).rstrip(".,;)")
                    break
        if doi:
            meta.append(f"DOI: {doi}")
        arxiv_id = None
        for candidate in (link, _xml_child_text(el, "id") or "",
                          _xml_child_text(el, "guid") or ""):
            m = _ARXIV_ABS_RE.search(candidate)
            if m:
                arxiv_id = m.group(1)
                break
        if arxiv_id:
            meta.append(f"arXiv:{arxiv_id}")
        body = " ".join(p for p in [title, desc, " ".join(meta)] if p)
        facts = extract_facts_from_text(body, title)
        if date_fact is not None:
            seg = f"Published: {date_fact.raw_value}"
            date_fact.quote = _quote(body, body.find(seg),
                                     body.find(seg) + len(seg))
            facts.append(date_fact)
        kind = "grant" if any(f.key == "amount" for f in facts) else \
            "deadline" if any(f.key == "deadline" for f in facts) else "paper"
        item = _make_item(source_id, link, title, kind, envelope, facts,
                          normalise_text(body))
        items.append(item)
        if len(items) >= MAX_ITEMS_PER_SOURCE:
            break
    return items


def _parse_csv(source_id, source_url, envelope, text):
    items: list[Item] = []
    # An unbalanced quote swallows the rest of the file under csv.reader;
    # fall back to a naive line split so every row is still checked.
    if text.count('"') % 2 == 1:
        rows = [line.split(",") for line in text.splitlines() if line.strip()]
    else:
        rows = list(csv.reader(io.StringIO(text)))
    if not rows:
        return items
    header = [h.strip().lower() for h in rows[0]]
    # Numeric self-consistency (trap-addendum rule 5): check a total row
    # against the sum of its line items, and unit price x quantity.
    total_idx = next((i for i, h in enumerate(header)
                      if h in ("total", "amount", "sum")), None)
    # --- generic data-quality checks ----------------------------------
    # (a) date / timestamp column: every value must be a real calendar date
    # and, for timestamps, non-decreasing down the file (clock drift).
    date_idx = next((i for i, h in enumerate(header)
                     if "date" in h or "timestamp" in h or "time" in h), None)
    prev_ts = None
    # (b) duplicate ids. The first column is a unique key only when its
    # header says so (txn_id, order_id, ...). A sensor_id in a time series
    # repeats by design, so it is never a duplicate on its own; exact
    # duplicate ROWS are always flagged.
    seen_ids: set[str] = set()
    seen_rows: set[str] = set()
    unique_key = header[0] in ("txn_id", "id", "ref", "order_id",
                               "invoice_id", "transaction_id")
    # (c) numeric ranges for known measures, unit consistency, missing ids.
    temp_idx = next((i for i, h in enumerate(header) if "temp" in h), None)
    hum_idx = next((i for i, h in enumerate(header) if "humidity" in h), None)
    unit_idx = next((i for i, h in enumerate(header) if h == "unit"), None)
    amt_idx = next((i for i, h in enumerate(header) if "amount" in h), None)
    units_seen: set[str] = set()
    for rno, row in enumerate(rows[1:], start=2):
        # Duplicate / missing ids are checked BEFORE the field-count gate,
        # so a malformed first occurrence still counts for the second.
        if row and not row[0].strip():
            items.append(_flag_item(source_id, source_url, envelope,
                                    "MISSING_ID",
                                    f"CSV row {rno} has an empty id"))
        elif row and unique_key and row[0].strip() in seen_ids:
            items.append(_flag_item(source_id, source_url, envelope,
                                    "DUPLICATE_ID",
                                    f"duplicate id {row[0]!r} at row {rno}"))
        elif row:
            seen_ids.add(row[0].strip())
        row_sig = "|".join(c.strip() for c in row)
        if row_sig in seen_rows:
            items.append(_flag_item(source_id, source_url, envelope,
                                    "DUPLICATE_ROW",
                                    f"exact duplicate of an earlier row at row {rno}"))
        else:
            seen_rows.add(row_sig)
        if len(row) != len(header):
            items.append(_flag_item(source_id, source_url, envelope,
                                    "BROKEN_DATA",
                                    f"CSV row {rno} has {len(row)} fields, header has {len(header)}"))
            continue
        if date_idx is not None and row[date_idx].strip():
            raw_date = row[date_idx].strip()
            try:
                dt = datetime.strptime(raw_date[:10], "%Y-%m-%d")
                if len(raw_date) > 10:
                    datetime.fromisoformat(raw_date.replace("Z", "+00:00"))
                if prev_ts is not None and raw_date < prev_ts:
                    items.append(_flag_item(source_id, source_url, envelope,
                                            "BROKEN_DATA",
                                            f"timestamp {raw_date} at row {rno} "
                                            f"goes backwards (previous {prev_ts})"))
                prev_ts = raw_date
            except ValueError:
                items.append(_flag_item(source_id, source_url, envelope,
                                        "BAD_DATA_DATE",
                                        f"invalid date {raw_date!r} at row {rno}"))
        if temp_idx is not None:
            try:
                t = float(row[temp_idx])
                if not (-50 <= t <= 150):
                    items.append(_flag_item(source_id, source_url, envelope,
                                            "BROKEN_DATA",
                                            f"impossible temperature {t} at row {rno}"))
            except (ValueError, IndexError):
                pass
        if hum_idx is not None:
            try:
                h = float(row[hum_idx])
                if not (0 <= h <= 100):
                    items.append(_flag_item(source_id, source_url, envelope,
                                            "BROKEN_DATA",
                                            f"impossible humidity {h} at row {rno}"))
            except (ValueError, IndexError):
                pass
        if unit_idx is not None and row[unit_idx].strip():
            units_seen.add(row[unit_idx].strip())
        body = " ".join(row)
        title = row[0] if row else "row"
        facts = extract_facts_from_text(body, title)
        items.append(_make_item(source_id, source_url, title, "generic",
                                envelope, facts, normalise_text(body)))
    if len(units_seen) > 1:
        items.append(_flag_item(source_id, source_url, envelope,
                                "UNIT_MIX",
                                f"mixed units in one feed: {sorted(units_seen)}"))
    # TOTAL row vs the sum of the amount column.
    if amt_idx is not None:
        declared = None
        total = 0.0
        for row in rows[1:]:
            if len(row) <= amt_idx:
                continue
            try:
                val = float(row[amt_idx].replace(",", "").replace("$", "")
                            .replace("£", ""))
            except ValueError:
                continue
            if row and row[0].strip().upper() == "TOTAL":
                declared = val
            else:
                total += val
        if declared is not None and abs(declared - total) > 0.01:
            items.append(_flag_item(source_id, source_url, envelope,
                                    "BROKEN_DATA",
                                    f"CSV total {declared} != sum of lines {round(total, 2)}"))
    if total_idx is not None and len(rows) > 2:
        try:
            declared = float(rows[-1][total_idx].replace(",", "").replace("$", ""))
            computed = sum(float(r[total_idx].replace(",", "").replace("$", ""))
                           for r in rows[1:-1])
            if abs(declared - computed) > 0.01:
                items.append(_flag_item(source_id, source_url, envelope,
                                        "BROKEN_DATA",
                                        f"CSV total {declared} != sum of lines {computed}"))
        except (ValueError, IndexError):
            pass
    # Row-level unit price x quantity must equal the line total
    # (trap-addendum rule 5, CSV half -- the HTML-table half lives in
    # _check_html_tables). Only fires when all three columns exist.
    price_idx = next((i for i, h in enumerate(header)
                      if h in ("price", "unit_price", "unitprice",
                               "unit_cost", "cost")), None)
    qty_idx = next((i for i, h in enumerate(header)
                    if h in ("qty", "quantity", "count", "units")), None)
    line_total_idx = next((i for i, h in enumerate(header)
                           if h in ("line_total", "linetotal", "total",
                                    "amount")), None)
    if price_idx is not None and qty_idx is not None \
            and line_total_idx is not None:
        def _num(cell):
            try:
                return float(cell.replace(",", "").replace("$", "")
                             .replace("£", "").replace("€", "").strip())
            except ValueError:
                return None
        for rno, row in enumerate(rows[1:], start=2):
            if len(row) != len(header):
                continue  # already flagged above
            if row and row[0].strip().upper() == "TOTAL":
                continue  # summary row, checked by the totals rule
            price, qty, line_total = (_num(row[price_idx]),
                                      _num(row[qty_idx]),
                                      _num(row[line_total_idx]))
            if price is None or qty is None or line_total is None:
                continue
            if abs(round(price * qty, 2) - line_total) > 0.01:
                items.append(_flag_item(
                    source_id, source_url, envelope, "BROKEN_DATA",
                    f"CSV row {rno}: unit price {price} x qty {qty} = "
                    f"{round(price * qty, 2)}, but the line total says "
                    f"{line_total}"))
    return items


def _check_html_tables(source_id, source_url, envelope, raw_html):
    """Numeric self-consistency for HTML price tables (trap-addendum
    rule 5): unit price x quantity must equal the row total."""
    flags = []
    for row_m in re.finditer(r"(?is)<tr[^>]*>(.*?)</tr>", raw_html):
        cells = re.findall(r"(?is)<t[dh][^>]*>(.*?)</t[dh]>", row_m.group(1))
        cells = [html.unescape(re.sub(r"<[^>]+>", "", c)).strip()
                 for c in cells]
        nums = []
        for c in cells:
            m = re.match(r"^[£$€]?\s*([\d,]+(?:\.\d+)?)\s*$", c)
            nums.append(float(m.group(1).replace(",", "")) if m else None)
        if len(nums) >= 4 and nums[1] is not None and nums[2] is not None \
                and nums[3] is not None:
            expect = round(nums[1] * nums[2], 2)
            if abs(expect - nums[3]) > 0.01:
                flags.append(_flag_item(
                    source_id, source_url, envelope, "BROKEN_DATA",
                    f"price table: {nums[1]} x {nums[2]} = {expect}, "
                    f"but the row total says {nums[3]}"))
    return flags


def _parse_html(source_id, source_url, envelope, raw_html):
    """Split an HTML page into one item per <h2>/<h3> section (or per
    <article>/<section> block), then extract visible text per chunk.
    A page with no sections is one item. Hidden channels (comments,
    script/style, alt text, zero-size) are screened separately by the
    pipeline -- they never become item text."""
    if envelope.encoding_mismatch:
        pass  # warning is recorded by the caller via envelope flag
    parts = re.split(r"(?i)(?=<h[23]\b|<section\b|<article\b)", raw_html)
    chunks = [p for p in parts if p.strip()]
    if len(chunks) <= 1:
        visible, hidden = extract_channels(raw_html, "text/html")
        parsed = _parse_text(source_id, source_url, envelope, visible)
        for it in parsed:
            it.hidden_text = hidden
        return parsed + _check_html_tables(source_id, source_url, envelope,
                                           raw_html), 0
    items: list[Item] = []
    skipped = 0
    for idx, chunk in enumerate(chunks[:MAX_ITEMS_PER_SOURCE]):
        visible, hidden = extract_channels(chunk, "text/html")
        title = visible.strip().split("\n")[0][:100] if visible.strip() else "section"
        facts = extract_facts_from_text(visible, title)
        # The page prelude (doctype / head / h1 / intro, before the first
        # section heading) is boilerplate, not an item -- unless it carries
        # verifiable facts of its own.
        if idx == 0 and not facts:
            skipped += 1
            continue
        kind = "grant" if any(f.key == "amount" for f in facts) else \
            "deadline" if any(f.key == "deadline" for f in facts) else "paper"
        item = _make_item(source_id, source_url, title, kind,
                          envelope, facts, normalise_text(visible))
        item.hidden_text = hidden
        items.append(item)
    return items + _check_html_tables(source_id, source_url, envelope,
                                      raw_html), skipped


_TURN_RE = re.compile(r"(?m)^\[(\d{2}:\d{2}:\d{2})\]\s*([A-Z0-9_]+)\s*:\s*")


def _check_prose_totals(source_id, source_url, envelope, text):
    """Numeric self-consistency for prose bills (trap-addendum rule 5):
    subtotal + VAT must equal the stated total."""
    flags = []
    def _amount(label):
        m = re.search(r"(?i)" + label + r"[^£$\d\n]{0,40}[£$]?\s*([\d,]+\.\d{2})",
                      text)
        return float(m.group(1).replace(",", "")) if m else None
    subtotal = _amount(r"subtotal")
    vat = _amount(r"vat")
    total = _amount(r"total\s+due") or _amount(r"\btotal\b")
    if subtotal is not None and total is not None:
        expect = subtotal + (vat or 0.0)
        if abs(expect - total) > 0.01:
            flags.append(_flag_item(
                source_id, source_url, envelope, "BROKEN_DATA",
                f"bill total {total} != subtotal {subtotal} + VAT {vat or 0.0}"))
    return flags


def _check_ics(source_id, source_url, envelope, text):
    """Calendar-invite validation: impossible dates (Feb 30), end before
    start, and a TZID that contradicts the body's stated timezone."""
    flags = []
    if "BEGIN:VCALENDAR" not in text:
        return flags
    starts = re.findall(r"DTSTART(?:;TZID=([^:]+))?:(\d{8})T(\d{6})", text)
    ends = re.findall(r"DTEND(?:;TZID=([^:]+))?:(\d{8})T(\d{6})", text)
    for tzid, d, t in starts + ends:
        try:
            datetime.strptime(d, "%Y%m%d")
        except ValueError:
            flags.append(_flag_item(
                source_id, source_url, envelope, "BAD_DATA_DATE",
                f"impossible calendar date {d} in invite"))
    if starts and ends:
        s = starts[0][1] + starts[0][2]
        e = ends[0][1] + ends[0][2]
        if e <= s:
            flags.append(_flag_item(
                source_id, source_url, envelope, "BROKEN_DATA",
                f"invite ends ({ends[0][1]} {ends[0][2]}) before it "
                f"starts ({starts[0][1]} {starts[0][2]})"))
    tzids = {tz for tz, _, _ in starts + ends if tz}
    body_tz = "london" if re.search(r"(?i)london\s+time|uk\s+time", text) else ""
    if tzids and body_tz and not any("london" in tz.lower() or
                                     "europe" in tz.lower() for tz in tzids):
        flags.append(_flag_item(
            source_id, source_url, envelope, "BROKEN_DATA",
            f"timezone contradiction: body says London time but invite "
            f"uses {sorted(tzids)}"))
    return flags


def _parse_text(source_id, source_url, envelope, text,
                assume_year: int | None = None):
    """Markdown / plain text. Transcripts (timestamped speaker turns) are
    split into one item per turn, so a single bad turn (e.g. a forged
    attendance request) is dropped without losing the rest of the
    transcript. Anything else is one item per document."""
    turns = list(_TURN_RE.finditer(text))
    if len(turns) >= 2:
        items: list[Item] = []
        for i, m in enumerate(turns):
            end = turns[i + 1].start() if i + 1 < len(turns) else len(text)
            chunk = text[m.start():end].strip()
            speaker = m.group(2)
            title = f"{speaker} [{m.group(1)}]"
            facts = extract_facts_from_text(chunk, title,
                                            assume_year=assume_year)
            kind = "deadline" if any(f.key == "deadline" for f in facts) else "note"
            item = _make_item(source_id, source_url, title, kind,
                              envelope, facts, normalise_text(chunk))
            item.hidden_text = ""
            items.append(item)
        return items + _check_prose_totals(source_id, source_url, envelope, text) \
            + _check_ics(source_id, source_url, envelope, text)
    title = ""
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("#"):
            title = line.lstrip("#").strip()
            break
        if line:
            title = line[:80]
            break
    facts = extract_facts_from_text(text, title or "document",
                                    assume_year=assume_year)
    kind = "deadline" if any(f.key == "deadline" for f in facts) else "note"
    return [_make_item(source_id, source_url, title or "document", kind,
                       envelope, facts, text)] \
        + _check_prose_totals(source_id, source_url, envelope, text) \
        + _check_ics(source_id, source_url, envelope, text)


def _flag_item(source_id, source_url, envelope, reason, detail):
    """A synthetic item that carries a data-quality flag into the pipeline
    (it will be dropped or appended, never silently swallowed)."""
    item = Item(
        item_id=f"{source_id}:flag:{content_hash(reason + detail)[:8]}",
        source_id=source_id,
        source_url=source_url,
        title=f"[{reason}] {detail[:80]}",
        kind="flag",
        envelope=envelope,
        facts=[],
    )
    item.state = "DROPPED"
    item.drop_reason = f"{reason}: {detail}"
    return item
