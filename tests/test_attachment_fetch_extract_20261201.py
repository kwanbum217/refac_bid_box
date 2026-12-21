"""공고 첨부 내려받기·텍스트 추출 순수 계층 시험.

네트워크를 실제로 쓰지 않고 httpx.MockTransport 로 응답을 대신합니다. PDF 는
시험 안에서 최소 바이트를 만들고, HWPX·zip 도 zipfile 로 직접 만듭니다. 새
심볼은 시험 함수 안에서 import 합니다.
"""

from __future__ import annotations

import io
import zipfile
from typing import Any

import httpx
import pytest

G2B = "https://www.g2b.go.kr"


def _build_pdf(text: str) -> bytes:
    stream = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET".encode("latin-1")
    objects: dict[int, bytes] = {
        1: b"<< /Type /Catalog /Pages 2 0 R >>",
        2: b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        3: (
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            b"/Resources << /Font << /F1 5 0 R >> >> /Contents 4 0 R >>"
        ),
        4: (
            b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream"
        ),
        5: b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>",
    }
    out = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets: dict[int, int] = {}
    for object_id in sorted(objects):
        offsets[object_id] = len(out)
        out += f"{object_id} 0 obj\n".encode("latin-1") + objects[object_id] + b"\nendobj\n"
    xref_offset = len(out)
    size = len(objects) + 1
    out += f"xref\n0 {size}\n".encode("latin-1")
    out += b"0000000000 65535 f \n"
    for object_id in sorted(objects):
        out += f"{offsets[object_id]:010d} 00000 n \n".encode("latin-1")
    out += b"trailer\n<< /Size " + str(size).encode() + b" /Root 1 0 R >>\n"
    out += b"startxref\n" + str(xref_offset).encode() + b"\n%%EOF\n"
    return bytes(out)


def _paragraph(text: str) -> str:
    return f"<hp:p><hp:run><hp:t>{text}</hp:t></hp:run></hp:p>"


def _table(rows: list[list[str]]) -> str:
    body: list[str] = []
    for row in rows:
        body.append("<hp:tr>")
        for cell in row:
            body.append(f"<hp:tc>{_paragraph(cell)}</hp:tc>")
        body.append("</hp:tr>")
    return "<hp:tbl>" + "".join(body) + "</hp:tbl>"


def _build_hwpx(paragraphs: list[str], rows: list[list[str]] | None = None) -> bytes:
    body = "".join(_paragraph(text) for text in paragraphs)
    if rows:
        body += _table(rows)
    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<hs:sec xmlns:hs="urn:hs" xmlns:hp="urn:hp">'
        f"{body}</hs:sec>"
    )
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("mimetype", "application/hwp+zip")
        archive.writestr("Contents/section0.xml", xml)
    return buffer.getvalue()


