"""AI 입찰 코파일럿 1단계 3줄 요약과 목록 칩.

설계 정본: `docs/design/ai_bid_copilot_stages_design_20261130.md` 5.4(3줄 요약),
5.5(목록 칩), 5.8(API). LLM 을 쓰지 않고 템플릿 상수로만 문장을 만듭니다.
판정은 `qualification.judge_qualification`, 시장 한 줄은 `market_headlines_bulk`
결과를 그대로 씁니다.

목록 칩은 공고 수와 무관하게 질의 3회로 계산합니다(설계 5.5).
  - 공고 행 IN 1회
  - 면허 제한·참가 지역·관심 조건·보유 면허·독소조항 높음 건수 UNION ALL 1회
    (`bulk_facts.load_notice_scope_bulk`)
  - `market_headline_bulk` 1회(대표값만)

공고 상세·카드처럼 독소조항 원문 행이 필요한 경로는 `load_findings` 를 한 번 더
읽어 질의 4회가 됩니다.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from sqlalchemy import select, tuple_
from sqlalchemy.orm import Session

from src.app.models.attachments import BidRiskFinding
from src.app.models.bids import BidAnnouncement
from src.app.services.announcement_attachments import describe_announcement_links
from src.app.services.copilot.bulk_facts import load_notice_scope_bulk
from src.app.services.copilot.market import HEADLINE_LABEL, market_headline_bulk
from src.app.services.copilot.qualification import (
    INTEREST_NOTICE,
    SEOUL_TZ,
    STATUS_FAIL,
    VERDICT_CHECK,
    VERDICT_GO_SCOPE,
    LicenseRow,
    QualificationJudgment,
    RegionRow,
    judge_qualification,
    normalize_region_name,
)
from src.app.services.copilot.risk_findings import (
    count_high,
    has_stored_attachments,
    high_risk_phrase,
    load_findings,
)
from src.app.services.copilot.risk_scan import RULE_VERSION, displayed_risk_clauses
from src.app.services.copilot.self_report import (
    HELD_LICENSE_BASIS,
    HELD_LICENSE_NOTICE,
)
from src.app.services.win_interval_stats import CATEGORY
from src.app.services.win_interval_stats import DEFAULT_WINDOW_DAYS as WIN_INTERVAL_WINDOW_DAYS

SUMMARY_LINE_LABELS = {
    "qualification": "참가자격",
    "risk": "리스크",
    "market": "시장",
}

# 5.4 1줄: "{면허 요약} 필요, {지역 요약}. 관심 업종 기준 {판정 라벨}".
# 면허·지역 제한이 없을 때는 "없음" 문구를 그대로 쓰고 "필요"를 붙이지 않습니다.
QUALIFICATION_LINE_TEMPLATE = "{license}, {region}. 관심 업종 기준 {label}"
QUALIFICATION_LINE_HELD_TEMPLATE = "{license}, {region}. 보유 면허 기준 {label}"
LICENSE_NONE_TEXT = "면허 제한 없음"
LICENSE_UNKNOWN_TEXT = "면허 제한 확인 필요"
LICENSE_PHRASE_TEMPLATE = "{names} 필요"
REGION_NONE_TEXT = "지역 제한 없음"
REGION_PHRASE_TEMPLATE = "{names} 지역 제한"

# 5.4 2줄: 원문 분석 결과가 없으면 준비 중과 첨부 건수를 씁니다. 높음 항목이
# 있으면 7.4 대로 "{높음 항목 요약}" 으로, 분석이 끝났는데 높음이 없으면 02 카드
# 판정과 발견 건수로 교체합니다.
RISK_LINE_TEMPLATE = "원문 리스크 분석 준비 중 · 첨부 {count}건"
RISK_READY_LINE_TEMPLATE = "{label} · 발견 {count}건"
RISK_READY_LABEL = "통상 기준 이내"

# 5.4 3줄: "최근 {창} 유사 공고 {지표명} {값}% (표본 {N}건, {기준})".
# 값이 없으면 줄 전체를 표본 부족 문구로 대체합니다.
MARKET_LINE_TEMPLATE = "최근 {window} 유사 공고 {label} {value}% (표본 {sample}건, {scope})"
MARKET_LINE_EMPTY = "시장 통계 표본 부족"

# 5.5 칩. 순서와 색을 고정하고, 보조 문구는 "{지표명} {값}%" 만 씁니다.
CHIP_AI_SUMMARY = {"key": "ai_summary", "label": "AI 요약", "tone": "blue"}
CHIP_QUALIFICATION_OK = {"key": "qualification_ok", "label": "자격충족", "tone": "green"}
CHIP_QUALIFICATION_CHECK = {"key": "qualification_check", "label": "자격주의", "tone": "orange"}
CHIP_REGION_LIMIT = {"key": "region_limit", "label": "지역제한", "tone": "orange"}
CHIP_LICENSE_MISMATCH = {"key": "license_mismatch", "label": "면허불일치", "tone": "red"}
CHIP_HINT_TEMPLATE = "{label} {value}%"
RISK_CHIP_HINT_TEMPLATE = "리스크 높음 {count}건"
CHIP_HINT_SEPARATOR = " · "

MAX_BULK_NOTICES = 50
PERCENT_QUANTUM = Decimal("0.01")

_LICENSE_CODE_SUFFIX = re.compile(r"/\d{4}(?!\d)")

NoticeKey = tuple[str, str]


@dataclass(frozen=True)
class MarketHeadline:
    """목록 칩·3줄 요약에 쓰는 시장 대표값 한 건."""

    window_days: int
    sample_count: int
    scope_label: str
    representative: Decimal | None

    @property
    def hint(self) -> str | None:
        if self.representative is None:
            return None
        return CHIP_HINT_TEMPLATE.format(
            label=HEADLINE_LABEL, value=format_percent(self.representative)
        )


@dataclass(frozen=True)
class NoticeFacts:
    """공고 한 건의 1단계 사실 묶음. 요약·칩·카드 조립의 공통 입력입니다."""

    key: NoticeKey
    bid_ntce_nm: str | None
    institution_name: str
    category: str
    lwlt_rate: Decimal | None
    attachment_count: int
    judgment: QualificationJudgment
    license_rows: tuple[LicenseRow, ...]
    region_rows: tuple[RegionRow, ...]
    market: MarketHeadline | None
    risk_findings: tuple[BidRiskFinding, ...] = ()
    risk_high_count: int | None = None
    user_id: int = 0
    bid_clse_dt: datetime | None = None
    stored_attachment: bool = False

    @property
    def notice(self) -> dict[str, str]:
        return {"bid_ntce_no": self.key[0], "bid_ntce_ord": self.key[1]}


def normalize_notice_keys(notices: Sequence[NoticeKey]) -> list[NoticeKey]:
    """공고 키를 (번호, 차수) 로 정리하고 중복을 없앱니다. 입력 순서를 지킵니다."""
    keys: list[NoticeKey] = []
    for number, order in notices:
        text = str(number or "").strip()
        if not text:
            continue
        key = (text, str(order or "000").strip() or "000")
        if key not in keys:
            keys.append(key)
    return keys


def format_window(window_days: int) -> str:
    """창 일수를 '1년'·'3년'처럼 사람이 읽는 단위로 바꿉니다."""
    if window_days > 0 and window_days % 365 == 0:
        return f"{window_days // 365}년"
    if window_days > 0 and window_days % 30 == 0:
        return f"{window_days // 30}개월"
    return f"{window_days}일"


def format_percent(value: Decimal | None) -> str:
    """백분율을 소수 둘째 자리까지 고정폭으로 만듭니다."""
    if value is None:
        return "-"
    return str(value.quantize(PERCENT_QUANTUM))


def parse_lwlt_rate(raw_data: Any) -> Decimal | None:
    """공고 원문의 낙찰하한율을 숫자로 읽습니다. 문자열이거나 없으면 None."""
    if not isinstance(raw_data, dict):
        return None
    value = raw_data.get("sucsfbidLwltRate")
    if value is None:
        return None
    text = str(value).strip().replace(",", "").replace("%", "")
    if not text or text.lower() == "none":
        return None
    try:
        return Decimal(text)
    except InvalidOperation:
        return None


def count_attachments(raw_data: Any) -> int:
    """첨부파일 링크 수를 셉니다. 표준공고문 단독 링크는 첨부로 세지 않습니다."""
    description = describe_announcement_links(raw_data)
    files = description.get("files")
    return len(files) if isinstance(files, list) else 0


def build_market_line(market: MarketHeadline | None) -> str:
    if market is None or market.representative is None:
        return MARKET_LINE_EMPTY
    return MARKET_LINE_TEMPLATE.format(
        window=format_window(market.window_days),
        label=HEADLINE_LABEL,
        value=format_percent(market.representative),
        sample=market.sample_count,
        scope=market.scope_label,
    )


def build_summary_lines(
    *,
    license_rows: Sequence[LicenseRow],
    region_rows: Sequence[RegionRow],
    judgment: QualificationJudgment,
    attachment_count: int,
    market: MarketHeadline | None,
    risk_findings: Sequence[BidRiskFinding] = (),
    stored_attachment: bool = False,
) -> list[dict[str, str]]:
    """3줄 요약을 템플릿으로 조립합니다. 문구에 '확률'을 쓰지 않습니다."""
    held_basis = judgment.basis.get("user_basis") == HELD_LICENSE_BASIS
    qualification_template = (
        QUALIFICATION_LINE_HELD_TEMPLATE if held_basis else QUALIFICATION_LINE_TEMPLATE
    )
    risk_text = _risk_line(risk_findings, attachment_count, stored_attachment)
    lines = [
        (
            "qualification",
            qualification_template.format(
                license=_license_phrase(license_rows),
                region=_region_phrase(region_rows),
                label=str(judgment.verdict.get("label", "")),
            ),
        ),
        ("risk", risk_text),
        ("market", build_market_line(market)),
    ]
    return [{"key": key, "label": SUMMARY_LINE_LABELS[key], "text": text} for key, text in lines]


def _risk_line(
    findings: Sequence[BidRiskFinding],
    attachment_count: int,
    stored_attachment: bool,
) -> str:
    """02 카드 상태를 반영한 리스크 줄.

    높음 항목이 있으면 그 요약을, 분석이 끝났으면 카드 판정과 발견 건수를,
    아직 분석 전이면 1단계 준비 중 문구를 씁니다. 호출자가 옛 규칙 버전 행을
    함께 넘겨도 현재 버전 결과만 셉니다.
    """
    current = [finding for finding in findings if finding.rule_version == RULE_VERSION]
    high_text = high_risk_phrase(current)
    if high_text:
        return high_text
    if current or stored_attachment:
        return RISK_READY_LINE_TEMPLATE.format(
            label=RISK_READY_LABEL,
            count=sum(1 for finding in current if finding.clause in displayed_risk_clauses()),
        )
    return RISK_LINE_TEMPLATE.format(count=attachment_count)


def build_chips(
    judgment: QualificationJudgment,
    *,
    market: MarketHeadline | None = None,
    risk_findings: Sequence[BidRiskFinding] = (),
    risk_high_count: int | None = None,
) -> list[dict[str, str]]:
    """목록 칩을 판정 결과로 고릅니다. 'AI 요약'은 항상 붙습니다.

    일괄 경로는 원문 행 대신 미리 센 높음 건수(`risk_high_count`)를 넘깁니다.
    """
    chips: list[dict[str, str]] = [dict(CHIP_AI_SUMMARY)]
    hints: list[str] = []
    hint = market.hint if market is not None else None
    if hint is not None:
        hints.append(hint)
    high_count = risk_high_count
    if high_count is None:
        high_count = count_high(
            [finding for finding in risk_findings if finding.rule_version == RULE_VERSION]
        )
    if high_count:
        hints.append(RISK_CHIP_HINT_TEMPLATE.format(count=high_count))
    if hints:
        chips[0]["hint"] = CHIP_HINT_SEPARATOR.join(hints)

    verdict_code = str(judgment.verdict.get("code", ""))
    if verdict_code == VERDICT_GO_SCOPE:
        chips.append(dict(CHIP_QUALIFICATION_OK))
    elif verdict_code == VERDICT_CHECK:
        chips.append(dict(CHIP_QUALIFICATION_CHECK))

    region_status = _item_status(judgment, "region")
    if region_status == STATUS_FAIL:
        chips.append(dict(CHIP_REGION_LIMIT))
    if _item_status(judgment, "license") == STATUS_FAIL:
        chips.append(dict(CHIP_LICENSE_MISMATCH))
    return chips


def notice_summary(facts: NoticeFacts) -> dict[str, Any]:
    """GET summary 응답 본문(3줄 요약 + 칩)을 만듭니다."""
    return {
        "notice": {**facts.notice, "bid_ntce_nm": facts.bid_ntce_nm},
        "lines": build_summary_lines(
            license_rows=facts.license_rows,
            region_rows=facts.region_rows,
            judgment=facts.judgment,
            attachment_count=facts.attachment_count,
            market=facts.market,
            risk_findings=facts.risk_findings,
            stored_attachment=facts.stored_attachment,
        ),
        "chips": build_chips(
            facts.judgment, market=facts.market, risk_findings=facts.risk_findings
        ),
        "tier": "free",
    }


def notice_chip_entry(facts: NoticeFacts) -> dict[str, Any]:
    """POST chips 응답의 공고 한 건 항목."""
    return {
        **facts.notice,
        "found": True,
        "chips": build_chips(
            facts.judgment,
            market=facts.market,
            risk_findings=facts.risk_findings,
            risk_high_count=facts.risk_high_count,
        ),
    }


def with_held_license_basis(judgment: QualificationJudgment) -> QualificationJudgment:
    """보유 면허 기준으로 판정한 결과의 기준값과 고지를 바꿉니다."""
    notices = [
        HELD_LICENSE_NOTICE if text == INTEREST_NOTICE else text for text in judgment.notices
    ]
    if HELD_LICENSE_NOTICE not in notices:
        notices.append(HELD_LICENSE_NOTICE)
    return replace(
        judgment,
        basis={**judgment.basis, "user_basis": HELD_LICENSE_BASIS},
        notices=notices,
    )


def load_notice_facts(
    session: Session,
    notices: Sequence[NoticeKey],
    *,
    user_id: int,
    now: datetime | None = None,
    include_risk_details: bool = True,
) -> dict[NoticeKey, NoticeFacts | None]:
    """공고 여러 건의 1단계 사실을 읽습니다.

    목록 칩 경로는 `include_risk_details=False` 로 독소조항 원문 조회를 건너뛰고
    미리 센 높음 건수만 씁니다(질의 3회). 상세·카드 경로는 원문 행까지 읽습니다.
    같은 공고번호·차수가 업종별로 여러 행이면 id 가 가장 작은 행을 씁니다.
    이 선택은 공고 상세의 행 선택과 무관한 코파일럿 전용 규칙입니다.
    """
    keys = normalize_notice_keys(notices)
    if len(keys) > MAX_BULK_NOTICES:
        raise ValueError(f"공고는 한 번에 {MAX_BULK_NOTICES}건까지 조회합니다")
    result: dict[NoticeKey, NoticeFacts | None] = dict.fromkeys(keys)
    if not keys:
        return result

    rows = session.execute(
        select(BidAnnouncement)
        .where(tuple_(BidAnnouncement.bid_ntce_no, BidAnnouncement.bid_ntce_ord).in_(keys))
        .order_by(BidAnnouncement.id.asc())
    ).scalars()
    announcements: dict[NoticeKey, BidAnnouncement] = {}
    for row in rows:
        key = (row.bid_ntce_no, row.bid_ntce_ord)
        if key in result and key not in announcements:
            announcements[key] = row

    scope = load_notice_scope_bulk(session, announcements, user_id=user_id)
    basis = scope.user_basis
    license_codes = basis.judgment_codes or None
    region_code = basis.region_code

    restrictions = scope.restrictions

    market_queries: list[tuple[str, str | None, str, Decimal]] = []
    rates: dict[NoticeKey, Decimal | None] = {}
    for key, row in announcements.items():
        rate = parse_lwlt_rate(row.raw_data)
        rates[key] = rate
        if rate is None:
            continue
        market_queries.append(
            (_market_key(key), row.dminstt_nm, str(row.category or CATEGORY), rate)
        )
    market_rows = (
        market_headline_bulk(session, market_queries, now=now or datetime.now(SEOUL_TZ))
        if market_queries
        else {}
    )
    findings = load_findings(session, keys) if include_risk_details else {}

    for key, row in announcements.items():
        license_rows, region_rows = restrictions.get(key, ([], []))
        judgment = judge_qualification(
            license_rows,
            region_rows,
            user_license_codes=license_codes,
            user_region_code=region_code,
        )
        if basis.held_license_codes:
            judgment = with_held_license_basis(judgment)
        result[key] = NoticeFacts(
            key=key,
            bid_ntce_nm=row.bid_ntce_nm,
            institution_name=str(row.dminstt_nm or "").strip(),
            category=str(row.category or CATEGORY),
            lwlt_rate=rates.get(key),
            attachment_count=count_attachments(row.raw_data),
            judgment=judgment,
            license_rows=tuple(license_rows),
            region_rows=tuple(region_rows),
            market=to_market_headline(market_rows.get(_market_key(key))),
            risk_findings=findings.get(key, ()),
            risk_high_count=None if include_risk_details else scope.high_risk_counts.get(key, 0),
            user_id=user_id,
            bid_clse_dt=row.bid_clse_dt,
            stored_attachment=(
                has_stored_attachments(session, key[0], key[1]) if include_risk_details else False
            ),
        )
    return result


def to_market_headline(entry: dict[str, Any] | None) -> MarketHeadline | None:
    """`market_headlines_bulk` 결과 한 건을 요약용 값으로 바꿉니다."""
    if entry is None:
        return None
    representative = entry.get("representative")
    return MarketHeadline(
        window_days=int(entry.get("window_days") or WIN_INTERVAL_WINDOW_DAYS),
        sample_count=int(entry.get("sample_count") or 0),
        scope_label=str(entry.get("scope_label") or ""),
        representative=representative if isinstance(representative, Decimal) else None,
    )


def _market_key(key: NoticeKey) -> str:
    return f"{key[0]}:{key[1]}"


def _item_status(judgment: QualificationJudgment, key: str) -> str:
    for item in judgment.items:
        if item.get("key") == key:
            return str(item.get("status", ""))
    return ""


def _license_phrase(rows: Sequence[LicenseRow]) -> str:
    if not rows:
        return LICENSE_NONE_TEXT
    names = _unique(_license_name(row.lcns_lmt_nm) for row in rows)
    if not names:
        return LICENSE_UNKNOWN_TEXT
    return LICENSE_PHRASE_TEMPLATE.format(names="·".join(names))


def _region_phrase(rows: Sequence[RegionRow]) -> str:
    names = _unique(normalize_region_name(row.prtcpt_psbl_rgn_nm) for row in rows)
    if not names:
        return REGION_NONE_TEXT
    return REGION_PHRASE_TEMPLATE.format(names="·".join(names))


def _license_name(value: str | None) -> str:
    """면허 제한명에서 코드 접미('/0036')를 떼어 표시 이름만 남깁니다."""
    text = (value or "").strip()
    if not text:
        return ""
    return _LICENSE_CODE_SUFFIX.sub("", text).strip() or text


def _unique(values: Iterable[Any]) -> list[str]:
    names: list[str] = []
    for value in values:
        text = str(value or "").strip()
        if text and text not in names:
            names.append(text)
    return names
