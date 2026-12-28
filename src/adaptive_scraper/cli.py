"""Command-line entrypoint for Adaptive Scraper v0.1."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

from pydantic import HttpUrl

from adaptive_scraper.models import EngineName, OutputFormat, SchemaConfig, ScrapeRequest
from adaptive_scraper.normalizer import export_result
from adaptive_scraper.router import AdaptiveRouter


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="scrape",
        description="Auto-probe a URL and scrape via BS4 or Crawl4AI.",
    )
    parser.add_argument("url", help="Target HTTP/HTTPS URL to scrape.")
    parser.add_argument(
        "-o",
        "--out",
        type=Path,
        default=Path("out/records.json"),
        help="Output file path (.json or .csv).",
    )
    parser.add_argument(
        "-s",
        "--schema",
        type=Path,
        default=None,
        help="Optional path to schema JSON file.",
    )
    parser.add_argument(
        "--engine",
        choices=["bs4", "crawl4ai"],
        default=None,
        help="Force a specific engine instead of auto-probing.",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=20.0,
        help="Request/render timeout in seconds (default: 20).",
    )
    parser.add_argument(
        "--audit-out",
        type=Path,
        default=None,
        help="Optional path for the audit JSONL log (default: audit.jsonl next to output).",
    )
    return parser


async def _run_async(args: argparse.Namespace) -> int:
    schema_cfg: SchemaConfig | None = None
    if args.schema is not None:
        raw_schema = json.loads(args.schema.read_text(encoding="utf-8"))
        schema_cfg = SchemaConfig.model_validate(raw_schema)

    fmt: OutputFormat = "csv" if args.out.suffix.lower() == ".csv" else "json"
    force: EngineName | None = args.engine

    request = ScrapeRequest(
        url=HttpUrl(args.url),
        schema_config=schema_cfg,
        force_engine=force,
        timeout_s=args.timeout,
        output_format=fmt,
    )

    router = AdaptiveRouter()
    try:
        result, report, audit = await router.route(request)
        out_path = export_result(
            result,
            output_path=args.out,
            output_format=fmt,
            dedup_keys=schema_cfg.dedup_keys if schema_cfg else None,
            audit_entry=audit,
            audit_path=args.audit_out,
        )
        print(
            f"[ok] engine={result.engine_used} "
            f"(probe={report.recommended_engine}: {report.reason}) "
            f"records={len(result.records)} saved={out_path}"
        )
        return 0
    finally:
        await router.aclose()


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    return asyncio.run(_run_async(args))


if __name__ == "__main__":
    sys.exit(main())