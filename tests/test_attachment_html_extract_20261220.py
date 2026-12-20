"""HTML 첨부(나라장터 공고문) 추출 회귀 시험.

이중 점 파일명(`..html`), 내용 서명만 있는 경우, cp949 인코딩, 표 셀 분리,
script·style 제거, 그리고 HTML 이 아닌 파일의 오판 방지를 확인합니다.
새 심볼은 시험 함수 안에서 import 해 기준 코드에서 수집 오류가 나지 않게 합니다.
"""

from __future__ import annotations

from pathlib import Path

FIXTURE_HTML = (
    Path(__file__).resolve().parent / "fixtures" / "attachment_html" / "notice_sample.html"
)
DOUBLE_DOT_NAME = "2026학년도 합성기관 인력경비 용역 입찰 공고문..html"
BARE_NAME = "붙임1"


def test_double_dot_html_attachment_is_extracted() -> None:
    from src.app.services.attachments.extract import detect_format, extract_text

    data = FIXTURE_HTML.read_bytes()

    assert detect_format(data, DOUBLE_DOT_NAME) == "html"
    units = extract_text(data, DOUBLE_DOT_NAME)

    texts = [unit.text for unit in units]
    assert "일반용역 입찰 공고문" in texts
    assert "사업명: 합성 경비용역" in texts
    assert all(unit.extractor == "html" for unit in units)
    assert [unit.index for unit in units] == list(range(1, len(units) + 1))


def test_html_signature_without_extension_is_detected() -> None:
    from src.app.services.attachments.extract import detect_format, extract_text

    data = "\ufeff  <!DOCTYPE html>\n<html><body><p>공고 본문</p></body></html>".encode("utf-8")

    assert detect_format(data, BARE_NAME) == "html"
    units = extract_text(data, BARE_NAME)

    assert [(unit.unit_type, unit.text) for unit in units] == [("para", "공고 본문")]


def test_htm_extension_is_detected_without_signature() -> None:
    from src.app.services.attachments.extract import detect_format, extract_text

    data = "<p>확장자만 있는 공고문</p>".encode()

    assert detect_format(data, "공고문.htm") == "html"
    assert [unit.text for unit in extract_text(data, "공고문.htm")] == ["확장자만 있는 공고문"]


def test_html_table_cells_are_separated_units() -> None:
    from src.app.services.attachments.extract import detect_format, extract_text

    data = FIXTURE_HTML.read_bytes()
    assert detect_format(data, DOUBLE_DOT_NAME) == "html"
    units = extract_text(data, DOUBLE_DOT_NAME)

    cells = [
        (unit.table_index, unit.cell_index, unit.text) for unit in units if unit.unit_type == "cell"
    ]
    assert cells == [
        (1, 1, "구분"),
        (1, 2, "내용"),
        (1, 3, "추정가격"),
        (1, 4, "일억오천만원"),
    ]
    assert all(unit.unit_type == "para" for unit in units if unit.table_index is None)


def test_html_script_and_style_contents_are_dropped() -> None:
    from src.app.services.attachments.extract import detect_format, extract_text

    data = FIXTURE_HTML.read_bytes()
    assert detect_format(data, DOUBLE_DOT_NAME) == "html"

    joined = "\n".join(unit.text for unit in extract_text(data, DOUBLE_DOT_NAME))
    assert "스크립트 본문 제거 확인" not in joined
    assert "font-family" not in joined
    assert "적격심사" in joined


def test_html_cp949_attachment_is_decoded() -> None:
    from src.app.services.attachments.extract import detect_format, extract_text

    body = (
        "<html><head><meta http-equiv='Content-Type' "
        "content='text/html; charset=euc-kr'></head>"
        "<body><p>추정가격 삼천만원</p><p>낙찰방법 적격심사</p></body></html>"
    ).encode("cp949")

    assert detect_format(body, "공고문.html") == "html"
    assert [unit.text for unit in extract_text(body, "공고문.html")] == [
        "추정가격 삼천만원",
        "낙찰방법 적격심사",
    ]


def test_html_cp949_without_declared_charset_is_decoded() -> None:
    from src.app.services.attachments.extract import detect_format, extract_text

    body = "<html><body><p>위생관리 용역 공고</p></body></html>".encode("cp949")

    assert detect_format(body, "공고문.html") == "html"
    assert [unit.text for unit in extract_text(body, "공고문.html")] == ["위생관리 용역 공고"]


def test_non_html_text_and_xml_stay_unknown() -> None:
    from src.app.services.attachments.extract import detect_format

    plain = "공고문 본문 텍스트입니다. <p> 태그가 아닌 산문".encode()
    xml = '<?xml version="1.0" encoding="utf-8"?><root><html>본문</html></root>'.encode()

    assert detect_format(plain, "공고문.txt") == "unknown"
    assert detect_format(plain, "공고문") == "unknown"
    assert detect_format(xml, "공고문.xml") == "unknown"
    assert detect_format(xml, "공고문") == "unknown"


def test_existing_formats_are_not_routed_to_html() -> None:
    from src.app.services.attachments.extract import detect_format

    assert detect_format(b"%PDF-1.7\n", "공고문.html") == "pdf"
    assert detect_format(b"PK\x03\x04broken", "공고문.html") == "unknown"
    assert (
        detect_format(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 8, "공고문.html") == "unknown"
    )
