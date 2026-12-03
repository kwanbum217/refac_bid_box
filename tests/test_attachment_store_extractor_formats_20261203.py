"""첨부 수집 저장 경로의 행별 추출기·새 형식 지원 회귀 시험.

(1) PDF 에서 OCR 로 채운 쪽의 텍스트 행은 `ocr`, 나머지 쪽은 `pdfplumber` 로
남는지, (2) DOCX·XLSX 첨부가 '지원하지 않는 형식' 으로 끝나지 않고 텍스트 행을
남기는지, (3) ZIP 안에 DOCX 만 있어도 그 항목을 골라 텍스트를 남기는지,
(4) 기존 PDF·HWPX 경로의 행과 추출기가 그대로인지 확인합니다. 네트워크는
httpx.MockTransport, 저장 루트는 tmp_path 를 씁니다. 새 심볼은 시험 함수 안에서
import 하므로 기준 코드에서는 수집 오류가 아니라 단언 실패로 떨어집니다.
"""

from __future__ import annotations

import io
import zipfile
from datetime import datetime
from typing import Any
from urllib.parse import quote
from xml.sax.saxutils import escape

import httpx
import pytest

G2B = "https://www.g2b.go.kr"
NOTICE_NO = "R26BK01234567"
NOTICE_ORD = "00"
W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
S_NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"


def _zip_bytes(entries: list[tuple[str, bytes]]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, payload in entries:
            archive.writestr(name, payload)
    return buffer.getvalue()


def _build_pdf(pages: list[str]) -> bytes:
    """쪽마다 텍스트 한 줄을 담은 최소 PDF. 빈 문자열은 글자 없는 쪽입니다."""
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
    out += b"trailer\n<< /Size " + str(size).encode("latin-1") + b" /Root 1 0 R >>\n"
    out += b"startxref\n" + str(xref_offset).encode("latin-1") + b"\n%%EOF\n"
    return bytes(out)


def _build_hwpx(paragraphs: list[str]) -> bytes:
    body = "".join(
        f"<hp:p><hp:run><hp:t>{escape(text)}</hp:t></hp:run></hp:p>" for text in paragraphs
    )
    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<hs:sec xmlns:hs="urn:hs" xmlns:hp="urn:hp">'
        f"{body}</hs:sec>"
    )
    return _zip_bytes(
        [
            ("mimetype", b"application/hwp+zip"),
            ("Contents/section0.xml", xml.encode("utf-8")),
        ]
    )


def _build_docx(paragraphs: list[str]) -> bytes:
    body = "".join(f"<w:p><w:r><w:t>{escape(text)}</w:t></w:r></w:p>" for text in paragraphs)
    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        f'<w:document xmlns:w="{W_NS}"><w:body>{body}</w:body></w:document>'
    )
    return _zip_bytes([("word/document.xml", xml.encode("utf-8"))])


def _build_xlsx(rows: list[list[str]]) -> bytes:
    cells = "".join(
        f'<row r="{row_no}">'
        + "".join(f'<c t="inlineStr"><is><t>{escape(value)}</t></is></c>' for value in row)
        + "</row>"
        for row_no, row in enumerate(rows, start=1)
    )
    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        f'<worksheet xmlns="{S_NS}"><sheetData>{cells}</sheetData></worksheet>'
    )
    return _zip_bytes([("xl/worksheets/sheet1.xml", xml.encode("utf-8"))])


def _raw_data(entries: list[tuple[str, str]]) -> dict[str, str]:
    data: dict[str, str] = {}
    for number, (url, name) in enumerate(entries, start=1):
        data[f"ntceSpecDocUrl{number}"] = url
        data[f"ntceSpecFileNm{number}"] = name
    return data


def _client(handler: Any) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler))


def _attachment_response(payload: bytes, name: str) -> httpx.Response:
    return httpx.Response(
        200,
        headers={
            "content-type": "application/octet-stream",
            "content-disposition": f"attachment; filename*=UTF-8''{quote(name)}",
        },
        content=payload,
    )


