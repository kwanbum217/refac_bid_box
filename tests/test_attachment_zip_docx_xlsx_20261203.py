"""ZIP 안 지원 파일 1단계 추출과 DOCX·XLSX 본문 추출 회귀 시험.

메모리에서 만든 ZIP·DOCX·XLSX 픽스처만 씁니다. ZIP 시험은 CP949 항목 이름,
`..` 경로, 중첩 ZIP, 암호 항목, 항목 수·크기·압축률 상한을 모두 확인하고,
DOCX·XLSX 시험은 문서·시트·행 순서를 확인합니다. 새 심볼은 시험 함수 안에서
import 하므로 기준 코드에서는 수집 오류가 아니라 단언 실패로 떨어집니다.
"""

from __future__ import annotations

import io
import struct
import zipfile
import zlib
from typing import Any
from xml.sax.saxutils import escape

W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
S_NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
R_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
PKG_REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"


def _zip_bytes(entries: list[tuple[str, bytes]]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, payload in entries:
            archive.writestr(name, payload)
    return buffer.getvalue()


def _manual_zip(entries: list[tuple[bytes, bytes, int]]) -> bytes:
    """플래그를 직접 지정하는 최소 ZIP. CP949 이름·암호 항목 재현에 씁니다."""
    locals_: list[bytes] = []
    centrals: list[bytes] = []
    offset = 0
    for raw_name, payload, flag in entries:
        crc = zlib.crc32(payload) & 0xFFFFFFFF
        local = (
            struct.pack(
                "<4sHHHHHIIIHH",
                b"PK\x03\x04",
                20,
                flag,
                0,
                0,
                0,
                crc,
                len(payload),
                len(payload),
                len(raw_name),
                0,
            )
            + raw_name
            + payload
        )
        locals_.append(local)
        centrals.append(
            struct.pack(
                "<4sHHHHHHIIIHHHHHII",
                b"PK\x01\x02",
                20,
                20,
                flag,
                0,
                0,
                0,
                crc,
                len(payload),
                len(payload),
                len(raw_name),
                0,
                0,
                0,
                0,
                0,
                offset,
            )
            + raw_name
        )
        offset += len(local)
    central = b"".join(centrals)
    eocd = struct.pack(
        "<4sHHHHIIH",
        b"PK\x05\x06",
        0,
        0,
        len(entries),
        len(entries),
        len(central),
        sum(len(item) for item in locals_),
        0,
    )
    return b"".join(locals_) + central + eocd


def _hwpx(text: str) -> bytes:
    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        f'<hs:sec xmlns:hs="http://www.hancom.co.kr/hwpml/2011/section">'
        f"<hs:p><hs:t>{escape(text)}</hs:t></hs:p></hs:sec>"
    )
    return _zip_bytes([("Contents/section0.xml", xml.encode())])


def _docx(body: str) -> bytes:
    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        f'<w:document xmlns:w="{W_NS}"><w:body>{body}</w:body></w:document>'
    )
    return _zip_bytes([("word/document.xml", xml.encode())])


def _docx_paragraph(text: str) -> str:
    return f"<w:p><w:r><w:t>{escape(text)}</w:t></w:r></w:p>"


def _docx_table(rows: list[list[str]]) -> str:
    body = ""
    for row in rows:
        cells = "".join(f"<w:tc>{_docx_paragraph(cell)}</w:tc>" for cell in row)
        body += f"<w:tr>{cells}</w:tr>"
    return f"<w:tbl>{body}</w:tbl>"


def _xlsx(sheets: list[tuple[str, list[list[Any]]]]) -> bytes:
    shared: list[str] = []
    sheet_entries: list[tuple[str, bytes]] = []
    for index, (_, rows) in enumerate(sheets, start=1):
        row_xml = ""
        for row_number, row in enumerate(rows, start=1):
            cells = ""
            for column, value in enumerate(row, start=1):
                ref = f"{chr(64 + column)}{row_number}"
                if isinstance(value, str):
                    shared.append(value)
                    cells += f'<c r="{ref}" t="s"><v>{len(shared) - 1}</v></c>'
                else:
                    cells += f'<c r="{ref}"><v>{value}</v></c>'
            row_xml += f'<row r="{row_number}">{cells}</row>'
        sheet_entries.append(
            (
                f"xl/worksheets/sheet{index}.xml",
                (
                    '<?xml version="1.0" encoding="UTF-8"?>'
                    f'<worksheet xmlns="{S_NS}"><sheetData>{row_xml}</sheetData></worksheet>'
                ).encode(),
            )
        )
    shared_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        f'<sst xmlns="{S_NS}">'
        + "".join(f"<si><t>{escape(value)}</t></si>" for value in shared)
        + "</sst>"
    )
    sheet_tags = "".join(
        f'<sheet name="{escape(name)}" sheetId="{index}" r:id="rId{index}"/>'
        for index, (name, _) in enumerate(sheets, start=1)
    )
    workbook_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        f'<workbook xmlns="{S_NS}" xmlns:r="{R_NS}"><sheets>{sheet_tags}</sheets></workbook>'
    )
    rels_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        f'<Relationships xmlns="{PKG_REL_NS}">'
        + "".join(
            f'<Relationship Id="rId{index}" Type="{R_NS}/worksheet" '
            f'Target="worksheets/sheet{index}.xml"/>'
            for index in range(1, len(sheets) + 1)
        )
        + "</Relationships>"
    )
    return _zip_bytes(
        [
            ("xl/workbook.xml", workbook_xml.encode()),
            ("xl/_rels/workbook.xml.rels", rels_xml.encode()),
            ("xl/sharedStrings.xml", shared_xml.encode()),
            *sheet_entries,
        ]
    )


