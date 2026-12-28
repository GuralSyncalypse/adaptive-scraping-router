"""Static HTML scraping engine backed by httpx and BeautifulSoup4."""

from __future__ import annotations

import re
import time
from typing import Any

import httpx
from bs4 import BeautifulSoup, Tag

from adaptive_scraper.engines.base import EngineError
from adaptive_scraper.models import EngineName, SchemaConfig, ScrapeResult
from adaptive_scraper.probe import DEFAULT_HEADERS, decode_html

_NOISE_TAGS = ("script", "style", "noscript", "svg", "iframe", "nav", "footer", "aside")
_WS_RE = re.compile(r"\n{3,}")
_SPACE_RE = re.compile(r"\s+")


def _dedupe_key(text: str) -> str:
    return _SPACE_RE.sub(" ", text).strip().casefold()


def _extract_value(node: Tag, selector: str, attr: str | None) -> str | None:
    target = node.select_one(selector)
    if target is None:
        return None
    if attr:
        raw = target.get(attr)
        if isinstance(raw, list):
            return " ".join(str(x) for x in raw).strip() or None
        return str(raw).strip() if raw is not None else None
    text = " ".join(target.stripped_strings)
    return text or None


def _html_to_clean_markdown(soup: BeautifulSoup) -> str:
    clone = BeautifulSoup(str(soup), "html.parser")
    for tag in clone.find_all(_NOISE_TAGS):
        tag.decompose()

    root = clone.find("main") or clone.find("article") or clone.body or clone
    lines: list[str] = []
    seen: set[str] = set()

    if soup.title and soup.title.string:
        title_text = soup.title.string.strip()
        if title_text:
            lines.append(f"# {title_text}")
            seen.add(_dedupe_key(title_text))

    heading_keys = {
        _dedupe_key(" ".join(el.stripped_strings))
        for el in root.find_all(["h1", "h2", "h3", "h4"])
        if el.stripped_strings
    }

    for el in root.find_all(["h1", "h2", "h3", "h4", "p", "li", "pre"]):
        text = " ".join(el.stripped_strings)
        if not text:
            continue
        name = el.name or ""
        key = _dedupe_key(text)
        if key in seen:
            continue
        # List bullets that just repeat a heading (common in news/home pages)
        # add noise instead of information.
        if name == "li" and key in heading_keys:
            continue
        seen.add(key)
        if name == "h1":
            lines.append(f"# {text}")
        elif name == "h2":
            lines.append(f"## {text}")
        elif name in {"h3", "h4"}:
            lines.append(f"### {text}")
        elif name == "li":
            lines.append(f"- {text}")
        else:
            lines.append(text)

    joined = "\n\n".join(lines)
    return _WS_RE.sub("\n\n", joined).strip()


def _extract_tables_fallback(soup: BeautifulSoup) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    for table in soup.find_all("table"):
        headers = [
            " ".join(th.stripped_strings) or f"col_{idx}"
            for idx, th in enumerate(table.find_all("th"))
        ]
        for tr in table.find_all("tr"):
            cells = [" ".join(td.stripped_strings) for td in tr.find_all("td")]
            if not cells:
                continue
            keys = headers if len(headers) == len(cells) else [f"col_{i}" for i in range(len(cells))]
            records.append(dict(zip(keys, cells)))
    return records


def parse_html_with_bs4(
    html: str,
    *,
    url: str,
    final_url: str | None = None,
    schema: SchemaConfig | None = None,
    elapsed_ms: int = 0,
) -> ScrapeResult:
    """Pure HTML parser helper so tests and offline fixtures can reuse it."""
    soup = BeautifulSoup(html, "html.parser")
    markdown = _html_to_clean_markdown(soup)
    records: list[dict[str, Any]] = []
    warnings: list[str] = []

    if schema and schema.fields:
        containers: list[Tag] = (
            list(soup.select(schema.container_selector))
            if schema.container_selector
            else [soup]  # type: ignore[list-item]
        )
        for item in containers:
            row: dict[str, Any] = {}
            missing_required = False
            for field_name, rule in schema.fields.items():
                val = _extract_value(item, rule.selector, rule.attr)
                if val is None and rule.required:
                    missing_required = True
                    break
                row[field_name] = val
            if not missing_required and any(v is not None for v in row.values()):
                records.append(row)
        if not records:
            warnings.append("schema_matched_zero_records")
    else:
        records = _extract_tables_fallback(soup)

    return ScrapeResult(
        url=url,
        final_url=final_url or url,
        engine_used="bs4",
        markdown=markdown,
        records=records,
        raw_html_len=len(html),
        elapsed_ms=elapsed_ms,
        warnings=warnings,
    )


class BS4Engine:
    """Lightweight static scraper using httpx + BeautifulSoup4."""

    name: EngineName = "bs4"

    def __init__(self, client: httpx.AsyncClient | None = None) -> None:
        self._external_client = client
        self._client: httpx.AsyncClient | None = client

    async def _get_client(self, timeout_s: float) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(
                follow_redirects=True,
                timeout=httpx.Timeout(timeout_s),
                headers=DEFAULT_HEADERS,
            )
        return self._client

    async def fetch(
        self,
        url: str,
        *,
        schema: SchemaConfig | None = None,
        timeout_s: float = 20.0,
    ) -> ScrapeResult:
        started = time.perf_counter()
        client = await self._get_client(timeout_s)
        try:
            response = await client.get(url, timeout=timeout_s)
        except httpx.HTTPError as exc:
            raise EngineError(
                "bs4", url, f"HTTP transport error: {exc}", retryable=True
            ) from exc

        elapsed_ms = int((time.perf_counter() - started) * 1000)
        if response.status_code >= 400:
            raise EngineError(
                "bs4",
                url,
                f"HTTP status {response.status_code}",
                retryable=response.status_code in {403, 408, 429, 500, 502, 503, 504},
                status_code=response.status_code,
            )

        return parse_html_with_bs4(
            decode_html(response.content, response.charset_encoding),
            url=url,
            final_url=str(response.url),
            schema=schema,
            elapsed_ms=elapsed_ms,
        )

    async def aclose(self) -> None:
        if self._client is not None and self._external_client is None:
            await self._client.aclose()
            self._client = None