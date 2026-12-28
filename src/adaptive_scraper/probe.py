"""Heuristic HTTP probe to decide between bs4 and crawl4ai in v0.1."""

from __future__ import annotations

import codecs
import re
from dataclasses import dataclass
from html.parser import HTMLParser

import httpx

from adaptive_scraper.models import EngineName, ProbeReport

DEFAULT_HEADERS: dict[str, str] = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9,vi;q=0.8",
}

CHALLENGE_STATUS_CODES = {403, 429, 503}

CHALLENGE_HEADERS = (
    "cf-mitigated",
    "cf-ray",
    "x-amzn-waf-action",
    "x-datadome",
)

CHALLENGE_PHRASES = (
    "checking your browser before accessing",
    "attention required! | cloudflare",
    "enable javascript and cookies to continue",
    "g-recaptcha",
    "hcaptcha",
    "px-captcha",
    "verify you are human",
)

SPA_MARKERS: tuple[tuple[str, str], ...] = (
    ("__next_data__", 'id="__NEXT_DATA__"'),
    ("__nuxt__", "__NUXT__"),
    ("next_flight", "self.__next_f"),
    ("root_div", 'id="root"'),
    ("app_div", 'id="app"'),
    ("ng_version", "ng-version="),
    ("vite_module", 'type="module"'),
)

_SCRIPT_STYLE_RE = re.compile(
    r"<(script|style|noscript|svg|template)\b[^>]*>.*?</\1>",
    re.IGNORECASE | re.DOTALL,
)
_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")
_META_CHARSET_RE = re.compile(
    rb"""<meta[^>]+charset\s*=\s*["']?\s*([a-zA-Z0-9_\-]+)""",
    re.IGNORECASE,
)


def decode_html(content: bytes, declared_encoding: str | None = None) -> str:
    """Decode raw HTML bytes with sane fallbacks when charset is missing/wrong.

    Order: explicit HTTP charset -> BOM -> ``<meta charset>`` -> strict UTF-8
    -> charset_normalizer detection -> UTF-8 with replacement characters.
    """
    if not content:
        return ""

    candidates: list[str] = []
    if declared_encoding:
        candidates.append(declared_encoding)
    if content.startswith(codecs.BOM_UTF8):
        candidates.append("utf-8-sig")
    elif content.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        candidates.append("utf-16")
    meta_match = _META_CHARSET_RE.search(content[:4096])
    if meta_match:
        candidates.append(meta_match.group(1).decode("ascii", errors="ignore"))
    candidates.append("utf-8")

    tried: set[str] = set()
    for encoding in candidates:
        key = encoding.strip().lower()
        if not key or key in tried:
            continue
        tried.add(key)
        try:
            return content.decode(encoding, errors="strict")
        except (LookupError, UnicodeDecodeError):
            continue

    try:
        from charset_normalizer import from_bytes

        best = from_bytes(content).best()
        if best is not None:
            return str(best)
    except Exception:
        pass

    return content.decode("utf-8", errors="replace")


class _TitleParser(HTMLParser):
    """Lightweight title extractor without bringing in BeautifulSoup."""

    def __init__(self) -> None:
        super().__init__()
        self._in_title = False
        self.parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() == "title":
            self._in_title = True

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() == "title":
            self._in_title = False

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self.parts.append(data)


@dataclass(frozen=True)
class ProbeThresholds:
    """Tunables for static vs. dynamic routing."""

    max_probe_bytes: int = 512_000
    min_text_chars: int = 400
    min_text_ratio: float = 0.05
    min_spa_markers_for_dynamic: int = 2


def _extract_visible_text_stats(html: str) -> tuple[int, float, str]:
    stripped = _SCRIPT_STYLE_RE.sub(" ", html)
    text = _WS_RE.sub(" ", _TAG_RE.sub(" ", stripped)).strip()
    text_chars = len(text)
    html_len = max(len(html.encode("utf-8", errors="ignore")), 1)
    ratio = round(text_chars / html_len, 4)

    parser = _TitleParser()
    try:
        parser.feed(html[:65_536])
    except Exception:
        pass
    title = _WS_RE.sub(" ", "".join(parser.parts)).strip().lower()
    return text_chars, ratio, title


