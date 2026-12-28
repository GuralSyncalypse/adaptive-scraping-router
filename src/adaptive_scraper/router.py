"""Adaptive router with probe-based selection, quality gate, and 1-hop fallback."""

from __future__ import annotations

from dataclasses import dataclass

import httpx

from adaptive_scraper.engines.base import BaseEngine, EngineError
from adaptive_scraper.engines.bs4_engine import BS4Engine
from adaptive_scraper.engines.crawl4ai_engine import Crawl4AIEngine
from adaptive_scraper.models import (
    AuditEntry,
    EngineName,
    ProbeReport,
    ScrapeRequest,
    ScrapeResult,
    SchemaConfig,
)
from adaptive_scraper.probe import probe_url


@dataclass(frozen=True)
class QualityThresholds:
    """Criteria deciding whether an initial scrape result is good enough."""

    min_markdown_chars: int = 200


def _evaluate_quality(
    result: ScrapeResult,
    schema: SchemaConfig | None,
    thresholds: QualityThresholds,
) -> tuple[bool, str | None]:
    if schema and schema.fields:
        if len(result.records) == 0:
            return False, "empty_schema_records"
        return True, None

    if len(result.markdown.strip()) < thresholds.min_markdown_chars and not result.records:
        return False, "thin_markdown_output"

    return True, None


def _other_engine(engine: EngineName) -> EngineName:
    return "crawl4ai" if engine == "bs4" else "bs4"


class AdaptiveRouter:
    """Routes each URL across bs4 and crawl4ai with at most one fallback hop."""

    def __init__(
        self,
        *,
        bs4_engine: BaseEngine | None = None,
        crawl4ai_engine: BaseEngine | None = None,
        probe_client: httpx.AsyncClient | None = None,
        quality_thresholds: QualityThresholds = QualityThresholds(),
    ) -> None:
        self._engines: dict[EngineName, BaseEngine] = {
            "bs4": bs4_engine or BS4Engine(client=probe_client),
            "crawl4ai": crawl4ai_engine or Crawl4AIEngine(),
        }
        self._probe_client = probe_client
        self._quality = quality_thresholds

    async def route(
        self, request: ScrapeRequest
    ) -> tuple[ScrapeResult, ProbeReport, AuditEntry]:
        url = str(request.url)

        if request.force_engine is not None:
            report = ProbeReport(
                url=url,
                final_url=url,
                recommended_engine=request.force_engine,
                reason=f"forced_engine:{request.force_engine}",
            )
        else:
            report = await probe_url(
                url,
                timeout_s=min(request.timeout_s, 10.0),
                client=self._probe_client,
            )

        primary_name: EngineName = report.recommended_engine
        fallback_name: EngineName = _other_engine(primary_name)

        primary_result: ScrapeResult | None = None
        fallback_reason: str | None = None

        try:
            primary_result = await self._engines[primary_name].fetch(
                url,
                schema=request.schema_config,
                timeout_s=request.timeout_s,
            )
            passed, fail_reason = _evaluate_quality(
                primary_result, request.schema_config, self._quality
            )
            if passed or request.force_engine is not None:
                audit = self._build_audit(url, report, primary_result, fallback_reason=None)
                return primary_result, report, audit
            fallback_reason = f"quality_gate:{fail_reason}"
        except EngineError as exc:
            if request.force_engine is not None or not exc.retryable:
                raise
            fallback_reason = f"engine_error:{exc.status_code or type(exc).__name__}"

        # Single fallback hop to the complementary engine
        try:
            secondary_result = await self._engines[fallback_name].fetch(
                url,
                schema=request.schema_config,
                timeout_s=request.timeout_s,
            )
            secondary_result.fallback_from = primary_name
            secondary_result.fallback_reason = fallback_reason
            audit = self._build_audit(
                url, report, secondary_result, fallback_reason=fallback_reason
            )
            return secondary_result, report, audit
        except EngineError:
            if primary_result is not None:
                primary_result.warnings.append(f"fallback_failed:{fallback_reason}")
                audit = self._build_audit(
                    url,
                    report,
                    primary_result,
                    fallback_reason=fallback_reason,
                    status="partial",
                )
                return primary_result, report, audit
            raise

    @staticmethod
    def _build_audit(
        input_url: str,
        report: ProbeReport,
        result: ScrapeResult,
        *,
        fallback_reason: str | None,
        status: str = "ok",
    ) -> AuditEntry:
        return AuditEntry(
            input_url=input_url,
            final_url=result.final_url,
            recommended_engine=report.recommended_engine,
            engine_used=result.engine_used,
            probe_reason=report.reason,
            fallback_used=result.fallback_from is not None,
            fallback_reason=fallback_reason,
            record_count=len(result.records),
            markdown_chars=len(result.markdown),
            elapsed_ms=result.elapsed_ms,
            status="partial" if status == "partial" else "ok",
        )

    async def aclose(self) -> None:
        for engine in self._engines.values():
            await engine.aclose()