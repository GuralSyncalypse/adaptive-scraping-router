"""Data contracts for v0.1 Adaptive Scraper."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Literal

from pydantic import BaseModel, Field, HttpUrl

EngineName = Literal["bs4", "crawl4ai"]
OutputFormat = Literal["json", "csv"]


class FieldRule(BaseModel):
    """Extraction rule for a single field in a schema."""

    selector: str = Field(..., min_length=1, description="CSS selector or field path.")
    attr: str | None = Field(
        default=None,
        description="Optional HTML attribute to read; None reads text content.",
    )
    required: bool = Field(default=False)


class SchemaConfig(BaseModel):
    """Optional structured extraction specification."""

    name: str = Field(default="records", min_length=1)
    container_selector: str | None = Field(
        default=None,
        description="Repeating item selector for list/table extraction.",
    )
    fields: dict[str, FieldRule] = Field(default_factory=dict)
    dedup_keys: list[str] = Field(
        default_factory=list,
        description="Keys used to deduplicate normalized records.",
    )


class ProbeReport(BaseModel):
    """Heuristic signals collected before selecting an engine."""

    url: str
    final_url: str
    status_code: int | None = None
    is_challenge: bool = False
    challenge_reason: str | None = None
    html_bytes: int = 0
    text_chars: int = 0
    text_ratio: float = 0.0
    has_spa_markers: bool = False
    spa_markers: list[str] = Field(default_factory=list)
    recommended_engine: EngineName = "bs4"
    reason: str = "default_static"


class ScrapeResult(BaseModel):
    """Unified output contract returned by every engine."""

    url: str
    final_url: str | None = None
    engine_used: EngineName
    markdown: str = ""
    records: list[dict[str, Any]] = Field(default_factory=list)
    raw_html_len: int = 0
    elapsed_ms: int = 0
    fallback_from: EngineName | None = None
    fallback_reason: str | None = None
    warnings: list[str] = Field(default_factory=list)


class AuditEntry(BaseModel):
    """Single line persisted to audit.jsonl for traceability."""

    timestamp: str = Field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )
    input_url: str
    final_url: str | None = None
    recommended_engine: EngineName
    engine_used: EngineName
    probe_reason: str
    fallback_used: bool = False
    fallback_reason: str | None = None
    record_count: int = 0
    markdown_chars: int = 0
    elapsed_ms: int = 0
    status: Literal["ok", "partial", "error"] = "ok"
    error: str | None = None


class ScrapeRequest(BaseModel):
    """Input configuration passed by CLI or Python caller."""

    url: HttpUrl
    schema_config: SchemaConfig | None = None
    force_engine: EngineName | None = None
    timeout_s: float = Field(default=20.0, gt=0.0, le=180.0)
    respect_robots: bool = True
    output_format: OutputFormat = "json"