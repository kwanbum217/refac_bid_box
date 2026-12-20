"""HTML 첨부 인코딩 판정의 BOM·선언 충돌과 전부 실패 대체 동작 고정 시험.

(1) BOM 과 meta charset 선언이 충돌할 때 BOM 이 우선하는지, (2) BOM 이 없고
utf-8·선언 charset·cp949 strict 디코드가 모두 실패할 때 빈 문자열이나 예외가
아니라 utf-8 대체 문자 디코드로 돌아가는지 확인합니다. 새 심볼은 시험 함수
안에서 import 해 기준 코드에서 수집 오류가 나지 않게 합니다.
"""

from __future__ import annotations

from pathlib import Path

import pytest

FIXTURE_DIR = Path(__file__).resolve().parent / "fixtures" / "attachment_html"
BOM_UTF8_EUCKR = FIXTURE_DIR / "bom_utf8_declared_euckr.html"
BOM_UTF8_LATIN1 = FIXTURE_DIR / "bom_utf8_declared_latin1.html"
BOM_UTF16LE_UTF8 = FIXTURE_DIR / "bom_utf16le_declared_utf8.utf16"
BOM_UTF16BE_LATIN1 = FIXTURE_DIR / "bom_utf16be_declared_latin1.utf16"
ALL_FAIL_EUCKR = FIXTURE_DIR / "all_decode_fail_euckr.html"
ALL_FAIL_PLAIN = FIXTURE_DIR / "all_decode_fail_plain.html"
ALL_FAIL_UNKNOWN = FIXTURE_DIR / "all_decode_fail_unknown_charset.html"


@pytest.mark.parametrize(
    ("fixture", "expected_texts"),
    [
        (BOM_UTF8_EUCKR, ["채권 추심 용역 공고"]),
        (BOM_UTF8_LATIN1, ["합성 BOM 우선 공고문"]),
        (BOM_UTF16LE_UTF8, ["합성 UTF-16LE 선언 충돌 공고문"]),
        (BOM_UTF16BE_LATIN1, ["합성 UTF-16BE 선언 충돌 공고문"]),
    ],
)
def test_bom_wins_over_conflicting_declared_charset(
    fixture: Path,
    expected_texts: list[str],
) -> None:
    from src.app.services.attachments.extract import extract_text

    data = fixture.read_bytes()

    units = extract_text(data, "공고문.html")

    assert [unit.text for unit in units] == expected_texts
    assert all("\ufffd" not in unit.text for unit in units)


def test_bom_decoding_ignores_declared_charset_in_decoder() -> None:
    from src.app.services.attachments import extract

    latin1_declared = BOM_UTF8_LATIN1.read_bytes()
    decoded = extract._decode_html(latin1_declared)

    assert decoded.startswith("<html>")
    assert not decoded.startswith("\ufeff")
    assert "ï»¿" not in decoded

    utf16_declared = BOM_UTF16LE_UTF8.read_bytes()
    utf16_decoded = extract._decode_html(utf16_declared)

    assert utf16_decoded.startswith("<html>")
    assert not utf16_decoded.startswith("\ufeff")
    assert "합성 UTF-16LE 선언 충돌 공고문" in utf16_decoded


@pytest.mark.parametrize(
    "fixture",
    [ALL_FAIL_EUCKR, ALL_FAIL_PLAIN, ALL_FAIL_UNKNOWN],
)
def test_all_strict_decodes_failing_falls_back_to_utf8_replace(fixture: Path) -> None:
    from src.app.services.attachments.extract import extract_text

    data = fixture.read_bytes()
    with pytest.raises(UnicodeDecodeError):
        data.decode("utf-8")
    with pytest.raises(UnicodeDecodeError):
        data.decode("cp949")

    units = extract_text(data, "공고문.html")

    assert units
    joined = "\n".join(unit.text for unit in units)
    assert joined
    assert "\ufffd" in joined
    assert all(unit.extractor == "html" for unit in units)


@pytest.mark.parametrize(
    "fixture",
    [ALL_FAIL_EUCKR, ALL_FAIL_PLAIN, ALL_FAIL_UNKNOWN],
)
def test_all_fail_fallback_matches_previous_utf8_replace_behavior(fixture: Path) -> None:
    from src.app.services.attachments import extract

    data = fixture.read_bytes()
    expected = data.decode("utf-8", "replace").lstrip("\ufeff")

    decoded = extract._decode_html(data)

    assert decoded == expected
    assert decoded


def test_unknown_declared_charset_is_ignored_before_fallback() -> None:
    from src.app.services.attachments import extract

    data = (
        b"<html><head><meta charset='x-no-such-charset'></head><body><p>\x80\xff</p></body></html>"
    )

    decoded = extract._decode_html(data)

    assert decoded == data.decode("utf-8", "replace").lstrip("\ufeff")
    assert "\ufffd" in decoded
