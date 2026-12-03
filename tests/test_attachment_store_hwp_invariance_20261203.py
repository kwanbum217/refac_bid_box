"""첨부 저장 경로의 HWP·HWPX·PDF·ZIP 회귀(불변) 시험.

Q-22(d4b8bfcc, 행별 extractor + DOCX·XLSX 저장) 뒤에도 기존 형식의 저장 결과가
그대로인지 고정합니다. HWP·PDF·HWPX·ZIP(HWP 한 개 포함) 첨부를 한 공고에 넣고
`collect_notice` 가 만드는 `bid_attachment_files` 행(ext, stored_path, size,
sha256, error)과 `bid_attachment_texts` 행(extractor, 단위 순서, 텍스트)을
단언합니다. 기대값은 Q-22 이전 커밋 73dc4af1 의 store.py 와 같은 입력에서 얻은
값이며, HWP OLE 컨테이너는 가짜 객체로 바꿔 네트워크·실제 파일 없이 돌립니다.
"""

from __future__ import annotations

import hashlib
import io
import zipfile
from datetime import datetime
from typing import Any
from urllib.parse import quote

import httpx
import pytest

G2B = "https://www.g2b.go.kr"
NOTICE_NO = "R26BK01234567"
NOTICE_ORD = "00"
NOW = datetime(2026, 12, 3, 0, 0, 0)

OLE_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
PARA_HEADER = 0x10 + 50
PARA_TEXT = 0x10 + 51


class _FakeOle:
    """olefile.OleFileIO 대역. 시험이 만든 스트림만 돌려줍니다."""

    def __init__(self, streams: dict[str, bytes]) -> None:
        self._streams = streams
        self.closed = False

    def listdir(self) -> list[list[str]]:
        return [name.split("/") for name in self._streams]

    def exists(self, name: str) -> bool:
        return name in self._streams

    def openstream(self, name: str) -> io.BytesIO:
        if name not in self._streams:
            raise OSError(name)
        return io.BytesIO(self._streams[name])

    def close(self) -> None:
        self.closed = True


def _record(tag_id: int, level: int, data: bytes = b"") -> bytes:
    size = len(data)
    if size >= 0xFFF:
        header = tag_id | (level << 10) | (0xFFF << 20)
        return header.to_bytes(4, "little") + size.to_bytes(4, "little") + data
    header = tag_id | (level << 10) | (size << 20)
    return header.to_bytes(4, "little") + data


def _build_hwp(paragraphs: list[str]) -> tuple[bytes, dict[str, bytes]]:
    """HWP 5.x 본문 문단을 담은 가짜 OLE 스트림과 매직 바이트를 만듭니다."""
    section = b"".join(
        _record(PARA_HEADER, 0) + _record(PARA_TEXT, 1, text.encode("utf-16-le"))
        for text in paragraphs
    )
    header = (
        b"HWP Document File".ljust(32, b"\x00")
        + b"\x05\x00\x00\x00"
        + (0).to_bytes(4, "little")
        + b"\x00" * 216
    )
    return OLE_MAGIC + b"\x00" * 64, {"FileHeader": header, "BodyText/Section0": section}