def _extract_or_none(data: bytes, name: str) -> list[Any] | None:
    """기준 코드의 UnsupportedFormatError 를 단언 실패로 바꿉니다."""
    from src.app.services.attachments.extract import (
        UnsupportedFormatError,
        extract_text,
    )

    try:
        return extract_text(data, name)
    except UnsupportedFormatError:
        return None


def test_zip_extracts_supported_members_in_archive_order() -> None:
    data = _zip_bytes(
        [
            ("공고문.hwpx", _hwpx("공고 본문")),
            ("과업지시서.docx", _docx(_docx_paragraph("과업 범위"))),
            ("산출내역.xlsx", _xlsx([("내역", [["품명", "수량"], ["케이블", 3]])])),
            ("설명.txt", "지원하지 않는 형식".encode()),
        ]
    )

    units = _extract_or_none(data, "첨부묶음.zip")

    assert units is not None
    assert [unit.unit_type for unit in units] == ["file", "file", "file"]
    assert [unit.extractor for unit in units] == ["zip", "zip", "zip"]
    assert units[0].text.startswith("[공고문.hwpx]\n공고 본문")
    assert units[1].text.startswith("[과업지시서.docx]\n과업 범위")
    assert units[2].text.startswith("[산출내역.xlsx]\n품명 수량\n케이블 3")


def test_zip_does_not_extract_nested_zip() -> None:
    inner = _zip_bytes([("안쪽.hwpx", _hwpx("안쪽 본문"))])
    data = _zip_bytes(
        [
            ("바깥.hwpx", _hwpx("바깥 본문")),
            ("중첩.zip", inner),
        ]
    )

    units = _extract_or_none(data, "중첩묶음.zip")

    assert units is not None
    assert len(units) == 1
    assert "바깥 본문" in units[0].text
    assert "안쪽 본문" not in units[0].text


def test_zip_with_only_nested_zip_returns_empty() -> None:
    inner = _zip_bytes([("안쪽.hwpx", _hwpx("안쪽 본문"))])
    data = _zip_bytes([("중첩.zip", inner)])

    units = _extract_or_none(data, "중첩만.zip")

    assert units == []


def test_zip_decodes_cp949_member_name() -> None:
    data = _manual_zip(
        [
            ("공고문.hwpx".encode("cp949"), _hwpx("한글 이름 본문"), 0),
        ]
    )

    units = _extract_or_none(data, "cp949.zip")

    assert units is not None
    assert len(units) == 1
    assert units[0].text.startswith("[공고문.hwpx]\n한글 이름 본문")


def test_zip_skips_encrypted_member_and_keeps_others() -> None:
    data = _manual_zip(
        [
            (b"locked.hwpx", _hwpx("암호 본문"), 1),
            (b"open.hwpx", _hwpx("열린 본문"), 0),
        ]
    )

    units = _extract_or_none(data, "암호묶음.zip")

    assert units is not None
    assert len(units) == 1
    assert units[0].text.startswith("[open.hwpx]\n열린 본문")


def test_zip_path_traversal_name_is_read_without_disk_write(
    tmp_path: Any,
    monkeypatch: Any,
) -> None:
    monkeypatch.chdir(tmp_path)
    data = _zip_bytes([("../evil.hwpx", _hwpx("경로 항목 본문"))])

    units = _extract_or_none(data, "경로묶음.zip")

    assert units is not None
    assert len(units) == 1
    assert "경로 항목 본문" in units[0].text
    assert list(tmp_path.rglob("*")) == []


