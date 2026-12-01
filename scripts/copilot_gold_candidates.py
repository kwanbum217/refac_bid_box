#!/usr/bin/env python3
"""AI 입찰 코파일럿 3단계 독소조항 정답 세트 후보를 준비합니다.

설계서 7.5 의 정답 세트(용역 공고 100건, HWP 60·PDF 30·HWPX 10 내외)를
사람이 라벨링할 수 있도록, 최근 용역 공고를 고르고 첨부를 내려받아 텍스트를
추출한 뒤 규칙 스캐너 후보를 붙입니다. 출력은 저장소 밖(gitignore) 폴더에만
쓰며 운영 DB 에는 SELECT 만 합니다. `store.collect_notice` 는 DB 에 쓰므로
쓰지 않고 `fetch`·`extract`·`risk_scan` 을 직접 호출합니다.

저장 파일명은 `{공고번호}_{차수}_{순번}_{sha256 앞 12자}.{확장자}` 로 짧게
쓰고 원본 파일명은 notices.csv 에 남깁니다. 공고 하나·파일 하나에서 난
예외는 notices.csv 추출 오류 열에 기록하고 다음 공고로 넘어가며, notices.csv
와 labels.csv 는 공고마다 이어 써서 중간 실패에도 산출물이 남게 합니다.

무작위 공고에는 지체상금·하자담보 조항이 드물기 때문에(보통 첨부하지 않는
용역계약일반조건에 있음), 고정 간격 표본이 `--min-positive` 건에 못 미치면
`--max-scan` 개까지 후보를 더 훑어 양성 공고를 보충합니다. 보충한 만큼
음성 공고를 뒤에서 빼 총수는 `--limit` 로 유지합니다.

사용법:
    uv run python scripts/copilot_gold_candidates.py --limit 100 \
        --mix hwp=60,pdf=30,hwpx=10 --days 60 --min-positive 40 --max-scan 400 \
        --out data/gold/copilot_risk_20261201
    uv run python scripts/copilot_gold_candidates.py --dry-run
"""

from __future__ import annotations

import argparse
import contextlib
import csv
import hashlib
import json
import math
import sys
import time
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import httpx  # noqa: E402
from sqlalchemy import select, text  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

from src.app.models.bids import BidAnnouncement  # noqa: E402
from src.app.services.announcement_attachments import (  # noqa: E402
    describe_announcement_links,
)
from src.app.services.attachments.extract import (  # noqa: E402
    AttachmentExtractionError,
    TextUnit,
    detect_format,
    extract_text,
)
from src.app.services.attachments.fetch import (  # noqa: E402
    AttachmentError,
    download_attachment,
    unpack_archive,
)
from src.app.services.copilot.risk_scan import (  # noqa: E402
    CLAUSES,
    DEFECT_LIABILITY,
    DELAY_PENALTY,
    RiskFinding,
    scan_risks,
)

CATEGORY = "Servc"
CONTRACT_KIND = "service"
DEFAULT_LIMIT = 100
DEFAULT_MIX = "hwp=60,pdf=30,hwpx=10"
DEFAULT_DAYS = 60
DEFAULT_SEED = 20261201
DEFAULT_OUT = "data/gold/copilot_risk_20261201"
DEFAULT_SCOPE = "national"
DEFAULT_MIN_POSITIVE = 40
DEFAULT_MAX_SCAN = 400
DOWNLOAD_INTERVAL_SECONDS = 1.0
MIX_FORMATS = ("hwp", "pdf", "hwpx")

POSITIVE_KEYWORDS = ("지체상금", "지연배상금", "하자담보", "하자보수보증")
POSITIVE_CLAUSES = frozenset({DELAY_PENALTY, DEFECT_LIABILITY})

SELECTION_SAMPLED = "sampled"
SELECTION_ENRICHED = "enriched"

NOTICE_COLUMNS = (
    "공고번호",
    "차수",
    "공고명",
    "첨부 파일명",
    "형식",
    "추출 단위 수",
    "추출 오류",
    "positive",
    "선정 경로",
)
LABEL_IDENTITY_COLUMNS = ("공고번호", "차수")
LABEL_SUFFIXES = (
    "scanner_value",
    "scanner_level",
    "scanner_quote",
    "gold_value",
    "gold_present",
    "note",
)
_LEVEL_RANK = {"high": 0, "caution": 1, "normal": 2, "info": 3}
_SAFE_CHARS = set("0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ-_.")


