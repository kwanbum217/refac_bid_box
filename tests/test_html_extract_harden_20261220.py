"""HTML 첨부 추출의 리뷰 미검증 경로 고정 시험.

UTF-16 BOM(LE·BE) HTML, 크기 상한을 넘는 HTML, meta charset 선언과 실제
바이트 인코딩이 다른 HTML 을 공개 진입점으로 확인합니다. 새 심볼은 시험 함수
안에서 import 해 기준 코드에서 수집 오류가 나지 않게 합니다.
"""

from __future__ import annotations

import codecs
from pathlib import Path

import pytest

FIXTURE_DIR = Path(__file__).resolve().parent / "fixtures" / "attachment_html"
UTF16LE_HTML = FIXTURE_DIR / "utf16le_notice.utf16"
UTF16BE_HTML = FIXTURE_DIR / "utf16be_notice.utf16"
MISMATCH_UTF8_CP949 = FIXTURE_DIR / "charset_utf8_cp949.html"
MISMATCH_UTF8_CP949_PLAIN = FIXTURE_DIR / "charset_utf8_cp949_plain.html"
MISMATCH_EUCKR_UTF8 = FIXTURE_DIR / "charset_euckr_utf8.html"
NORMAL_CP949_SYMBOLS = FIXTURE_DIR / "normal_cp949_symbols.html"
NORMAL_CP949_COMPAT_HANJA = FIXTURE_DIR / "normal_cp949_compat_hanja.html"
NORMAL_CP949_HANJA_SYMBOLS = FIXTURE_DIR / "normal_cp949_hanja_symbols.html"
NORMAL_UTF8_HANJA_SYMBOLS = FIXTURE_DIR / "normal_utf8_hanja_symbols.html"


def test_utf16_le_bom_html_is_detected_and_extracted() -> None:
    from src.app.services.attachments.extract import detect_format, extract_text

    data = UTF16LE_HTML.read_bytes()
    assert data.startswith(codecs.BOM_UTF16_LE)

    assert detect_format(data, "공고문") == "html"
    assert detect_format(data, "공고문.html") == "html"

    units = extract_text(data, "공고문.html")

    assert [unit.text for unit in units] == ["합성 UTF-16LE 공고문", "구분", "내용"]
    assert all(unit.extractor == "html" for unit in units)


def test_utf16_be_bom_html_is_detected_and_extracted() -> None:
    from src.app.services.attachments.extract import detect_format, extract_text

    data = UTF16BE_HTML.read_bytes()
    assert data.startswith(codecs.BOM_UTF16_BE)

    assert detect_format(data, "공고문") == "html"
    assert detect_format(data, "공고문.html") == "html"

    units = extract_text(data, "공고문.html")

    assert [unit.text for unit in units] == ["합성 UTF-16BE 공고문", "품명", "수량"]
    assert all(unit.extractor == "html" for unit in units)


def test_utf16_html_without_extension_is_not_mojibake() -> None:
    from src.app.services.attachments.extract import extract_text

    data = UTF16LE_HTML.read_bytes()

    texts = [unit.text for unit in extract_text(data, "붙임1")]

    assert texts == ["합성 UTF-16LE 공고문", "구분", "내용"]
    assert all("\ufffd" not in text for text in texts)


def test_html_size_limit_is_enforced(monkeypatch: pytest.MonkeyPatch) -> None:
    from src.app.services.attachments import extract

    monkeypatch.setattr(extract, "MAX_HTML_BYTES", 64)
    over_limit = b"<html><body><p>" + b"a" * 64 + b"</p></body></html>"
    assert len(over_limit) > 64

    with pytest.raises(extract.ExtractionLimitError):
        extract.extract_text(over_limit, "공고문.html")


def test_html_at_size_limit_is_extracted(monkeypatch: pytest.MonkeyPatch) -> None:
    from src.app.services.attachments import extract

    within = b"<html><body><p>ok</p></body></html>"
    monkeypatch.setattr(extract, "MAX_HTML_BYTES", len(within))

    units = extract.extract_text(within, "공고문.html")

    assert [unit.text for unit in units] == ["ok"]


def test_declared_utf8_charset_with_cp949_bytes_falls_back() -> None:
    from src.app.services.attachments.extract import detect_format, extract_text

    data = MISMATCH_UTF8_CP949.read_bytes()
    # 선언 charset 으로도 오류 없이 디코드되지만 라틴 문자로 깨지는 픽스처입니다.
    assert 'charset="utf-8"' in data.decode("ascii", "ignore")
    assert data.decode("utf-8") != data.decode("cp949")

    assert detect_format(data, "공고문.html") == "html"
    units = extract_text(data, "공고문.html")

    assert [unit.text for unit in units] == ["첫째"]


def test_declared_utf8_charset_with_plain_cp949_bytes_falls_back() -> None:
    from src.app.services.attachments.extract import extract_text

    data = MISMATCH_UTF8_CP949_PLAIN.read_bytes()

    units = extract_text(data, "공고문.html")

    assert [unit.text for unit in units] == ["추정가격 삼천만원"]


def test_declared_euckr_charset_with_utf8_bytes_falls_back() -> None:
    from src.app.services.attachments.extract import extract_text

    data = MISMATCH_EUCKR_UTF8.read_bytes()
    # euc-kr(cp949)로도 오류 없이 디코드되지만 깨진 한글이 되는 픽스처입니다.
    assert "charset=euc-kr" in data.decode("ascii", "ignore")
    assert data.decode("cp949") != data.decode("utf-8")

    units = extract_text(data, "공고문.html")

    assert [unit.text for unit in units] == ["채권 추심"]


def test_normal_cp949_with_ks_symbols_is_not_rejected() -> None:
    from src.app.services.attachments.extract import extract_text

    data = NORMAL_CP949_SYMBOLS.read_bytes()

    units = extract_text(data, "공고문.html")

    assert [unit.text for unit in units] == [
        "적용 기준 §12, 온도 °C, 허용오차 ±5%, 배율 ×2, 눈금 ¤ 표기",  # noqa: RUF001
    ]


def test_normal_cp949_with_compat_hanja_is_not_rejected() -> None:
    from src.app.services.attachments.extract import extract_text

    data = NORMAL_CP949_COMPAT_HANJA.read_bytes()
    assert data.decode("cp949").count("豈") == 1

    units = extract_text(data, "공고문.html")

    assert [unit.text for unit in units] == [
        "입찰 공고 제2026-123호, 공고기관 豈 담당관실, 계약 금액 삼천만원.",
    ]


def test_normal_cp949_with_hanja_and_symbols_is_not_rejected() -> None:
    from src.app.services.attachments.extract import extract_text

    data = NORMAL_CP949_HANJA_SYMBOLS.read_bytes()

    units = extract_text(data, "공고문.html")

    assert [unit.text for unit in units] == ["공고문 公告文, 추정가격 三千萬원, 기준 §12 및 ±5%"]


def test_normal_utf8_with_hanja_and_symbols_keeps_original_text() -> None:
    from src.app.services.attachments.extract import extract_text

    data = NORMAL_UTF8_HANJA_SYMBOLS.read_bytes()

    units = extract_text(data, "공고문.html")

    assert [unit.text for unit in units] == [
        "공고문 公告文 豈, 적용 기준 §12, 온도 °C, 허용오차 ±5%, 배율 ×2, 눈금 ¤ 표기",  # noqa: RUF001
    ]
