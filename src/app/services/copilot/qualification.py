"""AI 입찰 코파일럿 01 카드(참가자격)의 면허·지역 범위 판정 엔진.

설계서 `docs/design/ai_bid_copilot_stages_design_20261130.md` 5.2 절과 4.2 카드
공통 스키마를 따릅니다. 기존 테이블은 읽기만 하고 쓰지 않습니다.

면허 제한 규칙(2026-12-01 V0 확인):
- `lmt_grp_no` 가 같은 행은 AND, 서로 다른 그룹은 OR 입니다.
- 각 행은 `lcns_lmt_nm` 의 면허 코드와 `permsn_indstryty_list` 의 대체 업종 코드를
  함께 봅니다. 사용자 코드가 둘 중 하나와 같으면 그 행을 충족으로 봅니다.
- `permsn_indstryty_list` 는 SQL NULL 대신 문자열 'None' 이 저장된 행이 많아
  이를 대체 업종 없음으로 정규화합니다.
- 코드를 하나도 뽑지 못한 행은 그 행만 unknown 으로 두고, 그룹 판정을 확정하지
  않습니다.

지역 규칙:
- 행이 없거나 이름이 'None' 뿐이면 지역 제한이 없습니다.
- 행 사이는 OR 입니다. 시·도 단위 이름과 일치하면 ok, 시·군·구 단위 이름만
  일치하면 본사 소재지 확인이 필요해 warn 입니다.
- 지역명은 공백으로 나눈 첫 토큰만 시·도 접두로 봅니다. 첫 토큰이 별칭과 같거나
  별칭 뒤에 행정 접미(특별시·광역시·특별자치시·특별자치도·도)만 붙은 경우에만
  일치시키므로, 시·군·구 이름 안의 글자로 다른 시·도가 걸리지 않습니다.
- '전남광주통합특별시' 처럼 두 시·도를 묶은 접두는 둘째 토큰으로 소속을 가릅니다.
  광주 자치구면 gwangju, 그 밖의 시·군이면 jeonnam, 둘째 토큰이 없으면 두 코드
  모두로 봅니다.

판정은 면허·지역 범위만 봅니다. 실적·부정당 항목은 항상 unknown('준비 중')으로
싣되 verdict 계산에서는 제외합니다(설계서 5.2.2 마지막 문단).
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import select, tuple_
from sqlalchemy.orm import Session

from src.app.models.bid_restrictions import (
    BidAnnouncementLicenseLimit,
    BidAnnouncementParticipationRegion,
)
from src.app.services.bid_queries import BID_REGION_CHOICES, normalize_region_code
from src.app.services.search_index import extract_license_codes

STATUS_OK = "ok"
STATUS_WARN = "warn"
STATUS_FAIL = "fail"
STATUS_UNKNOWN = "unknown"

VERDICT_GO_SCOPE = "GO_SCOPE"
VERDICT_NO_GO = "NO_GO"
VERDICT_CHECK = "CHECK"

LICENSE_SOURCE = "g2b_license_limit"
REGION_SOURCE = "g2b_region"
INTEREST_BASIS = "interest_licenses"
INTEREST_NOTICE = "관심 업종 기준 판정입니다. 보유 면허를 등록하면 정확해집니다."
PREFERENCE_NOTICE = "마이페이지에서 업종·지역을 등록하세요."
PENDING_TEXT = "준비 중"
MAX_BULK_NOTICES = 50
SEOUL_TZ = ZoneInfo("Asia/Seoul")

_LICENSE_CODE_SUFFIX = re.compile(r"/\d{4}(?!\d)")
_PROVINCE_ADMIN_SUFFIXES = ("특별시", "광역시", "특별자치시", "특별자치도", "도")
_COMPOSITE_PROVINCE_SUFFIX = "통합특별시"
_COMPOSITE_PROVINCE_CODES = ("gwangju", "jeonnam")
_GWANGJU_DISTRICTS = frozenset({"동구", "서구", "남구", "북구", "광산구"})

NoticeKey = tuple[str, str]


@dataclass(frozen=True)
class LicenseRow:
    """공고 면허 제한 1행. DB 모델과 같은 컬럼 이름을 씁니다."""

    lmt_grp_no: str
    lmt_sno: str
    lcns_lmt_nm: str | None = None
    permsn_indstryty_list: str | None = None


@dataclass(frozen=True)
class RegionRow:
    """공고 참가 가능 지역 1행."""

    lmt_sno: str
    prtcpt_psbl_rgn_nm: str | None = None


@dataclass(frozen=True)
class QualificationJudgment:
    """01 카드 판정 결과. 4.2 카드 공통 스키마의 판정부만 담습니다."""

    verdict: dict[str, str]
    items: list[dict[str, Any]]
    basis: dict[str, str]
    notices: list[str]

    def as_dict(self) -> dict[str, Any]:
        return {
            "verdict": dict(self.verdict),
            "items": [dict(item) for item in self.items],
            "basis": dict(self.basis),
            "notices": list(self.notices),
        }


def judge_qualification(
    license_rows: Sequence[LicenseRow],
    region_rows: Sequence[RegionRow],
    *,
    user_license_codes: Sequence[str] | None,
    user_region_code: str | None,
) -> QualificationJudgment:
    """면허·지역 제한과 사용자 관심 업종·지역을 비교해 01 카드를 판정합니다.

    순수 함수입니다. DB·세션·설정을 읽지 않으므로 같은 입력에는 같은 판정이
    나옵니다(단, `basis.computed_at` 은 계산 시각입니다).
    """
    codes = {
        str(code).strip()
        for code in (user_license_codes or [])
        if code is not None and str(code).strip()
    }
    region_code = normalize_region_code(user_region_code)

    items = [
        _judge_license(license_rows, codes),
        _judge_region(region_rows, region_code),
        _pending_item("performance"),
        _pending_item("sanction"),
    ]
    notices = [INTEREST_NOTICE]
    if not codes or not region_code:
        notices.append(PREFERENCE_NOTICE)

    return QualificationJudgment(
        verdict=_build_verdict(items[0]["status"], items[1]["status"]),
        items=items,
        basis={"user_basis": INTEREST_BASIS, "computed_at": _computed_at()},
        notices=notices,
    )


def region_codes_for_name(name: str | None) -> list[str]:
    """참가 가능 지역명의 첫 토큰(시·도 접두)을 시·도 코드 목록으로 바꿉니다.

    첫 토큰이 별칭과 같거나 별칭 뒤에 행정 접미만 붙은 경우에만 일치합니다.
    '부산광역시 해운대구' 는 부산만, '경기도 광주시' 는 경기만 남습니다.
    '전남광주통합특별시' 접두는 둘째 토큰으로 소속 시·도를 가릅니다.
    """
    text = normalize_region_name(name)
    if not text:
        return []
    return _region_codes_from_tokens(text.split())


def is_province_level_region_name(name: str | None) -> bool:
    """지역명이 시·도 단위인지 판별합니다.

    첫 토큰만 있는 이름이 시·도 접두로 매핑되면 시·도 단위입니다.
    '전남광주통합특별시' 단독은 시·도 단위이고, 뒤에 시·군·구가 붙으면 아닙니다.
    """
    text = normalize_region_name(name)
    if not text:
        return False
    if len(text.split()) > 1:
        return False
    return bool(region_codes_for_name(text))


def _region_codes_from_tokens(tokens: Sequence[str]) -> list[str]:
    first = tokens[0]
    if first.endswith(_COMPOSITE_PROVINCE_SUFFIX):
        if len(tokens) == 1:
            return list(_COMPOSITE_PROVINCE_CODES)
        if tokens[1] in _GWANGJU_DISTRICTS:
            return ["gwangju"]
        return ["jeonnam"]
    codes: list[str] = []
    for item in BID_REGION_CHOICES:
        code = str(item["code"])
        for alias in item["aliases"]:
            text = str(alias)
            if first == text or (
                first.startswith(text) and first[len(text) :] in _PROVINCE_ADMIN_SUFFIXES
            ):
                if code not in codes:
                    codes.append(code)
                break
    return codes


def normalize_region_name(name: str | None) -> str:
    """지역명 공백을 정리하고 'None' 문자열을 빈 값으로 바꿉니다."""
    if name is None:
        return ""
    text = " ".join(str(name).split())
    if not text or text.lower() == "none":
        return ""
    return text


def load_notice_facts_bulk(
    session: Session,
    notices: Iterable[NoticeKey],
) -> dict[NoticeKey, tuple[list[LicenseRow], list[RegionRow]]]:
    """공고 여러 건의 면허 제한·참가 가능 지역을 질의 2번으로 읽습니다.

    `notices` 는 `(bid_ntce_no, bid_ntce_ord)` 순서쌍이며 최대 50건입니다.
    요청한 모든 키를 결과에 넣고, 행이 없는 공고는 빈 목록을 돌려줍니다.
    """
    keys = normalize_notice_keys(notices)
    if len(keys) > MAX_BULK_NOTICES:
        raise ValueError(f"공고는 한 번에 {MAX_BULK_NOTICES}건까지 조회합니다")
    result: dict[NoticeKey, tuple[list[LicenseRow], list[RegionRow]]] = {
        key: ([], []) for key in keys
    }
    if not keys:
        return result

    license_records = (
        session.execute(
            select(BidAnnouncementLicenseLimit).where(
                tuple_(
                    BidAnnouncementLicenseLimit.bid_ntce_no,
                    BidAnnouncementLicenseLimit.bid_ntce_ord,
                ).in_(keys)
            )
        )
        .scalars()
        .all()
    )
    region_records = (
        session.execute(
            select(BidAnnouncementParticipationRegion).where(
                tuple_(
                    BidAnnouncementParticipationRegion.bid_ntce_no,
                    BidAnnouncementParticipationRegion.bid_ntce_ord,
                ).in_(keys)
            )
        )
        .scalars()
        .all()
    )

    for license_record in license_records:
        key = (license_record.bid_ntce_no, license_record.bid_ntce_ord)
        if key not in result:
            continue
        result[key][0].append(
            LicenseRow(
                lmt_grp_no=license_record.lmt_grp_no,
                lmt_sno=license_record.lmt_sno,
                lcns_lmt_nm=license_record.lcns_lmt_nm,
                permsn_indstryty_list=license_record.permsn_indstryty_list,
            )
        )
    for region_record in region_records:
        key = (region_record.bid_ntce_no, region_record.bid_ntce_ord)
        if key not in result:
            continue
        result[key][1].append(
            RegionRow(
                lmt_sno=region_record.lmt_sno,
                prtcpt_psbl_rgn_nm=region_record.prtcpt_psbl_rgn_nm,
            )
        )

    for key, (licenses, regions) in result.items():
        result[key] = (
            sorted(
                licenses, key=lambda row: (numeric_key(row.lmt_grp_no), numeric_key(row.lmt_sno))
            ),
            sorted(regions, key=lambda row: numeric_key(row.lmt_sno)),
        )
    return result


def _judge_license(rows: Sequence[LicenseRow], user_codes: set[str]) -> dict[str, Any]:
    normalized = sorted(
        rows,
        key=lambda row: (numeric_key(row.lmt_grp_no), numeric_key(row.lmt_sno)),
    )
    if not normalized:
        return _item("license", STATUS_OK, "면허 제한 없음", [])

    evidence = [_license_evidence(row) for row in normalized]
    if not user_codes:
        return _item(
            "license",
            STATUS_UNKNOWN,
            "관심 업종 미등록으로 면허 제한 확인 필요",
            evidence,
        )

    grouped: dict[str, list[LicenseRow]] = {}
    for row in normalized:
        grouped.setdefault(row.lmt_grp_no or "1", []).append(row)

    statuses: list[tuple[str, str, list[LicenseRow]]] = []
    for group_no in sorted(grouped, key=numeric_key):
        group_rows = grouped[group_no]
        row_statuses = [_license_row_status(row, user_codes) for row in group_rows]
        statuses.append((group_no, _group_status(row_statuses), group_rows))

    satisfied = [entry for entry in statuses if entry[1] == STATUS_OK]
    if satisfied:
        _, _, group_rows = satisfied[0]
        names = _license_names(group_rows)
        text = f"{'·'.join(names)} 제한 충족" if names else "면허 제한 충족"
        return _item(
            "license",
            STATUS_OK,
            text,
            [_license_evidence(row) for row in group_rows],
        )

    if any(entry[1] == STATUS_UNKNOWN for entry in statuses):
        return _item(
            "license",
            STATUS_UNKNOWN,
            "면허 제한 코드 확인 불가",
            evidence,
        )

    names = _license_names(normalized)
    text = f"면허 제한 불충족: {'·'.join(names)}" if names else "면허 제한 불충족"
    return _item("license", STATUS_FAIL, text, evidence)


def _judge_region(rows: Sequence[RegionRow], user_region_code: str) -> dict[str, Any]:
    named: list[tuple[RegionRow, str]] = []
    for row in sorted(rows, key=lambda entry: numeric_key(entry.lmt_sno)):
        name = normalize_region_name(row.prtcpt_psbl_rgn_nm)
        if name:
            named.append((row, name))
    if not named:
        return _item("region", STATUS_OK, "지역 제한 없음", [])

    evidence = [_region_evidence(row, name) for row, name in named]
    if not user_region_code:
        return _item(
            "region",
            STATUS_UNKNOWN,
            "관심 지역 미등록으로 지역 제한 확인 필요",
            evidence,
        )

    mapped: list[tuple[RegionRow, str, set[str], bool]] = []
    for row, name in named:
        codes = set(region_codes_for_name(name))
        if codes:
            mapped.append((row, name, codes, is_province_level_region_name(name)))
    if not mapped:
        return _item("region", STATUS_UNKNOWN, "지역명 확인 불가", evidence)

    matching = [entry for entry in mapped if user_region_code in entry[2]]
    if not matching:
        return _item("region", STATUS_FAIL, "지역 제한 불충족", evidence)

    province_matches = [entry for entry in matching if entry[3]]
    if province_matches:
        names = _unique_names(entry[1] for entry in province_matches)
        return _item(
            "region",
            STATUS_OK,
            f"{'·'.join(names)} 지역 충족",
            [_region_evidence(entry[0], entry[1]) for entry in province_matches],
        )

    return _item(
        "region",
        STATUS_WARN,
        "시·군 단위 제한, 본사 소재지 확인 필요",
        [_region_evidence(entry[0], entry[1]) for entry in matching],
    )


def _license_row_status(row: LicenseRow, user_codes: set[str]) -> str:
    codes = _license_row_codes(row)
    if not codes:
        return STATUS_UNKNOWN
    if codes & user_codes:
        return STATUS_OK
    return STATUS_FAIL


def _license_row_codes(row: LicenseRow) -> set[str]:
    alternate = _clean_alternate_list(row.permsn_indstryty_list)
    return set(extract_license_codes(row.lcns_lmt_nm, alternate))


def _clean_alternate_list(value: str | None) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text or text.lower() == "none":
        return None
    return text


def _group_status(row_statuses: Sequence[str]) -> str:
    if any(status == STATUS_FAIL for status in row_statuses):
        return STATUS_FAIL
    if any(status == STATUS_UNKNOWN for status in row_statuses):
        return STATUS_UNKNOWN
    return STATUS_OK


def _build_verdict(license_status: str, region_status: str) -> dict[str, str]:
    statuses = (license_status, region_status)
    if STATUS_FAIL in statuses:
        return {"code": VERDICT_NO_GO, "label": "면허·지역 불충족", "level": STATUS_FAIL}
    if all(status == STATUS_OK for status in statuses):
        return {"code": VERDICT_GO_SCOPE, "label": "면허·지역 충족", "level": STATUS_OK}
    return {"code": VERDICT_CHECK, "label": "확인 필요", "level": STATUS_WARN}


def _pending_item(key: str) -> dict[str, Any]:
    return _item(key, STATUS_UNKNOWN, PENDING_TEXT, [])


def _item(key: str, status: str, text: str, evidence: list[dict[str, str]]) -> dict[str, Any]:
    return {"key": key, "status": status, "text": text, "evidence": evidence}


def _license_evidence(row: LicenseRow) -> dict[str, str]:
    return {
        "source": LICENSE_SOURCE,
        "ref": f"lmt_grp_no={row.lmt_grp_no}, lmt_sno={row.lmt_sno}",
        "value": row.lcns_lmt_nm or "",
    }


def _region_evidence(row: RegionRow, name: str) -> dict[str, str]:
    return {
        "source": REGION_SOURCE,
        "ref": f"lmt_sno={row.lmt_sno}",
        "value": name,
    }


def _license_names(rows: Sequence[LicenseRow]) -> list[str]:
    return _unique_names(_license_display_name(row) for row in rows)


def _license_display_name(row: LicenseRow) -> str:
    text = (row.lcns_lmt_nm or "").strip()
    if not text:
        return ""
    return _LICENSE_CODE_SUFFIX.sub("", text).strip() or text


def _unique_names(values: Iterable[str]) -> list[str]:
    names: list[str] = []
    for value in values:
        if value and value not in names:
            names.append(value)
    return names


def normalize_notice_keys(notices: Iterable[NoticeKey]) -> list[NoticeKey]:
    keys: list[NoticeKey] = []
    for notice in notices:
        number, order = notice
        number = (number or "").strip()
        if not number:
            continue
        key = (number, (order or "000").strip() or "000")
        if key not in keys:
            keys.append(key)
    return keys


def numeric_key(value: str | None) -> tuple[int, str]:
    """문자열 번호를 숫자 우선으로 정렬하는 키로 바꿉니다. 숫자가 아니면 뒤로 보냅니다."""
    text = (value or "").strip()
    try:
        return (int(text), text)
    except ValueError:
        return (10**9, text)


def _computed_at() -> str:
    return datetime.now(SEOUL_TZ).isoformat(timespec="seconds")
