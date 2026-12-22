"""
src/app/services/prediction_applicability.py

AI 예측가를 산출하지 않는 낙찰방법 판정 단일 기준.

규격가격동시입찰(낙030002)은 낙찰하한율 없이 제안서 통과 업체 중 예정가격 이하
최저가 낙찰이므로 낙찰률 기반 예측가를 산출하지 않습니다. 예측 API·추천 API·
챗봇 예측 도구는 모두 이 모듈의 판정 함수 하나를 따릅니다.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from src.app.models.method_reclass import VERDICT_QUALIFICATION
from src.app.services.evaluation_rules import METHOD_FAMILY_BY_CODE, resolve_method_name

SPCC_METHOD_CODE = "낙030002"
SPCC_METHOD_FAMILY = METHOD_FAMILY_BY_CODE[SPCC_METHOD_CODE]
SPCC_REASON = "낙찰하한율 없이 제안서 통과 업체 중 예정가격 이하 최저가 낙찰"
PREDICTION_NOT_APPLICABLE_CODE = "PREDICTION_NOT_APPLICABLE"


@dataclass(frozen=True)
class PredictionNotApplicable:
    """예측가를 산출하지 않는 낙찰방법 안내 값."""

    method_family: str
    message: str
    code: str = PREDICTION_NOT_APPLICABLE_CODE

    def as_detail(self) -> dict[str, str]:
        return {
            "code": self.code,
            "method_family": self.method_family,
            "message": self.message,
        }


def prediction_not_applicable(
    raw_data: Mapping[str, Any] | None,
    *,
    method_reclass: str | None = None,
) -> PredictionNotApplicable | None:
    """규격가격동시입찰 공고면 예측 불가 안내를, 아니면 None 을 돌려줍니다.

    낙찰방법 코드가 낙030002 이거나 정규화한 방법명 계열이 규격가격동시입찰일 때만
    참입니다. 첨부 원문 재분류로 적격심사(qualification) 판정된 공고는 기존 동작을
    유지하도록 제외합니다.
    """
    if method_reclass == VERDICT_QUALIFICATION:
        return None
    if not isinstance(raw_data, Mapping):
        return None

    method_code = str(
        raw_data.get("sucsfbidMthdCd") or raw_data.get("sucsfbid_mthd_cd") or ""
    ).strip()
    method_name_raw = raw_data.get("sucsfbidMthdNm") or raw_data.get("sucsfbid_mthd_nm")
    method_name, _, _ = resolve_method_name(
        method_name_raw if isinstance(method_name_raw, str) else None,
        method_code or None,
    )
    method_family = str(method_name or "").split("-", 1)[0].strip()
    if method_code == SPCC_METHOD_CODE or method_family == SPCC_METHOD_FAMILY:
        return PredictionNotApplicable(
            method_family=SPCC_METHOD_FAMILY,
            message=SPCC_REASON,
        )
    return None
