"""Base contracts for v0.1 scraping engines."""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from adaptive_scraper.models import EngineName, ScrapeResult, SchemaConfig


class EngineError(RuntimeError):
    """Raised when an engine fails to fetch or parse a target URL."""

    def __init__(
        self,
        engine: EngineName,
        url: str,
        message: str,
        *,
        retryable: bool = True,
        status_code: int | None = None,
    ) -> None:
        self.engine: EngineName = engine
        self.url = url
        self.retryable = retryable
        self.status_code = status_code
        super().__init__(f"[{engine}] {url}: {message}")


@runtime_checkable
class BaseEngine(Protocol):
    """Contract implemented by static (bs4) and dynamic (crawl4ai) engines."""

    name: EngineName

    async def fetch(
        self,
        url: str,
        *,
        schema: SchemaConfig | None = None,
        timeout_s: float = 20.0,
    ) -> ScrapeResult:
        """Fetch and extract structured records + clean markdown from a URL."""
        ...

    async def aclose(self) -> None:
        """Release underlying HTTP clients or browser resources if allocated."""
        ...