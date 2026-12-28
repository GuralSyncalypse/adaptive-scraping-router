from pathlib import Path

from adaptive_scraper.cli import _build_parser
from adaptive_scraper.engines.bs4_engine import parse_html_with_bs4
from adaptive_scraper.probe import decode_html


def test_decode_html_uses_meta_charset_when_header_missing() -> None:
    text = "Café crème – résumé"
    html = f'<html><head><meta charset="windows-1252"></head><body>{text}</body></html>'
    raw = html.encode("windows-1252")
    assert decode_html(raw, None) == html


def test_decode_html_falls_back_when_declared_charset_is_wrong() -> None:
    text = "Phở bò Hà Nội đặc biệt"
    raw = text.encode("utf-16")
    # Server claims UTF-8 but payload is UTF-16 with BOM and no meta tag.
    decoded = decode_html(raw, "utf-8")
    assert decoded == text


def test_markdown_drops_bullets_duplicating_headings_and_repeated_lines() -> None:
    html = (
        "<html><head><title>Trang chủ</title></head><body><main>"
        "<ul><li>Tin nóng hôm nay</li></ul>"
        "<h3>Tin nóng hôm nay</h3><p>Nội dung chính.</p>"
        "<p>Nội dung chính.</p>"
        "<h3>Tin khác</h3><p>Đoạn khác.</p>"
        "</main></body></html>"
    )
    result = parse_html_with_bs4(html, url="https://example.com/")
    assert result.markdown.count("Tin nóng hôm nay") == 1
    assert result.markdown.count("Nội dung chính.") == 1
    assert "- Tin nóng hôm nay" not in result.markdown


def test_cli_accepts_audit_out(tmp_path: Path) -> None:
    audit_path = tmp_path / "logs" / "audit.jsonl"
    args = _build_parser().parse_args(
        ["https://example.com", "-o", "out/items.csv", "--audit-out", str(audit_path)]
    )
    assert args.audit_out == audit_path
