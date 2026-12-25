"""공고 첨부 수집·저장·보존.

내려받은 첨부를 `data/attachments/{공고번호}/{차수}/{순번}.{ext}` 에 저장하고
`bid_attachment_files` 에 상태·해시를, `bid_attachment_texts` 에 추출 텍스트를
기록합니다. 경로는 storage_root 아래로만 만들며 공고번호·차수는 안전한 문자만
허용합니다. 원본 보존은 90일이며 텍스트 행은 지우지 않습니다(결정 D3-3).
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from src.app.core.timeutil import utcnow
from src.app.models.attachments import (
    ATTACHMENT_STATUS_FAILED,
    ATTACHMENT_STATUS_PENDING,
    ATTACHMENT_STATUS_STORED,
    EXTRACTOR_HWP,
    EXTRACTOR_HWPX,
    EXTRACTOR_PDFPLUMBER,
    BidAttachmentFile,
    BidAttachmentText,
)
from src.app.services.announcement_attachments import describe_announcement_links
from src.app.services.attachments.extract import (
    DOCX,
    DOCX_EXTRACTOR,
    HWP,
    HWPX,
    PDF,
    XLSX,
    XLSX_EXTRACTOR,
    AttachmentExtractionError,
    TextUnit,
    detect_format,
    extract_text,
)
from src.app.services.attachments.fetch import (
    MAX_NOTICE_ATTACHMENTS,
    AttachmentError,
    download_attachment,
    unpack_archive,
)

# status 컬럼은 VARCHAR(20) 이라 만료 상태를 덧붙일 수 있습니다.
ATTACHMENT_STATUS_EXPIRED = "expired"

DEFAULT_RETENTION_DAYS = 90
MAX_TEXT_BYTES = 20 * 1024 * 1024
DEFAULT_STORAGE_ROOT = Path(__file__).resolve().parents[4] / "data" / "attachments"

_DELETE_CHUNK = 500

TRUNCATED_NOTE = "추출 텍스트가 20MB 상한을 넘어 일부만 저장했습니다."

_SAFE_NOTICE_RE = re.compile(r"^[0-9A-Za-z][0-9A-Za-z_-]{0,39}$")
_SAFE_ORD_RE = re.compile(r"^[0-9A-Za-z][0-9A-Za-z_-]{0,9}$")
_SAFE_EXT_RE = re.compile(r"^[0-9a-z]{1,20}$")

# 형식별 저장 확장자와 텍스트 추출기. 형식 기본값은 TextUnit.extractor 가
# 비어 있을 때만 쓰고, 실제 행에는 단위별 추출기(PDF 쪽의 ocr 등)를 남깁니다.
_FORMAT_EXT = {PDF: "pdf", HWPX: "hwpx", HWP: "hwp", DOCX: "docx", XLSX: "xlsx"}
_FORMAT_EXTRACTOR = {
    PDF: EXTRACTOR_PDFPLUMBER,
    HWPX: EXTRACTOR_HWPX,
    HWP: EXTRACTOR_HWP,
    DOCX: DOCX_EXTRACTOR,
    XLSX: XLSX_EXTRACTOR,
}


@dataclass(frozen=True)
class CollectResult:
    """공고 1건의 첨부 수집 결과. 각 목록은 첨부 순번입니다."""

    stored: tuple[int, ...] = ()
    failed: tuple[int, ...] = ()
    skipped: tuple[int, ...] = ()

    @property
    def total(self) -> int:
        return len(self.stored) + len(self.failed) + len(self.skipped)


@dataclass(frozen=True)
class _Extraction:
    """추출 결과. `extractor` 가 없으면 `error` 가 사유입니다."""

    extractor: str | None = None
    units: list[TextUnit] = field(default_factory=list)
    error: str | None = None


@dataclass(frozen=True)
class _PendingWrite:
    """아직 DB 에 반영하지 않은 첨부 1건. `extraction` 이 없으면 텍스트는 그대로 둡니다."""

    row: BidAttachmentFile
    values: dict[str, Any]
    extraction: _Extraction | None = None


def _safe_segment(value: str, *, label: str, pattern: re.Pattern[str]) -> str:
    """경로 조각으로 쓸 수 있는 값인지 확인합니다."""
    if not isinstance(value, str) or pattern.match(value) is None:
        raise ValueError(f"{label} 값이 저장 경로로 쓸 수 없습니다: {value!r}")
    return value


def _extension(format_name: str, file_name: str) -> str:
    """형식 우선, 없으면 파일명 확장자, 그것도 없으면 bin 을 씁니다."""
    if format_name in _FORMAT_EXT:
        return _FORMAT_EXT[format_name]
    base = (file_name or "").replace("\\", "/").rsplit("/", 1)[-1]
    suffix = base.rsplit(".", 1)[-1].lower() if "." in base else ""
    return suffix if _SAFE_EXT_RE.match(suffix) else "bin"


def _notice_target(root: Path, notice_no: str, notice_ord: str, seq: int, ext: str) -> Path:
    """storage_root 아래 저장 경로를 만들고 밖으로 벗어나지 않는지 확인합니다."""
    target = root / notice_no / notice_ord / f"{seq}.{ext}"
    if not target.resolve().is_relative_to(root):
        raise ValueError("첨부 저장 경로가 storage_root 를 벗어납니다.")
    return target


def _write_bytes(path: Path, data: bytes) -> None:
    """임시 파일에 쓴 뒤 바꿔 넣어 반쯤 쓰인 파일을 남기지 않습니다."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f"{path.name}.part")
    temporary.write_bytes(data)
    temporary.replace(path)