def test_zip_entry_count_cap_skips_remainder(monkeypatch: Any) -> None:
    from src.app.services.attachments import extract

    monkeypatch.setattr(extract, "MAX_ZIP_ENTRIES", 1)
    data = _zip_bytes(
        [
            ("첫째.hwpx", _hwpx("첫째 본문")),
            ("둘째.hwpx", _hwpx("둘째 본문")),
        ]
    )

    units = _extract_or_none(data, "항목수.zip")

    assert units is not None
    assert len(units) == 1
    assert "첫째 본문" in units[0].text


def test_zip_entry_size_cap_skips_member(monkeypatch: Any) -> None:
    from src.app.services.attachments import extract

    monkeypatch.setattr(extract, "MAX_ZIP_ENTRY_BYTES", 32)
    data = _zip_bytes([("큰문서.hwpx", _hwpx("상한을 넘는 본문"))])

    units = _extract_or_none(data, "크기상한.zip")

    assert units is not None
    assert units == []


def test_zip_total_size_cap_skips_remainder(monkeypatch: Any) -> None:
    from src.app.services.attachments import extract

    monkeypatch.setattr(extract, "MAX_ZIP_TOTAL_BYTES", 0)
    data = _zip_bytes([("문서.hwpx", _hwpx("전체 상한 본문"))])

    units = _extract_or_none(data, "전체상한.zip")

    assert units is not None
    assert units == []


def test_zip_compression_ratio_cap_skips_bomb(monkeypatch: Any) -> None:
    from src.app.services.attachments import extract

    monkeypatch.setattr(extract, "MAX_ZIP_COMPRESSION_RATIO", 10)
    monkeypatch.setattr(extract, "ZIP_RATIO_MIN_BYTES", 0)
    data = _zip_bytes(
        [
            ("폭탄.txt", ("가" * 4096).encode()),
            ("정상.hwpx", _hwpx("정상 본문")),
        ]
    )

    units = _extract_or_none(data, "압축률.zip")

    assert units is not None
    assert len(units) == 1
    assert "정상 본문" in units[0].text
    assert "폭탄" not in units[0].text


def test_docx_extracts_paragraphs_and_table_cells_in_order() -> None:
    body = (
        _docx_paragraph("첫 문단")
        + _docx_table([["표 첫째", "표 둘째"], ["표 셋째", "표 넷째"]])
        + _docx_paragraph("마지막 문단")
    )

    units = _extract_or_none(_docx(body), "과업지시서.docx")

    assert units is not None
    assert [(unit.unit_type, unit.text) for unit in units] == [
        ("para", "첫 문단"),
        ("cell", "표 첫째"),
        ("cell", "표 둘째"),
        ("cell", "표 셋째"),
        ("cell", "표 넷째"),
        ("para", "마지막 문단"),
    ]
    assert [unit.table_index for unit in units[1:5]] == [1, 1, 1, 1]
    assert [unit.cell_index for unit in units[1:5]] == [1, 2, 3, 4]
    assert all(unit.extractor == "docx" for unit in units)


def test_xlsx_extracts_shared_strings_and_numbers_in_sheet_order() -> None:
    data = _xlsx(
        [
            ("공고", [["품명", "수량"], ["케이블", 3]]),
            ("기준", [["적격심사", 1]]),
        ]
    )

    units = _extract_or_none(data, "산출내역.xlsx")

    assert units is not None
    assert [unit.text for unit in units] == [
        "품명 수량",
        "케이블 3",
        "적격심사 1",
    ]
    assert [unit.index for unit in units] == [1, 2, 3]
    assert all(unit.unit_type == "row" for unit in units)
    assert all(unit.extractor == "xlsx" for unit in units)


def test_corrupt_docx_xml_raises_corrupt_error() -> None:
    from src.app.services.attachments.extract import CorruptAttachmentError

    data = _zip_bytes([("word/document.xml", b"<w:document><w:body><w:p>")])

    error: Exception | None = None
    try:
        _extract_or_none(data, "깨진.docx")
    except Exception as exc:
        error = exc
    assert isinstance(error, CorruptAttachmentError)


def test_corrupt_xlsx_xml_raises_corrupt_error() -> None:
    from src.app.services.attachments.extract import CorruptAttachmentError

    data = _zip_bytes([("xl/worksheets/sheet1.xml", b"<worksheet><sheetData>")])

    error: Exception | None = None
    try:
        _extract_or_none(data, "깨진.xlsx")
    except Exception as exc:
        error = exc
    assert isinstance(error, CorruptAttachmentError)


def test_docx_xml_size_cap_raises_limit_error(monkeypatch: Any) -> None:
    from src.app.services.attachments import extract

    monkeypatch.setattr(extract, "MAX_OFFICE_XML_BYTES", 16)

    error: Exception | None = None
    try:
        _extract_or_none(_docx(_docx_paragraph("상한을 넘는 문단")), "큰문서.docx")
    except Exception as exc:
        error = exc
    assert isinstance(error, extract.ExtractionLimitError)