def label_columns() -> list[str]:
    """labels.csv 열 순서. 조항마다 스캐너 후보 3열과 빈 정답 3열을 둡니다."""
    columns = list(LABEL_IDENTITY_COLUMNS)
    for clause in CLAUSES:
        columns.extend(f"{clause}_{suffix}" for suffix in LABEL_SUFFIXES)
    return columns


def parse_mix(spec: str) -> dict[str, int]:
    """`hwp=60,pdf=30,hwpx=10` 을 형식별 목표 건수로 읽습니다."""
    mix: dict[str, int] = {}
    for part in spec.split(","):
        part = part.strip()
        if not part:
            continue
        if "=" not in part:
            raise ValueError(f"혼합 비율 형식이 아닙니다: {part}")
        name, raw = part.split("=", 1)
        name = name.strip().lower()
        if name not in MIX_FORMATS:
            raise ValueError(f"지원하지 않는 첨부 형식입니다: {name}")
        try:
            count = int(raw.strip())
        except ValueError as exc:
            raise ValueError(f"혼합 비율 건수가 정수가 아닙니다: {part}") from exc
        if count < 0:
            raise ValueError(f"혼합 비율 건수는 0 이상이어야 합니다: {part}")
        mix[name] = mix.get(name, 0) + count
    if not mix or sum(mix.values()) <= 0:
        raise ValueError("혼합 비율의 합이 0 입니다.")
    return mix


def attachment_format(file_name: str) -> str:
    """파일명 확장자로 첨부 형식을 판별합니다. 모르면 빈 문자열입니다."""
    name = (file_name or "").replace("\\", "/").rsplit("/", 1)[-1].strip()
    if "." not in name:
        return ""
    extension = name.rsplit(".", 1)[-1].lower()
    return extension if extension in MIX_FORMATS else ""


def scale_quotas(mix: Mapping[str, int], limit: int) -> dict[str, int]:
    """혼합 비율을 `limit` 건에 맞게 최대잔여법으로 환산합니다."""
    if limit <= 0:
        raise ValueError("limit 은 1 이상이어야 합니다.")
    total = sum(mix.values())
    if total <= 0:
        raise ValueError("혼합 비율의 합이 0 입니다.")
    exact = {name: count * limit / total for name, count in mix.items()}
    quotas = {name: math.floor(value) for name, value in exact.items()}
    remainder = limit - sum(quotas.values())
    ordered = sorted(exact, key=lambda name: (-(exact[name] - quotas[name]), name))
    for name in ordered[:remainder]:
        quotas[name] += 1
    return quotas


@dataclass(frozen=True)
class NoticeSelection:
    """내려받을 공고 하나와 그 공고에서 고른 첨부 하나."""

    bid_ntce_no: str
    bid_ntce_ord: str
    bid_ntce_nm: str
    attachment_name: str
    attachment_url: str
    format: str
    attachment_index: int = 1


@dataclass(frozen=True)
class ProcessedNotice:
    """공고 하나를 처리한 결과. CSV 행과 보충 판정을 함께 들고 있습니다."""

    selection: NoticeSelection
    notice_row: dict[str, str]
    label_row: dict[str, str]
    positive: bool
    selection_path: str
    saved_path: str
    evidence_path: str


def _as_text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _candidate(row: Any, allowed: Iterable[str]) -> NoticeSelection | None:
    """공고 행의 첨부 중 혼합 대상 형식 하나를 고릅니다."""
    allowed_set = set(allowed)
    links = describe_announcement_links(row.raw_data)["files"]
    for index, link in enumerate(links, start=1):
        name = _as_text(link.get("name"))
        url = _as_text(link.get("url"))
        format_name = attachment_format(name) or attachment_format(url)
        if format_name in allowed_set:
            return NoticeSelection(
                bid_ntce_no=_as_text(row.bid_ntce_no),
                bid_ntce_ord=_as_text(row.bid_ntce_ord) or "000",
                bid_ntce_nm=_as_text(row.bid_ntce_nm),
                attachment_name=name,
                attachment_url=url,
                format=format_name,
                attachment_index=index,
            )
    return None


