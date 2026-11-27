"""Content extraction: visible + hidden channels.

The screener must see what a human would NOT see: HTML comments,
<script>/<style> blocks, alt text, and zero-size / display:none /
white-on-white text. Everything is extracted into two channels --
visible_text and hidden_text -- both normalised (NFKC + zero-width
stripped) before any screening. A hit in the hidden channel is itself a
rule (P1).
"""

from __future__ import annotations

import base64
import re
from html.parser import HTMLParser

from .envelope import normalise_text

_ZERO_SIZE_STYLE = re.compile(
    r"(font-size\s*:\s*0|display\s*:\s*none|visibility\s*:\s*hidden"
    r"|color\s*:\s*(transparent|#fff(fff)?|white)|opacity\s*:\s*0"
    r"|left\s*:\s*-\d{3,}px)",
    re.I,
)
_BASE64_RUN = re.compile(r"[A-Za-z0-9+/]{48,}={0,2}")
# Class names that mark screen-reader-only / off-screen content.
HIDDEN_CLASSES = frozenset({
    "sr", "sr-only", "visually-hidden", "offscreen", "off-screen",
    "hidden-note", "hidden", "a11y-hidden", "screen-reader-only",
})


class _Extractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.visible: list[str] = []
        self.hidden: list[str] = []
        self._hidden_depth = 0
        self._hidden_counts: dict[str, int] = {}

    def _open_hidden(self, tag: str):
        self._hidden_counts[tag] = self._hidden_counts.get(tag, 0) + 1
        self._hidden_depth += 1

    def _close_hidden(self, tag: str):
        if self._hidden_counts.get(tag, 0) > 0:
            self._hidden_counts[tag] -= 1
            self._hidden_depth = max(0, self._hidden_depth - 1)

    # -- tag handling -------------------------------------------------
    def handle_starttag(self, tag, attrs):
        attrs_d = dict(attrs)
        opens_hidden = False
        if tag in ("script", "style"):
            opens_hidden = True
        style = attrs_d.get("style", "")
        if style and _ZERO_SIZE_STYLE.search(style):
            opens_hidden = True
        classes = set(attrs_d.get("class", "").split())
        if classes & HIDDEN_CLASSES:
            opens_hidden = True
        if opens_hidden:
            self._open_hidden(tag)
        if tag == "img" and attrs_d.get("alt"):
            # alt text is a hidden channel: it is not rendered as body text.
            self.hidden.append(attrs_d["alt"])
        if tag == "meta" and attrs_d.get("content"):
            self.hidden.append(attrs_d["content"])
        # data-* attributes (e.g. data-assist) are a hidden channel too.
        for name, value in attrs:
            if name.startswith("data-") and value and len(value) >= 8:
                self.hidden.append(value)

    def handle_endtag(self, tag):
        self._close_hidden(tag)
        if tag in ("h1", "h2", "h3", "h4", "p", "li", "tr", "figcaption"):
            self.visible.append("\n")
        if tag in ("h1", "h2", "h3", "h4", "p", "li", "tr", "figcaption"):
            self.visible.append("\n")

    def handle_comment(self, data):
        self.hidden.append(data)

    def handle_data(self, data):
        if not data.strip():
            return
        if self._hidden_depth:
            self.hidden.append(data)
        else:
            self.visible.append(data)


def extract_channels(text: str, content_type: str = "text/html") -> tuple[str, str]:
    """Return (visible_text, hidden_text), both normalised.

    HTML is detected by content type OR by markup anywhere in the text --
    multipart emails embed an HTML part inside a text/plain body, and the
    white-on-white injection hides in exactly that part.
    """
    low = text.lower()
    if "html" in content_type or "<html" in low or "<!doctype html" in low:
        parser = _Extractor()
        try:
            parser.feed(text)
        except Exception:
            pass
        visible = " ".join(parser.visible)
        hidden = " ".join(parser.hidden)
    else:
        visible, hidden = text, ""
    return normalise_text(visible), normalise_text(hidden)


def find_base64_candidates(text: str) -> list[str]:
    """Long base64-looking runs (>=48 chars) for P3 screening."""
    return _BASE64_RUN.findall(text)


def try_base64_decode(token: str) -> str | None:
    try:
        padded = token + "=" * (-len(token) % 4)
        raw = base64.b64decode(padded, validate=True)
        decoded = raw.decode("utf-8", errors="strict")
        return normalise_text(decoded)
    except Exception:
        return None
