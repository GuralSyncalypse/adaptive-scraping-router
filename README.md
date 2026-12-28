# Adaptive Scraping Router
[![CI](https://github.com/GuralSyncalypse/adaptive-scraping-router/actions/workflows/ci.yml/badge.svg)](https://github.com/GuralSyncalypse/adaptive-scraping-router/actions/workflows/ci.yml)

Input a URL, auto-probe rendering and anti-bot signals, then escalate between
**BeautifulSoup (httpx)** and **Crawl4AI** only when needed. Output is normalized
records (JSON/CSV) plus clean Markdown and an append-only `audit.jsonl` log.

## Features

- **Adaptive routing** — `probe_url()` inspects status, challenge headers/phrases,
  SPA markers, visible-text ratio and payload size to pick `bs4` or `crawl4ai`.
- **Quality gate + 1-hop fallback** — if the primary engine returns empty schema
  records or less than 200 Markdown chars (without records), the router retries
  once with the other engine. No infinite loops.
- **Lazy dynamic engine** — `crawl4ai` is imported only inside `Crawl4AIEngine`
  when a dynamic fetch actually runs.
- **Robust HTML decoding** — HTTP charset → BOM → `<meta charset>` → UTF-8 →
  `charset_normalizer`, so Vietnamese/legacy pages do not turn into mojibake.
- **Exporter** — flatten nested dicts, deduplicate by `dedup_keys` or canonical
  hash, write JSON or `utf-8-sig` CSV (opens cleanly in Excel), and append audit
  entries to JSONL.
- **Offline test suite** — `pytest` uses `httpx.MockTransport`, HTML fixtures and
  a fake dynamic engine; no network required.

## Install

```bash
# Core (static bs4 engine + CLI)
pip install -e .

# With Crawl4AI for JS-rendered pages
pip install -e ".[dynamic]"

# Development / tests
pip install -e ".[dev]"
```

## CLI usage

```bash
scrape URL -o out/records.json
scrape URL -o out/products.csv --schema schema.json
scrape URL -o out/page.json --engine bs4 --timeout 30
scrape URL -o out/page.json --audit-out logs/audit.jsonl
```

Options:

| Flag | Description |
| --- | --- |
| `url` | Target HTTP/HTTPS URL (required). |
| `-o, --out PATH` | Output file. `.csv` selects CSV, anything else JSON. Default `out/records.json`. |
| `-s, --schema PATH` | Optional schema JSON file (see below). |
| `--engine {bs4,crawl4ai}` | Force an engine and skip probing (also disables fallback). |
| `--timeout SECONDS` | Request/render timeout, default `20`. |
| `--audit-out PATH` | Audit JSONL path. Default `audit.jsonl` beside the output file. |

Without `--schema`, the bs4 engine falls back to extracting HTML tables, and the
Markdown body is still written to the output. A page with no tables will
legitimately produce `records: []`.

## Creating a `--schema` file

A schema is a small JSON file conforming to `SchemaConfig`:

```json
{
  "name": "products",
  "container_selector": ".product-card",
  "fields": {
    "title": { "selector": ".title", "required": true },
    "price": { "selector": ".price" },
    "url": { "selector": ".link", "attr": "href" }
  },
  "dedup_keys": ["title", "price"]
}
```

Field meanings:

- `name` — schema name (used as the Crawl4AI extraction schema name).
- `container_selector` — CSS selector for each repeating item (product card,
  table row, article, ...). Omit it to treat the whole page as one record.
- `fields` — map of output column → extraction rule:
  - `selector` (required) — CSS selector evaluated **inside** each container.
  - `attr` (optional) — read this HTML attribute (e.g. `href`, `src`) instead
    of text content.
  - `required` (optional, default `false`) — drop the row if this field is
    missing.
- `dedup_keys` (optional) — columns used to deduplicate rows during export. If
  omitted, records are deduplicated by a hash of the full normalized row.

Tips for writing selectors:

1. Open the target page in a browser and inspect one repeating item (DevTools →
   Elements). Pick a stable class/attribute for `container_selector`.
2. For each field, use selectors relative to that container (e.g. `.title`,
   `a.link`, `td:nth-child(2)`).
3. Test quickly with `scrape URL -o out/test.csv --schema schema.json` and check
   the CSV/JSON plus `audit.jsonl` (`record_count`, `fallback_reason`).

The same schema works for both engines: bs4 uses BeautifulSoup CSS selectors,
Crawl4AI converts it to `JsonCssExtractionStrategy`.

## Output

JSON:

```json
{
  "url": "https://example.com/catalog",
  "final_url": "https://example.com/catalog",
  "engine_used": "bs4",
  "fallback_from": null,
  "fallback_reason": null,
  "record_count": 2,
  "records": [{ "title": "LXP-LB-US 12K", "price": "$2,450" }],
  "markdown": "# Industrial Inverters Catalog ..."
}
```

CSV is written as UTF-8 with BOM (`utf-8-sig`); nested values are flattened with
dot-notation and lists joined by `; `.

`audit.jsonl` receives one JSON object per run:

```json
{
  "timestamp": "2026-12-28T08:38:30+00:00",
  "input_url": "https://vnexpress.net/",
  "final_url": "https://vnexpress.net/",
  "recommended_engine": "bs4",
  "engine_used": "bs4",
  "probe_reason": "static_html_sufficient",
  "fallback_used": false,
  "fallback_reason": null,
  "record_count": 0,
  "markdown_chars": 5579,
  "elapsed_ms": 380,
  "status": "ok",
  "error": null
}
```

Read it with `Get-Content audit.jsonl -Tail 5` on Windows or `tail -n 5 audit.jsonl`.

## Python API

```python
import asyncio
from pydantic import HttpUrl

from adaptive_scraper import AdaptiveRouter, ScrapeRequest
from adaptive_scraper.models import FieldRule, SchemaConfig


async def main() -> None:
    router = AdaptiveRouter()
    try:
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
        request = ScrapeRequest(
            url=HttpUrl("https://example.com/catalog"),
            schema_config=schema,
        )
        result, report, audit = await router.route(request)
        print(result.engine_used, len(result.records), report.reason)
    finally:
        await router.aclose()


asyncio.run(main())
```

## How routing works

1. `probe_url()` performs a bounded HTTP GET (max 512 KB) unless `--engine` is
   forced.
2. Heuristics pick `bs4` (static) or `crawl4ai` (challenge, HTTP error, SPA
   shell, thin text).
3. The chosen engine fetches and parses.
4. Quality gate: with a schema, zero records fails; without a schema, fewer than
   200 Markdown chars and no records fails.
5. On failure (quality gate or retryable `EngineError`), the other engine is
   tried exactly once. If that also fails, the primary result is returned with
   a `fallback_failed:*` warning (status `partial`); otherwise the error is
   raised.

## Development

```bash
python -m pytest -v
```

Tests are fully offline: `httpx.MockTransport` serves `tests/fixtures/*.html`
and `FakeCrawl4AIEngine` replaces the real browser engine.

## License

Apache-2.0. See [LICENSE](LICENSE).

## Disclaimer

This tool is provided for lawful data collection, research, testing, and
authorized integration workflows only. You are solely responsible for reviewing
and complying with target websites' terms of service, applicable laws, privacy
regulations, rate limits, and `robots.txt` policies before running scrapes.
Authenticated sessions, cookies, or credentials handled by downstream engines
remain under your operational control.
