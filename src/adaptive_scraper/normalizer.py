"""Record normalization, deduplication, and JSON/CSV/audit exporters."""

from __future__ import annotations

import csv
import hashlib
import json
from pathlib import Path
from typing import Any

from adaptive_scraper.models import AuditEntry, OutputFormat, ScrapeResult


def flatten_record(record: dict[str, Any], prefix: str = "") -> dict[str, Any]:
    """Flatten nested dicts/lists into scalar CSV-safe columns."""
    out: dict[str, Any] = {}
    for key, value in record.items():
        col = f"{prefix}.{key}" if prefix else str(key)
        if isinstance(value, dict):
            out.update(flatten_record(value, col))
        elif isinstance(value, list):
            out[col] = "; ".join(
                json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else str(v)
                for v in value
            )
        else:
            out[col] = value
    return out


def normalize_records(
    records: list[dict[str, Any]],
    *,
    dedup_keys: list[str] | None = None,
) -> list[dict[str, Any]]:
    """Flatten records and drop exact or key-based duplicates preserving order."""
    seen: set[str] = set()
    normalized: list[dict[str, Any]] = []

    for raw in records:
        flat = flatten_record(raw)
        if dedup_keys:
            key_tuple = tuple(str(flat.get(k, "")).strip() for k in dedup_keys)
            digest = hashlib.sha256("|".join(key_tuple).encode("utf-8")).hexdigest()
        else:
            canonical = json.dumps(flat, sort_keys=True, ensure_ascii=False)
            digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()

        if digest in seen:
            continue
        seen.add(digest)
        normalized.append(flat)

    return normalized


def export_result(
    result: ScrapeResult,
    *,
    output_path: Path,
    output_format: OutputFormat | None = None,
    dedup_keys: list[str] | None = None,
    audit_entry: AuditEntry | None = None,
    audit_path: Path | None = None,
) -> Path:
    """Write normalized records to JSON or UTF-8-BOM CSV and append audit log."""
    fmt: OutputFormat = output_format or (
        "csv" if output_path.suffix.lower() == ".csv" else "json"
    )
    output_path.parent.mkdir(parents=True, exist_ok=True)
    rows = normalize_records(result.records, dedup_keys=dedup_keys)

    if fmt == "csv":
        fieldnames: list[str] = []
        for row in rows:
            for k in row:
                if k not in fieldnames:
                    fieldnames.append(k)

        # utf-8-sig ensures Excel on Windows opens Vietnamese characters cleanly
        with output_path.open("w", encoding="utf-8-sig", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=fieldnames or ["markdown"])
            writer.writeheader()
            if rows:
                writer.writerows(rows)
            elif result.markdown:
                writer.writerow({"markdown": result.markdown})
    else:
        payload = {
            "url": result.url,
            "final_url": result.final_url,
            "engine_used": result.engine_used,
            "fallback_from": result.fallback_from,
            "fallback_reason": result.fallback_reason,
            "record_count": len(rows),
            "records": rows,
            "markdown": result.markdown,
        }
        output_path.write_text(
            json.dumps(payload, indent=2, ensure_ascii=False),
            encoding="utf-8",
        )

    if audit_entry is not None:
        log_file = audit_path or output_path.with_name("audit.jsonl")
        log_file.parent.mkdir(parents=True, exist_ok=True)
        with log_file.open("a", encoding="utf-8") as af:
            af.write(audit_entry.model_dump_json() + "\n")

    return output_path