def _attachment_seq_map(raw_data: Any) -> dict[str, int]:
    """원문 첨부 URL 을 원래 번호(1~10)에 대응시킵니다."""
    mapping: dict[str, int] = {}
    if isinstance(raw_data, dict):
        for number in range(1, MAX_NOTICE_ATTACHMENTS + 1):
            url = raw_data.get(f"ntceSpecDocUrl{number}")
            if isinstance(url, str) and url and url not in mapping:
                mapping[url] = number
    return mapping


def _select_payload(data: bytes, file_name: str) -> tuple[bytes, str, str]:
    """내려받은 바이트에서 실제로 저장할 파일을 고릅니다.

    zip 첨부는 항목 중 지원 형식(PDF·HWPX·HWP·DOCX·XLSX)을 우선 고르고, 없으면
    첫 항목을 씁니다. 압축 해제 실패는 `AttachmentError` 로 호출자에게 넘깁니다.
    """
    format_name = detect_format(data, file_name)
    if format_name != "zip":
        return data, file_name, format_name
    members = unpack_archive(data)
    if not members:
        raise AttachmentError("압축 첨부에 저장할 항목이 없습니다.")
    chosen = next(
        (member for member in members if member.format in _FORMAT_EXT),
        members[0],
    )
    return chosen.data, chosen.name.replace("\\", "/").rsplit("/", 1)[-1], chosen.format


def _find_row(
    session: Session, notice_no: str, notice_ord: str, seq: int
) -> BidAttachmentFile | None:
    return session.scalars(
        select(BidAttachmentFile).where(
            BidAttachmentFile.bid_ntce_no == notice_no,
            BidAttachmentFile.bid_ntce_ord == notice_ord,
            BidAttachmentFile.seq == seq,
        )
    ).one_or_none()


def _stored_file(root: Path, row: BidAttachmentFile | None) -> Path | None:
    """이미 저장된 원본이 디스크에 남아 있으면 그 경로를 돌려줍니다.

    `stored` 상태라도 파일이 사라졌거나 storage_root 밖을 가리키면 없는 것으로
    보아 다시 받게 합니다.
    """
    if row is None or row.status != ATTACHMENT_STATUS_STORED or not row.stored_path:
        return None
    path = (root / row.stored_path).resolve()
    if not path.is_relative_to(root) or not path.is_file():
        return None
    return path


def _new_row(
    notice_no: str, notice_ord: str, seq: int, file_name: str, ext: str
) -> BidAttachmentFile:
    return BidAttachmentFile(
        bid_ntce_no=notice_no,
        bid_ntce_ord=notice_ord,
        seq=seq,
        file_name=file_name[:255],
        ext=ext,
        size=0,
        sha256="",
        status=ATTACHMENT_STATUS_PENDING,
        stored_path=None,
        fetched_at=None,
        error=None,
    )


