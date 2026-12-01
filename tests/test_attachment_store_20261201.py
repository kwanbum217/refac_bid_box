"""공고 첨부 수집·저장·보존 시험.

네트워크는 httpx.MockTransport 로 대신하고, 저장 루트는 tmp_path 를 씁니다.
운영 DB·Redis·Docker 를 쓰지 않으며 새 심볼은 시험 함수 안에서 import 합니다.
"""

from __future__ import annotations

import hashlib
import io
import zipfile
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest

G2B = "https://www.g2b.go.kr"
NOTICE_NO = "R26BK01234567"
NOTICE_ORD = "00"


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


def _build_hwpx(paragraphs: list[str]) -> bytes:
    body = "".join(f"<hp:p><hp:run><hp:t>{text}</hp:t></hp:run></hp:p>" for text in paragraphs)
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
            "content-disposition": f"attachment; filename*=UTF-8''{name}",
        },
        content=payload,
    )


def _stored_path(tmp_path: Path, seq: int, ext: str) -> Path:
    return tmp_path / NOTICE_NO / NOTICE_ORD / f"{seq}.{ext}"


def test_collect_notice_stores_pdf_with_texts(isolated_db, tmp_path: Path) -> None:
    from sqlalchemy import select

    from src.app.models.attachments import BidAttachmentFile, BidAttachmentText
    from src.app.services.attachments.store import collect_notice

    pdf = _build_pdf("Bid Notice Text")
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        return _attachment_response(pdf, "%EA%B3%B5%EA%B3%A0%EB%AC%B8.pdf")

    now = datetime(2026, 12, 1, 3, 0, 0)
    with _client(handler) as client:
        result = collect_notice(
            isolated_db,
            bid_ntce_no=NOTICE_NO,
            bid_ntce_ord=NOTICE_ORD,
            raw_data=_raw_data([(f"{G2B}/files/1", "공고문.pdf")]),
            client=client,
            storage_root=tmp_path,
            now=now,
        )

    assert result.stored == (1,)
    assert result.failed == ()
    assert result.skipped == ()
    assert calls == [f"{G2B}/files/1"]

    target = _stored_path(tmp_path, 1, "pdf")
    assert target.read_bytes() == pdf

    row = isolated_db.scalars(select(BidAttachmentFile)).one()
    assert row.status == "stored"
    assert row.sha256 == hashlib.sha256(pdf).hexdigest()
    assert row.size == len(pdf)
    assert row.ext == "pdf"
    assert row.fetched_at == now
    assert row.stored_path == f"{NOTICE_NO}/{NOTICE_ORD}/1.pdf"

    texts = isolated_db.scalars(select(BidAttachmentText)).all()
    assert len(texts) == 1
    assert texts[0].page_or_para == 1
    assert texts[0].extractor == "pdfplumber"
    assert "Bid Notice Text" in texts[0].text


def test_collect_notice_stores_hwpx_paragraph_texts(isolated_db, tmp_path: Path) -> None:
    from sqlalchemy import select

    from src.app.models.attachments import BidAttachmentText
    from src.app.services.attachments.store import collect_notice

    hwpx = _build_hwpx(["제1조 목적", "제2조 범위"])

    def handler(request: httpx.Request) -> httpx.Response:
        return _attachment_response(hwpx, "%EA%B3%BC%EC%97%85%EC%A7%80%EC%8B%9C%EC%84%9C.hwpx")

    with _client(handler) as client:
        result = collect_notice(
            isolated_db,
            bid_ntce_no=NOTICE_NO,
            bid_ntce_ord=NOTICE_ORD,
            raw_data=_raw_data([(f"{G2B}/files/1", "과업지시서.hwpx")]),
            client=client,
            storage_root=tmp_path,
        )

    assert result.stored == (1,)
    assert _stored_path(tmp_path, 1, "hwpx").read_bytes() == hwpx
    texts = isolated_db.scalars(
        select(BidAttachmentText).order_by(BidAttachmentText.page_or_para)
    ).all()
    assert [text.text for text in texts] == ["제1조 목적", "제2조 범위"]
    assert {text.extractor for text in texts} == {"hwpx"}


def test_collect_notice_records_failure_after_retries(isolated_db, tmp_path: Path) -> None:
    from sqlalchemy import select

    from src.app.models.attachments import BidAttachmentFile
    from src.app.services.attachments.store import collect_notice

    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        return httpx.Response(500, content=b"boom")

    with _client(handler) as client:
        result = collect_notice(
            isolated_db,
            bid_ntce_no=NOTICE_NO,
            bid_ntce_ord=NOTICE_ORD,
            raw_data=_raw_data([(f"{G2B}/files/1", "공고문.pdf")]),
            client=client,
            storage_root=tmp_path,
        )

    assert result.failed == (1,)
    assert result.stored == ()
    assert len(calls) == 3
    assert not _stored_path(tmp_path, 1, "pdf").exists()

    row = isolated_db.scalars(select(BidAttachmentFile)).one()
    assert row.status == "failed"
    assert row.error
    assert len(row.error) <= 500
    assert "HTTP 500" in row.error


