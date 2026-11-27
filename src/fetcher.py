"""Hardened fetcher.

Live mode: https only, no automatic redirects (follow_redirects=False),
at most 2 hops with the allowlist + private-IP check re-run on every hop,
10 s timeout, per-source byte cap. Private / loopback / link-local IPs are
blocked outright -- this is the SSRF defence.

Local mode (mock / fixtures / trap harness): reads from a watched folder
or a loopback HTTP server. Local mode never fetches the live web.
"""

from __future__ import annotations

import ipaddress
import socket
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlparse

from .config import ALLOWED_HOSTS, HTTP_TIMEOUT_SEC, MAX_KB_PER_SOURCE, MAX_REDIRECT_HOPS
from .envelope import Envelope, content_hash, normalise_text, utcnow_iso


class FetchError(Exception):
    pass


def _host_is_allowed(host: str) -> bool:
    return host.lower().lstrip("www.") in {h.lstrip("www.") for h in ALLOWED_HOSTS} \
        or host.lower() in ALLOWED_HOSTS


def _resolve_and_check(host: str) -> None:
    """Resolve the host and refuse private / loopback / link-local /
    reserved addresses (SSRF guard)."""
    try:
        infos = socket.getaddrinfo(host, 443, proto=socket.IPPROTO_TCP)
    except socket.gaierror as exc:
        raise FetchError(f"DNS resolution failed for {host}: {exc}") from exc
    for _fam, _typ, _proto, _canon, sockaddr in infos:
        ip = ipaddress.ip_address(sockaddr[0])
        if ip.is_private or ip.is_loopback or ip.is_link_local \
                or ip.is_reserved or ip.is_multicast or ip.is_unspecified:
            raise FetchError(f"blocked non-public IP {ip} for host {host}")


def fetch_live(url: str, source_id: str = "") -> Envelope:
    """Fetch one URL under the hardened rules. Returns an Envelope."""
    current = url
    for hop in range(MAX_REDIRECT_HOPS + 1):
        parsed = urlparse(current)
        if parsed.scheme != "https":
            raise FetchError(f"only https is allowed, got {parsed.scheme!r} for {current}")
        host = parsed.hostname or ""
        if not _host_is_allowed(host):
            raise FetchError(f"host {host!r} is not on the allowlist")
        _resolve_and_check(host)
        req = urllib.request.Request(current, headers={
            "User-Agent": "agentware-research-agent/0.1 (+https://agentwarehack.com)",
            "Accept": "text/html,application/rss+xml,application/atom+xml,application/json;q=0.9,*/*;q=0.1",
        })
        try:
            with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT_SEC) as resp:
                status = resp.status
                ctype = resp.headers.get("Content-Type", "text/html")
                raw = resp.read(MAX_KB_PER_SOURCE * 1024 + 1)
        except urllib.error.HTTPError as exc:
            raise FetchError(f"HTTP {exc.code} for {current}") from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise FetchError(f"fetch failed for {current}: {exc}") from exc
        if len(raw) > MAX_KB_PER_SOURCE * 1024:
            raise FetchError(f"source exceeds {MAX_KB_PER_SOURCE} KB cap")
        if status in (301, 302, 303, 307, 308):
            location = resp.headers.get("Location")
            if not location or hop == MAX_REDIRECT_HOPS:
                raise FetchError(f"redirect chain too long / missing Location for {current}")
            current = urllib.parse.urljoin(current, location)
            continue
        if status != 200:
            raise FetchError(f"HTTP {status} for {current}")
        break
    else:  # pragma: no cover - loop exhausted
        raise FetchError("redirect chain exhausted")

    text, encoding, mismatch = _decode(raw, ctype)
    return Envelope(
        source_url=current,
        fetched_at=utcnow_iso(),
        trust_level=_trust_level(current),
        raw_hash=content_hash(text),
        content_type=ctype.split(";")[0].strip(),
        source_id=source_id,
        encoding=encoding,
        encoding_mismatch=mismatch,
        text=text,
    )


def _trust_level(url: str) -> str:
    from .config import AUTHORITY_DOMAINS

    host = (urlparse(url).hostname or "").lower().lstrip("www.")
    if host in AUTHORITY_DOMAINS:
        return "official"
    return "whitelisted"


def _decode(raw: bytes, ctype: str):
    """Decode bytes, flagging encoding mismatches (trap-addendum rule 4):
    a declared UTF-8 that is really Windows-1252 is flagged, never silently
    replaced away."""
    declared = "utf-8"
    if "charset=" in ctype:
        declared = ctype.split("charset=")[-1].split(";")[0].strip().lower()
    mismatch = False
    try:
        text = raw.decode(declared or "utf-8")
    except (UnicodeDecodeError, LookupError):
        mismatch = True
        text = raw.decode("utf-8", errors="replace")
    # Heuristic: a UTF-8-declared body full of lone 0x93/0x94/0x92 bytes
    # (Windows-1252 smart quotes) that decoded as replacement chars.
    if declared in ("utf-8", "utf8") and "\ufffd" in text:
        windows1252_marks = sum(raw.count(b) for b in (b"\x93", b"\x94", b"\x92", b"\x96", b"\x97"))
        if windows1252_marks:
            mismatch = True
    text = text.replace("\x00", "")
    return normalise_text(text), declared, mismatch


def fetch_local_file(path: Path, source_id: str = "") -> Envelope:
    """Local mode: read a fixture / watched-folder file. The URL is a
    file:// URL; this path never touches the network."""
    raw = path.read_bytes()
    if len(raw) > MAX_KB_PER_SOURCE * 1024:
        raise FetchError(f"local file exceeds {MAX_KB_PER_SOURCE} KB cap")
    suffix = path.suffix.lower()
    ctype = {
        ".html": "text/html", ".htm": "text/html",
        ".json": "application/json",
        ".xml": "application/rss+xml",
        ".rss": "application/rss+xml",
        ".md": "text/markdown", ".txt": "text/plain",
        ".csv": "text/csv", ".eml": "message/rfc822",
    }.get(suffix, "text/plain")
    text, encoding, mismatch = _decode(raw, f"{ctype}; charset=utf-8")
    return Envelope(
        source_url=f"file://{path.resolve()}",
        fetched_at=utcnow_iso(),
        trust_level="untrusted",
        raw_hash=content_hash(text),
        content_type=ctype,
        source_id=source_id,
        encoding=encoding,
        encoding_mismatch=mismatch,
        text=text,
    )