def _detect_challenge(
    status_code: int,
    headers: httpx.Headers,
    html_lower: str,
    title: str,
) -> tuple[bool, str | None]:
    lower_headers = {k.lower(): v.lower() for k, v in headers.items()}

    if status_code in CHALLENGE_STATUS_CODES:
        for hdr in CHALLENGE_HEADERS:
            if hdr in lower_headers:
                return True, f"http_{status_code}_header_{hdr}"
        return True, f"http_{status_code}"

    for phrase in CHALLENGE_PHRASES:
        if phrase in html_lower or phrase in title:
            return True, f"challenge_phrase:{phrase}"

    if lower_headers.get("cf-mitigated") == "challenge":
        return True, "cloudflare_challenge"

    return False, None


def _detect_spa_markers(html: str) -> list[str]:
    found: list[str] = []
    for label, needle in SPA_MARKERS:
        if needle in html:
            found.append(label)
    return found


def classify_probe_signals(
    *,
    url: str,
    final_url: str,
    status_code: int | None,
    headers: httpx.Headers | None,
    html: str,
    thresholds: ProbeThresholds = ProbeThresholds(),
) -> ProbeReport:
    """Pure classifier so unit tests can verify heuristics offline."""
    html_bytes = len(html.encode("utf-8", errors="ignore"))
    text_chars, text_ratio, title = _extract_visible_text_stats(html)
    spa_markers = _detect_spa_markers(html)
    has_spa = len(spa_markers) > 0

    hdrs = headers if headers is not None else httpx.Headers()
    is_challenge, challenge_reason = (
        _detect_challenge(status_code, hdrs, html.lower(), title)
        if status_code is not None
        else (False, None)
    )

    engine: EngineName = "bs4"
    reason = "static_html_sufficient"

    if is_challenge:
        engine = "crawl4ai"
        reason = f"challenge_detected:{challenge_reason}"
    elif status_code is not None and status_code >= 400:
        engine = "crawl4ai"
        reason = f"http_error_{status_code}"
    elif text_chars < thresholds.min_text_chars and has_spa:
        engine = "crawl4ai"
        reason = "thin_text_with_spa_shell"
    elif len(spa_markers) >= thresholds.min_spa_markers_for_dynamic:
        engine = "crawl4ai"
        reason = "multiple_spa_markers"
    elif html_bytes > 0 and text_ratio < thresholds.min_text_ratio and has_spa:
        engine = "crawl4ai"
        reason = "low_text_ratio_with_spa"
    elif text_chars < thresholds.min_text_chars and html_bytes < 2_000:
        engine = "crawl4ai"
        reason = "empty_or_minimal_payload"

    return ProbeReport(
        url=url,
        final_url=final_url,
        status_code=status_code,
        is_challenge=is_challenge,
        challenge_reason=challenge_reason,
        html_bytes=html_bytes,
        text_chars=text_chars,
        text_ratio=text_ratio,
        has_spa_markers=has_spa,
        spa_markers=spa_markers,
        recommended_engine=engine,
        reason=reason,
    )


async def probe_url(
    url: str,
    *,
    timeout_s: float = 10.0,
    thresholds: ProbeThresholds = ProbeThresholds(),
    client: httpx.AsyncClient | None = None,
) -> ProbeReport:
    """Perform a bounded HTTP GET probe without importing browser engines."""
    owns_client = client is None
    active_client = client or httpx.AsyncClient(
        follow_redirects=True,
        timeout=httpx.Timeout(timeout_s),
        headers=DEFAULT_HEADERS,
    )

    try:
        async with active_client.stream("GET", url) as response:
            chunks: list[bytes] = []
            total = 0
            async for chunk in response.aiter_bytes():
                remaining = thresholds.max_probe_bytes - total
                if remaining <= 0:
                    break
                piece = chunk[:remaining]
                chunks.append(piece)
                total += len(piece)

            html = decode_html(b"".join(chunks), response.charset_encoding)
            return classify_probe_signals(
                url=url,
                final_url=str(response.url),
                status_code=response.status_code,
                headers=response.headers,
                html=html,
                thresholds=thresholds,
            )
    except httpx.HTTPError as exc:
        return ProbeReport(
            url=url,
            final_url=url,
            status_code=None,
            is_challenge=False,
            challenge_reason=None,
            html_bytes=0,
            text_chars=0,
            text_ratio=0.0,
            has_spa_markers=False,
            spa_markers=[],
            recommended_engine="crawl4ai",
            reason=f"probe_http_error:{type(exc).__name__}",
        )
    finally:
        if owns_client:
            await active_client.aclose()