"""AI 입찰 코파일럿 1단계 카드 조립.

설계 정본: `docs/design/ai_bid_copilot_stages_design_20261130.md` 4.2(카드 공통
스키마), 4.3(캐시 없음), 5.7(추천 질문), 5.8(API), 9.2(고지).

1단계 카드는 세 장입니다.
  - 01 `qualification`: `judge_qualification` 결과를 그대로 싣습니다. 사용자가
    보유 면허를 신고했으면 판정 기준이 보유 면허로 바뀌고(2단계 6.3), 실적 항목은
    최근 3년 신고 건수만 표시합니다. 4단계 항목(부정당 제재·낙찰 실적)은
    `stage4_judgment` 가 사업자번호와 파생 테이블을 읽어 채웁니다(8.2·8.3).
  - 02 `risk`: 저장된 첨부를 스캔한 결과(`bid_risk_findings`)가 있으면 조항별
    대표 항목과 원문 인용·위치를 싣습니다. 결과가 없고 저장된 첨부도 없으면
    `pending`/`준비 중` 자리를 유지합니다(7.3).
  - 03 `market`: `market_facts` 의 지표·evidence 와 막대·낙찰사 상세를 싣습니다.

evidence 의 `source` 는 4.2 등록 키만 씁니다. 캐시는 이 단계에서 넣지 않습니다
(4.3, 성능 실측 뒤 결정).
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from dataclasses import replace
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from src.app.models.attachments import RISK_LEVEL_HIGH, BidRiskFinding
from src.app.models.business import AccountWinRecord, G2BSanction
from src.app.services.business.bizno import normalize_bizno
from src.app.services.business.sanction_store import (
    JUDGEMENT_FAIL,
    JUDGEMENT_OK,
    JUDGEMENT_WARN,
    get_coverage_start,
    judge_bizno,
)
from src.app.services.copilot.collect_trigger import (
    RESULT_FAILED_RECENT,
    RESULT_IN_PROGRESS,
    RESULT_QUEUED,
    request_collection,
    suppression_retry_after,
)
from src.app.services.copilot.market import (
    SCOPE_LABELS,
    MarketFacts,
    get_market_redis,
    market_facts,
)
from src.app.services.copilot.qualification import (
    INTEREST_BASIS,
    PENDING_TEXT,
    SEOUL_TZ,
    STATUS_FAIL,
    VERDICT_NO_GO,
    QualificationJudgment,
)
from src.app.services.copilot.risk_findings import (
    finding_status,
    finding_text,
    has_legacy_only_findings,
    has_stored_attachments,
    highest_by_clause,
    unreadable_text_notice,
)
from src.app.services.copilot.risk_scan import (
    INDUSTRY_CLAUSES,
    INFO_CLAUSES,
    RULE_VERSION,
    displayed_risk_clauses,
    industry_clauses_enabled,
    visible_industry_clauses,
)
from src.app.services.copilot.self_report import performance_count_text, recent_performance_count
from src.app.services.copilot.summary import NoticeFacts, load_notice_facts, normalize_notice_keys

logger = logging.getLogger(__name__)

CARD_VERSION = 1
TIER_FREE = "free"

CARD_QUALIFICATION = "qualification"
CARD_RISK = "risk"
CARD_MARKET = "market"

RISK_CARD_PENDING = "pending"
RISK_CARD_READY = "ready"
RISK_CARD_COLLECTING = "collecting"
RISK_CARD_UNAVAILABLE = "unavailable"
RISK_ITEM_TEXT = PENDING_TEXT
RISK_COLLECTING_TEXT = "원문을 가져오는 중입니다. 잠시 뒤 다시 확인합니다."
RISK_UNAVAILABLE_TEXT = "원문을 가져오지 못했습니다."
RISK_UNAVAILABLE_NOTICE = "최근 수집 시도가 실패했습니다. 잠시 뒤 다시 확인해 주세요."
RISK_SUPPRESSED_NOTICE_TEMPLATE = (
    "첨부 원문을 가져오지 못해 분석하지 못했습니다. {retry} 이후 다시 시도합니다. "
    "공고에 첨부가 없으면 분석할 원문이 없습니다."
)
KST_LABEL = "KST"
RISK_NO_FINDINGS_TEXT = "확인된 독소조항 없음"
RISK_BASIS_PENDING = "attachment_pending"
RISK_BASIS_ATTACHMENT = "attachment"
MARKET_BASIS = "notice_stats"

RISK_VERDICT = {"code": "PENDING", "label": PENDING_TEXT, "level": "unknown"}
RISK_VERDICT_CHECK = {"code": "CHECK", "label": "확인 필요", "level": "warn"}
RISK_VERDICT_OK = {"code": "OK", "label": "통상 기준 이내", "level": "ok"}
RISK_READY_NOTICES = (
    "법적 효력 판단이 아니라 통상 기준과의 비교입니다. 인용과 위치로 원문을 확인하세요."
)
MARKET_VERDICT_DATA = {"code": "OK", "label": "통계 있음", "level": "ok"}
MARKET_VERDICT_EMPTY = {"code": "NO_DATA", "label": "표본 부족", "level": "unknown"}

# 8.2 부정당 제재·8.3 낙찰 실적(4단계). 판정 문구는 9.1 문구 정책을 따릅니다.
SANCTION_SOURCE = "sanction"
STATUS_INFO = "info"
SANCTION_VERDICT_LABEL = "부정당 제재 기간"
SANCTION_NO_BIZNO_TEXT = "마이페이지에서 사업자번호를 등록하면 확인합니다"
SANCTION_NO_DATA_TEXT = "제재 정보 수집 전입니다"
SANCTION_NO_CLOSE_DATE_TEXT = "공고 마감일이 없어 제재 기간을 비교할 수 없습니다"
SANCTION_UNKNOWN_TEXT = "사업자번호를 확인할 수 없습니다"
SANCTION_UNVERIFIED_NOTE_TEXT = "국세청 상태조회에서 계속사업자로 확인되지 않은 번호"
SANCTION_COVERAGE_NOTE_TEMPLATE = "수집 범위 이전 제재는 확인 불가({start} 이후 수집)"
SANCTION_FAIL_TEXT = "입찰마감일이 부정당 제재 기간에 포함됩니다"
SANCTION_WARN_TEXT = "제재 이력이 있습니다(기간 밖)"
SANCTION_OK_TEXT = "확인된 제재 없음(조달청 공개 정보 기준)"
SANCTION_FAIL_VALUE = "제재 기간 내"
SANCTION_WARN_VALUE = "제재 기간 밖"
SANCTION_OK_VALUE = "제재 이력 없음"
PERFORMANCE_AUTO_TEMPLATE = "낙찰 실적 {count}건, {amount}억원(2025-01 이후 자동 산출)"
PERFORMANCE_PENDING_TEXT = "다음 갱신 때 반영됩니다"

WON_PER_EOK = Decimal(100_000_000)
EOK_QUANTUM = Decimal("0.1")

# 9.2 카드 하단 고정 고지.
DISCLAIMER = (
    "이 정보는 나라장터 공개 데이터와 사용자 등록 정보를 바탕으로 자동 계산한 "
    "참고 자료입니다. 입찰 참가 판단과 그 결과의 책임은 사용자에게 있습니다."
)

# 5.7 추천 질문. 독소조항 질문은 3단계 전까지 비활성입니다.
SUGGESTED_QUESTIONS: tuple[dict[str, Any], ...] = (
    {
        "key": "qualification",
        "label": "이 공고, 우리 회사가 참여 가능한가요?",
        "enabled": True,
    },
    {"key": "evaluation", "label": "적격심사 배점은 어떻게 되나요?", "enabled": True},
    {"key": "competitor", "label": "경쟁사 투찰 패턴은?", "enabled": True},
    {"key": "toxicity", "label": "독소조항 보완 협의가 가능한가요?", "enabled": False},
)

MARKET_MISSING_ITEMS: tuple[dict[str, Any], ...] = (
    {
        "key": "win_interval",
        "status": "unknown",
        "text": "낙찰하한율 정보가 없어 시장 통계를 조회하지 못했습니다.",
        "evidence": [],
    },
)

PERCENT_QUANTUM = Decimal("0.01")


def assemble_cards(
    *,
    notice: dict[str, str],
    judgment: QualificationJudgment,
    market: MarketFacts | None,
    attachment_count: int,
    computed_at: str,
    risk_findings: Sequence[BidRiskFinding] = (),
    stored_attachment: bool = False,
    collect_status: str | None = None,
    collect_retry_after: datetime | None = None,
    unreadable_reason: str | None = None,
) -> list[dict[str, Any]]:
    """01·02·03 카드를 4.2 공통 스키마로 조립합니다."""
    return [
        _qualification_card(notice, judgment, computed_at),
        _risk_card(
            notice,
            attachment_count,
            computed_at,
            findings=risk_findings,
            stored_attachment=stored_attachment,
            collect_status=collect_status,
            collect_retry_after=collect_retry_after,
            unreadable_reason=unreadable_reason,
        ),
        _market_card(notice, market, computed_at),
    ]


def build_cards_response(
    *,
    notice: dict[str, str],
    bid_ntce_nm: str | None,
    judgment: QualificationJudgment,
    market: MarketFacts | None,
    attachment_count: int,
    computed_at: str,
    risk_findings: Sequence[BidRiskFinding] = (),
    stored_attachment: bool = False,
    collect_status: str | None = None,
    collect_retry_after: datetime | None = None,
    unreadable_reason: str | None = None,
) -> dict[str, Any]:
    """GET cards 응답 본문(카드 3장 + 추천 질문)을 만듭니다."""
    cards = assemble_cards(
        notice=notice,
        judgment=judgment,
        market=market,
        attachment_count=attachment_count,
        computed_at=computed_at,
        risk_findings=risk_findings,
        stored_attachment=stored_attachment,
        collect_status=collect_status,
        collect_retry_after=collect_retry_after,
        unreadable_reason=unreadable_reason,
    )
    return {
        "notice": {**notice, "bid_ntce_nm": bid_ntce_nm},
        "verdict_summary": verdict_summary(judgment, cards),
        "cards": cards,
        "questions": [dict(question) for question in SUGGESTED_QUESTIONS],
        "disclaimer": DISCLAIMER,
        "tier": TIER_FREE,
    }


def verdict_summary(judgment: QualificationJudgment, cards: list[dict[str, Any]]) -> dict[str, Any]:
    """판정 요약. '근거 N건'은 실제 evidence 개수를 셉니다(5.6)."""
    evidence_count = sum(
        len(item.get("evidence") or []) for card in cards for item in card.get("items", [])
    )
    return {
        "code": str(judgment.verdict.get("code", "")),
        "label": str(judgment.verdict.get("label", "")),
        "evidence_count": evidence_count,
        "text": f"나라장터 근거 {evidence_count}건",
    }


def load_cards(
    session: Session,
    bid_ntce_no: str,
    bid_ntce_ord: str = "000",
    *,
    user_id: int,
    now: datetime | None = None,
    redis: Any = None,
    bizno_lookup: Callable[[Session, int], str | None] | None = None,
) -> dict[str, Any] | None:
    """공고 한 건의 카드 응답을 만듭니다. 공고가 없으면 None 입니다.

    상세 카드 요청 경로이므로, 02 카드에 쓸 저장 첨부와 분석 결과가 모두 없으면
    첨부 수집 작업을 한 번 큐에 넣습니다(설계서 7.1, 결정 D3-2). 목록 칩 일괄
    경로는 `cards_for_facts` 를 직접 불러 수집을 요청하지 않습니다.
    """
    key = normalize_notice_keys([(bid_ntce_no, bid_ntce_ord)])[0]
    facts = load_notice_facts(session, [key], user_id=user_id, now=now).get(key)
    if facts is None:
        return None
    performance_count = recent_performance_count(
        session, user_id, now=now or datetime.now(SEOUL_TZ)
    )
    # facts.stored_attachment 는 분석 완료 여부이므로 참이면 첨부도 있고 재분석도 없습니다.
    stored_attachment = facts.stored_attachment or has_stored_attachments(
        session, facts.key[0], facts.key[1]
    )
    collect_status: str | None = None
    collect_retry_after: datetime | None = None
    analyzed_attachment = stored_attachment
    # 현재 규칙 버전 결과가 없으면 수집을 요청합니다. 저장된 첨부가 있어도 옛
    # 버전 행뿐이면 재분석 작업을 넣고, 결과가 아예 없던 공고는 요청하지 않고
    # 기존처럼 `stored` 상태로 둡니다. 옛 행뿐이어도 현재 규칙으로 0건이면
    # 재분석 대상이 아니라 분석 완료입니다.
    needs_reanalysis = (
        stored_attachment
        and not facts.stored_attachment
        and has_legacy_only_findings(session, facts.key[0], facts.key[1])
    )
    if not facts.risk_findings and (not stored_attachment or needs_reanalysis):
        try:
            result = request_collection(
                session,
                redis,
                bid_ntce_no=facts.key[0],
                bid_ntce_ord=facts.key[1],
                now=now,
            )
        except Exception:
            logger.warning("코파일럿 첨부 수집 요청 실패 (무시됨)", exc_info=True)
            result = RESULT_FAILED_RECENT
        collect_status = _collect_card_status(result)
        if result == RESULT_FAILED_RECENT and redis is not None:
            # 억제 표시가 있을 때만 재시도 예정 시각을 읽습니다. 카드 1회에
            # TTL 조회 1회만 더하며, Redis 오류는 fail-open 으로 None 입니다.
            collect_retry_after = suppression_retry_after(
                facts.key[0],
                facts.key[1],
                now=now,
                redis=redis,
            )
        if needs_reanalysis and result == RESULT_FAILED_RECENT:
            # 재분석 결과가 나올 공고인데 예약하지 못했으므로 "확인된 조항 없음"으로
            # 안내하지 않고 분석 전 상태로 둡니다.
            analyzed_attachment = False
            collect_status = None
    return cards_for_facts(
        session,
        facts,
        now=now,
        performance_count=performance_count,
        stored_attachment=analyzed_attachment,
        collect_status=collect_status,
        collect_retry_after=collect_retry_after,
        bizno_lookup=bizno_lookup,
    )


def _collect_card_status(result: str) -> str | None:
    """수집 요청 결과를 02 카드 상태로 옮깁니다. None 이면 기존 pending 입니다."""
    if result in {RESULT_QUEUED, RESULT_IN_PROGRESS}:
        return RISK_CARD_COLLECTING
    if result == RESULT_FAILED_RECENT:
        return RISK_CARD_UNAVAILABLE
    return None


def cards_for_facts(
    session: Session,
    facts: NoticeFacts,
    *,
    now: datetime | None = None,
    performance_count: int | None = None,
    stored_attachment: bool | None = None,
    collect_status: str | None = None,
    collect_retry_after: datetime | None = None,
    bizno_lookup: Callable[[Session, int], str | None] | None = None,
) -> dict[str, Any]:
    """이미 읽은 공고 사실로 카드 응답을 만듭니다. 시장 카드만 추가 조회합니다.

    4단계 항목은 이 상세 카드 경로에서만 계산합니다. 목록 칩 경로는 이 함수를
    부르지 않으므로 제재·실적 질의가 늘지 않습니다.
    """
    current = now or datetime.now(SEOUL_TZ)
    market: MarketFacts | None = None
    if facts.lwlt_rate is not None:
        market = market_facts(
            session,
            institution_name=facts.institution_name or None,
            category=facts.category,
            lwlt_rate=facts.lwlt_rate,
            now=current,
            redis=get_market_redis(),
        )
    stored = (
        has_stored_attachments(session, facts.key[0], facts.key[1])
        if stored_attachment is None
        else stored_attachment
    )
    judgment = stage4_judgment(
        session,
        facts.judgment,
        user_id=facts.user_id,
        bid_close_date=_bid_close_date(facts, current),
        performance_count=performance_count,
        bizno_lookup=bizno_lookup,
    )
    # 첨부는 있는데 읽은 글자가 없으면 "조항 없음" 대신 보고서와 같은 안내를 씁니다.
    unreadable_reason = (
        unreadable_text_notice(session, facts.key[0], facts.key[1])
        if stored and not _visible_findings(facts.risk_findings)
        else None
    )
    return build_cards_response(
        notice=facts.notice,
        bid_ntce_nm=facts.bid_ntce_nm,
        judgment=judgment,
        market=market,
        attachment_count=facts.attachment_count,
        computed_at=_computed_at(facts, now),
        risk_findings=facts.risk_findings,
        stored_attachment=stored,
        collect_status=collect_status,
        collect_retry_after=collect_retry_after,
        unreadable_reason=unreadable_reason,
    )


def stage4_judgment(
    session: Session,
    judgment: QualificationJudgment,
    *,
    user_id: int,
    bid_close_date: date | None,
    performance_count: int | None = None,
    bizno_lookup: Callable[[Session, int], str | None] | None = None,
) -> QualificationJudgment:
    """01 카드의 실적·부정당 항목을 4단계 데이터로 채웁니다(8.2·8.3).

    사업자번호 조회는 주입 가능합니다. 주입이 없으면 지연 import 로
    `identity.get_user_bizno` 를 쓰고, 아직 병합 전이라 모듈이 없으면 사업자번호
    없음으로 처리합니다. 실적 항목은 판정을 바꾸지 않고, 부정당 fail 만
    verdict 를 NO_GO 로 내립니다. 공고 마감일이 없으면(bid_close_date=None)
    제재 기간을 비교하지 않고 unknown 으로 둡니다.
    """
    if not user_id:
        return judgment
    bizno = _resolve_bizno(session, user_id, bizno_lookup)
    unverified = bizno is not None and _member_bizno_unverified(session, user_id)
    sanction = _sanction_item(
        session,
        bizno=bizno,
        bid_close_date=bid_close_date,
        unverified=unverified,
    )
    performance = _performance_item(
        session,
        user_id=user_id,
        bizno=bizno,
        performance_count=performance_count,
    )
    items: list[dict[str, Any]] = []
    for item in judgment.items:
        key = str(item.get("key", ""))
        if key == "sanction":
            items.append(sanction)
        elif key == "performance" and performance is not None:
            items.append(performance)
        else:
            items.append(dict(item))
    return replace(
        judgment,
        items=items,
        verdict=_verdict_with_sanction(judgment.verdict, str(sanction.get("status", ""))),
    )


def _bid_close_date(facts: NoticeFacts, now: datetime) -> date | None:
    """제재 판정 기준일. 공고 입찰마감일의 날짜, 없으면 None 입니다.

    마감일이 없을 때 오늘 날짜를 쓰면 아직 일어나지 않은 제재를 오판할 수
    있으므로, 비교 자체를 하지 않고 unknown 으로 둡니다.
    """
    if facts.bid_clse_dt is not None:
        return facts.bid_clse_dt.date()
    return None


def _resolve_bizno(
    session: Session,
    user_id: int,
    bizno_lookup: Callable[[Session, int], str | None] | None,
) -> str | None:
    """복호화된 사업자번호를 정규화해 돌려줍니다. 없거나 실패하면 None 입니다."""
    lookup = bizno_lookup
    if lookup is None:
        try:
            from src.app.services.business.identity import get_user_bizno
        except ImportError:
            return None
        lookup = get_user_bizno
    try:
        value = lookup(session, user_id)
    except Exception:
        logger.warning("코파일럿 사업자번호 조회 실패 (무시됨)", exc_info=True)
        return None
    return normalize_bizno(value)


def _member_bizno_unverified(session: Session, user_id: int) -> bool:
    """저장된 사업자번호가 국세청 상태조회에서 계속사업자로 확인되지 않았는지.

    회원 정보가 없거나 신원 모듈을 쓸 수 없으면 False 입니다. 이때는 안내를
    붙이지 않아 기존 동작을 유지합니다.
    """
    try:
        from src.app.services.business.identity import get_identity
    except ImportError:
        return False
    try:
        row = get_identity(session, user_id)
    except Exception:
        logger.warning("코파일럿 사업자 확인 상태 조회 실패 (무시됨)", exc_info=True)
        return False
    return row is not None and not row.verified


def _sanction_item(
    session: Session,
    *,
    bizno: str | None,
    bid_close_date: date | None,
    unverified: bool = False,
) -> dict[str, Any]:
    """부정당 제재 항목. 데이터가 없으면 'ok' 로 단정하지 않고 unknown 입니다.

    국세청 상태조회에서 계속사업자로 확인되지 않은 회원이면 판정 값은 그대로
    두고 안내 문장만 덧붙입니다.
    """
    item = _sanction_judgment_item(session, bizno=bizno, bid_close_date=bid_close_date)
    if unverified and bizno is not None:
        item["text"] = f"{item['text']} · {SANCTION_UNVERIFIED_NOTE_TEXT}"
    return item


def _sanction_judgment_item(
    session: Session, *, bizno: str | None, bid_close_date: date | None
) -> dict[str, Any]:
    if bizno is None:
        return _item("sanction", "unknown", SANCTION_NO_BIZNO_TEXT, [])
    if bid_close_date is None:
        return _item("sanction", "unknown", SANCTION_NO_CLOSE_DATE_TEXT, [])
    if not _has_sanction_rows(session):
        return _item("sanction", "unknown", SANCTION_NO_DATA_TEXT, [])
    status = judge_bizno(session, bizno, bid_close_date=bid_close_date)
    if status == JUDGEMENT_FAIL:
        return _item(
            "sanction",
            STATUS_FAIL,
            SANCTION_FAIL_TEXT,
            _sanction_evidence(bizno, SANCTION_FAIL_VALUE),
        )
    if status == JUDGEMENT_WARN:
        return _item(
            "sanction", "warn", SANCTION_WARN_TEXT, _sanction_evidence(bizno, SANCTION_WARN_VALUE)
        )
    if status == JUDGEMENT_OK:
        return _item(
            "sanction",
            "ok",
            SANCTION_OK_TEXT,
            _sanction_ok_evidence(bizno),
        )
    return _item("sanction", "unknown", SANCTION_UNKNOWN_TEXT, [])


def _sanction_evidence(bizno: str, value: str) -> list[dict[str, str]]:
    """근거에는 마스킹한 사업자번호만 넣습니다(평문 금지)."""
    return [{"source": SANCTION_SOURCE, "ref": mask_bizno(bizno), "value": value}]


def _sanction_ok_evidence(bizno: str) -> list[dict[str, str]]:
    """'제재 없음' 근거에 수집 범위 한계를 덧붙입니다.

    수집 범위 시작일이 기록돼 있으면 그 이전에 시작해 아직 유효한 제재는
    확인할 수 없습니다. 판정 상태(ok)는 계약대로 유지하고 근거에만 남깁니다.
    """
    evidence = _sanction_evidence(bizno, SANCTION_OK_VALUE)
    coverage_start = get_coverage_start()
    if coverage_start is not None:
        evidence.append(
            {
                "source": SANCTION_SOURCE,
                "ref": mask_bizno(bizno),
                "value": SANCTION_COVERAGE_NOTE_TEMPLATE.format(start=coverage_start.isoformat()),
            }
        )
    return evidence


def mask_bizno(bizno: str) -> str:
    """사업자번호를 '123-45-*****' 형식으로 가립니다."""
    normalized = normalize_bizno(bizno)
    if normalized is None:
        return ""
    return f"{normalized[:3]}-{normalized[3:5]}-*****"


def _has_sanction_rows(session: Session) -> bool:
    """제재 데이터가 한 건이라도 있는지 EXISTS 1회로 확인합니다."""
    return session.execute(select(G2BSanction.id).limit(1)).first() is not None


def _performance_item(
    session: Session,
    *,
    user_id: int,
    bizno: str | None,
    performance_count: int | None,
) -> dict[str, Any] | None:
    """낙찰 실적 항목. 자동 산출 행이 없으면 자기 신고 문구를 유지합니다."""
    row_count, win_count, win_amount = session.execute(
        select(
            func.count(),
            func.coalesce(func.sum(AccountWinRecord.win_count), 0),
            func.coalesce(func.sum(AccountWinRecord.win_amount), 0),
        ).where(AccountWinRecord.user_id == user_id)
    ).one()
    if int(row_count or 0):
        text = PERFORMANCE_AUTO_TEMPLATE.format(
            count=int(win_count or 0),
            amount=_eok_text(int(win_amount or 0)),
        )
        return _item("performance", STATUS_INFO, text, [])
    if bizno is not None:
        return _item("performance", "unknown", PERFORMANCE_PENDING_TEXT, [])
    if performance_count is not None:
        return _item("performance", "unknown", performance_count_text(performance_count), [])
    return None


def _verdict_with_sanction(verdict: dict[str, str], sanction_status: str) -> dict[str, str]:
    """부정당 fail 만 verdict 를 NO_GO 로 내립니다. warn 은 영향을 주지 않습니다."""
    if sanction_status != STATUS_FAIL:
        return dict(verdict)
    if verdict.get("code") == VERDICT_NO_GO:
        return dict(verdict)
    return {"code": VERDICT_NO_GO, "label": SANCTION_VERDICT_LABEL, "level": STATUS_FAIL}


def _eok_text(amount: int) -> str:
    """원 단위 금액을 억원 표기로 바꿉니다. 정수면 소수점을 남기지 않습니다."""
    value = (Decimal(amount) / WON_PER_EOK).quantize(EOK_QUANTUM)
    text = format(value, "f")
    return text[:-2] if text.endswith(".0") else text


def _qualification_card(
    notice: dict[str, str],
    judgment: QualificationJudgment,
    computed_at: str,
) -> dict[str, Any]:
    return {
        "card": CARD_QUALIFICATION,
        "version": CARD_VERSION,
        "notice": dict(notice),
        "verdict": dict(judgment.verdict),
        "items": [_copy_item(item) for item in judgment.items],
        "basis": {
            "user_basis": str(judgment.basis.get("user_basis", INTEREST_BASIS)),
            "computed_at": computed_at,
        },
        "notices": list(judgment.notices),
        "tier": TIER_FREE,
    }


def _risk_card(
    notice: dict[str, str],
    attachment_count: int,
    computed_at: str,
    *,
    findings: Sequence[BidRiskFinding] = (),
    stored_attachment: bool = False,
    collect_status: str | None = None,
    collect_retry_after: datetime | None = None,
    unreadable_reason: str | None = None,
) -> dict[str, Any]:
    visible = _visible_findings(findings)
    if visible:
        return _risk_card_with_findings(notice, attachment_count, computed_at, visible)
    if stored_attachment:
        # 저장된 첨부가 있으면 재분석이 끝나기 전에도 "원문을 가져오지 못했습니다"
        # 로 보이지 않게 합니다. 재분석 중일 때만 진행 상태를 보여 줍니다.
        if collect_status == RISK_CARD_COLLECTING:
            return _risk_card_with_collect_status(
                notice,
                attachment_count,
                computed_at,
                collect_status,
                retry_after=collect_retry_after,
            )
        if unreadable_reason:
            return _risk_card_unreadable(notice, attachment_count, computed_at, unreadable_reason)
        return {
            "card": CARD_RISK,
            "version": CARD_VERSION,
            "status": RISK_CARD_READY,
            "notice": dict(notice),
            "verdict": dict(RISK_VERDICT_OK),
            "items": [
                {
                    "key": "risk_scan",
                    "status": "ok",
                    "text": RISK_NO_FINDINGS_TEXT,
                    "evidence": [],
                }
            ],
            "contract_terms": [],
            "basis": {
                "user_basis": RISK_BASIS_ATTACHMENT,
                "computed_at": computed_at,
            },
            "notices": [
                f"첨부 {attachment_count}건 원문에서 저장된 텍스트를 분석했습니다.",
                RISK_READY_NOTICES,
            ],
            "tier": TIER_FREE,
        }
    if collect_status in {RISK_CARD_COLLECTING, RISK_CARD_UNAVAILABLE}:
        return _risk_card_with_collect_status(
            notice,
            attachment_count,
            computed_at,
            collect_status,
            retry_after=collect_retry_after,
        )
    return {
        "card": CARD_RISK,
        "version": CARD_VERSION,
        "status": RISK_CARD_PENDING,
        "notice": dict(notice),
        "verdict": dict(RISK_VERDICT),
        "items": [
            {
                "key": "risk_scan",
                "status": RISK_CARD_PENDING,
                "text": RISK_ITEM_TEXT,
                "evidence": [],
            }
        ],
        "contract_terms": [],
        "basis": {"user_basis": RISK_BASIS_PENDING, "computed_at": computed_at},
        "notices": [f"첨부 {attachment_count}건은 3단계 원문 분석에서 사용합니다."],
        "tier": TIER_FREE,
    }


def _risk_card_unreadable(
    notice: dict[str, str],
    attachment_count: int,
    computed_at: str,
    reason: str,
) -> dict[str, Any]:
    """저장된 첨부에서 읽은 글자가 없는 02 카드입니다. 분석했다고 안내하지 않습니다."""
    return {
        "card": CARD_RISK,
        "version": CARD_VERSION,
        "status": RISK_CARD_READY,
        "notice": dict(notice),
        "verdict": dict(RISK_VERDICT_CHECK),
        "items": [{"key": "risk_scan", "status": "warn", "text": reason, "evidence": []}],
        "contract_terms": [],
        "basis": {"user_basis": RISK_BASIS_ATTACHMENT, "computed_at": computed_at},
        "notices": [f"첨부 {attachment_count}건은 원문을 직접 확인해 주십시오."],
        "tier": TIER_FREE,
    }


def _visible_findings(
    findings: Sequence[BidRiskFinding],
) -> list[BidRiskFinding]:
    """카드에 노출할 결과만 고릅니다.

    플래그가 꺼져 있으면 저장된 업종 조항을 숨깁니다. 플래그를 켜 두었다가 끈
    뒤에도 이전 스캔 결과가 DB 에 남을 수 있으므로, 화면 경로에서 한 번 더 걸러
    정답 세트 채점 전 노출을 막습니다. 규칙 버전이 다른 옛 행도 같은 이유로
    거릅니다. 옛 행은 지우지 않고 읽기 경로에서만 제외합니다.
    """
    current = [finding for finding in findings if finding.rule_version == RULE_VERSION]
    visible = visible_industry_clauses() if industry_clauses_enabled() else frozenset()
    return [
        finding
        for finding in current
        if finding.clause not in INDUSTRY_CLAUSES or finding.clause in visible
    ]


def _risk_card_with_collect_status(
    notice: dict[str, str],
    attachment_count: int,
    computed_at: str,
    collect_status: str,
    *,
    retry_after: datetime | None = None,
) -> dict[str, Any]:
    """첨부 수집이 진행 중이거나 최근 실패한 02 카드를 만듭니다.

    재시도 억제 중이면 언제 다시 시도하는지(KST)와 첨부 부재 가능성을 안내하고
    `retry_after`(ISO 8601, KST)를 덧붙입니다. 억제 표시가 없거나 TTL 을 읽을 수
    없는 Redis·큐 장애는 기존 문구를 그대로 두어 두 원인을 구분합니다.
    """
    collecting = collect_status == RISK_CARD_COLLECTING
    retry_after_iso: str | None = None
    if collecting:
        item_text = RISK_COLLECTING_TEXT
        notices = [f"첨부 {attachment_count}건 원문을 가져오면 자동으로 분석합니다."]
    else:
        item_text = RISK_UNAVAILABLE_TEXT
        notices = [RISK_UNAVAILABLE_NOTICE]
        if retry_after is not None:
            retry_after_iso = retry_after.isoformat(timespec="seconds")
            notices = [
                RISK_SUPPRESSED_NOTICE_TEMPLATE.format(
                    retry=f"{retry_after:%Y-%m-%d %H:%M}({KST_LABEL})"
                )
            ]
    card: dict[str, Any] = {
        "card": CARD_RISK,
        "version": CARD_VERSION,
        "status": collect_status,
        "notice": dict(notice),
        "verdict": dict(RISK_VERDICT),
        "items": [
            {
                "key": "risk_scan",
                "status": collect_status,
                "text": item_text,
                "evidence": [],
            }
        ],
        "contract_terms": [],
        "basis": {"user_basis": RISK_BASIS_PENDING, "computed_at": computed_at},
        "notices": notices,
        "tier": TIER_FREE,
    }
    if retry_after_iso is not None:
        card["retry_after"] = retry_after_iso
    return card


def _risk_card_with_findings(
    notice: dict[str, str],
    attachment_count: int,
    computed_at: str,
    findings: Sequence[BidRiskFinding],
) -> dict[str, Any]:
    items: list[dict[str, Any]] = []
    for finding in highest_by_clause(findings, displayed_risk_clauses()):
        items.append(
            {
                "key": finding.clause,
                "status": finding_status(finding),
                "text": finding_text(finding),
                "evidence": [
                    {
                        "source": "attachment",
                        "ref": finding.location or "",
                        "value": finding.quote or "",
                    }
                ],
            }
        )
    if not items:
        items.append(
            {
                "key": "risk_scan",
                "status": "ok",
                "text": RISK_NO_FINDINGS_TEXT,
                "evidence": [],
            }
        )
    contract_terms: list[dict[str, Any]] = []
    for finding in highest_by_clause(findings, INFO_CLAUSES):
        contract_terms.append(
            {
                "key": finding.clause,
                "text": finding_text(finding),
                "evidence": [
                    {
                        "source": "attachment",
                        "ref": finding.location or "",
                        "value": finding.quote or "",
                    }
                ],
            }
        )
    has_high = any(
        finding.clause in displayed_risk_clauses() and finding.level == RISK_LEVEL_HIGH
        for finding in findings
    )
    return {
        "card": CARD_RISK,
        "version": CARD_VERSION,
        "status": RISK_CARD_READY,
        "notice": dict(notice),
        "verdict": dict(RISK_VERDICT_CHECK if has_high else RISK_VERDICT_OK),
        "items": items,
        "contract_terms": contract_terms,
        "basis": {"user_basis": RISK_BASIS_ATTACHMENT, "computed_at": computed_at},
        "notices": [
            f"첨부 {attachment_count}건 원문에서 찾은 조항을 인용과 위치로 보여 줍니다.",
            RISK_READY_NOTICES,
        ],
        "tier": TIER_FREE,
    }


def _market_card(
    notice: dict[str, str], market: MarketFacts | None, computed_at: str
) -> dict[str, Any]:
    if market is None:
        items = [dict(item) for item in MARKET_MISSING_ITEMS]
        verdict = dict(MARKET_VERDICT_EMPTY)
        details: dict[str, Any] | None = None
        notices = ["낙찰하한율이 없어 시장 통계를 계산하지 못했습니다."]
    else:
        items = [item.as_dict() for item in market.items]
        verdict = dict(
            MARKET_VERDICT_DATA if market.representative is not None else MARKET_VERDICT_EMPTY
        )
        details = _market_details(market)
        notices = ["표본이 부족하면 발주처, 시·도, 업종 순으로 기준을 넓힙니다."]
    return {
        "card": CARD_MARKET,
        "version": CARD_VERSION,
        "notice": dict(notice),
        "verdict": verdict,
        "items": items,
        "basis": {"user_basis": MARKET_BASIS, "computed_at": computed_at},
        "notices": notices,
        "details": details,
        "tier": TIER_FREE,
    }


def _market_details(market: MarketFacts) -> dict[str, Any]:
    return {
        "institution_name": market.institution_name,
        "category": market.category,
        "lwlt_rate": _percent(market.lwlt_rate),
        "scope": market.scope,
        "scope_label": market.scope_label,
        "window_days": market.window_days,
        "sample_count": market.sample_count,
        "representative": _percent(market.representative),
        "frequent_low": _percent(market.frequent_low),
        "frequent_high": _percent(market.frequent_high),
        "bars": [
            {"low": _percent(bar.low), "high": _percent(bar.high), "ratio": bar.ratio}
            for bar in (market.bars or ())
        ],
        "quantile_reconstructed": market.quantile_reconstructed,
        "sajeong_scope_label": SCOPE_LABELS.get(market.sajeong_scope, market.sajeong_scope),
        "sajeong_rate": _percent(market.sajeong_rate),
        "sajeong_sample_count": market.sajeong_sample_count,
        "competition_average": (
            f"{market.competition_average:.1f}" if market.competition_average is not None else None
        ),
        "competition_sample_count": market.competition_sample_count,
        "competition_text": market.competition_text,
        "winner_top": [
            {"bidwinnr_nm": winner.bidwinnr_nm, "count": winner.count} for winner in market.winners
        ],
        "winner_average_rate": _percent(market.winner_average_rate),
        "winner_note": market.winner_note,
    }


def _copy_item(item: dict[str, Any]) -> dict[str, Any]:
    evidence = item.get("evidence") or []
    return {
        "key": str(item.get("key", "")),
        "status": str(item.get("status", "")),
        "text": str(item.get("text", "")),
        "evidence": [dict(entry) for entry in evidence],
    }


def _item(key: str, status: str, text: str, evidence: list[dict[str, str]]) -> dict[str, Any]:
    return {"key": key, "status": status, "text": text, "evidence": evidence}


def _percent(value: Decimal | None) -> str | None:
    if value is None:
        return None
    return str(value.quantize(PERCENT_QUANTUM))


def _computed_at(facts: NoticeFacts, now: datetime | None) -> str:
    current = facts.judgment.basis.get("computed_at")
    if isinstance(current, str) and current:
        return current
    return (now or datetime.now(SEOUL_TZ)).isoformat(timespec="seconds")
