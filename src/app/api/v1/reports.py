"""공고분석 보고서 읽기 API.

| 메서드 | 경로 | 설명 |
| --- | --- | --- |
| GET | `/api/v1/reports/notices/{bid_id}/facts` | 공고 1건의 보고서 데이터 계약 |

인증은 기존 v1 과 같습니다. 미인증 401, 공고 없음 404 입니다.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from src.app.api.v1.accounts import require_current_user
from src.app.core.db import get_db
from src.app.models.accounts import CustomUser
from src.app.services.report.notice_facts import NoticeNotFoundError, build_notice_report_facts

router = APIRouter(prefix="/reports", tags=["Reports"])


@router.get("/notices/{bid_id}/facts", summary="공고분석 보고서 데이터 계약")
def notice_report_facts(
    bid_id: int,
    db: Session = Depends(get_db),
    user: CustomUser = Depends(require_current_user),
) -> dict[str, Any]:
    """공고 1건의 보고서 데이터를 반환합니다. 로그인한 회원만 읽을 수 있습니다."""
    try:
        return build_notice_report_facts(db, bid_id)
    except NoticeNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