def eligible_candidates(
    session: Session,
    *,
    days: int,
    formats: Sequence[str],
    now: datetime | None = None,
) -> list[NoticeSelection]:
    """최근 `days` 일 용역 공고를 id 오름차순으로 읽어 첨부 후보를 만듭니다.

    이 함수는 SELECT 만 합니다. 정렬은 id 로 고정해 같은 데이터에서 같은
    간격 표본이 나오게 합니다.
    """
    if days <= 0:
        raise ValueError("days 는 1 이상이어야 합니다.")
    current = now or datetime.now()
    cutoff = current - timedelta(days=days)
    statement = (
        select(
            BidAnnouncement.id,
            BidAnnouncement.bid_ntce_no,
            BidAnnouncement.bid_ntce_ord,
            BidAnnouncement.bid_ntce_nm,
            BidAnnouncement.raw_data,
        )
        .where(
            BidAnnouncement.category == CATEGORY,
            BidAnnouncement.bid_ntce_dt.isnot(None),
            BidAnnouncement.bid_ntce_dt >= cutoff,
            BidAnnouncement.raw_data.isnot(None),
        )
        .order_by(BidAnnouncement.id.asc())
    )
    candidates: list[NoticeSelection] = []
    for row in session.execute(statement):
        candidate = _candidate(row, formats)
        if candidate is not None:
            candidates.append(candidate)
    return candidates


