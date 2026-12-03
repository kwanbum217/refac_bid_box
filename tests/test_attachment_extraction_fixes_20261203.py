"""코파일럿 3단계 첨부 추출 결함 3건 회귀 시험.

(1) OLE FileHeader 서명으로 HWP 5.x 를 판별하고 `.hwpx` 오명명 파일을 읽는지,
(2) 글자 없는 PDF 쪽을 기존 OCR 경로로 채우되 쪽·시간 상한과 미설치 환경을
지키는지, (3) 일반 `filename=` 값의 퍼센트 인코딩을 푸는지 확인합니다. 새 심볼은
시험 함수 안에서 import 합니다.
"""

from __future__ import annotations

import io
from typing import Any

import httpx
import pytest

G2B = "https://www.g2b.go.kr"
OLE_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"

PARA_HEADER = 0x10 + 50
PARA_TEXT = 0x10 + 51


def _build_pdf(pages: list[str]) -> bytes:
    """쪽마다 텍스트 한 줄을 담은 최소 PDF 를 만듭니다. 빈 문자열은 빈 쪽입니다."""
    font_id = 2 + 2 * len(pages)
    kids = " ".join(f"{3 + 2 * index} 0 R" for index in range(len(pages)))
    objects: dict[int, bytes] = {
        1: b"<< /Type /Catalog /Pages 2 0 R >>",
        2: f"<< /Type /Pages /Kids [{kids}] /Count {len(pages)} >>".encode("latin-1"),
        font_id: (
            b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>"
        ),
    }
    for index, text in enumerate(pages):
        page_id = 3 + 2 * index
        content_id = page_id + 1
        stream = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET".encode("latin-1")
        objects[page_id] = (
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            f"/Resources << /Font << /F1 {font_id} 0 R >> >> "
            f"/Contents {content_id} 0 R >>"
        ).encode("latin-1")
        objects[content_id] = (
            b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream"
        )
    out = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets: dict[int, int] = {}
    for object_id in sorted(objects):
        offsets[object_id] = len(out)
        out += f"{object_id} 0 obj\n".encode("latin-1") + objects[object_id] + b"\nendobj\n"
    xref_offset = len(out)
    size = max(objects) + 1
    out += f"xref\n0 {size}\n".encode("latin-1")
    out += b"0000000000 65535 f \n"
    for object_id in sorted(objects):
        out += f"{offsets[object_id]:010d} 00000 n \n".encode("latin-1")
    out += b"trailer\n<< /Size " + str(size).encode() + b" /Root 1 0 R >>\n"
    out += b"startxref\n" + str(xref_offset).encode() + b"\n%%EOF\n"
    return bytes(out)


def _file_header() -> bytes:
    return b"HWP Document File".ljust(36, b"\x00") + b"\x00\x00\x00\x00"


def _record(tag_id: int, level: int, data: bytes = b"") -> bytes:
    header = tag_id | (level << 10) | (len(data) << 20)
    return header.to_bytes(4, "little") + data


def _hwp_body(text: str) -> bytes:
    return _record(PARA_HEADER, 0) + _record(PARA_TEXT, 1, text.encode("utf-16-le"))


class _FakeOle:
    """olefile.OleFileIO 대역. 스트림 이름과 바이트만 흉내 냅니다."""

    def __init__(self, streams: dict[str, bytes]) -> None:
        self._streams = streams
        self.closed = False

    def listdir(self) -> list[list[str]]:
        return [name.split("/") for name in self._streams]

    def exists(self, name: str) -> bool:
        return name in self._streams

    def openstream(self, name: str) -> io.BytesIO:
        return io.BytesIO(self._streams[name])

    def close(self) -> None:
        self.closed = True


def _install_ole(monkeypatch: pytest.MonkeyPatch, streams: dict[str, bytes]) -> None:
    from src.app.services.attachments import hwp as hwp_module

    monkeypatch.setattr(hwp_module.olefile, "OleFileIO", lambda source: _FakeOle(streams))


def test_ole_signature_routes_misnamed_hwpx_to_hwp(monkeypatch: pytest.MonkeyPatch) -> None:
    from src.app.services.attachments.extract import detect_format, extract_text

    _install_ole(
        monkeypatch,
        {"FileHeader": _file_header(), "BodyText/Section0": _hwp_body("공고 본문")},
    )
    data = OLE_MAGIC + b"\x00" * 8

    assert detect_format(data, "취소공고문.hwpx") == "hwp"
    units = extract_text(data, "취소공고문.hwpx")

    assert [(unit.unit_type, unit.index, unit.text) for unit in units] == [("para", 0, "공고 본문")]
    assert units[0].extractor == "hwp"