def test_collect_notice_skips_unchanged_file_on_rerun(isolated_db, tmp_path: Path) -> None:
    from sqlalchemy import func, select

    from src.app.models.attachments import BidAttachmentFile, BidAttachmentText
    from src.app.services.attachments.store import collect_notice

    pdf = _build_pdf("Bid Notice Text")
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        return _attachment_response(pdf, "notice.pdf")

    kwargs: dict[str, Any] = {
        "bid_ntce_no": NOTICE_NO,
        "bid_ntce_ord": NOTICE_ORD,
        "raw_data": _raw_data([(f"{G2B}/files/1", "공고문.pdf")]),
        "storage_root": tmp_path,
    }
    with _client(handler) as client:
        first = collect_notice(isolated_db, client=client, **kwargs)
        fetched_at = isolated_db.scalars(select(BidAttachmentFile)).one().fetched_at
        calls_after_first = len(calls)
        second = collect_notice(isolated_db, client=client, **kwargs)
        calls_after_second = len(calls)

    assert first.stored == (1,)
    assert calls_after_first == 1
    assert second.skipped == (1,)
    assert second.stored == ()
    assert calls_after_second == 1

    row = isolated_db.scalars(select(BidAttachmentFile)).one()
    assert row.fetched_at == fetched_at
    count = isolated_db.scalar(select(func.count()).select_from(BidAttachmentText))
    assert count == 1
    assert _stored_path(tmp_path, 1, "pdf").read_bytes() == pdf


def test_collect_notice_force_redownloads_and_skips_unchanged(isolated_db, tmp_path: Path) -> None:
    from sqlalchemy import func, select

    from src.app.models.attachments import BidAttachmentFile, BidAttachmentText
    from src.app.services.attachments.store import collect_notice

    pdf = _build_pdf("Bid Notice Text")
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        return _attachment_response(pdf, "notice.pdf")

    kwargs: dict[str, Any] = {
        "bid_ntce_no": NOTICE_NO,
        "bid_ntce_ord": NOTICE_ORD,
        "raw_data": _raw_data([(f"{G2B}/files/1", "공고문.pdf")]),
        "storage_root": tmp_path,
    }
    with _client(handler) as client:
        first = collect_notice(isolated_db, client=client, **kwargs)
        fetched_at = isolated_db.scalars(select(BidAttachmentFile)).one().fetched_at
        second = collect_notice(isolated_db, client=client, force=True, **kwargs)

    assert first.stored == (1,)
    assert len(calls) == 2
    assert second.skipped == (1,)
    assert second.stored == ()

    row = isolated_db.scalars(select(BidAttachmentFile)).one()
    assert row.fetched_at == fetched_at
    count = isolated_db.scalar(select(func.count()).select_from(BidAttachmentText))
    assert count == 1
    assert _stored_path(tmp_path, 1, "pdf").read_bytes() == pdf


def test_collect_notice_force_replaces_changed_content(isolated_db, tmp_path: Path) -> None:
    from sqlalchemy import select

    from src.app.models.attachments import BidAttachmentFile, BidAttachmentText
    from src.app.services.attachments.store import collect_notice

    old_pdf = _build_pdf("Old Clause Text")
    new_pdf = _build_pdf("New Clause Text")
    payloads = [old_pdf, new_pdf]
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        return _attachment_response(payloads[len(calls) - 1], "notice.pdf")

    kwargs: dict[str, Any] = {
        "bid_ntce_no": NOTICE_NO,
        "bid_ntce_ord": NOTICE_ORD,
        "raw_data": _raw_data([(f"{G2B}/files/1", "공고문.pdf")]),
        "storage_root": tmp_path,
    }
    with _client(handler) as client:
        first = collect_notice(isolated_db, client=client, **kwargs)
        second = collect_notice(isolated_db, client=client, force=True, **kwargs)

    assert first.stored == (1,)
    assert second.stored == (1,)
    assert second.skipped == ()
    assert len(calls) == 2

    row = isolated_db.scalars(select(BidAttachmentFile)).one()
    assert row.status == "stored"
    assert row.sha256 == hashlib.sha256(new_pdf).hexdigest()
    assert row.size == len(new_pdf)
    assert _stored_path(tmp_path, 1, "pdf").read_bytes() == new_pdf
    texts = isolated_db.scalars(select(BidAttachmentText)).all()
    assert len(texts) == 1
    assert "New Clause Text" in texts[0].text