def _stored_path(tmp_path: Any, seq: int, ext: str) -> Any:
    return tmp_path / NOTICE_NO / NOTICE_ORD / f"{seq}.{ext}"


def _collect(isolated_db: Any, payload: bytes, name: str, tmp_path: Any) -> Any:
    from src.app.services.attachments.store import collect_notice

    def handler(request: httpx.Request) -> httpx.Response:
        return _attachment_response(payload, name)

    with _client(handler) as client:
        return collect_notice(
            isolated_db,
            bid_ntce_no=NOTICE_NO,
            bid_ntce_ord=NOTICE_ORD,
            raw_data=_raw_data([(f"{G2B}/files/1", name)]),
            client=client,
            storage_root=tmp_path,
            now=datetime(2026, 12, 3, 0, 0, 0),
        )


def test_collect_notice_records_ocr_extractor_per_page(
    isolated_db: Any,
    tmp_path: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sqlalchemy import select

    from src.app.models.attachments import BidAttachmentText
    from src.app.services.attachments import extract

    def fake_ocr(data: bytes, page_numbers: list[int]) -> dict[int, str]:
        return dict.fromkeys(page_numbers, "OCR 로 읽은 안내문")

    monkeypatch.setattr(extract, "_ocr_page_texts", fake_ocr)
    pdf = _build_pdf(["Bid Notice Text For Attachment Extraction", ""])

    result = _collect(isolated_db, pdf, "공고문.pdf", tmp_path)

    assert result.stored == (1,)
    texts = isolated_db.scalars(
        select(BidAttachmentText).order_by(BidAttachmentText.page_or_para)
    ).all()
    assert [text.page_or_para for text in texts] == [1, 2]
    assert [text.extractor for text in texts] == ["pdfplumber", "ocr"]
    assert texts[1].text == "OCR 로 읽은 안내문"
    assert _stored_path(tmp_path, 1, "pdf").read_bytes() == pdf


def test_build_text_rows_keeps_unit_extractor_when_truncated(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from src.app.services.attachments import store
    from src.app.services.attachments.extract import TextUnit

    monkeypatch.setattr(store, "MAX_TEXT_BYTES", 40)
    rows, truncated = store._build_text_rows(
        [
            TextUnit("page", 1, "가나다라마바사아자차" * 4, extractor="ocr"),
            TextUnit("page", 2, "본문", extractor=""),
        ],
        file_id=7,
        extractor="pdfplumber",
        extracted_at=datetime(2026, 12, 3, 0, 0, 0),
    )

    assert truncated is True
    assert [row.page_or_para for row in rows] == [1]
    assert rows[0].extractor == "ocr"


def test_build_text_rows_falls_back_to_format_extractor() -> None:
    from src.app.services.attachments import store
    from src.app.services.attachments.extract import TextUnit

    rows, truncated = store._build_text_rows(
        [TextUnit("para", 1, "제1조 목적", extractor="")],
        file_id=8,
        extractor="hwpx",
        extracted_at=datetime(2026, 12, 3, 0, 0, 0),
    )

    assert truncated is False
    assert [row.extractor for row in rows] == ["hwpx"]


def test_collect_notice_stores_docx_and_xlsx_texts(isolated_db: Any, tmp_path: Any) -> None:
    from sqlalchemy import select

    from src.app.models.attachments import BidAttachmentFile, BidAttachmentText
    from src.app.services.attachments.store import collect_notice

    docx = _build_docx(["제1조 목적", "제2조 범위"])
    xlsx = _build_xlsx([["품명", "수량"], ["노트북", "3"]])
    payloads = {"docx": docx, "xlsx": xlsx}

    def handler(request: httpx.Request) -> httpx.Response:
        name = "과업지시서.docx" if str(request.url).endswith("/1") else "물량내역.xlsx"
        key = "docx" if str(request.url).endswith("/1") else "xlsx"
        return _attachment_response(payloads[key], name)

    with _client(handler) as client:
        result = collect_notice(
            isolated_db,
            bid_ntce_no=NOTICE_NO,
            bid_ntce_ord=NOTICE_ORD,
            raw_data=_raw_data(
                [(f"{G2B}/files/1", "과업지시서.docx"), (f"{G2B}/files/2", "물량내역.xlsx")]
            ),
            client=client,
            storage_root=tmp_path,
            now=datetime(2026, 12, 3, 0, 0, 0),
        )

    assert result.stored == (1, 2)
    assert _stored_path(tmp_path, 1, "docx").read_bytes() == docx
    assert _stored_path(tmp_path, 2, "xlsx").read_bytes() == xlsx

    files = {row.seq: row for row in isolated_db.scalars(select(BidAttachmentFile)).all()}
    assert files[1].ext == "docx"
    assert files[2].ext == "xlsx"
    for row in files.values():
        assert "지원하지 않는" not in (row.error or "")

    texts = isolated_db.scalars(
        select(BidAttachmentText).order_by(
            BidAttachmentText.file_id, BidAttachmentText.page_or_para
        )
    ).all()
    by_file: dict[int, list[BidAttachmentText]] = {}
    for text in texts:
        by_file.setdefault(text.file_id, []).append(text)
    assert {text.extractor for text in by_file[files[1].id]} == {"docx"}
    assert {text.extractor for text in by_file[files[2].id]} == {"xlsx"}
    assert [text.text for text in by_file[files[1].id]] == ["제1조 목적", "제2조 범위"]
    assert "노트북" in by_file[files[2].id][1].text


def test_collect_notice_picks_docx_inside_zip(isolated_db: Any, tmp_path: Any) -> None:
    from sqlalchemy import select

    from src.app.models.attachments import BidAttachmentFile, BidAttachmentText

    docx = _build_docx(["압축 안 본문"])
    archive = _zip_bytes([("안내.txt", b"plain text"), ("본문.docx", docx)])

    result = _collect(isolated_db, archive, "첨부.zip", tmp_path)

    assert result.stored == (1,)
    assert _stored_path(tmp_path, 1, "docx").read_bytes() == docx
    row = isolated_db.scalars(select(BidAttachmentFile)).one()
    assert row.ext == "docx"
    assert "지원하지 않는" not in (row.error or "")
    texts = isolated_db.scalars(select(BidAttachmentText)).all()
    assert [text.extractor for text in texts] == ["docx"]
    assert "압축 안 본문" in texts[0].text


def test_collect_notice_keeps_pdf_and_hwpx_extractors(isolated_db: Any, tmp_path: Any) -> None:
    from sqlalchemy import select

    from src.app.models.attachments import BidAttachmentFile, BidAttachmentText
    from src.app.services.attachments.store import collect_notice

    pdf = _build_pdf(["Bid Notice Text For Attachment Extraction"])
    hwpx = _build_hwpx(["제1조 목적"])

    def handler(request: httpx.Request) -> httpx.Response:
        if str(request.url).endswith("/1"):
            return _attachment_response(pdf, "공고문.pdf")
        return _attachment_response(hwpx, "과업지시서.hwpx")

    with _client(handler) as client:
        result = collect_notice(
            isolated_db,
            bid_ntce_no=NOTICE_NO,
            bid_ntce_ord=NOTICE_ORD,
            raw_data=_raw_data(
                [(f"{G2B}/files/1", "공고문.pdf"), (f"{G2B}/files/2", "과업지시서.hwpx")]
            ),
            client=client,
            storage_root=tmp_path,
            now=datetime(2026, 12, 3, 0, 0, 0),
        )

    assert result.stored == (1, 2)
    files = {row.seq: row for row in isolated_db.scalars(select(BidAttachmentFile)).all()}
    texts = isolated_db.scalars(select(BidAttachmentText)).all()
    extractors = {(text.file_id, text.extractor) for text in texts}
    assert (files[1].id, "pdfplumber") in extractors
    assert (files[2].id, "hwpx") in extractors
    assert _stored_path(tmp_path, 1, "pdf").read_bytes() == pdf
    assert _stored_path(tmp_path, 2, "hwpx").read_bytes() == hwpx
