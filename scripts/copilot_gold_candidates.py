#!/usr/bin/env python3
"""AI 입찰 코파일럿 3단계 독소조항 정답 세트 후보를 준비합니다.

설계서 7.5 의 정답 세트(용역 공고 100건, HWP 60·PDF 30·HWPX 10 내외)를
사람이 라벨링할 수 있도록, 최근 용역 공고를 고르고 첨부를 내려받아 텍스트를
추출한 뒤 규칙 스캐너 후보를 붙입니다. 출력은 저장소 밖(gitignore) 폴더에만
쓰며 운영 DB 에는 SELECT 만 합니다. `store.collect_notice` 는 DB 에 쓰므로
쓰지 않고 `fetch`·`extract`·`risk_scan` 을 직접 호출합니다.

사용법:
    uv run python scripts/copilot_gold_candidates.py --limit 100 \
        --mix hwp=60,pdf=30,hwpx=10 --days 60 \
        --out data/gold/copilot_risk_20261201
    uv run python scripts/copilot_gold_candidates.py --dry-run
"""

from __future__ import annotations

import argparse
import csv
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
DOWNLOAD_INTERVAL_SECONDS = 1.0
MIX_FORMATS = ("hwp", "pdf", "hwpx")

NOTICE_COLUMNS = (
    "공고번호",
    "차수",
    "공고명",
    "첨부 파일명",
    "형식",
    "추출 단위 수",
    "추출 오류",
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


@dataclass(frozen=True)
class _Candidate:
    bid_ntce_no: str
    bid_ntce_ord: str
    bid_ntce_nm: str
    attachment_name: str
    attachment_url: str
    format: str


def _as_text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _candidate(row: Any, allowed: Iterable[str]) -> _Candidate | None:
    """공고 행의 첨부 중 혼합 대상 형식 하나를 고릅니다."""
    allowed_set = set(allowed)
    links = describe_announcement_links(row.raw_data)["files"]
    for link in links:
        name = _as_text(link.get("name"))
        url = _as_text(link.get("url"))
        format_name = attachment_format(name) or attachment_format(url)
        if format_name in allowed_set:
            return _Candidate(
                bid_ntce_no=_as_text(row.bid_ntce_no),
                bid_ntce_ord=_as_text(row.bid_ntce_ord) or "000",
                bid_ntce_nm=_as_text(row.bid_ntce_nm),
                attachment_name=name,
                attachment_url=url,
                format=format_name,
            )
    return None


def eligible_candidates(
    session: Session,
    *,
    days: int,
    formats: Sequence[str],
    now: datetime | None = None,
) -> list[_Candidate]:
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
    candidates: list[_Candidate] = []
    for row in session.execute(statement):
        candidate = _candidate(row, formats)
        if candidate is not None:
            candidates.append(candidate)
    return candidates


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

    간격은 목표 건수의 3배를 후보 풀로 잡도록 정하고, 시작 위치만 `seed` 로
    고정합니다. 같은 결과 행 집합이면 언제 실행해도 같은 공고가 나옵니다.
    """
    mix_counts = parse_mix(mix)
    quotas = scale_quotas(mix_counts, limit)
    candidates = eligible_candidates(session, days=days, formats=list(mix_counts), now=now)
    if not candidates:
        return []

    pool_target = max(limit * 3, 1)
    stride = max(1, len(candidates) // pool_target)
    offset = seed % stride
    pool = candidates[offset::stride]

    selections: list[NoticeSelection] = []
    remaining = dict(quotas)
    for candidate in pool:
        if remaining.get(candidate.format, 0) <= 0:
            continue
        remaining[candidate.format] -= 1
        selections.append(
            NoticeSelection(
                bid_ntce_no=candidate.bid_ntce_no,
                bid_ntce_ord=candidate.bid_ntce_ord,
                bid_ntce_nm=candidate.bid_ntce_nm,
                attachment_name=candidate.attachment_name,
                attachment_url=candidate.attachment_url,
                format=candidate.format,
            )
        )
        if sum(remaining.values()) <= 0:
            break
    return selections


def _safe_name(value: str, fallback: str = "attachment") -> str:
    cleaned = "".join(char if char in _SAFE_CHARS else "_" for char in value).strip("._")
    return cleaned or fallback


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


def process_notice(
    selection: NoticeSelection,
    *,
    client: httpx.Client,
    files_dir: Path,
    evidence_dir: Path,
    contract_scope: str = DEFAULT_SCOPE,
) -> tuple[dict[str, str], dict[str, str], dict[str, Any]]:
    """공고 하나를 내려받아 notices·labels 행과 evidence 문서를 만듭니다."""
    data = b""
    file_name = selection.attachment_name
    units: list[TextUnit] = []
    findings: list[RiskFinding] = []
    error = ""
    try:
        data, file_name, units = _download_units(selection, client=client)
        findings = scan_risks(
            units,
            contract_kind=CONTRACT_KIND,
            contract_scope=contract_scope,
        )
    except (AttachmentError, AttachmentExtractionError) as exc:
        error = str(exc)

    saved_path = ""
    if data:
        target = files_dir / (
            f"{_safe_name(selection.bid_ntce_no)}_"
            f"{_safe_name(selection.bid_ntce_ord)}_"
            f"{_safe_name(file_name, selection.format)}"
        )
        target.write_bytes(data)
        saved_path = str(target)

    notice_row = {
        "공고번호": selection.bid_ntce_no,
        "차수": selection.bid_ntce_ord,
        "공고명": selection.bid_ntce_nm,
        "첨부 파일명": selection.attachment_name,
        "형식": selection.format,
        "추출 단위 수": str(len(units)),
        "추출 오류": error,
    }
    label_row = _label_row(selection, findings)
    evidence = _evidence_document(
        selection,
        units,
        findings,
        contract_scope=contract_scope,
        saved_path=saved_path,
        error=error,
    )
    evidence_path = evidence_dir / (
        f"{_safe_name(selection.bid_ntce_no)}_{_safe_name(selection.bid_ntce_ord)}.json"
    )
    evidence_path.write_text(
        json.dumps(evidence, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return notice_row, label_row, evidence


def _write_csv(path: Path, columns: Sequence[str], rows: Sequence[Mapping[str, str]]) -> None:
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(columns))
        writer.writeheader()
        for row in rows:
            writer.writerow({column: row.get(column, "") for column in columns})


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
) -> dict[str, Any]:
    """후보 선정·내려받기·추출·스캔을 실행하고 결과 요약을 돌려줍니다.

    DB 세션은 조회에만 쓰며 flush·commit 을 호출하지 않습니다. `dry_run` 은
    선정까지만 하고 파일을 쓰지 않습니다.
    """
    selections = select_notices(session, limit=limit, mix=mix, days=days, seed=seed, now=now)
    summary: dict[str, Any] = {
        "selected": len(selections),
        "formats": dict(Counter(item.format for item in selections)),
        "downloaded": 0,
        "extracted": 0,
        "failed": 0,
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
    notice_rows: list[dict[str, str]] = []
    label_rows: list[dict[str, str]] = []
    try:
        for index, selection in enumerate(selections):
            notice_row, label_row, evidence = process_notice(
                selection,
                client=http_client,
                files_dir=files_dir,
                evidence_dir=evidence_dir,
                contract_scope=contract_scope,
            )
            notice_rows.append(notice_row)
            label_rows.append(label_row)
            if notice_row["추출 오류"]:
                summary["failed"] += 1
            else:
                summary["extracted"] += 1
            if evidence["saved_path"]:
                summary["downloaded"] += 1
            if index < len(selections) - 1:
                sleep(DOWNLOAD_INTERVAL_SECONDS)
    finally:
        if own_client:
            http_client.close()

    _write_csv(output / "notices.csv", NOTICE_COLUMNS, notice_rows)
    _write_csv(output / "labels.csv", label_columns(), label_rows)
    summary["output_rows"] = len(notice_rows)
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
        )
    finally:
        session.close()
        engine.dispose()
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
