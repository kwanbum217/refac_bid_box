"""목록 칩 일괄 경로의 1차 사실 로더.

설계 정본: `docs/design/ai_bid_copilot_stages_design_20261130.md` 5.5.

목록 30건 칩 계산은 공고 수와 무관하게 질의 3회로 끝냅니다.

| 순서 | 질의 | 대상 |
| --- | --- | --- |
| 1 | 공고 IN 1회 | `bid_announcements` |
| 2 | UNION ALL 1회 | 면허 제한·참가 지역·관심 조건·보유 면허·독소조항 높음 건수 |
| 3 | 집계 1회 | `win_interval_stats` 대표값(`market_headline_bulk`) |

2번 질의는 서로 다른 테이블을 같은 8열 모양으로 맞춰 한 문장으로 읽습니다.
응답에 쓰는 값은 기존 개별 조회와 같고, 정렬도 같은 숫자 키를 씁니다.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Any

from sqlalchemy import Integer, String, cast, func, literal, select, tuple_, union_all
from sqlalchemy.orm import Session

from src.app.models.attachments import BidRiskFinding
from src.app.models.bid_preferences import AccountBidPreference
from src.app.models.bid_restrictions import (
    BidAnnouncementLicenseLimit,
    BidAnnouncementParticipationRegion,
)
from src.app.models.copilot import AccountHeldLicense
from src.app.services.bid_preferences import BidPreferenceView
from src.app.services.copilot.qualification import (
    LicenseRow,
    NoticeKey,
    RegionRow,
    normalize_notice_keys,
    numeric_key,
)
from src.app.services.copilot.risk_findings import RISK_LEVEL_HIGH
from src.app.services.copilot.risk_scan import RULE_VERSION, displayed_risk_clauses
from src.app.services.copilot.self_report import UserLicenseBasis

_KIND_LICENSE = "license"
_KIND_REGION = "region"
_KIND_PREFERENCE = "preference"
_KIND_HELD = "held"
_KIND_RISK_COUNT = "risk_count"


@dataclass(frozen=True)
class NoticeScopeFacts:
    """칩 판정 입력. 면허·지역·관심 조건·보유 면허·높음 건수를 함께 담습니다."""

    user_basis: UserLicenseBasis
    restrictions: dict[NoticeKey, tuple[list[LicenseRow], list[RegionRow]]]
    high_risk_counts: dict[NoticeKey, int]


_TABLE_COLLATION = "utf8mb4_unicode_ci"


def load_notice_scope_bulk(
    session: Session,
    notices: Iterable[NoticeKey],
    *,
    user_id: int,
) -> NoticeScopeFacts:
    """면허·지역·관심 조건·보유 면허·독소조항 높음 건수를 UNION ALL 1회로 읽습니다."""
    keys = normalize_notice_keys(notices)
    restrictions: dict[NoticeKey, tuple[list[LicenseRow], list[RegionRow]]] = {
        key: ([], []) for key in keys
    }
    high_risk_counts: dict[NoticeKey, int] = dict.fromkeys(keys, 0)
    preference: BidPreferenceView | None = None
    held_codes: list[str] = []
    if keys:
        dialect = session.get_bind().dialect.name
        rows = session.execute(_scope_statement(keys, user_id, dialect=dialect)).all()
        for kind, notice_no, notice_ord, col1, col2, col3, col4, count_value in rows:
            if kind == _KIND_PREFERENCE:
                preference = BidPreferenceView(
                    license_codes=_license_codes(col1),
                    region_code=str(col2 or ""),
                )
                continue
            if kind == _KIND_HELD:
                code = str(col1 or "").strip()
                if code and code not in held_codes:
                    held_codes.append(code)
                continue
            key = (str(notice_no or ""), str(notice_ord or ""))
            if key not in restrictions:
                continue
            if kind == _KIND_LICENSE:
                restrictions[key][0].append(
                    LicenseRow(
                        lmt_grp_no=str(col1 or ""),
                        lmt_sno=str(col2 or ""),
                        lcns_lmt_nm=col3,
                        permsn_indstryty_list=col4,
                    )
                )
            elif kind == _KIND_REGION:
                restrictions[key][1].append(
                    RegionRow(lmt_sno=str(col1 or ""), prtcpt_psbl_rgn_nm=col2)
                )
            elif kind == _KIND_RISK_COUNT:
                high_risk_counts[key] = int(count_value or 0)

    for key, (licenses, regions) in restrictions.items():
        restrictions[key] = (
            sorted(
                licenses, key=lambda row: (numeric_key(row.lmt_grp_no), numeric_key(row.lmt_sno))
            ),
            sorted(regions, key=lambda row: numeric_key(row.lmt_sno)),
        )
    return NoticeScopeFacts(
        user_basis=UserLicenseBasis(preference=preference, held_license_codes=held_codes),
        restrictions=restrictions,
        high_risk_counts=high_risk_counts,
    )


def _scope_statement(keys: Sequence[NoticeKey], user_id: int, *, dialect: str = "") -> Any:
    """MySQL 에서 JSON 을 CHAR 로 바꾸면 연결 기본 콜레이션이 붙어 UNION 이 1271 로 실패합니다.

    다른 부분의 문자열 열은 모두 utf8mb4_unicode_ci 이므로 그 값만 같은 콜레이션으로 맞춥니다.
    """
    preference_codes: Any = cast(AccountBidPreference.license_codes, String)
    if dialect == "mysql":
        preference_codes = preference_codes.collate(_TABLE_COLLATION)
    notice_filter_license = tuple_(
        BidAnnouncementLicenseLimit.bid_ntce_no,
        BidAnnouncementLicenseLimit.bid_ntce_ord,
    ).in_(keys)
    notice_filter_region = tuple_(
        BidAnnouncementParticipationRegion.bid_ntce_no,
        BidAnnouncementParticipationRegion.bid_ntce_ord,
    ).in_(keys)
    notice_filter_risk = tuple_(
        BidRiskFinding.bid_ntce_no,
        BidRiskFinding.bid_ntce_ord,
    ).in_(keys)

    license_part = select(
        literal(_KIND_LICENSE, String).label("kind"),
        BidAnnouncementLicenseLimit.bid_ntce_no.label("bid_ntce_no"),
        BidAnnouncementLicenseLimit.bid_ntce_ord.label("bid_ntce_ord"),
        BidAnnouncementLicenseLimit.lmt_grp_no.label("col1"),
        BidAnnouncementLicenseLimit.lmt_sno.label("col2"),
        BidAnnouncementLicenseLimit.lcns_lmt_nm.label("col3"),
        BidAnnouncementLicenseLimit.permsn_indstryty_list.label("col4"),
        literal(None, Integer).label("count_value"),
    ).where(notice_filter_license)
    region_part = select(
        literal(_KIND_REGION, String).label("kind"),
        BidAnnouncementParticipationRegion.bid_ntce_no.label("bid_ntce_no"),
        BidAnnouncementParticipationRegion.bid_ntce_ord.label("bid_ntce_ord"),
        BidAnnouncementParticipationRegion.lmt_sno.label("col1"),
        BidAnnouncementParticipationRegion.prtcpt_psbl_rgn_nm.label("col2"),
        literal(None, String).label("col3"),
        literal(None, String).label("col4"),
        literal(None, Integer).label("count_value"),
    ).where(notice_filter_region)
    preference_part = select(
        literal(_KIND_PREFERENCE, String).label("kind"),
        literal(None, String).label("bid_ntce_no"),
        literal(None, String).label("bid_ntce_ord"),
        preference_codes.label("col1"),
        AccountBidPreference.region_code.label("col2"),
        literal(None, String).label("col3"),
        literal(None, String).label("col4"),
        literal(None, Integer).label("count_value"),
    ).where(AccountBidPreference.user_id == user_id)
    held_part = select(
        literal(_KIND_HELD, String).label("kind"),
        literal(None, String).label("bid_ntce_no"),
        literal(None, String).label("bid_ntce_ord"),
        AccountHeldLicense.license_code.label("col1"),
        literal(None, String).label("col2"),
        literal(None, String).label("col3"),
        literal(None, String).label("col4"),
        literal(None, Integer).label("count_value"),
    ).where(AccountHeldLicense.user_id == user_id)
    risk_part = (
        select(
            literal(_KIND_RISK_COUNT, String).label("kind"),
            BidRiskFinding.bid_ntce_no.label("bid_ntce_no"),
            BidRiskFinding.bid_ntce_ord.label("bid_ntce_ord"),
            literal(None, String).label("col1"),
            literal(None, String).label("col2"),
            literal(None, String).label("col3"),
            literal(None, String).label("col4"),
            func.count(BidRiskFinding.id).label("count_value"),
        )
        .where(
            notice_filter_risk,
            BidRiskFinding.level == RISK_LEVEL_HIGH,
            BidRiskFinding.clause.in_(displayed_risk_clauses()),
            BidRiskFinding.rule_version == RULE_VERSION,
        )
        .group_by(BidRiskFinding.bid_ntce_no, BidRiskFinding.bid_ntce_ord)
    )
    return union_all(license_part, region_part, preference_part, held_part, risk_part)


def _license_codes(value: Any) -> list[str]:
    """JSON 으로 저장한 관심 업종 코드 목록을 문자열 목록으로 읽습니다."""
    parsed = value
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except ValueError:
            return []
    if not isinstance(parsed, list):
        return []
    return [code for code in parsed if isinstance(code, str) and code]
