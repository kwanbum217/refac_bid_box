"""AI 입찰 코파일럿 1단계 v1 API.

설계 정본: `docs/design/ai_bid_copilot_stages_design_20261130.md` 5.8.

| 메서드 | 경로 | 설명 |
| --- | --- | --- |
| GET | `/api/v1/copilot/notices/{bid_ntce_no}/summary?ord=` | 3줄 요약 + 칩 |
| GET | `/api/v1/copilot/notices/{bid_ntce_no}/cards?ord=` | 01·02·03 카드 |
| POST | `/api/v1/copilot/chips` | 목록 칩 일괄(최대 50건) |

인증은 기존 v1 과 같습니다. 미인증 401, 공고 없음 404, 50건 초과 422 입니다.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from src.app.api.v1.accounts import require_current_user
from src.app.core.db import get_db
from src.app.models.accounts import CustomUser
from src.app.services.copilot.cards import load_cards
from src.app.services.copilot.qualification import MAX_BULK_NOTICES, SEOUL_TZ
from src.app.services.copilot.summary import (
    load_notice_facts,
    normalize_notice_keys,
    notice_chip_entry,
    notice_summary,
)

router = APIRouter(prefix="/copilot", tags=["Copilot"])

NOTICE_NOT_FOUND = "공고를 찾을 수 없습니다."


class ChipNoticeRef(BaseModel):
    """목록 칩 요청의 공고 한 건."""

    no: str = Field(min_length=1, max_length=50)
    ord: str = Field(default="000", max_length=10)


class ChipsRequest(BaseModel):
    """목록 칩 일괄 요청. 5.8 의 최대 50건을 넘으면 422 입니다."""

    notices: list[ChipNoticeRef] = Field(min_length=1, max_length=MAX_BULK_NOTICES)


@router.get("/notices/{bid_ntce_no}/summary")
def notice_summary_endpoint(
    bid_ntce_no: str,
    ord: str = Query(default="000", max_length=10),
    db: Session = Depends(get_db),
    user: CustomUser = Depends(require_current_user),
) -> dict[str, Any]:
    key = normalize_notice_keys([(bid_ntce_no, ord)])[0]
    facts = load_notice_facts(db, [key], user_id=user.id, now=datetime.now(SEOUL_TZ)).get(key)
    if facts is None:
        raise HTTPException(status_code=404, detail=NOTICE_NOT_FOUND)
    return notice_summary(facts)


@router.get("/notices/{bid_ntce_no}/cards")
def notice_cards_endpoint(
    bid_ntce_no: str,
    ord: str = Query(default="000", max_length=10),
    db: Session = Depends(get_db),
    user: CustomUser = Depends(require_current_user),
) -> dict[str, Any]:
    payload = load_cards(db, bid_ntce_no, ord, user_id=user.id, now=datetime.now(SEOUL_TZ))
    if payload is None:
        raise HTTPException(status_code=404, detail=NOTICE_NOT_FOUND)
    return payload


@router.post("/chips")
def notice_chips_endpoint(
    payload: ChipsRequest,
    db: Session = Depends(get_db),
    user: CustomUser = Depends(require_current_user),
) -> dict[str, Any]:
    requested = normalize_notice_keys([(item.no, item.ord) for item in payload.notices])
    facts_map = load_notice_facts(db, requested, user_id=user.id, now=datetime.now(SEOUL_TZ))
    entries: list[dict[str, Any]] = []
    for key in requested:
        facts = facts_map.get(key)
        if facts is None:
            entries.append(
                {
                    "bid_ntce_no": key[0],
                    "bid_ntce_ord": key[1],
                    "found": False,
                    "chips": [],
                }
            )
            continue
        entries.append(notice_chip_entry(facts))
    return {"notices": entries, "tier": "free"}