def _build_text_rows(
    units: list[TextUnit],
    *,
    file_id: int,
    extractor: str,
    extracted_at: datetime,
) -> tuple[list[BidAttachmentText], bool]:
    """인용 단위를 행으로 바꾸고, 20MB 상한을 넘으면 자릅니다."""
    rows: list[BidAttachmentText] = []
    total = 0
    truncated = False
    for unit in units:
        text = unit.text
        if not text:
            continue
        unit_extractor = unit.extractor or extractor
        size = len(text.encode("utf-8"))
        if total + size > MAX_TEXT_BYTES:
            remaining = MAX_TEXT_BYTES - total
            if remaining > 0:
                rows.append(
                    BidAttachmentText(
                        file_id=file_id,
                        page_or_para=unit.index,
                        text=text.encode("utf-8")[:remaining].decode("utf-8", "ignore"),
                        extractor=unit_extractor,
                        extracted_at=extracted_at,
                    )
                )
            truncated = True
            break
        rows.append(
            BidAttachmentText(
                file_id=file_id,
                page_or_para=unit.index,
                text=text,
                extractor=unit_extractor,
                extracted_at=extracted_at,
            )
        )
        total += size
    return rows, truncated


def _extract_units(data: bytes, file_name: str, format_name: str) -> _Extraction:
    """저장한 파일에서 텍스트를 추출합니다. DB 에는 접근하지 않습니다."""
    extractor = _FORMAT_EXTRACTOR.get(format_name)
    if extractor is None:
        return _Extraction(
            error=f"지원하지 않는 형식({format_name})이라 텍스트를 추출하지 않았습니다."
        )
    try:
        units = extract_text(data, file_name)
    except AttachmentExtractionError as exc:
        return _Extraction(error=f"텍스트를 추출하지 못했습니다: {exc}")
    return _Extraction(extractor=extractor, units=units)


def _replace_texts(
    session: Session,
    row: BidAttachmentFile,
    extraction: _Extraction,
    *,
    extracted_at: datetime,
) -> str | None:
    """기존 텍스트를 지우고 추출 결과를 넣은 뒤 `error` 에 남길 문구를 돌려줍니다.

    지울 행이 없을 때 DELETE 를 실행하면 MySQL 이 인덱스 간격을 잠가 다른 공고의
    저장과 교착하므로, 잠금 없는 SELECT 로 찾은 기본키만 지웁니다.
    """
    text_ids = session.scalars(
        select(BidAttachmentText.id).where(BidAttachmentText.file_id == row.id)
    ).all()
    for start in range(0, len(text_ids), _DELETE_CHUNK):
        chunk = text_ids[start : start + _DELETE_CHUNK]
        session.execute(delete(BidAttachmentText).where(BidAttachmentText.id.in_(chunk)))
    if extraction.extractor is None:
        return extraction.error
    rows, truncated = _build_text_rows(
        extraction.units,
        file_id=row.id,
        extractor=extraction.extractor,
        extracted_at=extracted_at,
    )
    if rows:
        session.add_all(rows)
    return TRUNCATED_NOTE if truncated else None


def _apply_write(session: Session, write: _PendingWrite, *, extracted_at: datetime) -> None:
    """준비를 마친 첨부 1건을 DB 에 반영합니다."""
    row = write.row
    for name, value in write.values.items():
        setattr(row, name, value)
    session.add(row)
    if write.extraction is None:
        return
    session.flush()
    row.error = _replace_texts(session, row, write.extraction, extracted_at=extracted_at)


