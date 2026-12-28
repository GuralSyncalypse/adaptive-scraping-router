from pathlib import Path
import httpx
from adaptive_scraper.probe import classify_probe_signals

FIXTURES = Path(__file__).parent / "fixtures"


def test_probe_detects_static_html() -> None:
    html = (FIXTURES / "static_catalog.html").read_text(encoding="utf-8")
    report = classify_probe_signals(
        url="https://example.com/catalog",
        final_url="https://example.com/catalog",
        status_code=200,
        headers=httpx.Headers({"content-type": "text/html"}),
        html=html,
    )
    assert report.recommended_engine == "bs4"
    assert report.is_challenge is False


def test_probe_detects_spa_shell() -> None:
    html = (FIXTURES / "spa_shell.html").read_text(encoding="utf-8")
    report = classify_probe_signals(
        url="https://example.com/app",
        final_url="https://example.com/app",
        status_code=200,
        headers=httpx.Headers({"content-type": "text/html"}),
        html=html,
    )
    assert report.recommended_engine == "crawl4ai"
    assert report.has_spa_markers is True


def test_probe_detects_cloudflare_challenge() -> None:
    report = classify_probe_signals(
        url="https://example.com/protected",
        final_url="https://example.com/protected",
        status_code=403,
        headers=httpx.Headers({"cf-mitigated": "challenge", "cf-ray": "abc123"}),
        html="<html><title>Attention Required! | Cloudflare</title></html>",
    )
    assert report.recommended_engine == "crawl4ai"
    assert report.is_challenge is True