def _build_zip(entries: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, payload in entries.items():
            info = zipfile.ZipInfo(name, date_time=(2020, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(info, payload)
    return buffer.getvalue()


def _mock_client(handler: Any) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_detect_format_uses_magic_bytes() -> None:
    from src.app.services.attachments.extract import detect_format

    assert detect_format(_build_pdf("x"), "공고문.pdf") == "pdf"
    assert detect_format(_build_hwpx(["본문"]), "공고문.hwpx") == "hwpx"
    assert detect_format(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"x" * 8, "공고문.hwp") == "hwp"
    assert detect_format(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"x" * 8, "공고문.doc") == "unknown"
    assert detect_format(_build_zip({"word/document.xml": b"<x/>"}), "a.zip") == "docx"
    assert detect_format(_build_zip({"xl/workbook.xml": b"<x/>"}), "a.zip") == "xlsx"
    assert detect_format(_build_zip({"readme.txt": b"hi"}), "a.zip") == "zip"
    assert detect_format(b"RANDOM", "a.bin") == "unknown"
    assert detect_format(b"", "a.bin") == "unknown"


def test_zip_fixture_bytes_are_deterministic_across_workers() -> None:
    data = _build_zip({"readme.txt": b"hi"})

    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        assert archive.infolist()[0].date_time == (2020, 1, 1, 0, 0, 0)


def test_extract_pdf_returns_page_units() -> None:
    from src.app.services.attachments.extract import extract_text

    units = extract_text(_build_pdf("Bid Notice Text"), "공고문.pdf")

    assert [(unit.unit_type, unit.index) for unit in units] == [("page", 1)]
    assert "Bid Notice Text" in units[0].text


def test_extract_hwpx_keeps_paragraph_and_table_cell_order() -> None:
    from src.app.services.attachments.extract import extract_text

    data = _build_hwpx(["제1조 목적", "", "제2조 범위"], [["지체상금률", "1/1000"]])
    units = extract_text(data, "과업지시서.hwpx")

    assert [unit.text for unit in units] == ["제1조 목적", "제2조 범위", "지체상금률", "1/1000"]
    assert [unit.index for unit in units] == [1, 2, 3, 4]
    assert {unit.unit_type for unit in units} == {"para"}


@pytest.mark.parametrize(
    ("data", "name", "format_name"),
    [
        (_build_zip({"word/document.xml": b"<x/>"}), "공고문.docx", "docx"),
        (_build_zip({"xl/workbook.xml": b"<x/>"}), "내역.xlsx", "xlsx"),
        (_build_zip({"readme.txt": b"hi"}), "묶음.zip", "zip"),
        (b"RANDOMBYTES", "알수없음.bin", "unknown"),
    ],
    ids=["docx-zip", "xlsx-zip", "plain-zip", "unknown"],
)
def test_unsupported_formats_are_classified(data: bytes, name: str, format_name: str) -> None:
    from src.app.services.attachments.extract import UnsupportedFormatError, extract_text

    with pytest.raises(UnsupportedFormatError) as excinfo:
        extract_text(data, name)

    assert excinfo.value.format == format_name


def test_broken_hwp_container_is_corrupt_not_unsupported() -> None:
    from src.app.services.attachments.extract import CorruptAttachmentError, extract_text

    with pytest.raises(CorruptAttachmentError):
        extract_text(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"x" * 8, "공고문.hwp")


def test_corrupt_pdf_is_reported() -> None:
    from src.app.services.attachments.extract import CorruptAttachmentError, extract_text

    with pytest.raises(CorruptAttachmentError):
        extract_text(b"%PDF-1.4 broken body", "깨진.pdf")


def test_download_attachment_returns_bytes_type_and_name() -> None:
    from src.app.services.attachments.fetch import download_attachment

    def handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == f"{G2B}/files/1"
        return httpx.Response(
            200,
            headers={
                "content-type": "application/hwp",
                "content-disposition": "attachment; filename*=UTF-8''%EA%B3%B5%EA%B3%A0%EB%AC%B8.hwp",
            },
            content=b"payload",
        )

    with _mock_client(handler) as client:
        data, content_type, name = download_attachment(f"{G2B}/files/1", client=client)

    assert data == b"payload"
    assert content_type == "application/hwp"
    assert name == "공고문.hwp"


def test_download_attachment_falls_back_to_url_name() -> None:
    from src.app.services.attachments.fetch import download_attachment

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"payload")

    with _mock_client(handler) as client:
        _, _, name = download_attachment(f"{G2B}/files/notice%20spec.pdf", client=client)

    assert name == "notice spec.pdf"


def test_redirect_outside_allowed_host_is_refused() -> None:
    from src.app.services.attachments.fetch import AttachmentHostError, download_attachment

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.host == "www.g2b.go.kr"
        return httpx.Response(302, headers={"location": "https://evil.example/steal"})

    with _mock_client(handler) as client, pytest.raises(AttachmentHostError):
        download_attachment(f"{G2B}/files/1", client=client)


def test_redirect_inside_allowed_host_is_followed() -> None:
    from src.app.services.attachments.fetch import download_attachment

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/files/1":
            return httpx.Response(302, headers={"location": f"{G2B}/files/2"})
        return httpx.Response(200, content=b"final")

    with _mock_client(handler) as client:
        data, _, _ = download_attachment(f"{G2B}/files/1", client=client)

    assert data == b"final"


def test_download_rejects_oversized_attachment() -> None:
    from src.app.services.attachments.fetch import AttachmentTooLargeError, download_attachment

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"x" * 2048)

    with _mock_client(handler) as client, pytest.raises(AttachmentTooLargeError):
        download_attachment(f"{G2B}/files/1", client=client, max_bytes=1024)


@pytest.mark.parametrize(
    ("name", "payload"),
    [
        ("setup.exe", b"plain"),
        ("notice.bin", b"MZ" + b"\x00" * 8),
        ("tool.bin", b"\x7fELF" + b"\x00" * 8),
    ],
)
def test_download_rejects_executables(name: str, payload: bytes) -> None:
    from src.app.services.attachments.fetch import (
        ExecutableAttachmentError,
        download_attachment,
    )

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=payload)

    with _mock_client(handler) as client, pytest.raises(ExecutableAttachmentError):
        download_attachment(f"{G2B}/files/{name}", client=client)


