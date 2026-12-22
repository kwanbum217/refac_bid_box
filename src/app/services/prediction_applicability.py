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
from decimal import Decimal, InvalidOperation
from typing import Any

from src.app.models.method_reclass import VERDICT_QUALIFICATION
from src.app.services.evaluation_rules import METHOD_FAMILY_BY_CODE, resolve_method_name
from src.ml.prediction_api import LOWEST_BID_FLOOR_METHOD_CODES

SPCC_METHOD_CODE = "낙030002"
SPCC_METHOD_FAMILY = METHOD_FAMILY_BY_CODE[SPCC_METHOD_CODE]
SPCC_REASON = "낙찰하한율 없이 제안서 통과 업체 중 예정가격 이하 최저가 낙찰"
PREDICTION_NOT_APPLICABLE_CODE = "PREDICTION_NOT_APPLICABLE"
NEGOTIATION_METHOD_CODE = "낙030005"
NEGOTIATION_METHOD_FAMILY = METHOD_FAMILY_BY_CODE[NEGOTIATION_METHOD_CODE]
RESTRICTED_LOWEST_METHOD_CODE = "낙030022"
RESTRICTED_LOWEST_PREDICTION_BADGE = "제한적최저가 AI 예측"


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


def resolve_prediction_reference_amount(bid: Any) -> int | None:
    """예측·적격심사 추천 금액이 예정가격 기준액으로 쓰는 금액을 돌려줍니다.

    기준 금액 결정(공개 기초금액 -> 예산금액 -> 추정가격)을 캐시한 공고 객체의
    `prediction_reference_amount` 를 단일 진입점으로 읽습니다.
    """
    value = getattr(bid, "prediction_reference_amount", None)
    return int(value) if value is not None else None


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


@dataclass(frozen=True)
class NegotiationPricePrediction:
    """협상에의한계약(낙030005) 공고 가격평가 배점의 AI 예측 안내 값."""

    method_code: str
    method_family: str
    tech_eval_rate: Decimal | None
    price_eval_rate: Decimal
    message: str

    @property
    def tech_eval_rate_text(self) -> str | None:
        return _format_rate_text(self.tech_eval_rate) if self.tech_eval_rate is not None else None

    @property
    def price_eval_rate_text(self) -> str:
        return _format_rate_text(self.price_eval_rate)

    def as_detail(self) -> dict[str, Any]:
        return {
            "method_code": self.method_code,
            "method_family": self.method_family,
            "tech_eval_rate": (
                float(self.tech_eval_rate) if self.tech_eval_rate is not None else None
            ),
            "price_eval_rate": float(self.price_eval_rate),
            "message": self.message,
        }


def _parse_eval_rate(raw_data: Mapping[str, Any], *keys: str) -> Decimal | None:
    for key in keys:
        value = raw_data.get(key)
        if value is None:
            continue
        text = str(value).strip()
        if not text:
            continue
        try:
            parsed = Decimal(text)
        except (InvalidOperation, TypeError, ValueError):
            return None
        if not parsed.is_finite():
            return None
        return parsed
    return None


def _format_rate_text(value: Decimal) -> str:
    return format(value.normalize(), "f")


def _negotiation_price_message(price_eval_rate: Decimal) -> str:
    price_text = _format_rate_text(price_eval_rate)
    return (
        f"가격평가 {price_text}점에 대한 AI 예측입니다. "
        "낙찰자는 제안서 점수를 합산해 정하므로 예측가가 낙찰을 뜻하지 않습니다."
    )


def _method_code(raw_data: Mapping[str, Any] | None) -> str | None:
    if not isinstance(raw_data, Mapping):
        return None
    method_code = str(
        raw_data.get("sucsfbidMthdCd") or raw_data.get("sucsfbid_mthd_cd") or ""
    ).strip()
    return method_code or None


