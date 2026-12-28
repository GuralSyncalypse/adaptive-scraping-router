from pathlib import Path
import httpx
import pytest
from pydantic import HttpUrl

from adaptive_scraper.engines.bs4_engine import BS4Engine
from adaptive_scraper.models import (
    EngineName,
    FieldRule,
    SchemaConfig,
    ScrapeRequest,
    ScrapeResult,
)
from adaptive_scraper.normalizer import export_result
from adaptive_scraper.router import AdaptiveRouter

FIXTURES = Path(__file__).parent / "fixtures"


class FakeCrawl4AIEngine:
    name: EngineName = "crawl4ai"

    def __init__(self) -> None:
        self.calls = 0

    async def fetch(
        self,
        url: str,
        *,
        schema: SchemaConfig | None = None,
        timeout_s: float = 20.0,
    ) -> ScrapeResult:
        self.calls += 1
        return ScrapeResult(
            url=url,
            final_url=url,
            engine_used="crawl4ai",
            markdown="# Dynamic Rendered Page\n\nLoaded via JS.",
            records=[{"title": "Dynamic Item", "price": "$999"}],
            raw_html_len=2048,
            elapsed_ms=42,
        )

    async def aclose(self) -> None:
        return None


@pytest.mark.asyncio
async def test_router_uses_bs4_and_exports_deduped_csv(tmp_path: Path) -> None:
    static_html = (FIXTURES / "static_catalog.html").read_text(encoding="utf-8")

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=static_html, headers={"content-type": "text/html"})

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as client:
        fake_dynamic = FakeCrawl4AIEngine()
        router = AdaptiveRouter(
            bs4_engine=BS4Engine(client=client),
            crawl4ai_engine=fake_dynamic,
            probe_client=client,
        )

        schema = SchemaConfig(
            name="products",
            container_selector=".product-card",
            fields={
                "title": FieldRule(selector=".title", required=True),
                "price": FieldRule(selector=".price"),
                "url": FieldRule(selector=".link", attr="href"),
            },
            dedup_keys=["title", "price"],
        )
        req = ScrapeRequest(
            url=HttpUrl("https://example.com/catalog"),
            schema_config=schema,
            output_format="csv",
        )
        result, report, audit = await router.route(req)
        assert report.recommended_engine == "bs4"
        assert result.engine_used == "bs4"
        assert fake_dynamic.calls == 0

        csv_path = tmp_path / "out" / "items.csv"
        export_result(
            result,
            output_path=csv_path,
            dedup_keys=schema.dedup_keys,
            audit_entry=audit,
        )
        lines = csv_path.read_text(encoding="utf-8-sig").splitlines()
        assert len(lines) == 3  # 1 header + 2 unique rows (duplicate dropped)
        assert (tmp_path / "out" / "audit.jsonl").exists()


@pytest.mark.asyncio
async def test_router_falls_back_to_crawl4ai_when_schema_empty() -> None:
    # HTML looks static (plenty of text, no SPA markers) but lacks target selectors
    tricky_html = (
        "<html><body><main><p>" + ("Static intro text. " * 40) + "</p></main></body></html>"
    )

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=tricky_html, headers={"content-type": "text/html"})

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as client:
        fake_dynamic = FakeCrawl4AIEngine()
        router = AdaptiveRouter(
            bs4_engine=BS4Engine(client=client),
            crawl4ai_engine=fake_dynamic,
            probe_client=client,
        )
        schema = SchemaConfig(
            container_selector=".js-injected-card",
            fields={"title": FieldRule(selector=".title", required=True)},
        )
        req = ScrapeRequest(url=HttpUrl("https://example.com/tricky"), schema_config=schema)
        result, report, audit = await router.route(req)

        assert report.recommended_engine == "bs4"
        assert result.engine_used == "crawl4ai"
        assert result.fallback_from == "bs4"
        assert result.fallback_reason == "quality_gate:empty_schema_records"
        assert fake_dynamic.calls == 1
        assert audit.fallback_used is True