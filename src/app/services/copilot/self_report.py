"""AI 입찰 코파일럿 2단계 자기 신고(보유 면허·공공 실적).

설계 정본: `docs/design/ai_bid_copilot_stages_design_20261130.md` 6.3.

| 함수 | 설명 |
| --- | --- |
| `list_held_licenses` | 본인 보유 면허 목록 |
| `add_held_license` | 보유 면허 1건 등록. 코드는 공고 필터 업종 코드와 같은 체계 |
| `delete_held_license` | 본인 행만 삭제 |
| `list_performance_records` | 본인 실적 목록 |
| `add_performance_record` | 실적 1건 등록. 금액 양수, 시작일이 종료일보다 늦을 수 없음 |
| `delete_performance_record` | 본인 행만 삭제 |
| `recent_performance_count` | 최근 3년 실적 건수(01 카드 표시용) |
| `load_user_license_basis` | 관심 조건과 보유 면허 코드를 한 번의 질의로 읽음 |

01 카드의 판정 입력은 보유 면허가 1건 이상이면 보유 면허 코드이고, 없으면
기존 관심 업종입니다. 조회·삭제는 모두 `user_id` 조건을 붙여 다른 회원 행에
접근하지 않습니다.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any

from sqlalchemy import func, literal, select
from sqlalchemy.orm import Session

from src.app.models.bid_preferences import AccountBidPreference
from src.app.models.bids import CATEGORY_LABELS
from src.app.models.copilot import AccountHeldLicense, AccountPerformanceRecord
from src.app.services.bid_preferences import BidPreferenceView
from src.app.services.bid_queries import (
    BID_INDUSTRY_CODE_SET,
    BID_INDUSTRY_GROUPS,
    normalize_license_codes,
)

HELD_LICENSE_BASIS = "held_licenses"
HELD_LICENSE_NOTICE = "사용자 신고 기준 판정입니다. 신고한 보유 면허로 판정했습니다."
PERFORMANCE_RECENT_YEARS = 3
PERFORMANCE_COUNT_TEMPLATE = "신고 실적 {count}건(최근 {years}년)"

LICENSE_NAME_MAX_LENGTH = 200
PERFORMANCE_TEXT_MAX_LENGTH = 200


class SelfReportValidationError(ValueError):
    """자기 신고 입력 검증 실패. 화면은 `field` 로 오류 위치를 표시합니다."""

    def __init__(self, field: str, message: str) -> None:
        super().__init__(message)
        self.field = field
        self.message = message


@dataclass(frozen=True)
class UserLicenseBasis:
    """01 판정에 쓰는 사용자 조건. 보유 면허 코드가 있으면 판정 기준이 됩니다."""

    preference: BidPreferenceView | None
    held_license_codes: list[str]

    @property
    def judgment_codes(self) -> list[str]:
        """판정에 넘길 코드. 보유 면허가 우선이고, 없으면 관심 업종입니다."""
        if self.held_license_codes:
            return list(self.held_license_codes)
        if self.preference is None:
            return []
        return list(self.preference.license_codes)

    @property
    def region_code(self) -> str | None:
        if self.preference is None:
            return None
        return self.preference.region_code or None


def license_label(code: str) -> str:
    """업종 코드의 화면 표시 이름을 돌려줍니다. 모르는 코드는 코드 그대로입니다."""
    for _key, label, codes in BID_INDUSTRY_GROUPS:
        if code in codes:
            return label
    return code


def license_choices() -> list[dict[str, str]]:
    """보유 면허 선택 폼의 코드 목록. 공고 필터 업종 코드만 노출합니다."""
    choices: list[dict[str, str]] = []
    for _key, label, codes in BID_INDUSTRY_GROUPS:
        for code in codes:
            choices.append({"code": code, "label": f"{label} ({code})"})
    return choices


def performance_category_choices() -> list[dict[str, str]]:
    """실적 업무구분 선택 폼의 값 목록. 값 체계는 공고 업무구분과 같습니다."""
    return [{"code": code, "label": label} for code, label in CATEGORY_LABELS.items()]


def list_held_licenses(db: Session, user_id: int) -> list[AccountHeldLicense]:
    """본인이 신고한 보유 면허를 코드 순으로 읽습니다."""
    return list(
        db.execute(
            select(AccountHeldLicense)
            .where(AccountHeldLicense.user_id == user_id)
            .order_by(AccountHeldLicense.license_code.asc(), AccountHeldLicense.id.asc())
        ).scalars()
    )


def add_held_license(
    db: Session,
    user_id: int,
    *,
    license_code: str,
    license_name: str | None = None,
    registered_on: date | str | None = None,
) -> AccountHeldLicense:
    """보유 면허 1건을 등록하고 커밋합니다. 코드는 공고 필터 업종 코드만 받습니다."""
    codes = [
        code for code in normalize_license_codes(license_code) if code in BID_INDUSTRY_CODE_SET
    ]
    if len(codes) != 1:
        raise SelfReportValidationError("license_code", "업종 코드를 하나 골라 주세요.")
    code = codes[0]
    duplicate = db.execute(
        select(AccountHeldLicense.id).where(
            AccountHeldLicense.user_id == user_id,
            AccountHeldLicense.license_code == code,
        )
    ).first()
    if duplicate is not None:
        raise SelfReportValidationError("license_code", "이미 등록한 보유 면허입니다.")
    name = (license_name or "").strip() or license_label(code)
    if len(name) > LICENSE_NAME_MAX_LENGTH:
        raise SelfReportValidationError(
            "license_name", f"면허 이름은 {LICENSE_NAME_MAX_LENGTH}자까지 입력할 수 있습니다."
        )
    row = AccountHeldLicense(
        user_id=user_id,
        license_code=code,
        license_name=name,
        registered_on=_coerce_date("registered_on", registered_on),
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def delete_held_license(db: Session, user_id: int, license_id: int) -> bool:
    """본인 행만 삭제합니다. 다른 회원 행이면 아무것도 지우지 않고 False 입니다."""
    row = db.execute(
        select(AccountHeldLicense).where(
            AccountHeldLicense.id == license_id,
            AccountHeldLicense.user_id == user_id,
        )
    ).scalar_one_or_none()
    if row is None:
        return False
    db.delete(row)
    db.commit()
    return True


def list_performance_records(db: Session, user_id: int) -> list[AccountPerformanceRecord]:
    """본인이 신고한 실적을 최근 종료일 순으로 읽습니다."""
    return list(
        db.execute(
            select(AccountPerformanceRecord)
            .where(AccountPerformanceRecord.user_id == user_id)
            .order_by(
                AccountPerformanceRecord.end_date.desc(),
                AccountPerformanceRecord.id.desc(),
            )
        ).scalars()
    )


def add_performance_record(
    db: Session,
    user_id: int,
    *,
    category: str,
    title: str,
    client_name: str,
    contract_amount: int | str,
    start_date: date | str | None = None,
    end_date: date | str | None = None,
    is_public_sector: bool = False,
) -> AccountPerformanceRecord:
    """공공 실적 1건을 등록하고 커밋합니다. 필수값과 기간 순서를 검증합니다."""
    category_code = str(category or "").strip()
    if category_code not in CATEGORY_LABELS:
        raise SelfReportValidationError("category", "업무구분을 골라 주세요.")
    title_text = _required_text("title", title, "용역명을 입력해 주세요.")
    client_text = _required_text("client_name", client_name, "발주처를 입력해 주세요.")
    amount = _coerce_amount(contract_amount)
    start = _coerce_date("start_date", start_date)
    end = _coerce_date("end_date", end_date)
    if start is not None and end is not None and start > end:
        raise SelfReportValidationError("start_date", "계약 시작일은 종료일보다 늦을 수 없습니다.")
    row = AccountPerformanceRecord(
        user_id=user_id,
        category=category_code,
        title=title_text,
        client_name=client_text,
        contract_amount=amount,
        start_date=start,
        end_date=end,
        is_public_sector=bool(is_public_sector),
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def delete_performance_record(db: Session, user_id: int, record_id: int) -> bool:
    """본인 행만 삭제합니다. 다른 회원 행이면 아무것도 지우지 않고 False 입니다."""
    row = db.execute(
        select(AccountPerformanceRecord).where(
            AccountPerformanceRecord.id == record_id,
            AccountPerformanceRecord.user_id == user_id,
        )
    ).scalar_one_or_none()
    if row is None:
        return False
    db.delete(row)
    db.commit()
    return True


def recent_performance_count(
    db: Session,
    user_id: int,
    *,
    now: datetime | date,
    years: int = PERFORMANCE_RECENT_YEARS,
) -> int:
    """신고 실적 중 최근 N년(기본 3년)에 해당하는 건수를 셉니다.

    종료일이 있는 실적은 종료일, 없는 실적은 시작일을 기준으로 하며 날짜가 둘 다
    없으면 세지 않습니다. 기준일은 `now` 에서 365일 x N년을 뺀 날입니다.
    """
    today = now.date() if isinstance(now, datetime) else now
    cutoff = today - timedelta(days=365 * years)
    effective = func.coalesce(
        AccountPerformanceRecord.end_date, AccountPerformanceRecord.start_date
    )
    count = db.execute(
        select(func.count())
        .select_from(AccountPerformanceRecord)
        .where(
            AccountPerformanceRecord.user_id == user_id,
            effective >= cutoff,
        )
    ).scalar_one()
    return int(count or 0)


def performance_count_text(count: int, *, years: int = PERFORMANCE_RECENT_YEARS) -> str:
    """01 카드 실적 항목에 쓰는 표시 문구. 비교 판정은 3단계 범위입니다."""
    return PERFORMANCE_COUNT_TEMPLATE.format(count=count, years=years)


def load_user_license_basis(db: Session, user_id: int) -> UserLicenseBasis:
    """관심 조건과 보유 면허 코드를 질의 1회로 읽습니다.

    목록 칩 경로의 질의 예산(8회 이하)을 지키기 위해 두 테이블을 LEFT JOIN 한
    한 문장으로 읽고, 파이썬에서 관심 조건과 코드 목록으로 나눕니다.
    """
    anchor = select(literal(user_id).label("user_id")).subquery()
    rows = db.execute(
        select(AccountBidPreference, AccountHeldLicense.license_code)
        .select_from(anchor)
        .outerjoin(AccountBidPreference, AccountBidPreference.user_id == anchor.c.user_id)
        .outerjoin(AccountHeldLicense, AccountHeldLicense.user_id == anchor.c.user_id)
        .order_by(AccountHeldLicense.id.asc())
    ).all()

    preference_row = rows[0][0] if rows else None
    preference = (
        BidPreferenceView(
            license_codes=[
                code for code in (preference_row.license_codes or []) if isinstance(code, str)
            ],
            region_code=preference_row.region_code or "",
        )
        if preference_row is not None
        else None
    )
    codes: list[str] = []
    for _preference, code in rows:
        if isinstance(code, str) and code and code not in codes:
            codes.append(code)
    return UserLicenseBasis(preference=preference, held_license_codes=codes)


def _required_text(field: str, value: Any, message: str) -> str:
    text = str(value or "").strip()
    if not text:
        raise SelfReportValidationError(field, message)
    if len(text) > PERFORMANCE_TEXT_MAX_LENGTH:
        raise SelfReportValidationError(
            field, f"{PERFORMANCE_TEXT_MAX_LENGTH}자까지 입력할 수 있습니다."
        )
    return text


def _coerce_amount(value: int | str | None) -> int:
    text = str(value if value is not None else "").strip().replace(",", "")
    if not text:
        raise SelfReportValidationError("contract_amount", "계약 금액을 입력해 주세요.")
    try:
        amount = int(text)
    except (TypeError, ValueError) as exc:
        raise SelfReportValidationError(
            "contract_amount", "계약 금액은 숫자로 입력해 주세요."
        ) from exc
    if amount <= 0:
        raise SelfReportValidationError("contract_amount", "계약 금액은 0보다 커야 합니다.")
    return amount


def _coerce_date(field: str, value: date | str | None) -> date | None:
    if value is None or value == "":
        return None
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    try:
        return date.fromisoformat(str(value).strip())
    except ValueError as exc:
        raise SelfReportValidationError(field, "날짜는 YYYY-MM-DD 형식으로 입력해 주세요.") from exc
