"""AI 입찰 코파일럿 3단계 02 카드 독소조항 결과 기록.

설계 정본: `docs/design/ai_bid_copilot_stages_design_20261130.md` 7.3(독소조항
스캔), 7.4(요약·칩), 7.6(새 테이블), 9.1(문구 정책).

역할은 세 가지입니다.
  - `analyze_notice`: 공고의 저장된 첨부 텍스트를 `risk_scan.scan_risks` 에 넣고
    결과를 `bid_risk_findings` 에 다시 씁니다. 같은 공고·규칙 버전의 이전 결과만
    지우므로 재분석은 멱등이고 다른 공고 결과는 건드리지 않습니다.
  - `load_findings`: 목록·요약·카드가 공고 여러 건의 결과를 질의 1회로 읽습니다.
  - 문구 도우미: 카드 항목과 3줄 요약은 저장된 값과 판정 등급만으로 비교 문구를
    만듭니다. 법적 효력을 단정하지 않고 "통상 기준"과의 비교만 씁니다(9.1).
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import replace
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import delete, or_, select, tuple_
from sqlalchemy.orm import Session

from src.app.core.timeutil import utcnow
from src.app.models.attachments import (
    ATTACHMENT_STATUS_STORED,
    EXTRACTOR_HWP,
    EXTRACTOR_HWPX,
    EXTRACTOR_OCR,
    EXTRACTOR_PDFPLUMBER,
    RISK_LEVEL_CAUTION,
    RISK_LEVEL_HIGH,
    RISK_LEVEL_NORMAL,
    BidAttachmentFile,
    BidAttachmentText,
    BidRiskFinding,
)
from src.app.models.bids import BidAnnouncement
from src.app.services.attachments.extract import TextUnit
from src.app.services.copilot.risk_scan import (
    CLAUSES,
    DEFECT_LIABILITY,
    DELAY_NO_BASELINE,
    DELAY_PENALTY,
    EXTRA_COMPENSATION,
    LIABILITY_SHIFT,
    PAYMENT_DEDUCTION,
    PERFORMANCE_LIMIT,
    PERIOD,
    RULE_VERSION,
    STAFF_REPLACEMENT,
    UNILATERAL_CHANGE,
    UNILATERAL_TERMINATION,
    RiskFinding,
    displayed_risk_clauses,
    scan_risks,
)

NoticeKey = tuple[str, str]

# 첨부 저장 단계(attachments/store.py)가 추출 실패 때 error 에 남기는 문구입니다.
# 내려받기 실패나 잘림 안내도 error 에 남으므로 접두어로 구분합니다.
EXTRACTION_FAILURE_PREFIXES = ("텍스트를 추출하지 못했습니다", "지원하지 않는 형식(")

# 공고 업종(category)을 스캐너 계약 종류로 옮깁니다. BidAnnouncement.category 의
# 실제 값은 Thng(물품), Cnstwk(공사), Servc(용역), Frgcpt(외자)이며, 외자는
# 물품 기준(제조·구매)으로 비교합니다.
CATEGORY_CONTRACT_KINDS = {
    "Thng": "goods",
    "Frgcpt": "goods",
    "Cnstwk": "construction",
    "Servc": "service",
}
# 업종을 알 수 없을 때 스캐너에 넘기는 임시 값입니다. 비교 기준은 붙이지 않습니다.
_SCANNER_FALLBACK_CONTRACT_KIND = "service"

# 수요기관명으로 지방자치단체·교육청을 판별하는 보조 표기입니다. 기관 유형
# 메타데이터가 없는 공고 목록 경로에서 쓰며, 판별 규칙은 7.3 비교 기준과 같습니다.
LOCAL_INSTITUTION_MARKERS: tuple[str, ...] = (
    "시청",
    "군청",
    "구청",
    "도청",
    "특별시",
    "광역시",
    "교육청",
)
CONTRACT_SCOPE_LOCAL = "local"
CONTRACT_SCOPE_NATIONAL = "national"

CLAUSE_LABELS = {
    DELAY_PENALTY: "지체상금률",
    DEFECT_LIABILITY: "하자담보책임기간",
    PERIOD: "납기·계약기간",
    UNILATERAL_CHANGE: "일방적 과업 변경",
    PERFORMANCE_LIMIT: "실적 제한",
    STAFF_REPLACEMENT: "인력 교체 요구",
    UNILATERAL_TERMINATION: "일방 해지",
    PAYMENT_DEDUCTION: "대가 삭감",
    LIABILITY_SHIFT: "책임 전가",
    EXTRA_COMPENSATION: "추가 변상",
}

_LEVEL_RANK = {
    RISK_LEVEL_HIGH: 3,
    RISK_LEVEL_CAUTION: 2,
    RISK_LEVEL_NORMAL: 1,
    "info": 0,
}

# 02 카드 항목 상태(4.2). 판정 등급을 화면 상태로만 옮깁니다.
_ITEM_STATUS = {
    RISK_LEVEL_HIGH: "warn",
    RISK_LEVEL_CAUTION: "warn",
    RISK_LEVEL_NORMAL: "ok",
    "info": "ok",
}

_INFO_PHRASE = {
    DELAY_PENALTY: "기준보다 낮음",
    DEFECT_LIABILITY: "법정 기준 없음",
    PERIOD: "자체 통계 비교는 후속",
    UNILATERAL_CHANGE: "문구 존재",
    PERFORMANCE_LIMIT: "문구 존재",
}

_HIGH_PHRASE = {
    DELAY_PENALTY: "통상보다 높음",
    DEFECT_LIABILITY: "통상 기준 초과",
    PERIOD: "통상 기준 초과",
    UNILATERAL_CHANGE: "통상 기준 초과",
    PERFORMANCE_LIMIT: "통상 기준 초과",
}

_PDF_EXTRACTORS = {EXTRACTOR_PDFPLUMBER, EXTRACTOR_OCR}
_PARA_EXTRACTORS = {EXTRACTOR_HWP, EXTRACTOR_HWPX}


def contract_kind_for_category(category: str | None) -> str | None:
    """공고 업종을 스캐너 계약 종류로 바꿉니다. 모르는 값은 None 입니다."""
    return CATEGORY_CONTRACT_KINDS.get(str(category or "").strip())


def contract_scope_for_institution(name: str | None) -> str:
    """수요기관명이 지방자치단체·교육청이면 local, 그 밖은 national 입니다."""
    text = str(name or "").strip()
    if any(marker in text for marker in LOCAL_INSTITUTION_MARKERS):
        return CONTRACT_SCOPE_LOCAL
    return CONTRACT_SCOPE_NATIONAL


def analyze_notice(
    session: Session,
    *,
    bid_ntce_no: str,
    bid_ntce_ord: str,
    contract_kind: str | None,
    contract_scope: str,
    now: datetime | None = None,
) -> list[BidRiskFinding]:
    """저장된 첨부 텍스트를 스캔해 이 공고의 결과를 다시 기록합니다.

    같은 공고·규칙 버전의 기존 결과만 지우고 새 결과를 씁니다. 호출자는 커밋
    시점을 정합니다(서비스는 flush 까지만 수행). `contract_kind` 가 None 이면
    업종을 알 수 없다는 뜻이므로 지체상금률 비교 기준을 붙이지 않고 info 로
    남깁니다.
    """
    units, file_ids = _stored_text_units(session, bid_ntce_no, bid_ntce_ord)
    scanned = scan_risks(
        units,
        contract_kind=contract_kind or _SCANNER_FALLBACK_CONTRACT_KIND,
        contract_scope=contract_scope,
    )
    if contract_kind is None:
        scanned = [_without_contract_baseline(finding) for finding in scanned]
    _detach_stale_findings(session, bid_ntce_no, bid_ntce_ord)
    _delete_current_findings(session, bid_ntce_no, bid_ntce_ord)
    session.flush()

    created_at = now or utcnow()
    created: list[BidRiskFinding] = []
    for finding in scanned:
        location = _location_text(finding.location)
        row = BidRiskFinding(
            bid_ntce_no=bid_ntce_no,
            bid_ntce_ord=bid_ntce_ord,
            clause=finding.clause,
            value=_number_text(finding.value),
            unit=finding.unit or None,
            baseline=_number_text(finding.baseline) or None,
            level=finding.level,
            file_id=_file_id_for(finding.location, file_ids),
            location=location,
            quote=finding.quote,
            method=finding.method,
            rule_version=finding.rule_version,
            created_at=created_at,
        )
        session.add(row)
        created.append(row)
    session.flush()
    return created


def _without_contract_baseline(finding: RiskFinding) -> RiskFinding:
    """업종을 모를 때 지체상금률 비교를 기준 없음(info)으로 낮춥니다."""
    if finding.clause != DELAY_PENALTY:
        return finding
    return replace(finding, baseline=None, level="info", message=DELAY_NO_BASELINE)


def load_findings(
    session: Session, keys: Iterable[NoticeKey]
) -> dict[NoticeKey, tuple[BidRiskFinding, ...]]:
    """공고 여러 건의 결과를 IN 1회로 읽습니다. 순서는 기록 순서입니다.

    읽기 경로는 현재 규칙 버전(`RULE_VERSION`) 행만 돌려줍니다. 규칙 버전을 올린
    뒤에도 옛 버전 행은 지우지 않으므로(데이터 보존), 화면에 옛 버전 값이 섞여
    보이지 않도록 여기서 거릅니다.
    """
    normalized: list[NoticeKey] = []
    for number, order in keys:
        text = str(number or "").strip()
        if not text:
            continue
        key = (text, str(order or "000").strip() or "000")
        if key not in normalized:
            normalized.append(key)
    result: dict[NoticeKey, tuple[BidRiskFinding, ...]] = dict.fromkeys(normalized, ())
    if not normalized:
        return result
    rows = session.execute(
        select(BidRiskFinding)
        .where(
            tuple_(BidRiskFinding.bid_ntce_no, BidRiskFinding.bid_ntce_ord).in_(normalized),
            BidRiskFinding.rule_version == RULE_VERSION,
        )
        .order_by(BidRiskFinding.id.asc())
    ).scalars()
    collected: dict[NoticeKey, list[BidRiskFinding]] = {key: [] for key in normalized}
    for row in rows:
        key = (row.bid_ntce_no, row.bid_ntce_ord)
        if key in collected:
            collected[key].append(row)
    for key, values in collected.items():
        result[key] = tuple(values)
    return result


def has_stored_attachments(session: Session, bid_ntce_no: str, bid_ntce_ord: str) -> bool:
    """이 공고에 내려받기 완료(stored) 첨부가 있는지 확인합니다."""
    row = session.execute(
        select(BidAttachmentFile.id)
        .where(
            BidAttachmentFile.bid_ntce_no == bid_ntce_no,
            BidAttachmentFile.bid_ntce_ord == bid_ntce_ord,
            BidAttachmentFile.status == ATTACHMENT_STATUS_STORED,
        )
        .limit(1)
    ).first()
    return row is not None


def unreadable_text_notice(session: Session, bid_ntce_no: str, bid_ntce_ord: str) -> str | None:
    """저장된 첨부에 읽을 글자가 하나도 없으면 안내 문구를, 있으면 None 을 돌려줍니다.

    보고서와 02 카드가 같은 판정과 문구를 쓰도록 여기 한 곳에 둡니다.
    """
    if _has_stored_text(session, bid_ntce_no, bid_ntce_ord):
        return None
    failed = session.execute(
        select(BidAttachmentFile.id)
        .where(
            BidAttachmentFile.bid_ntce_no == bid_ntce_no,
            BidAttachmentFile.bid_ntce_ord == bid_ntce_ord,
            or_(*(BidAttachmentFile.error.startswith(p) for p in EXTRACTION_FAILURE_PREFIXES)),
        )
        .limit(1)
    ).first()
    state = "읽지 못해" if failed else "아직 확인하지 못해"
    return f"첨부 문서의 글자를 {state} 독소조항을 확인하지 못했습니다. 원문을 확인해 주십시오."


def is_attachment_analyzed(session: Session, bid_ntce_no: str, bid_ntce_ord: str) -> bool:
    """저장된 글자가 있고 재분석이 남지 않아 분석 완료로 안내해도 되는지 확인합니다."""
    return _has_stored_text(session, bid_ntce_no, bid_ntce_ord) and not has_legacy_only_findings(
        session, bid_ntce_no, bid_ntce_ord
    )


def _has_stored_text(session: Session, bid_ntce_no: str, bid_ntce_ord: str) -> bool:
    row = session.execute(
        select(BidAttachmentText.id)
        .join(BidAttachmentFile, BidAttachmentFile.id == BidAttachmentText.file_id)
        .where(
            BidAttachmentFile.bid_ntce_no == bid_ntce_no,
            BidAttachmentFile.bid_ntce_ord == bid_ntce_ord,
            BidAttachmentFile.status == ATTACHMENT_STATUS_STORED,
        )
        .limit(1)
    ).first()
    return row is not None


def has_legacy_only_findings(session: Session, bid_ntce_no: str, bid_ntce_ord: str) -> bool:
    """옛 버전 결과만 남아 다시 분석해야 하는 공고인지 확인합니다.

    규칙 버전을 올리면 같은 공고의 옛 버전 행은 지우지 않으므로(데이터 보존),
    화면에서 옛 버전 값이 사라지려면 저장된 첨부로 다시 분석해야 합니다. 다만
    현재 규칙으로 0건이면 다시 분석해도 새 행이 생기지 않으므로 False 입니다.
    결과가 하나도 없는 공고도 False 이므로 기존처럼 `stored` 상태로 남습니다.
    """
    if not _has_only_legacy_rows(session, bid_ntce_no, bid_ntce_ord):
        return False
    return not _scans_empty(session, bid_ntce_no, bid_ntce_ord)


def is_confirmed_empty_after_upgrade(session: Session, bid_ntce_no: str, bid_ntce_ord: str) -> bool:
    """옛 버전 행만 있고, 저장된 글자가 현재 규칙으로는 0건인 공고인지 확인합니다."""
    return _has_only_legacy_rows(session, bid_ntce_no, bid_ntce_ord) and _scans_empty(
        session, bid_ntce_no, bid_ntce_ord
    )


def would_write_findings(session: Session, bid_ntce_no: str, bid_ntce_ord: str) -> bool:
    """지금 다시 분석하면 새 결과 행이 생기는 공고인지 읽기 전용으로 확인합니다.

    읽을 글자가 없거나 현재 규칙으로 0건이면 False 입니다.
    """
    return bool(_scan_stored_text(session, bid_ntce_no, bid_ntce_ord))


def _has_only_legacy_rows(session: Session, bid_ntce_no: str, bid_ntce_ord: str) -> bool:
    versions = set(
        session.scalars(
            select(BidRiskFinding.rule_version)
            .where(
                BidRiskFinding.bid_ntce_no == bid_ntce_no,
                BidRiskFinding.bid_ntce_ord == bid_ntce_ord,
            )
            .distinct()
        )
    )
    return bool(versions) and RULE_VERSION not in versions


def _scans_empty(session: Session, bid_ntce_no: str, bid_ntce_ord: str) -> bool:
    """저장된 글자를 현재 규칙으로 스캔해 0건인지 확인합니다.

    읽을 글자가 없으면 분석했다고 볼 수 없으므로 False 입니다.
    """
    return _scan_stored_text(session, bid_ntce_no, bid_ntce_ord) == []


def _scan_stored_text(
    session: Session, bid_ntce_no: str, bid_ntce_ord: str
) -> list[RiskFinding] | None:
    """저장된 글자를 현재 규칙으로 읽기 전용 스캔합니다. 읽을 글자가 없으면 None 입니다."""
    units, _file_ids = _stored_text_units(session, bid_ntce_no, bid_ntce_ord)
    if not units:
        return None
    announcement = session.execute(
        select(BidAnnouncement.category, BidAnnouncement.dminstt_nm).where(
            BidAnnouncement.bid_ntce_no == bid_ntce_no,
            BidAnnouncement.bid_ntce_ord == bid_ntce_ord,
        )
    ).first()
    category, institution = announcement if announcement else (None, None)
    return scan_risks(
        units,
        contract_kind=contract_kind_for_category(category) or _SCANNER_FALLBACK_CONTRACT_KIND,
        contract_scope=contract_scope_for_institution(institution),
    )


def count_high(findings: Iterable[BidRiskFinding]) -> int:
    """독소조항 중 높음 등급 결과 건수입니다.

    값 정보(지체상금률·하자담보책임기간·계약기간·실적 제한)는 업체에 불리한
    문구가 아니므로 세지 않습니다. 목록 칩 보조 문구가 이 값만 씁니다.
    """
    return sum(
        1
        for finding in findings
        if finding.clause in displayed_risk_clauses() and finding.level == RISK_LEVEL_HIGH
    )


def high_risk_phrase(findings: Sequence[BidRiskFinding]) -> str | None:
    """3줄 요약 2번 줄에 쓸 높음 독소조항 요약입니다. 높음이 없으면 None 입니다."""
    highs = [
        finding
        for finding in findings
        if finding.clause in displayed_risk_clauses() and finding.level == RISK_LEVEL_HIGH
    ]
    if not highs:
        return None
    first = highs[0]
    label = CLAUSE_LABELS.get(first.clause, first.clause)
    text = f"{label} {_HIGH_PHRASE.get(first.clause, '통상 기준 초과')}"
    if len(highs) > 1:
        text += f" 외 {len(highs) - 1}건"
    return text


def highest_by_clause(
    findings: Sequence[BidRiskFinding],
    clauses: Sequence[str] | None = None,
) -> list[BidRiskFinding]:
    """조항별로 등급이 가장 높은 결과 하나씩을 조항 순서대로 고릅니다.

    `clauses` 를 주면 그 조항만 고릅니다. 02 카드는 독소조항과 계약 조건 정보를
    나눠 그리므로 두 목록을 각각 이 함수로 만듭니다.
    """
    representatives: dict[str, BidRiskFinding] = {}
    for finding in findings:
        if clauses is not None and finding.clause not in clauses:
            continue
        current = representatives.get(finding.clause)
        if current is None or _LEVEL_RANK.get(finding.level, 0) > _LEVEL_RANK.get(current.level, 0):
            representatives[finding.clause] = finding
    if clauses is not None:
        return [representatives[clause] for clause in clauses if clause in representatives]
    ordered = [clause for clause in CLAUSES if clause in representatives]
    ordered += [clause for clause in representatives if clause not in ordered]
    return [representatives[clause] for clause in ordered]


def finding_status(finding: BidRiskFinding) -> str:
    """카드 항목 상태(ok/warn)입니다. 법적 판단이 아니라 비교 결과 표시입니다."""
    return _ITEM_STATUS.get(finding.level, "ok")


def finding_text(finding: BidRiskFinding) -> str:
    """카드 항목 비교 문구입니다. 법적 단정과 '확률'을 쓰지 않습니다."""
    label = CLAUSE_LABELS.get(finding.clause, finding.clause)
    value = _value_phrase(finding.value, finding.unit)
    baseline = _baseline_phrase(finding.baseline, finding.unit)
    if not value:
        return f"{label} {_INFO_PHRASE.get(finding.clause, '문구 존재')}"
    if finding.level == RISK_LEVEL_HIGH:
        if baseline:
            return f"{label} {value} — 통상 기준({baseline})보다 높음"
        return f"{label} {value} — 통상 기준보다 높음"
    if finding.level == RISK_LEVEL_NORMAL:
        return f"{label} {value} — 기준과 같음"
    if finding.clause == DELAY_PENALTY and baseline:
        return f"{label} {value} — 기준보다 낮음"
    if finding.clause == DELAY_PENALTY:
        return f"{label} {value} — 기준 없음"
    if finding.clause == DEFECT_LIABILITY and baseline:
        return f"{label} {value} — 법정 기준({baseline}) 참고"
    return f"{label} {value} — {_INFO_PHRASE.get(finding.clause, '기준 없음')}"


def _delete_current_findings(session: Session, bid_ntce_no: str, bid_ntce_ord: str) -> None:
    """같은 공고·규칙 버전의 기존 결과를 기본키로 지웁니다.

    지울 행이 없을 때 DELETE 를 실행하면 MySQL 이 인덱스 간격을 잠가 다른 공고의
    저장과 교착하므로, 잠금 없는 SELECT 로 먼저 확인합니다.
    """
    finding_ids = session.scalars(
        select(BidRiskFinding.id).where(
            BidRiskFinding.bid_ntce_no == bid_ntce_no,
            BidRiskFinding.bid_ntce_ord == bid_ntce_ord,
            BidRiskFinding.rule_version == RULE_VERSION,
        )
    ).all()
    if finding_ids:
        session.execute(
            delete(BidRiskFinding)
            .where(BidRiskFinding.id.in_(finding_ids))
            .execution_options(synchronize_session=False)
        )


def _detach_stale_findings(session: Session, bid_ntce_no: str, bid_ntce_ord: str) -> None:
    """지우기 전에 세션에 남은 이전 결과를 떼어 냅니다.

    SQLite 처럼 기본키를 다시 쓰는 DB 에서 새 행이 같은 키를 받으면 세션 항목이
    충돌하므로, 삭제 대상만 세션에서 분리합니다.
    """
    for instance in list(session.identity_map.values()):
        if (
            isinstance(instance, BidRiskFinding)
            and instance.bid_ntce_no == bid_ntce_no
            and instance.bid_ntce_ord == bid_ntce_ord
            and instance.rule_version == RULE_VERSION
        ):
            session.expunge(instance)


def _stored_text_units(
    session: Session, bid_ntce_no: str, bid_ntce_ord: str
) -> tuple[list[TextUnit], dict[tuple[str, int], int]]:
    rows = session.execute(
        select(
            BidAttachmentText.file_id,
            BidAttachmentText.page_or_para,
            BidAttachmentText.text,
            BidAttachmentText.extractor,
        )
        .join(BidAttachmentFile, BidAttachmentFile.id == BidAttachmentText.file_id)
        .where(
            BidAttachmentFile.bid_ntce_no == bid_ntce_no,
            BidAttachmentFile.bid_ntce_ord == bid_ntce_ord,
            BidAttachmentFile.status == ATTACHMENT_STATUS_STORED,
        )
        .order_by(
            BidAttachmentFile.id.asc(),
            BidAttachmentText.page_or_para.asc(),
            BidAttachmentText.id.asc(),
        )
    ).all()

    units: list[TextUnit] = []
    file_ids: dict[tuple[str, int], int] = {}
    for position, row in enumerate(rows, start=1):
        unit_type = _unit_type(str(row.extractor or ""))
        index = int(row.page_or_para) if row.page_or_para is not None else position
        units.append(TextUnit(unit_type, index, str(row.text or "")))
        file_ids.setdefault((unit_type, index), int(row.file_id))
    return units, file_ids


def _unit_type(extractor: str) -> str:
    if extractor in _PDF_EXTRACTORS:
        return "page"
    if extractor in _PARA_EXTRACTORS:
        return "para"
    return "para"


def _file_id_for(location: dict[str, Any], file_ids: dict[tuple[str, int], int]) -> int | None:
    unit_type = str(location.get("unit_type", ""))
    index = int(location.get("index", 0))
    return file_ids.get((unit_type, index))


def _location_text(location: dict[str, Any]) -> str:
    unit_type = str(location.get("unit_type", "para"))
    index = int(location.get("index", 0))
    table_index = location.get("table_index")
    cell_index = location.get("cell_index")
    if table_index is not None and cell_index is not None:
        return f"cell:t{int(table_index)}:c{int(cell_index)}"
    return f"{unit_type}:{index}"


def _number_text(value: Decimal | str | None) -> str:
    if value is None:
        return ""
    if isinstance(value, Decimal):
        return format(value.normalize(), "f")
    return str(value).strip()


def _value_phrase(value: str | None, unit: str | None) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    unit_name = str(unit or "").strip()
    if unit_name == "per_mille_per_day":
        return f"일 {text}‰"
    if unit_name == "months":
        return f"{text}개월"
    if unit_name == "days":
        try:
            return f"{int(Decimal(text)):,}일"
        except (ArithmeticError, ValueError):
            return f"{text}일"
    if unit_name == "krw":
        try:
            return f"{int(Decimal(text)):,}원"
        except (ArithmeticError, ValueError):
            return f"{text}원"
    return text


def _baseline_phrase(value: str | None, unit: str | None) -> str:
    """비교 기준값. 일 단위 접두어 없이 값과 단위만 씁니다."""
    text = str(value or "").strip()
    if not text:
        return ""
    unit_name = str(unit or "").strip()
    if unit_name == "per_mille_per_day":
        return f"{text}‰"
    if unit_name == "months":
        return f"{text}개월"
    if unit_name == "days":
        try:
            return f"{int(Decimal(text)):,}일"
        except (ArithmeticError, ValueError):
            return f"{text}일"
    if unit_name == "krw":
        try:
            return f"{int(Decimal(text)):,}원"
        except (ArithmeticError, ValueError):
            return f"{text}원"
    return text