def _sample_pool(
    candidates: Sequence[NoticeSelection], limit: int, seed: int
) -> list[NoticeSelection]:
    """목표의 3배를 후보 풀로 잡는 id 고정 간격 표본을 만듭니다."""
    pool_target = max(limit * 3, 1)
    stride = max(1, len(candidates) // pool_target)
    offset = seed % stride
    return list(candidates[offset::stride])


def _fill_quotas(
    pool: Sequence[NoticeSelection], quotas: Mapping[str, int]
) -> list[NoticeSelection]:
    """고정 간격 후보를 순서대로 훑어 형식별 목표를 채웁니다."""
    selections: list[NoticeSelection] = []
    remaining = dict(quotas)
    for candidate in pool:
        if remaining.get(candidate.format, 0) <= 0:
            continue
        remaining[candidate.format] -= 1
        selections.append(candidate)
        if sum(remaining.values()) <= 0:
            break
    return selections


def plan_candidates(
    session: Session,
    *,
    limit: int = DEFAULT_LIMIT,
    mix: str = DEFAULT_MIX,
    days: int = DEFAULT_DAYS,
    seed: int = DEFAULT_SEED,
    now: datetime | None = None,
) -> tuple[list[NoticeSelection], list[NoticeSelection]]:
    """고정 간격 표본과 양성 보충용 나머지 후보를 함께 돌려줍니다."""
    mix_counts = parse_mix(mix)
    quotas = scale_quotas(mix_counts, limit)
    candidates = eligible_candidates(session, days=days, formats=list(mix_counts), now=now)
    if not candidates:
        return [], []
    selections = _fill_quotas(_sample_pool(candidates, limit, seed), quotas)
    chosen = {(item.bid_ntce_no, item.bid_ntce_ord, item.attachment_url) for item in selections}
    extras = [
        item
        for item in candidates
        if (item.bid_ntce_no, item.bid_ntce_ord, item.attachment_url) not in chosen
    ]
    return selections, extras


def select_notices(
    session: Session,
    *,
    limit: int = DEFAULT_LIMIT,
    mix: str = DEFAULT_MIX,
    days: int = DEFAULT_DAYS,
    seed: int = DEFAULT_SEED,
    now: datetime | None = None,
) -> list[NoticeSelection]:
    """id 고정 간격으로 후보를 훑어 혼합 비율에 맞는 공고를 고릅니다.

    시작 위치만 `seed` 로 고정합니다. 같은 결과 행 집합이면 언제 실행해도
    같은 공고가 나옵니다.
    """
    selections, _extras = plan_candidates(
        session, limit=limit, mix=mix, days=days, seed=seed, now=now
    )
    return selections


def _safe_name(value: str, fallback: str = "attachment") -> str:
    cleaned = "".join(char if char in _SAFE_CHARS else "_" for char in value).strip("._")
    return cleaned or fallback


def attachment_file_name(selection: NoticeSelection, data: bytes) -> str:
    """저장 파일명을 짧게 만듭니다.

    원본 파일명은 255바이트를 넘길 수 있으므로(한글 200자 등) 저장 이름에는
    쓰지 않고, 공고번호·차수·순번과 내용 해시 12자만 씁니다. 원본 이름은
    notices.csv 첨부 파일명 열에 남습니다.
    """
    digest = hashlib.sha256(data).hexdigest()[:12]
    extension = selection.format or attachment_format(selection.attachment_name) or "bin"
    notice_no = _safe_name(selection.bid_ntce_no, "notice")
    ord_no = _safe_name(selection.bid_ntce_ord, "000")
    return f"{notice_no}_{ord_no}_{selection.attachment_index}_{digest}.{extension}"


def positive_notice(units: Sequence[TextUnit], findings: Sequence[RiskFinding]) -> bool:
    """추출 텍스트의 키워드나 스캐너 결과로 양성 공고를 판정합니다."""
    for unit in units:
        text = unit.text or ""
        if any(keyword in text for keyword in POSITIVE_KEYWORDS):
            return True
    return any(finding.clause in POSITIVE_CLAUSES for finding in findings)


def _error_text(exc: BaseException) -> str:
    message = str(exc).strip()
    return f"{type(exc).__name__}: {message}" if message else type(exc).__name__


def _decimal_text(value: Decimal | None) -> str:
    if value is None:
        return ""
    normalized = value.normalize()
    return format(normalized, "f")


def _jsonable(value: Any) -> Any:
    if isinstance(value, Decimal):
        return _decimal_text(value)
    if isinstance(value, dict):
        return {str(key): _jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(item) for item in value]
    return value


def _best_finding(findings: Sequence[RiskFinding]) -> RiskFinding | None:
    if not findings:
        return None
    return min(findings, key=lambda finding: _LEVEL_RANK.get(finding.level, 99))


def _label_row(
    selection: NoticeSelection,
    findings: Sequence[RiskFinding],
) -> dict[str, str]:
    row: dict[str, str] = {
        "공고번호": selection.bid_ntce_no,
        "차수": selection.bid_ntce_ord,
    }
    for clause in CLAUSES:
        best = _best_finding([item for item in findings if item.clause == clause])
        row[f"{clause}_scanner_value"] = _decimal_text(best.value) if best else ""
        row[f"{clause}_scanner_level"] = best.level if best else ""
        row[f"{clause}_scanner_quote"] = best.quote if best else ""
        row[f"{clause}_gold_value"] = ""
        row[f"{clause}_gold_present"] = ""
        row[f"{clause}_note"] = ""
    return row


def _evidence_document(
    selection: NoticeSelection,
    units: Sequence[TextUnit],
    findings: Sequence[RiskFinding],
    *,
    contract_scope: str,
    saved_path: str,
    error: str,
) -> dict[str, Any]:
    return {
        "bid_ntce_no": selection.bid_ntce_no,
        "bid_ntce_ord": selection.bid_ntce_ord,
        "bid_ntce_nm": selection.bid_ntce_nm,
        "attachment_name": selection.attachment_name,
        "attachment_url": selection.attachment_url,
        "format": selection.format,
        "contract_kind": CONTRACT_KIND,
        "contract_scope": contract_scope,
        "saved_path": saved_path,
        "error": error,
        "units": [
            {
                "unit_type": unit.unit_type,
                "index": unit.index,
                "text": unit.text,
                "table_index": unit.table_index,
                "cell_index": unit.cell_index,
            }
            for unit in units
        ],
        "findings": [_jsonable(asdict(finding)) for finding in findings],
    }


def _download_units(
    selection: NoticeSelection,
    *,
    client: httpx.Client,
) -> tuple[bytes, str, list[TextUnit]]:
    """첨부 하나를 받아 (원본 바이트, 파일명, 인용 단위) 를 돌려줍니다."""
    data, _content_type, file_name = download_attachment(selection.attachment_url, client=client)
    format_name = detect_format(data, file_name or selection.attachment_name)
    if format_name == "zip":
        member = next(
            (item for item in unpack_archive(data) if item.format == selection.format),
            None,
        )
        if member is None:
            raise AttachmentExtractionError(f"압축 첨부 안에 {selection.format} 파일이 없습니다.")
        data = member.data
        file_name = member.name
    return data, file_name, extract_text(data, file_name or selection.attachment_name)


def _notice_row(
    selection: NoticeSelection,
    *,
    unit_count: int,
    error: str,
    positive: bool,
    selection_path: str,
) -> dict[str, str]:
    return {
        "공고번호": selection.bid_ntce_no,
        "차수": selection.bid_ntce_ord,
        "공고명": selection.bid_ntce_nm,
        "첨부 파일명": selection.attachment_name,
        "형식": selection.format,
        "추출 단위 수": str(unit_count),
        "추출 오류": error,
        "positive": "Y" if positive else "N",
        "선정 경로": selection_path,
    }


def _evidence_path(evidence_dir: Path, selection: NoticeSelection) -> Path:
    notice_no = _safe_name(selection.bid_ntce_no, "notice")
    ord_no = _safe_name(selection.bid_ntce_ord, "000")
    return evidence_dir / f"{notice_no}_{ord_no}.json"


def process_notice(
    selection: NoticeSelection,
    *,
    client: httpx.Client,
    files_dir: Path,
    evidence_dir: Path,
    contract_scope: str = DEFAULT_SCOPE,
    selection_path: str = SELECTION_SAMPLED,
) -> ProcessedNotice:
    """공고 하나를 내려받아 notices·labels 행과 evidence 문서를 만듭니다.

    내려받기·추출·스캔·저장 중 예외는 notices.csv 추출 오류 열에 적고 다음
    공고로 넘어갈 수 있게 여기서 붙잡습니다.
    """
    data = b""
    units: list[TextUnit] = []
    findings: list[RiskFinding] = []
    errors: list[str] = []
    if selection.attachment_url:
        try:
            data, _downloaded_name, units = _download_units(selection, client=client)
        except (AttachmentError, AttachmentExtractionError) as exc:
            errors.append(_error_text(exc))
        except Exception as exc:
            errors.append(_error_text(exc))
    else:
        errors.append("첨부 URL 이 비어 있습니다.")

    if units:
        try:
            findings = scan_risks(
                units,
                contract_kind=CONTRACT_KIND,
                contract_scope=contract_scope,
            )
        except Exception as exc:
            errors.append(f"스캔 실패: {_error_text(exc)}")

    saved_path = ""
    if data:
        try:
            target = files_dir / attachment_file_name(selection, data)
            target.write_bytes(data)
            saved_path = str(target)
        except OSError as exc:
            errors.append(f"저장 실패: {_error_text(exc)}")

    positive = positive_notice(units, findings)
    error = " | ".join(errors)
    evidence = _evidence_document(
        selection,
        units,
        findings,
        contract_scope=contract_scope,
        saved_path=saved_path,
        error=error,
    )
    evidence_name = ""
    try:
        target_evidence = _evidence_path(evidence_dir, selection)
        target_evidence.write_text(
            json.dumps(evidence, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        evidence_name = str(target_evidence)
    except OSError as exc:
        error = (
            f"{error} | 근거 저장 실패: {_error_text(exc)}"
            if error
            else (f"근거 저장 실패: {_error_text(exc)}")
        )

    return ProcessedNotice(
        selection=selection,
        notice_row=_notice_row(
            selection,
            unit_count=len(units),
            error=error,
            positive=positive,
            selection_path=selection_path,
        ),
        label_row=_label_row(selection, findings),
        positive=positive,
        selection_path=selection_path,
        saved_path=saved_path,
        evidence_path=evidence_name,
    )


def _failed_notice(
    selection: NoticeSelection,
    exc: BaseException,
    *,
    selection_path: str,
) -> ProcessedNotice:
    """공고 처리 자체가 예외로 끝났을 때도 CSV 에 남길 행을 만듭니다."""
    return ProcessedNotice(
        selection=selection,
        notice_row=_notice_row(
            selection,
            unit_count=0,
            error=_error_text(exc),
            positive=False,
            selection_path=selection_path,
        ),
        label_row=_label_row(selection, []),
        positive=False,
        selection_path=selection_path,
        saved_path="",
        evidence_path="",
    )


def _drop_last_negative(
    processed: list[ProcessedNotice],
    *,
    keep_format: str,
) -> ProcessedNotice | None:
    """뒤에서부터 음성 공고를 빼 형식 비율을 최대한 지킵니다."""
    for index in range(len(processed) - 1, -1, -1):
        item = processed[index]
        if item.positive or item.selection.format != keep_format:
            continue
        return processed.pop(index)
    for index in range(len(processed) - 1, -1, -1):
        if not processed[index].positive:
            return processed.pop(index)
    return None


def _remove_outputs(item: ProcessedNotice) -> None:
    for raw in (item.saved_path, item.evidence_path):
        if not raw:
            continue
        with contextlib.suppress(OSError):
            Path(raw).unlink()


class _CsvStream:
    """공고마다 바로 써서 중간 실패에도 산출물이 남게 하는 CSV 작성기."""

    def __init__(self, path: Path, columns: Sequence[str]) -> None:
        self._columns = list(columns)
        self._handle = path.open("w", encoding="utf-8-sig", newline="")
        self._writer = csv.DictWriter(self._handle, fieldnames=self._columns)
        self._writer.writeheader()
        self._handle.flush()

    def write(self, row: Mapping[str, str]) -> None:
        self._writer.writerow({column: row.get(column, "") for column in self._columns})
        self._handle.flush()

    def rewrite(self, rows: Sequence[Mapping[str, str]]) -> None:
        self._handle.seek(0)
        self._handle.truncate()
        self._writer.writeheader()
        for row in rows:
            self._writer.writerow({column: row.get(column, "") for column in self._columns})
        self._handle.flush()

    def close(self) -> None:
        if not self._handle.closed:
            self._handle.close()


def run(
    session: Session,
    *,
    out_dir: str | Path = DEFAULT_OUT,
    limit: int = DEFAULT_LIMIT,
    mix: str = DEFAULT_MIX,
    days: int = DEFAULT_DAYS,
    seed: int = DEFAULT_SEED,
    dry_run: bool = False,
    client: httpx.Client | None = None,
    now: datetime | None = None,
    contract_scope: str = DEFAULT_SCOPE,
    sleep: Callable[[float], None] = time.sleep,
    min_positive: int = DEFAULT_MIN_POSITIVE,
    max_scan: int = DEFAULT_MAX_SCAN,
) -> dict[str, Any]:
    """후보 선정·내려받기·추출·스캔을 실행하고 결과 요약을 돌려줍니다.

    고정 간격 표본의 양성이 `min_positive` 에 못 미치면 나머지 후보를
    `max_scan` 개까지 더 훑어 양성을 보충하고, 보충한 만큼 음성을 뒤에서
    뺍니다. DB 세션은 조회에만 쓰며 flush·commit 을 호출하지 않습니다.
    `dry_run` 은 선정까지만 하고 파일을 쓰지 않습니다.
    """
    if min_positive < 0:
        raise ValueError("min_positive 는 0 이상이어야 합니다.")
    if max_scan < 0:
        raise ValueError("max_scan 은 0 이상이어야 합니다.")
    selections, extras = plan_candidates(
        session, limit=limit, mix=mix, days=days, seed=seed, now=now
    )
    summary: dict[str, Any] = {
        "selected": len(selections),
        "formats": dict(Counter(item.format for item in selections)),
        "positive": 0,
        "positive_ratio": None,
        "scanned": 0,
        "enrichment_scanned": 0,
        "downloaded": 0,
        "extracted": 0,
        "failed": 0,
        "min_positive": min_positive,
        "max_scan": max_scan,
        "dry_run": dry_run,
        "out_dir": str(out_dir),
    }
    if dry_run:
        summary["selections"] = [
            {
                "bid_ntce_no": item.bid_ntce_no,
                "bid_ntce_ord": item.bid_ntce_ord,
                "format": item.format,
                "attachment_name": item.attachment_name,
                "positive": "",
                "선정 경로": SELECTION_SAMPLED,
            }
            for item in selections
        ]
        return summary

    output = Path(out_dir)
    files_dir = output / "files"
    evidence_dir = output / "evidence"
    files_dir.mkdir(parents=True, exist_ok=True)
    evidence_dir.mkdir(parents=True, exist_ok=True)

    own_client = client is None
    http_client = client if client is not None else httpx.Client()
    processed: list[ProcessedNotice] = []
    dropped: list[ProcessedNotice] = []
    scanned = 0
    enrichment_scanned = 0
    notice_stream = _CsvStream(output / "notices.csv", NOTICE_COLUMNS)
    label_stream = _CsvStream(output / "labels.csv", label_columns())
    try:
        for index, selection in enumerate(selections):
            try:
                item = process_notice(
                    selection,
                    client=http_client,
                    files_dir=files_dir,
                    evidence_dir=evidence_dir,
                    contract_scope=contract_scope,
                    selection_path=SELECTION_SAMPLED,
                )
            except Exception as exc:
                item = _failed_notice(selection, exc, selection_path=SELECTION_SAMPLED)
            processed.append(item)
            notice_stream.write(item.notice_row)
            label_stream.write(item.label_row)
            scanned += 1
            if index < len(selections) - 1 or extras:
                sleep(DOWNLOAD_INTERVAL_SECONDS)

        positive_count = sum(1 for item in processed if item.positive)
        for index, selection in enumerate(extras):
            if positive_count >= min_positive:
                break
            if enrichment_scanned >= max_scan:
                break
            try:
                item = process_notice(
                    selection,
                    client=http_client,
                    files_dir=files_dir,
                    evidence_dir=evidence_dir,
                    contract_scope=contract_scope,
                    selection_path=SELECTION_ENRICHED,
                )
            except Exception as exc:
                item = _failed_notice(selection, exc, selection_path=SELECTION_ENRICHED)
            enrichment_scanned += 1
            scanned += 1
            if item.positive:
                displaced = _drop_last_negative(processed, keep_format=selection.format)
                if displaced is None:
                    dropped.append(item)
                    break
                dropped.append(displaced)
                processed.append(item)
                positive_count += 1
                notice_stream.write(item.notice_row)
                label_stream.write(item.label_row)
            else:
                dropped.append(item)
            if index < len(extras) - 1:
                sleep(DOWNLOAD_INTERVAL_SECONDS)

        for item in dropped:
            _remove_outputs(item)
        notice_stream.rewrite([item.notice_row for item in processed])
        label_stream.rewrite([item.label_row for item in processed])
    finally:
        notice_stream.close()
        label_stream.close()
        if own_client:
            http_client.close()

    positive_total = sum(1 for item in processed if item.positive)
    summary.update(
        {
            "selected": len(processed),
            "formats": dict(Counter(item.selection.format for item in processed)),
            "positive": positive_total,
            "positive_ratio": (round(positive_total / len(processed), 4) if processed else None),
            "scanned": scanned,
            "enrichment_scanned": enrichment_scanned,
            "downloaded": sum(1 for item in processed if item.saved_path),
            "extracted": sum(1 for item in processed if not item.notice_row["추출 오류"]),
            "failed": sum(1 for item in processed if item.notice_row["추출 오류"]),
            "output_rows": len(processed),
        }
    )
    return summary


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="AI 입찰 코파일럿 독소조항 정답 세트 후보를 준비합니다."
    )
    parser.add_argument("--limit", type=int, default=DEFAULT_LIMIT)
    parser.add_argument("--mix", default=DEFAULT_MIX)
    parser.add_argument("--days", type=int, default=DEFAULT_DAYS)
    parser.add_argument("--out", default=DEFAULT_OUT)
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED)
    parser.add_argument("--contract-scope", default=DEFAULT_SCOPE, choices=("national", "local"))
    parser.add_argument(
        "--min-positive",
        type=int,
        default=DEFAULT_MIN_POSITIVE,
        help="표본에서 확보할 양성(지체상금·하자담보) 공고 최소 건수",
    )
    parser.add_argument(
        "--max-scan",
        type=int,
        default=DEFAULT_MAX_SCAN,
        help="양성 보충 때 표본 이후 추가로 훑을 후보 상한",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="공고 선정만 하고 내려받지 않습니다.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from src.app.core.config import settings

    engine = create_engine(settings.DATABASE_URL, pool_pre_ping=True)
    factory = sessionmaker(bind=engine, autocommit=False, autoflush=False)
    session = factory()
    try:
        if session.get_bind().dialect.name == "mysql":
            session.execute(text("SET TRANSACTION READ ONLY"))
        summary = run(
            session,
            out_dir=args.out,
            limit=args.limit,
            mix=args.mix,
            days=args.days,
            seed=args.seed,
            dry_run=args.dry_run,
            contract_scope=args.contract_scope,
            min_positive=args.min_positive,
            max_scan=args.max_scan,
        )
    finally:
        session.close()
        engine.dispose()
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