def lowest_bid_floor_terms(
    raw_data: Mapping[str, Any] | None,
) -> tuple[str | None, float | None]:
    """하한 규칙 입력인 낙찰방법 코드와 공고 낙찰하한율(%)을 꺼냅니다.

    세 낙찰방법 코드가 아니거나 낙찰하한율이 없거나 0 이하이면 하한율을 None 으로
    돌려주어 적용 대상에서 빠지게 합니다.
    """
    method_code = _method_code(raw_data)
    if method_code not in LOWEST_BID_FLOOR_METHOD_CODES or not isinstance(raw_data, Mapping):
        return method_code, None
    rate = _parse_eval_rate(raw_data, "sucsfbidLwltRate", "sucsfbid_lwlt_rate")
    if rate is None or rate <= Decimal("0"):
        return method_code, None
    return method_code, float(rate)


def restricted_lowest_price_prediction_badge(
    raw_data: Mapping[str, Any] | None,
    *,
    method_reclass: str | None = None,
) -> str | None:
    """낙찰방법 코드 낙030022 이고 공고에 낙찰하한율이 있으면 목록 표기 문구를 돌려줍니다.

    첨부 원문 재분류로 적격심사(qualification) 판정된 공고와 낙030002 는 표기하지 않습니다.
    """
    if method_reclass == VERDICT_QUALIFICATION:
        return None
    if _method_code(raw_data) != RESTRICTED_LOWEST_METHOD_CODE:
        return None
    lwlt_rate = (
        _parse_eval_rate(
            raw_data,
            "sucsfbidLwltRate",
            "sucsfbid_lwlt_rate",
        )
        if isinstance(raw_data, Mapping)
        else None
    )
    if lwlt_rate is None or lwlt_rate <= 0:
        return None
    return RESTRICTED_LOWEST_PREDICTION_BADGE


def negotiation_price_prediction_excluded(
    raw_data: Mapping[str, Any] | None,
    *,
    method_reclass: str | None = None,
) -> bool:
    """협상에의한계약 공고에 가격평가 배점이 없어 예측가 자체를 붙이지 않을지 판정합니다."""
    if method_reclass == VERDICT_QUALIFICATION:
        return False
    if _method_code(raw_data) != NEGOTIATION_METHOD_CODE:
        return False
    return negotiation_price_prediction(raw_data, method_reclass=method_reclass) is None


def negotiation_price_prediction(
    raw_data: Mapping[str, Any] | None,
    *,
    method_reclass: str | None = None,
) -> NegotiationPricePrediction | None:
    """협상에의한계약(낙030005) 공고에서 가격평가 배점이 있으면 예측 안내 값을 돌려줍니다.

    판정은 낙찰방법 코드와 공고 raw_data 의 평가비율 값으로만 합니다. 공고명이나
    낙찰방법명 부분 문자열은 쓰지 않습니다. 입찰가격 평가비율(bidPrceEvlRt)이 없거나
    0 이하이면 None 입니다. 첨부 원문 재분류로 적격심사(qualification) 판정된 공고는
    기존 동작을 유지하도록 제외합니다.
    """
    if method_reclass == VERDICT_QUALIFICATION:
        return None
    if not isinstance(raw_data, Mapping):
        return None

    method_code = _method_code(raw_data)
    if method_code != NEGOTIATION_METHOD_CODE:
        return None

    price_eval_rate = _parse_eval_rate(raw_data, "bidPrceEvlRt", "bid_prce_evl_rt")
    if price_eval_rate is None or price_eval_rate <= 0:
        return None
    tech_eval_rate = _parse_eval_rate(raw_data, "techAbltEvlRt", "tech_ablt_evl_rt")
    return NegotiationPricePrediction(
        method_code=NEGOTIATION_METHOD_CODE,
        method_family=NEGOTIATION_METHOD_FAMILY,
        tech_eval_rate=tech_eval_rate,
        price_eval_rate=price_eval_rate,
        message=_negotiation_price_message(price_eval_rate),
    )