def test_ole_without_hwp_signature_stays_unknown(monkeypatch: pytest.MonkeyPatch) -> None:
    from src.app.services.attachments.extract import (
        UnsupportedFormatError,
        detect_format,
        extract_text,
    )

    _install_ole(monkeypatch, {"Workbook": b"\x00" * 16})
    data = OLE_MAGIC + b"\x00" * 8

    assert detect_format(data, "산출내역.xls") == "unknown"
    assert detect_format(data, "산출내역.hwpx") == "unknown"
    with pytest.raises(UnsupportedFormatError) as excinfo:
        extract_text(data, "산출내역.hwpx")
    assert excinfo.value.format == "unknown"


def test_truncated_hwp_does_not_crash_extraction(monkeypatch: pytest.MonkeyPatch) -> None:
    from src.app.services.attachments.extract import (
        CorruptAttachmentError,
        UnsupportedFormatError,
        extract_text,
    )

    _install_ole(monkeypatch, {"FileHeader": _file_header()})
    data = OLE_MAGIC + b"\x00" * 8

    with pytest.raises(UnsupportedFormatError) as excinfo:
        extract_text(data, "깨진문서.hwpx")
    assert excinfo.value.format == "unknown"
    with pytest.raises(CorruptAttachmentError):
        extract_text(data, "깨진문서.hwp")


def test_pdf_blank_page_is_filled_by_ocr(monkeypatch: pytest.MonkeyPatch) -> None:
    from src.app.services.attachments import extract

    requested: list[list[int]] = []

    def fake_ocr(data: bytes, page_numbers: list[int]) -> dict[int, str]:
        requested.append(list(page_numbers))
        return dict.fromkeys(page_numbers, "OCR 로 읽은 안내문")

    monkeypatch.setattr(extract, "_ocr_page_texts", fake_ocr)
    units = extract.extract_text(
        _build_pdf(["Bid Notice Text For Attachment Extraction", ""]),
        "공고문.pdf",
    )

    assert requested == [[2]]
    assert units[0].text.startswith("Bid Notice Text")
    assert units[0].extractor == "pdfplumber"
    assert units[1].text == "OCR 로 읽은 안내문"
    assert units[1].extractor == "ocr"


def test_pdf_ocr_respects_page_cap(monkeypatch: pytest.MonkeyPatch) -> None:
    from src.app.services.attachments import extract

    requested: list[list[int]] = []

    def fake_ocr(data: bytes, page_numbers: list[int]) -> dict[int, str]:
        requested.append(list(page_numbers))
        return dict.fromkeys(page_numbers, "OCR")

    monkeypatch.setattr(extract, "_ocr_page_texts", fake_ocr)
    units = extract.extract_text(_build_pdf([""] * 30), "스캔본.pdf")

    assert requested == [list(range(1, 11))]
    assert all(unit.extractor == "ocr" for unit in units[:10])
    assert all(unit.extractor == "pdfplumber" for unit in units[10:])
    assert all(unit.text == "" for unit in units[10:])


def test_pdf_ocr_skips_when_engine_unavailable(monkeypatch: pytest.MonkeyPatch) -> None:
    from src.app.services.attachments import extract
    from src.app.services.document_extraction import ocr

    def unavailable() -> Any:
        raise ocr.OcrUnavailableError("OCR 엔진을 사용할 수 없습니다.")

    monkeypatch.setattr(ocr, "get_engine", unavailable)

    units = extract.extract_text(_build_pdf(["", "Text"]), "스캔본.pdf")

    assert [unit.text for unit in units] == ["", "Text"]
    assert all(unit.extractor == "pdfplumber" for unit in units)


@pytest.mark.parametrize(
    ("disposition", "expected"),
    [
        ('attachment; filename="%EA%B3%B5%EA%B3%A0%EB%AC%B8.pdf"', "공고문.pdf"),
        ("attachment; filename=%EA%B3%B5%EA%B3%A0%EB%AC%B8.pdf", "공고문.pdf"),
        ('attachment; filename="%FF%FE.pdf"', "%FF%FE.pdf"),
        ('attachment; filename="report.pdf"', "report.pdf"),
        ('attachment; filename="%2E%2E%2F%2E%2E%2Fetc%2Fpasswd"', "passwd"),
        ("attachment; filename*=UTF-8''%EA%B3%B5%EA%B3%A0%EB%AC%B8.pdf", "공고문.pdf"),
    ],
)
def test_plain_filename_is_percent_decoded(disposition: str, expected: str) -> None:
    from src.app.services.attachments.fetch import download_attachment

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            content=b"%PDF-1.4\n",
            headers={"content-disposition": disposition},
        )

    client = httpx.Client(transport=httpx.MockTransport(handler))
    try:
        _, _, name = download_attachment(f"{G2B}/files/download", client=client)
    finally:
        client.close()

    assert name == expected