def test_download_retries_transient_failures() -> None:
    from src.app.services.attachments.fetch import download_attachment

    calls = {"count": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["count"] += 1
        if calls["count"] < 3:
            return httpx.Response(503)
        return httpx.Response(200, content=b"ok")

    with _mock_client(handler) as client:
        data, _, _ = download_attachment(f"{G2B}/files/1", client=client)

    assert data == b"ok"
    assert calls["count"] == 3


def test_download_gives_up_after_retries() -> None:
    from src.app.services.attachments.fetch import DownloadFailedError, download_attachment

    calls = {"count": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["count"] += 1
        return httpx.Response(500)

    with _mock_client(handler) as client, pytest.raises(DownloadFailedError):
        download_attachment(f"{G2B}/files/1", client=client, retries=2)

    assert calls["count"] == 2


def test_unpack_archive_expands_nested_zip_within_depth() -> None:
    from src.app.services.attachments.fetch import unpack_archive

    inner = _build_zip({"deep.txt": b"deep"})
    outer = _build_zip({"inner.zip": inner})

    members = unpack_archive(outer)

    assert [(member.name, member.data) for member in members] == [("inner.zip/deep.txt", b"deep")]


def test_unpack_archive_refuses_excessive_depth() -> None:
    from src.app.services.attachments.fetch import ArchiveDepthError, unpack_archive

    level3 = _build_zip({"deep.txt": b"deep"})
    level2 = _build_zip({"level3.zip": level3})
    level1 = _build_zip({"level2.zip": level2})

    with pytest.raises(ArchiveDepthError):
        unpack_archive(level1)


@pytest.mark.parametrize(
    "name", ["../evil.txt", "docs/../../evil.txt", "/etc/passwd", "C:/evil.txt"]
)
def test_unpack_archive_refuses_zip_slip(name: str) -> None:
    from src.app.services.attachments.fetch import ArchiveSlipError, unpack_archive

    with pytest.raises(ArchiveSlipError):
        unpack_archive(_build_zip({name: b"payload"}))


def test_unpack_archive_refuses_total_size_over_limit() -> None:
    from src.app.services.attachments.fetch import ArchiveTooLargeError, unpack_archive

    with pytest.raises(ArchiveTooLargeError):
        unpack_archive(_build_zip({"a.txt": b"x" * 64}), max_total_bytes=32)


def test_unpack_archive_refuses_too_many_entries() -> None:
    from src.app.services.attachments.fetch import ArchiveEntryLimitError, unpack_archive

    data = _build_zip({"a.txt": b"a", "b.txt": b"b", "c.txt": b"c"})

    with pytest.raises(ArchiveEntryLimitError):
        unpack_archive(data, max_entries=2)


def test_unpack_archive_keeps_hwpx_member_as_document() -> None:
    from src.app.services.attachments.fetch import unpack_archive

    hwpx = _build_hwpx(["본문"])
    members = unpack_archive(_build_zip({"과업지시서.hwpx": hwpx}))

    assert len(members) == 1
    assert members[0].name == "과업지시서.hwpx"
    assert members[0].format == "hwpx"
    assert members[0].data == hwpx


def test_collect_notice_attachments_caps_zip_and_reports_failures() -> None:
    from src.app.services.attachments.fetch import collect_notice_attachments

    raw_data = {
        "ntceSpecFileNm1": "첨부묶음.zip",
        "ntceSpecDocUrl1": f"{G2B}/files/zip",
        "ntceSpecFileNm2": "과업지시서.hwpx",
        "ntceSpecDocUrl2": f"{G2B}/files/fail",
    }

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/files/zip":
            return httpx.Response(200, content=_build_zip({"docs/readme.txt": b"hi"}))
        return httpx.Response(500)

    with _mock_client(handler) as client:
        batch = collect_notice_attachments(raw_data, client=client)

    assert [file.name for file in batch.files] == ["첨부묶음.zip"]
    assert batch.files[0].format == "zip"
    assert [member.name for member in batch.files[0].members] == ["docs/readme.txt"]
    assert [(failure.name, failure.url) for failure in batch.failures] == [
        ("과업지시서.hwpx", f"{G2B}/files/fail")
    ]


def test_collect_notice_attachments_requests_at_most_ten_files() -> None:
    from src.app.services.attachments.fetch import collect_notice_attachments

    raw_data: dict[str, Any] = {}
    for number in range(1, 13):
        raw_data[f"ntceSpecFileNm{number}"] = f"첨부{number}.pdf"
        raw_data[f"ntceSpecDocUrl{number}"] = f"{G2B}/files/{number}"
    requested: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested.append(request.url.path)
        return httpx.Response(200, content=_build_pdf("Notice"))

    with _mock_client(handler) as client:
        batch = collect_notice_attachments(raw_data, client=client)

    assert len(requested) == 10
    assert len(batch.files) == 10
    assert batch.failures == ()