def collect_notice(
    session: Session,
    *,
    bid_ntce_no: str,
    bid_ntce_ord: str,
    raw_data: Any,
    client: httpx.Client,
    storage_root: str | Path = DEFAULT_STORAGE_ROOT,
    now: datetime | None = None,
    force: bool = False,
) -> CollectResult:
    """공고 1건의 첨부를 내려받아 저장하고 상태·텍스트를 기록합니다.

    `stored` 상태이면서 저장 파일이 디스크에 남아 있는 순번은 내려받지 않고
    skipped 로 돌려줍니다. `force=True` 이면 다시 받되 내용 해시가 같으면
    파일·텍스트를 다시 쓰지 않고 skipped 로 셉니다. `failed`·`expired` 이거나
    파일이 사라진 순번은 force 없이도 다시 받습니다. 실패는 fetch 계층의
    재시도 뒤 `failed` 와 사유(500자 이내)로 남기며, `fetched_at` 에는 마지막
    시도 시각을 기록해 기간 지표가 실패도 셀 수 있게 합니다.

    모든 첨부의 내려받기와 추출을 끝낸 뒤에 DB 에 반영합니다. OCR 추출 동안
    행 잠금을 쥐지 않기 위해서입니다.
    """
    notice_no = _safe_segment(bid_ntce_no, label="공고번호", pattern=_SAFE_NOTICE_RE)
    notice_ord = _safe_segment(bid_ntce_ord, label="공고차수", pattern=_SAFE_ORD_RE)
    root = Path(storage_root).resolve()
    fetched_at = now or utcnow()

    seq_map = _attachment_seq_map(raw_data)
    links = describe_announcement_links(raw_data)["files"][:MAX_NOTICE_ATTACHMENTS]

    stored: list[int] = []
    failed: list[int] = []
    skipped: list[int] = []
    writes: list[_PendingWrite] = []

    for index, link in enumerate(links, start=1):
        seq = seq_map.get(link["url"], index)
        row = _find_row(session, notice_no, notice_ord, seq)
        existing = _stored_file(root, row)
        if existing is not None and not force:
            skipped.append(seq)
            continue
        try:
            data, _content_type, file_name = download_attachment(link["url"], client=client)
            payload, file_name, format_name = _select_payload(data, file_name)
        except AttachmentError as exc:
            failure: dict[str, Any] = {"error": str(exc)[:500]}
            if existing is None or row is None:
                failure |= {"status": ATTACHMENT_STATUS_FAILED, "fetched_at": fetched_at}
            if row is None:
                row = _new_row(
                    notice_no,
                    notice_ord,
                    seq,
                    link["name"],
                    _extension("", link["name"]),
                )
            writes.append(_PendingWrite(row, failure))
            failed.append(seq)
            continue

        digest = hashlib.sha256(payload).hexdigest()
        if existing is not None and row is not None and row.sha256 == digest:
            skipped.append(seq)
            continue

        ext = _extension(format_name, file_name)
        target = _notice_target(root, notice_no, notice_ord, seq, ext)
        _write_bytes(target, payload)
        if existing is not None and existing != target.resolve():
            existing.unlink(missing_ok=True)

        if row is None:
            row = _new_row(notice_no, notice_ord, seq, file_name, ext)
        values = {
            "file_name": file_name[:255],
            "ext": ext,
            "size": len(payload),
            "sha256": digest,
            "status": ATTACHMENT_STATUS_STORED,
            "stored_path": target.relative_to(root).as_posix(),
            "fetched_at": fetched_at,
        }
        extraction = _extract_units(payload, file_name, format_name)
        writes.append(_PendingWrite(row, values, extraction))
        stored.append(seq)

    for write in writes:
        _apply_write(session, write, extracted_at=fetched_at)
    session.commit()
    return CollectResult(
        stored=tuple(stored),
        failed=tuple(failed),
        skipped=tuple(skipped),
    )


def purge_expired_files(
    session: Session,
    *,
    storage_root: str | Path = DEFAULT_STORAGE_ROOT,
    now: datetime | None = None,
    retention_days: int = DEFAULT_RETENTION_DAYS,
) -> int:
    """보존 기간이 지난 원본 파일만 지우고 상태를 `expired` 로 바꿉니다.

    추출 텍스트 행과 보존 기간 안의 파일은 건드리지 않습니다. 기간 경계는
    `fetched_at < now - retention_days` 이며 정확히 경계인 파일은 남깁니다.
    """
    if retention_days < 0:
        raise ValueError("retention_days 는 0 이상이어야 합니다.")
    root = Path(storage_root).resolve()
    cutoff = (now or utcnow()) - timedelta(days=retention_days)
    rows = session.scalars(
        select(BidAttachmentFile).where(
            BidAttachmentFile.status == ATTACHMENT_STATUS_STORED,
            BidAttachmentFile.fetched_at.is_not(None),
            BidAttachmentFile.fetched_at < cutoff,
        )
    ).all()
    purged = 0
    for row in rows:
        if row.stored_path:
            path = (root / row.stored_path).resolve()
            if path.is_relative_to(root) and path.is_file():
                path.unlink()
        row.status = ATTACHMENT_STATUS_EXPIRED
        purged += 1
    session.commit()
    return purged