def _zip_bytes(entries: list[tuple[str, bytes]]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, payload in entries:
            archive.writestr(name, payload)
    return buffer.getvalue()


def _build_pdf(pages: list[str]) -> bytes:
    """쪽마다 텍스트 한 줄을 담은 최소 PDF."""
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
    body = "".join(f"<hp:p><hp:run><hp:t>{text}</hp:t></hp:run></hp:p>" for text in paragraphs)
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


def _raw_data(entries: list[tuple[str, str]]) -> dict[str, str]:
    data: dict[str, str] = {}
    for number, (url, name) in enumerate(entries, start=1):
        data[f"ntceSpecDocUrl{number}"] = url
        data[f"ntceSpecFileNm{number}"] = name
    return data


def _attachment_response(payload: bytes, name: str) -> httpx.Response:
    return httpx.Response(
        200,
        headers={
            "content-type": "application/octet-stream",
            "content-disposition": f"attachment; filename*=UTF-8''{quote(name)}",
        },
        content=payload,
    )


def _install_fake_ole(monkeypatch: pytest.MonkeyPatch, streams: dict[str, bytes]) -> None:
    from src.app.services.attachments import hwp as hwp_module

    monkeypatch.setattr(hwp_module.olefile, "OleFileIO", lambda _source: _FakeOle(streams))


def _texts_by_seq(session: Any, files: dict[int, Any]) -> dict[int, list[Any]]:
    from sqlalchemy import select

    from src.app.models.attachments import BidAttachmentText

    rows = session.scalars(
        select(BidAttachmentText).order_by(
            BidAttachmentText.file_id, BidAttachmentText.page_or_para
        )
    ).all()
    by_file: dict[int, list[Any]] = {}
    for text in rows:
        by_file.setdefault(text.file_id, []).append(text)
    return {seq: by_file.get(row.id, []) for seq, row in files.items()}


def test_collect_notice_keeps_pdf_hwp_hwpx_and_zip_rows(
    isolated_db: Any, tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sqlalchemy import select

    from src.app.models.attachments import BidAttachmentFile
    from src.app.services.attachments.store import collect_notice

    hwp, hwp_streams = _build_hwp(["제1조 목적", "제2조 범위"])
    hwpx = _build_hwpx(["제1조 목적", "제2조 범위"])
    pdf = _build_pdf(["Bid Notice Text For Attachment Extraction"])
    archive = _zip_bytes([("안내.txt", b"plain text"), ("본문.hwp", hwp)])
    _install_fake_ole(monkeypatch, hwp_streams)

    payloads = {
        1: (pdf, "공고문.pdf"),
        2: (hwp, "과업지시서.hwp"),
        3: (hwpx, "과업지시서.hwpx"),
        4: (archive, "첨부.zip"),
    }

    def handler(request: httpx.Request) -> httpx.Response:
        seq = int(str(request.url).rsplit("/", 1)[-1])
        return _attachment_response(*payloads[seq])

    raw_data = _raw_data([(f"{G2B}/files/{seq}", name) for seq, (_, name) in payloads.items()])
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        result = collect_notice(
            isolated_db,
            bid_ntce_no=NOTICE_NO,
            bid_ntce_ord=NOTICE_ORD,
            raw_data=raw_data,
            client=client,
            storage_root=tmp_path,
            now=NOW,
        )

    assert result.stored == (1, 2, 3, 4)
    assert result.failed == ()
    assert result.skipped == ()

    files = {row.seq: row for row in isolated_db.scalars(select(BidAttachmentFile)).all()}
    assert set(files) == {1, 2, 3, 4}
    expected = {
        1: ("pdf", pdf, "공고문.pdf"),
        2: ("hwp", hwp, "과업지시서.hwp"),
        3: ("hwpx", hwpx, "과업지시서.hwpx"),
        4: ("hwp", hwp, "본문.hwp"),
    }
    for seq, (ext, payload, name) in expected.items():
        row = files[seq]
        path = tmp_path / NOTICE_NO / NOTICE_ORD / f"{seq}.{ext}"
        assert row.ext == ext
        assert row.file_name == name
        assert row.status == "stored"
        assert row.error is None
        assert row.size == len(payload)
        assert row.sha256 == hashlib.sha256(payload).hexdigest()
        assert row.stored_path == f"{NOTICE_NO}/{NOTICE_ORD}/{seq}.{ext}"
        assert path.read_bytes() == payload

    # ZIP 은 압축 바이트가 아니라 안의 HWP 항목을 저장합니다.
    assert (tmp_path / NOTICE_NO / NOTICE_ORD / "4.hwp").read_bytes() != archive

    texts = _texts_by_seq(isolated_db, files)
    assert [(row.page_or_para, row.extractor, row.text) for row in texts[1]] == [
        (1, "pdfplumber", "Bid Notice Text For Attachment Extraction")
    ]
    assert [(row.page_or_para, row.extractor, row.text) for row in texts[2]] == [
        (0, "hwp", "제1조 목적"),
        (1, "hwp", "제2조 범위"),
    ]
    assert [(row.page_or_para, row.extractor, row.text) for row in texts[3]] == [
        (1, "hwpx", "제1조 목적"),
        (2, "hwpx", "제2조 범위"),
    ]
    assert [(row.page_or_para, row.extractor, row.text) for row in texts[4]] == [
        (0, "hwp", "제1조 목적"),
        (1, "hwp", "제2조 범위"),
    ]


def test_format_maps_keep_preexisting_hwp_hwpx_pdf_values() -> None:
    from src.app.services.attachments.store import _FORMAT_EXT, _FORMAT_EXTRACTOR

    assert {pdf: _FORMAT_EXT[pdf] for pdf in ("pdf", "hwpx", "hwp")} == {
        "pdf": "pdf",
        "hwpx": "hwpx",
        "hwp": "hwp",
    }
    assert {name: _FORMAT_EXTRACTOR[name] for name in ("pdf", "hwpx", "hwp")} == {
        "pdf": "pdfplumber",
        "hwpx": "hwpx",
        "hwp": "hwp",
    }
