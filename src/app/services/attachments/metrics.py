"""공고 첨부 수집·추출 손실 운영 지표.

R-18 조사(2026-12-03)는 수집 실패율 0% 와 별개로, 수집에 성공했지만 텍스트가
0건인 파일(추출 손실)이 8.67% 남아 있음을 지적했습니다. 기존 `stored`/`failed`
상태만 보면 이 손실이 드러나지 않으므로, 기간 안의 첨부를 다음으로 나눕니다.

| 분류 | 의미 |
| --- | --- |
| `stored_with_text` | 수집 성공, 텍스트 행 1건 이상 |
| `stored_no_text` | 수집 성공, 텍스트 행 0건 (추출 손실) |
| `failed` | 수집 실패 |

추출 손실은 `bid_attachment_files.error` 문구로 사유를 나눕니다. 미지원 형식,
손상(추출기 예외), 빈 텍스트(예외 없이 결과 0건)이며 나머지는 기타로 묶습니다.
공고 단위로는 텍스트 있는 첨부가 하나도 없는 공고 수를 셉니다.

기간은 `fetched_at` 기준 최근 days 일(현재 시각 포함)이고, 집계는 파일·텍스트를
한 번에 묶는 질의 1회와 누적 실패 1회로 끝냅니다. 스키마는 바꾸지 않습니다.
기간 안 `failed` 는 수집 경로가 실패 행에 남기는 마지막 시도 시각으로 셉니다.
그 시각이 없는 과거 실패 행은 기간에 넣을 수 없으므로 `failed_all_time`(전체
누적)과 `failed_untimed`(시각 없음)로 따로 드러내 손실을 가리지 않습니다.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from src.app.core.timeutil import utcnow
from src.app.models.attachments import (
    ATTACHMENT_STATUS_FAILED,
    ATTACHMENT_STATUS_STORED,
    BidAttachmentFile,
    BidAttachmentText,
)

DEFAULT_DAYS = 7
MAX_DAYS = 90

REASON_UNSUPPORTED_FORMAT = "unsupported_format"
REASON_CORRUPT = "corrupt"
REASON_EMPTY_TEXT = "empty_text"
REASON_OTHER = "other"

REASON_KEYS = (
    REASON_UNSUPPORTED_FORMAT,
    REASON_CORRUPT,
    REASON_EMPTY_TEXT,
    REASON_OTHER,
)

_UNSUPPORTED_PREFIX = "지원하지 않는 형식"
_CORRUPT_PREFIX = "텍스트를 추출하지 못했습니다"


def _loss_reason(error: str | None) -> str:
    """저장 성공·텍스트 0건 파일의 사유를 분류합니다."""
    if not error:
        return REASON_EMPTY_TEXT
    if error.startswith(_UNSUPPORTED_PREFIX):
        return REASON_UNSUPPORTED_FORMAT
    if error.startswith(_CORRUPT_PREFIX):
        return REASON_CORRUPT
    return REASON_OTHER


def _rate(part: int, whole: int) -> float:
    """0 나눗셈 없이 비율을 반올림합니다."""
    if whole <= 0:
        return 0.0
    return round(part / whole, 4)


def collect_attachment_loss(
    session: Session,
    *,
    days: int = DEFAULT_DAYS,
    now: datetime | None = None,
) -> dict[str, Any]:
    """기간 안 첨부의 수집·추출 손실을 집계합니다.

    `days` 는 1 이상 `MAX_DAYS` 이하여야 합니다. 기간 경계는
    `fetched_at >= now - days` 이고 정확히 경계인 파일도 포함합니다.
    기간 안 `failed` 는 마지막 시도 시각이 있는 실패 행만 셉니다. 시각이 없는
    과거 실패 행은 기간에 넣을 수 없어 `failed_all_time`·`failed_untimed` 로
    따로 드러냅니다.
    """
    if days < 1 or days > MAX_DAYS:
        raise ValueError(f"days 는 1 이상 {MAX_DAYS} 이하여야 합니다.")
    until = now or utcnow()
    since = until - timedelta(days=days)

    text_count = func.count(BidAttachmentText.id)
    rows = session.execute(
        select(
            BidAttachmentFile.bid_ntce_no,
            BidAttachmentFile.bid_ntce_ord,
            BidAttachmentFile.status,
            BidAttachmentFile.error,
            text_count.label("text_count"),
        )
        .outerjoin(BidAttachmentText, BidAttachmentText.file_id == BidAttachmentFile.id)
        .where(
            BidAttachmentFile.status.in_((ATTACHMENT_STATUS_STORED, ATTACHMENT_STATUS_FAILED)),
            BidAttachmentFile.fetched_at.is_not(None),
            BidAttachmentFile.fetched_at >= since,
            BidAttachmentFile.fetched_at <= until,
        )
        .group_by(BidAttachmentFile.id)
    ).all()

    stored_with_text = 0
    stored_no_text = 0
    failed = 0
    reasons = dict.fromkeys(REASON_KEYS, 0)
    notices_with_stored: set[tuple[str, str]] = set()
    notices_with_text: set[tuple[str, str]] = set()

    for row in rows:
        notice = (row.bid_ntce_no, row.bid_ntce_ord)
        if row.status == ATTACHMENT_STATUS_FAILED:
            failed += 1
            continue
        notices_with_stored.add(notice)
        if row.text_count:
            stored_with_text += 1
            notices_with_text.add(notice)
        else:
            stored_no_text += 1
            reasons[_loss_reason(row.error)] += 1

    stored = stored_with_text + stored_no_text
    notices_without_text = len(notices_with_stored - notices_with_text)

    failed_all_time, failed_untimed = session.execute(
        select(
            func.count(BidAttachmentFile.id),
            func.sum(case((BidAttachmentFile.fetched_at.is_(None), 1), else_=0)),
        ).where(BidAttachmentFile.status == ATTACHMENT_STATUS_FAILED)
    ).one()

    return {
        "days": days,
        "since": since.isoformat(timespec="seconds"),
        "until": until.isoformat(timespec="seconds"),
        "files": {
            "total": stored + failed,
            "stored": stored,
            "stored_with_text": stored_with_text,
            "stored_no_text": stored_no_text,
            "failed": failed,
            "failed_all_time": int(failed_all_time or 0),
            "failed_untimed": int(failed_untimed or 0),
            "extract_loss_rate": _rate(stored_no_text, stored),
        },
        "stored_no_text_reasons": reasons,
        "notices": {
            "with_stored": len(notices_with_stored),
            "without_text": notices_without_text,
            "without_text_rate": _rate(notices_without_text, len(notices_with_stored)),
        },
    }
