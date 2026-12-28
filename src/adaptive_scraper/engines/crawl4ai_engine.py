"""Dynamic JS-rendered scraping engine backed by Crawl4AI (lazy-imported)."""

from __future__ import annotations

import json
import time
from typing import Any

from adaptive_scraper.engines.base import EngineError
from adaptive_scraper.models import EngineName, SchemaConfig, ScrapeResult


class Crawl4AIEngine:
    """Async Crawl4AI wrapper that defers heavy browser imports until fetch()."""

    name: EngineName = "crawl4ai"

    def __init__(self, *, headless: bool = True, verbose: bool = False) -> None:
        self.headless = headless
        self.verbose = verbose
        self._crawler: Any = None

    def _build_extraction_strategy(self, schema: SchemaConfig | None) -> Any:
        if schema is None or not schema.fields:
            return None

        from crawl4ai.extraction_strategy import JsonCssExtractionStrategy

        css_schema: dict[str, Any] = {
            "name": schema.name,
            "baseSelector": schema.container_selector or "body",
            "fields": [],
        }
        for field_name, rule in schema.fields.items():
            entry: dict[str, Any] = {
                "name": field_name,
                "selector": rule.selector,
                "type": "attribute" if rule.attr else "text",
            }
            if rule.attr:
                entry["attribute"] = rule.attr
            css_schema["fields"].append(entry)

        return JsonCssExtractionStrategy(css_schema, verbose=self.verbose)

    async def _ensure_crawler(self) -> Any:
        if self._crawler is None:
            try:
                from crawl4ai import AsyncWebCrawler, BrowserConfig
            except ImportError as exc:
                raise EngineError(
                    "crawl4ai",
                    "",
                    "crawl4ai is not installed. Install with: pip install 'adaptive-scraper[dynamic]'",
                    retryable=False,
                ) from exc

            browser_cfg = BrowserConfig(headless=self.headless, verbose=self.verbose)
            self._crawler = AsyncWebCrawler(config=browser_cfg)
            await self._crawler.__aenter__()
        return self._crawler

    async def fetch(
        self,
        url: str,
        *,
        schema: SchemaConfig | None = None,
        timeout_s: float = 20.0,
    ) -> ScrapeResult:
        started = time.perf_counter()
        crawler = await self._ensure_crawler()

        try:
            from crawl4ai import CacheMode, CrawlerRunConfig

            strategy = self._build_extraction_strategy(schema)
            run_cfg = CrawlerRunConfig(
                cache_mode=CacheMode.BYPASS,
                page_timeout=int(timeout_s * 1000),
                extraction_strategy=strategy,
                verbose=self.verbose,
            )
            result = await crawler.arun(url=url, config=run_cfg)
        except EngineError:
            raise
        except Exception as exc:
            raise EngineError(
                "crawl4ai", url, f"Crawl4AI execution failed: {exc}", retryable=True
            ) from exc

        elapsed_ms = int((time.perf_counter() - started) * 1000)
        if not getattr(result, "success", False):
            err_msg = getattr(result, "error_message", None) or "unknown crawl error"
            raise EngineError("crawl4ai", url, err_msg, retryable=True)

        raw_html = getattr(result, "html", "") or ""
        md_obj = getattr(result, "markdown", "")
        markdown = (
            getattr(md_obj, "raw_markdown", None)
            or getattr(md_obj, "fit_markdown", None)
            or (md_obj if isinstance(md_obj, str) else "")
        )

        records: list[dict[str, Any]] = []
        warnings: list[str] = []
        extracted_raw = getattr(result, "extracted_content", None)
        if extracted_raw:
            try:
                parsed = json.loads(extracted_raw)
                if isinstance(parsed, list):
                    records = [row for row in parsed if isinstance(row, dict)]
                elif isinstance(parsed, dict):
                    records = [parsed]
            except json.JSONDecodeError:
                warnings.append("invalid_extracted_json")

        if schema and schema.fields and not records:
            warnings.append("schema_matched_zero_records")

        return ScrapeResult(
            url=url,
            final_url=getattr(result, "url", None) or url,
            engine_used="crawl4ai",
            markdown=markdown.strip(),
            records=records,
            raw_html_len=len(raw_html),
            elapsed_ms=elapsed_ms,
            warnings=warnings,
        )

    async def aclose(self) -> None:
        if self._crawler is not None:
            await self._crawler.__aexit__(None, None, None)
            self._crawler = None