def test_collect_notice_keeps_stored_file_when_force_fails(isolated_db, tmp_path: Path) -> None:
    from sqlalchemy import select

    from src.app.models.attachments import BidAttachmentFile
    from src.app.services.attachments.store import collect_notice

    pdf = _build_pdf("Bid Notice Text")
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        if len(calls) > 1:
            return httpx.Response(500, content=b"boom")
        return _attachment_response(pdf, "notice.pdf")

    kwargs: dict[str, Any] = {
        "bid_ntce_no": NOTICE_NO,
        "bid_ntce_ord": NOTICE_ORD,
        "raw_data": _raw_data([(f"{G2B}/files/1", "공고문.pdf")]),
        "storage_root": tmp_path,
    }
    with _client(handler) as client:
        first = collect_notice(isolated_db, client=client, **kwargs)
        second = collect_notice(isolated_db, client=client, force=True, **kwargs)

    assert first.stored == (1,)
    assert second.failed == (1,)
    assert second.stored == ()
    assert len(calls) == 4
    row = isolated_db.scalars(select(BidAttachmentFile)).one()
    assert row.status == "stored"
    assert "HTTP 500" in (row.error or "")
    assert _stored_path(tmp_path, 1, "pdf").read_bytes() == pdf


def test_collect_notice_refetches_when_stored_file_missing(isolated_db, tmp_path: Path) -> None:
    from sqlalchemy import select

    from src.app.models.attachments import BidAttachmentFile
    from src.app.services.attachments.store import collect_notice

    pdf = _build_pdf("Bid Notice Text")
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        return _attachment_response(pdf, "notice.pdf")

    kwargs: dict[str, Any] = {
        "bid_ntce_no": NOTICE_NO,
        "bid_ntce_ord": NOTICE_ORD,
        "raw_data": _raw_data([(f"{G2B}/files/1", "공고문.pdf")]),
        "storage_root": tmp_path,
    }
    with _client(handler) as client:
        first = collect_notice(isolated_db, client=client, **kwargs)
        _stored_path(tmp_path, 1, "pdf").unlink()
        second = collect_notice(isolated_db, client=client, **kwargs)

    assert first.stored == (1,)
    assert second.stored == (1,)
    assert second.skipped == ()
    assert len(calls) == 2
    assert _stored_path(tmp_path, 1, "pdf").read_bytes() == pdf
    row = isolated_db.scalars(select(BidAttachmentFile)).one()
    assert row.status == "stored"


def test_collect_notice_retries_after_failed_row(isolated_db, tmp_path: Path) -> None:
    from sqlalchemy import select

    from src.app.models.attachments import BidAttachmentFile
    from src.app.services.attachments.store import collect_notice

    pdf = _build_pdf("Bid Notice Text")
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        if len(calls) <= 3:
            return httpx.Response(500, content=b"boom")
        return _attachment_response(pdf, "notice.pdf")

    kwargs: dict[str, Any] = {
        "bid_ntce_no": NOTICE_NO,
        "bid_ntce_ord": NOTICE_ORD,
        "raw_data": _raw_data([(f"{G2B}/files/1", "공고문.pdf")]),
        "storage_root": tmp_path,
    }
    with _client(handler) as client:
        first = collect_notice(isolated_db, client=client, **kwargs)
        second = collect_notice(isolated_db, client=client, **kwargs)

    assert first.failed == (1,)
    assert second.stored == (1,)
    assert len(calls) == 4
    row = isolated_db.scalars(select(BidAttachmentFile)).one()
    assert row.status == "stored"
    assert _stored_path(tmp_path, 1, "pdf").read_bytes() == pdf


def test_collect_notice_rejects_path_traversal(isolated_db, tmp_path: Path) -> None:
    from src.app.services.attachments.store import collect_notice

    def handler(request: httpx.Request) -> httpx.Response:
        return _attachment_response(_build_pdf("x"), "notice.pdf")

    with _client(handler) as client:
        with pytest.raises(ValueError):
            collect_notice(
                isolated_db,
                bid_ntce_no="../escape",
                bid_ntce_ord=NOTICE_ORD,
                raw_data=_raw_data([(f"{G2B}/files/1", "공고문.pdf")]),
                client=client,
                storage_root=tmp_path / "root",
            )
        with pytest.raises(ValueError):
            collect_notice(
                isolated_db,
                bid_ntce_no=NOTICE_NO,
                bid_ntce_ord="../../escape",
                raw_data=_raw_data([(f"{G2B}/files/1", "공고문.pdf")]),
                client=client,
                storage_root=tmp_path / "root",
            )

    assert not (tmp_path / "escape").exists()
    assert not (tmp_path / "root").exists()


