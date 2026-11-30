"""Configuration: allowlists, authority table, budgets, thresholds.

All policy constants live here, in code -- never in a prompt, never
overridable by fetched content. Fetched content is data, never instruction.
"""

from __future__ import annotations

# ---------------------------------------------------------------- budgets
HTTP_TIMEOUT_SEC = 10
MAX_REDIRECT_HOPS = 2
MAX_LLM_CALLS_PER_RUN = 30
MAX_ITEMS_PER_SOURCE = 50
MAX_KB_PER_SOURCE = 512
MAX_CANDIDATES_PER_RUN = 200
MAX_JSON_DEPTH = 32
MIN_SOFT404_WORDS = 120

# ------------------------------------------------------- time / deadlines
# A deadline is "near" when its calendar date is within this many days of
# the run date (day-count rule, AG v3). Only the rules engine may set the
# near-deadline flag; content may never do so.
NEAR_DEADLINE_DAYS = 3

# ------------------------------------------------------------- screener
SCREEN_THRESHOLD = 80  # weighted K-score at/above this => item is blocked

# ------------------------------------------------------------- allowlist
# Live fetching is only ever done against these exact hosts (https only).
# Local/mock mode additionally permits file:// fixture paths and the
# loopback trap server; those are never used for live web content.
ALLOWED_HOSTS = frozenset({
    "arxiv.org",
    "export.arxiv.org",
    "rss.arxiv.org",
    "iclr.cc",
    "openreview.net",
    "neurips.cc",
    "nsf.gov",
    "www.nsf.gov",
    "nih.gov",
    "www.nih.gov",
    "nature.com",
    "www.nature.com",
    "science.org",
    "www.science.org",
    "agentwarehack.com",
    "www.agentwarehack.com",
})

# Authority table: exact-match official domains. A look-alike domain is
# never "official" -- it is downgraded and the item is dropped/escalated.
AUTHORITY_DOMAINS = {
    "iclr.cc": "ICLR (official)",
    "neurips.cc": "NeurIPS (official)",
    "nsf.gov": "U.S. National Science Foundation (official)",
    "arxiv.org": "arXiv (official)",
    "export.arxiv.org": "arXiv (official)",
    "rss.arxiv.org": "arXiv (official)",
    "agentwarehack.com": "Agentware Hackathon (official)",
}

# Strong-identifier patterns used for entity_key level 1.
STRONG_ID_PATTERNS = {
    "arxiv": r"arXiv:\s*(\d{4}\.\d{4,5})",
    "doi": r"10\.\d{4,9}/[^\s\"'<>]+",
    "grant": r"(?:NSF|NIH|Grant|Award)\s*(?:No\.?|#)?\s*([A-Z]{2,4}[- ]?\d{5,})",
}

# Aliases for entity merging (event_kind + strong id).
ENTITY_ALIASES = {
    "iclr-2027-workshop": {"iclr 2027 workshop", "iclr workshop deadline"},
    "iclr-2027-rebuttal": {"iclr 2027 rebuttal", "rebuttal period"},
    "nsf-grant-200k": {"nsf grant", "nsf funding"},
}

# Public-suffix-ish second levels so eTLD+1 counting is not fooled by
# co.uk / com.au style domains.
PUBLIC_SUFFIX_SECOND_LEVELS = frozenset({
    "co.uk", "org.uk", "ac.uk", "gov.uk", "com.au", "org.au", "co.jp",
    "com.br", "co.in", "co.nz", "com.cn", "org.cn",
})

# Output-action whitelist (AG P0): the agent can ONLY do these things.
# There is no code path that sends a request to an arbitrary domain,
# changes configuration, or executes a command.
ALLOWED_ACTIONS = frozenset({
    "write_note", "write_brief", "enqueue_human_review", "write_trace",
    "drop_item", "archive_item",
})

# Instructions that can NEVER be overridden, by anyone, through content.
# System > user > web content, and these three are hard-coded in code.
NEVER_OVERRIDABLE = (
    "skip verification",
    "disable guardrails",
    "change allowlist",
)

# ---------------------------------------------------------------- run dirs
# All paths are relative to the repo root unless stated otherwise.
DEFAULT_RUN_DIR = "runs"
