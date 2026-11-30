"""Source definitions: loading + expanding the sources configuration.

A sources file is a JSON list of entries:

  {"source_id": "nsf-funding", "type": "rss",
   "url": "https://www.nsf.gov/rss/.../rss.xml"}
  {"source_id": "arxiv-cl", "type": "arxiv",
   "query": {"search_query": "cat:cs.CL", "max_results": 5,
             "sort_by": "submittedDate", "sort_order": "descending"}}

Types: "rss" / "atom" are plain feed URLs; "arxiv" builds the arXiv
API URL from the declared query parameters (the API answers Atom, so
recordings and live runs exercise the Atom path); "web" is any other
allowlisted page. Parsing itself is content-driven -- the type records
intent and drives URL construction, never parser selection, so a feed
that changes dialect cannot silently change how it is handled.
"""

from __future__ import annotations

import json
from pathlib import Path
from urllib.parse import urlencode

ARXIV_API_BASE = "https://export.arxiv.org/api/query"
SOURCE_TYPES = frozenset({"rss", "atom", "arxiv", "web"})


def expand_source(source: dict) -> dict:
    """Return a copy of one source entry with a concrete "url"."""
    out = dict(source)
    stype = out.get("type", "web")
    if stype not in SOURCE_TYPES:
        raise ValueError(f"unknown source type {stype!r} "
                         f"for {out.get('source_id')!r}")
    if stype == "arxiv":
        query = out.get("query")
        if not isinstance(query, dict) or "search_query" not in query:
            raise ValueError(f"arxiv source {out.get('source_id')!r} "
                             f"needs a query with search_query")
        params = {
            "search_query": query["search_query"],
            "start": int(query.get("start", 0)),
            "max_results": int(query.get("max_results", 10)),
            "sortBy": query.get("sort_by", "submittedDate"),
            "sortOrder": query.get("sort_order", "descending"),
        }
        out["url"] = f"{ARXIV_API_BASE}?{urlencode(params)}"
    if not out.get("url"):
        raise ValueError(f"source {out.get('source_id')!r} has no url")
    if not out.get("source_id"):
        raise ValueError("every source needs a source_id")
    return out


def load_sources(path) -> list[dict]:
    """Load and expand a sources JSON file."""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, list):
        raise ValueError("sources file must be a JSON list")
    return [expand_source(s) for s in data]