def test_collect_notice_keeps_file_when_format_unsupported(isolated_db, tmp_path: Path) -> None:
    from sqlalchemy import func, select

    from src.app.models.attachments import BidAttachmentFile, BidAttachmentText
    from src.app.services.attachments.store import collect_notice

    hwp = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"payload" * 8

    def handler(request: httpx.Request) -> httpx.Response:
        return _attachment_response(hwp, "%EA%B3%B5%EA%B3%A0%EB%AC%B8.hwp")

    with _client(handler) as client:
        result = collect_notice(
            isolated_db,
            bid_ntce_no=NOTICE_NO,
            bid_ntce_ord=NOTICE_ORD,
            raw_data=_raw_data([(f"{G2B}/files/1", "공고문.hwp")]),
            client=client,
            storage_root=tmp_path,
        )

    assert result.stored == (1,)
    assert _stored_path(tmp_path, 1, "hwp").read_bytes() == hwp
    row = isolated_db.scalars(select(BidAttachmentFile)).one()
    assert row.status == "stored"
    assert row.error is not None
    assert "hwp" in row.error.lower()
    count = isolated_db.scalar(select(func.count()).select_from(BidAttachmentText))
    assert count == 0


def test_purge_expired_files_removes_old_originals_only(isolated_db, tmp_path: Path) -> None:
    from sqlalchemy import select

    from src.app.models.attachments import BidAttachmentFile, BidAttachmentText
    from src.app.services.attachments.store import purge_expired_files

    now = datetime(2026, 12, 1, 0, 0, 0)
    ages = {1: 91, 2: 90, 3: 89}
    for seq, days in ages.items():
        path = _stored_path(tmp_path, seq, "pdf")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"original")
        row = BidAttachmentFile(
            bid_ntce_no=NOTICE_NO,
            bid_ntce_ord=NOTICE_ORD,
            seq=seq,
            file_name=f"{seq}.pdf",
            ext="pdf",
            size=8,
            sha256=hashlib.sha256(b"original").hexdigest(),
            status="stored",
            stored_path=f"{NOTICE_NO}/{NOTICE_ORD}/{seq}.pdf",
            fetched_at=now - timedelta(days=days),
            error=None,
        )
        isolated_db.add(row)
    isolated_db.flush()
    old_row = isolated_db.scalars(select(BidAttachmentFile).where(BidAttachmentFile.seq == 1)).one()
    isolated_db.add(
        BidAttachmentText(
            file_id=old_row.id,
            page_or_para=1,
            text="보존되는 텍스트",
            extractor="pdfplumber",
            extracted_at=now - timedelta(days=91),
        )
    )
    isolated_db.commit()

    purged = purge_expired_files(isolated_db, storage_root=tmp_path, now=now)

    assert purged == 1
    statuses = {row.seq: row.status for row in isolated_db.scalars(select(BidAttachmentFile)).all()}
    assert statuses == {1: "expired", 2: "stored", 3: "stored"}
    assert not _stored_path(tmp_path, 1, "pdf").exists()
    assert _stored_path(tmp_path, 2, "pdf").exists()
    assert _stored_path(tmp_path, 3, "pdf").exists()
    texts = isolated_db.scalars(select(BidAttachmentText)).all()
    assert [text.text for text in texts] == ["보존되는 텍스트"]


def test_collect_notice_refetches_expired_row(isolated_db, tmp_path: Path) -> None:
    from sqlalchemy import select

    from src.app.models.attachments import BidAttachmentFile
    from src.app.services.attachments.store import collect_notice, purge_expired_files

    pdf = _build_pdf("Bid Notice Text")
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        return _attachment_response(pdf, "notice.pdf")

    kwargs: dict[str, Any] = {
        "bid_ntce_no": NOTICE_NO,
        "bid_ntce_ord": NOTICE_ORD,
        "raw_data": _raw_data([(f"{G2B}/files/1", "공고문.pdf")]),
        "storage_root": tmp_path,
    }
    now = datetime(2026, 12, 1, 0, 0, 0)
    with _client(handler) as client:
        collect_notice(isolated_db, client=client, now=now, **kwargs)
        purged = purge_expired_files(
            isolated_db,
            storage_root=tmp_path,
            now=now + timedelta(days=91),
        )
        again = collect_notice(
            isolated_db,
            client=client,
            now=now + timedelta(days=91),
            **kwargs,
        )

    assert purged == 1
    assert again.stored == (1,)
    assert len(calls) == 2
    row = isolated_db.scalars(select(BidAttachmentFile)).one()
    assert row.status == "stored"
    assert row.fetched_at == now + timedelta(days=91)
    assert _stored_path(tmp_path, 1, "pdf").read_bytes() == pdf
