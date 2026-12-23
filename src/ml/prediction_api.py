import logging
import time
from dataclasses import dataclass
from decimal import ROUND_CEILING, Decimal, InvalidOperation
from enum import StrEnum
from typing import Any

from src.ml.floor_excess_model import select_model_for_features

logger = logging.getLogger(__name__)
latency_logger = logging.getLogger("uvicorn.error")

# model_registry.py 에서 로드 시점에 주입받는 런타임 종속성 (순환 import 방지).
# Any 로 선언해야 주입 후 호출이 타입 검사에서 "None not callable" 로 잡히지
# 않습니다. None 은 미주입 상태를 뜻하는 초기값일 뿐입니다.
ModelRegistry: Any = None
_resolve_model_id: Any = None
_preferred_model_for_features: Any = None
_prepare_full_frame: Any = None
_normalize_prediction_rate: Any = None
_prediction_supported: Any = None

# 전용 모델이 없는 분야의 공고에 대해 사용자에게 내보내는 단일 문구입니다.
# 화면, REST API, 챗봇 도구, 자동화 단계가 모두 이 상수를 그대로 씁니다.
UNSUPPORTED_CATEGORY_PREDICTION_MESSAGE = (
    "공사·외자 등 전용 모델이 없는 분야는 검증된 예측 모델이 없어 투찰가 추천을 제공하지 않습니다."
)


class UnsupportedPredictionCategoryError(ValueError):
    """전용 예측 모델이 없는 분야라 투찰가 추천을 낼 수 없을 때 발생합니다.

    ValueError 하위이므로 기존 호출부의 오류 처리 계약을 깨지 않습니다.
    호출부는 이 예외를 잡아 안내 문구만 사용자에게 전달해야 합니다.
    """


class PriceDecisionMethod(StrEnum):
    MULTI = "복수예가"
    SINGLE = "단일예가"
    NON_PREARNG = "비예가"
    MISSING = "Missing"
    UNKNOWN = "Unknown"


def classify_price_decision_method(raw_data: dict) -> PriceDecisionMethod:
    """raw_data.prearngPrceDcsnMthdNm 기반으로 예가 유형을 분류한다.

    세 경로(API, 챗봇 도구, 기본 모델 선택)가 동일한 판정을 사용하도록
    이 함수 한 곳에서 판정한다.

    Args:
        raw_data: 공고 raw_data JSON 딕셔너리 또는 특징 딕셔너리.
            ``prearngPrceDcsnMthdNm`` 또는 ``prearng_mthd`` 키를 읽는다.

    Returns:
        PriceDecisionMethod

    판정 근거:
        - ``"복수예가"`` 가 포함되면 복수예가
        - ``"단일예가"`` 가 포함되면 단일예가
        - 명시적 비예가 (``"없음"``, ``"비예가"``) -> 비예가
        - 키 부재 또는 빈 문자열 -> Missing
        - 그 외 인식 불가 값 -> Unknown (로그에 원값 기록)

    제도적 근거:
        비예가 공고는 예정가격을 작성하지 않는 제도이므로 낙찰률(= 낙찰금액 /
        예정가격)의 분모가 존재하지 않는다. 따라서 낙찰률 기반 투찰가 산출이
        제도적으로 불가하다.
        원인 규명: docs/design/servc_nonprearng_population_cause_20260812.md
    """
    # raw_data JSON 키와 학습 프레임 키를 모두 지원한다.
    value = raw_data.get("prearngPrceDcsnMthdNm")
    if value is None:
        value = raw_data.get("prearng_mthd")

    if value is None:
        return PriceDecisionMethod.MISSING

    if not isinstance(value, str):
        try:
            value = str(value)
        except Exception:
            logger.warning("prearngPrceDcsnMthdNm 파싱 실패: type=%s", type(value).__name__)
            return PriceDecisionMethod.UNKNOWN

    normalized = value.strip()

    if not normalized:
        return PriceDecisionMethod.MISSING
    if normalized == "없음" or "비예가" in normalized:
        return PriceDecisionMethod.NON_PREARNG
    if "복수예가" in normalized:
        return PriceDecisionMethod.MULTI
    if "단일예가" in normalized:
        return PriceDecisionMethod.SINGLE

    # 인식 불가 값: 임의로 차단하지 않되 Unknown 으로 안전하게 분류한다.
    logger.warning("prearngPrceDcsnMthdNm 인식 불가 값 -> Unknown 으로 분류")
    return PriceDecisionMethod.UNKNOWN


@dataclass(frozen=True)
class PredictionOutcome:
    """점 추정과 그 값을 실제로 낸 모델을 함께 담습니다.

    후보 순회는 요청 모델이 실패해도 다른 모델로 답을 냅니다. 값만 돌려주면
    호출부는 어느 모델이 답했는지 알 수 없어 모델명, 예측 구간, 로그가 전부
    답하지 않은 모델을 가리키게 됩니다. 그 은폐를 막는 것이 이 타입입니다.
    """

    predicted_rate: float
    requested_model: str
    actual_model: str
    fallback_used: bool
    fallback_reason: str | None = None


LOWEST_BID_FLOOR_METHOD_CODES = frozenset({"낙030001", "낙030022", "낙030029"})


@dataclass(frozen=True)
class LowestBidFloorApplication:
    """낙찰하한율 하한 규칙 적용 결과. 원래 모델 계산값은 따로 보존합니다."""

    floor_applied: bool
    floor_rate: float | None
    prediction_rate: float
    optimal_price: int
    rate_low: float | None
    rate_high: float | None
    price_low: int | None
    price_high: int | None
    notice: str | None
    raw_prediction_rate: float
    raw_optimal_price: int
    interval_notice: str | None = None
    price_raised: bool = False


def _floor_decimal(value: Any) -> Decimal | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    try:
        parsed = Decimal(text)
    except (InvalidOperation, TypeError, ValueError):
        return None
    return parsed if parsed.is_finite() else None


def _floor_rate_text(value: Decimal) -> str:
    text = format(value.normalize(), "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text


def lowest_bid_floor_price(reference_amount: Any, floor_rate: Decimal) -> int:
    """낙찰하한율 금액을 원 단위 올림으로 계산합니다."""
    amount = _floor_decimal(reference_amount) or Decimal("0")
    return int((amount * floor_rate / Decimal("100")).to_integral_value(rounding=ROUND_CEILING))


def _price_matches_reference_rate(
    reference_amount: Decimal, rate_percent: Decimal, price: int
) -> bool:
    """금액이 기준금액 x 낙찰률(퍼센트) 비율로 계산된 값인지 판정합니다.

    낙찰률이 소수 넷째 자리로 반올림돼 원래 비율과 최대 0.00005%p 차이가 날 수
    있고 원 단위 버림으로 1원까지 적어질 수 있어 그만큼만 허용합니다.
    """
    if price < 0:
        return False
    expected = reference_amount * rate_percent / Decimal("100")
    tolerance = reference_amount * Decimal("0.00005") / Decimal("100") + Decimal("2")
    return abs(Decimal(price) - expected) <= tolerance


def apply_lowest_bid_floor(
    *,
    method_code: str | None,
    lwlt_rate: Any,
    reference_amount: Any,
    predicted_rate_percent: float,
    optimal_price: int,
    rate_low: float | None = None,
    rate_high: float | None = None,
    price_low: int | None = None,
    price_high: int | None = None,
) -> LowestBidFloorApplication:
    """적격심사·제한적최저가·소액수의견적 예측에 낙찰하한율 하한을 적용합니다.

    API·화면·보고서·챗봇이 각자 계산하지 않도록 하한 규칙은 이 함수 하나만 씁니다.
    """
    raw_rate = float(predicted_rate_percent)
    raw_price = int(optimal_price)
    code = str(method_code or "").strip()
    floor = _floor_decimal(lwlt_rate)
    if code not in LOWEST_BID_FLOOR_METHOD_CODES or floor is None or floor <= Decimal("0"):
        return LowestBidFloorApplication(
            floor_applied=False,
            floor_rate=None,
            prediction_rate=raw_rate,
            optimal_price=raw_price,
            rate_low=rate_low,
            rate_high=rate_high,
            price_low=price_low,
            price_high=price_high,
            notice=None,
            raw_prediction_rate=raw_rate,
            raw_optimal_price=raw_price,
        )

    floor_float = float(floor)
    floor_price = lowest_bid_floor_price(reference_amount, floor)
    reference = _floor_decimal(reference_amount)
    raw_rate_decimal = _floor_decimal(raw_rate) or Decimal("0")
    point_below = raw_rate_decimal < floor
    new_rate = floor_float if point_below else raw_rate
    new_price = floor_price if point_below else raw_price
    amount_below = False
    if (
        not point_below
        and reference is not None
        and reference > Decimal("0")
        and raw_price < floor_price
        and _price_matches_reference_rate(reference, raw_rate_decimal, raw_price)
    ):
        amount_below = True
        new_price = floor_price

    interval_changed = False
    if rate_low is not None and (_floor_decimal(rate_low) or Decimal("0")) < floor:
        rate_low = floor_float
        interval_changed = True
    if rate_high is not None and (_floor_decimal(rate_high) or Decimal("0")) < floor:
        rate_high = floor_float
        interval_changed = True
    if price_low is not None and price_low < floor_price:
        price_low = floor_price
        interval_changed = True
    if price_high is not None and price_high < floor_price:
        price_high = floor_price
        interval_changed = True

    floor_text = _floor_rate_text(floor)
    raw_text = _floor_rate_text(_floor_decimal(raw_rate) or Decimal("0"))
    caveat = (
        "낙찰하한율은 예정가격 기준이므로 실제 하한 금액은 예정가격이 정해진 뒤 확정되며, "
        "낙찰이나 유효 투찰을 보장하지 않습니다."
    )
    # 예측 비율이 그대로이고 원 단위 올림으로 1원 안팎만 달라진 경우는
    # 금액을 올렸다고 강조하지 않습니다.
    rounding_only_raise = amount_below and not point_below and (floor_price - raw_price) <= 1
    price_raised = point_below or (amount_below and not rounding_only_raise)
    if point_below:
        notice: str | None = (
            f"모델 계산값 {raw_text}%({raw_price:,}원)가 공고 낙찰하한율 {floor_text}%보다 낮아 "
            f"하한율을 예측값으로 사용했습니다. {caveat}"
        )
    elif amount_below and not rounding_only_raise:
        notice = (
            f"모델 계산 금액 {raw_price:,}원이 공고 낙찰하한율 {floor_text}% 기준 금액 "
            f"{floor_price:,}원보다 낮아 하한금액으로 올렸습니다. {caveat}"
        )
    else:
        notice = None

    interval_notice = (
        f"모델 예측 범위의 아래쪽을 공고 낙찰하한율 {floor_text}%에 맞췄습니다."
        if interval_changed
        else None
    )
    floor_applied = point_below or amount_below or interval_changed
    return LowestBidFloorApplication(
        floor_applied=floor_applied,
        floor_rate=floor_float if floor_applied else None,
        prediction_rate=new_rate,
        optimal_price=new_price,
        rate_low=rate_low,
        rate_high=rate_high,
        price_low=price_low,
        price_high=price_high,
        notice=notice,
        raw_prediction_rate=raw_rate,
        raw_optimal_price=raw_price,
        interval_notice=interval_notice,
        price_raised=price_raised,
    )


def predict_interval(model_id, features_dict):
    """예측 구간 (하단%, 상단%, 명목 피복률) 을 돌려줍니다. 없으면 None 입니다.

    점 추정과 달리 구간은 선택 기능입니다. 구 모델은 분위 아티팩트가 없어
    None 이 나오며, 호출부는 그 경우 구간 없이 응답해야 합니다.
    """
    wrapper = ModelRegistry.get_model(_resolve_model_id(model_id))
    if wrapper is None or not hasattr(wrapper, "predict_interval"):
        return None
    try:
        bounds = wrapper.predict_interval(_prepare_full_frame(features_dict))
    except Exception as exc:
        logger.warning("구간 산출 실패 (%s): %s", model_id, exc)
        return None
    # 구간은 부가 정보입니다. 형태가 어긋나면 점 추정까지 막지 않고 조용히 뺍니다.
    if not isinstance(bounds, (tuple, list)) or len(bounds) != 2:
        return None
    try:
        low, high = (_normalize_prediction_rate(value) * 100 for value in bounds)
        coverage = (wrapper.metadata.get("interval") or {}).get("target_coverage")
    except (TypeError, ValueError) as exc:
        logger.warning("구간 값이 비정상입니다 (%s): %s", model_id, exc)
        return None
    return low, high, float(coverage) if coverage is not None else None


def _require_supported_category(features_dict) -> None:
    """features 의 분야에 전용 예측 모델이 있는지 검사합니다.

    전용 모델이 없는 분야(공사·외자 등)는 요청 모델과 무관하게 후보 순회와
    특징 계산 전에 끊습니다. 그래야 어떤 호출부도 예측 낙찰률이나 추천 금액을
    사용자에게 내보낼 수 없습니다.
    """
    category = features_dict.get("category") if isinstance(features_dict, dict) else None
    if not _prediction_supported(category):
        raise UnsupportedPredictionCategoryError(UNSUPPORTED_CATEGORY_PREDICTION_MESSAGE)


def predict_optimal_price_with_provenance(
    model_id, features_dict, full_map=None
) -> PredictionOutcome:
    """점 추정과 실제 사용 모델을 함께 돌려줍니다.

    응답의 모델명과 예측 구간은 반드시 `actual_model` 을 기준으로 계산해야
    합니다. 요청 모델을 그대로 쓰면 점 추정과 구간이 서로 다른 모델에서 나옵니다.

    full_map 은 호출부가 이미 구축한 전체 특징 맵입니다. 넘기면 후보 순회
    전체가 같은 맵을 재사용해 요청당 구축 횟수가 1회로 줄어듭니다.
    """
    _require_supported_category(features_dict)
    requested_id = _resolve_model_id(model_id or _preferred_model_for_features(features_dict))
    preferred_id = _preferred_model_for_features(features_dict)
    requested_id = select_model_for_features(requested_id, preferred_id, features_dict)
    candidate_ids = []
    # v25 는 원시 출력이 낙찰률 비율이 아니라 대체 후보로 쓰면 틀린 값이 나갑니다.
    for candidate in (requested_id, preferred_id, "v13_hybrid"):
        if candidate not in candidate_ids:
            candidate_ids.append(candidate)

    last_error = None
    failures: list[str] = []
    for candidate_id in candidate_ids:
        wrapper = ModelRegistry.get_model(candidate_id)
        if not wrapper:
            failures.append(f"{candidate_id}: 미등록")
            continue

        try:
            call_start = time.perf_counter()
            call_cpu_start = time.thread_time()
            custom_df = wrapper.run_preprocess(features_dict)
            df = (
                custom_df
                if custom_df is not None
                else _prepare_full_frame(features_dict, full_map=full_map)
            )
            raw_prediction = wrapper.predict(df)
            call_wall_ms = (time.perf_counter() - call_start) * 1000.0
            call_cpu_ms = (time.thread_time() - call_cpu_start) * 1000.0
            latency_logger.info(
                "model_call=model_id=%s, status=success, wall_ms=%.2f, thread_cpu_ms=%.2f",
                candidate_id,
                call_wall_ms,
                call_cpu_ms,
            )
            predicted_rate = float(_normalize_prediction_rate(raw_prediction))
        except Exception as exc:
            call_wall_ms = (time.perf_counter() - call_start) * 1000.0
            call_cpu_ms = (time.thread_time() - call_cpu_start) * 1000.0
            latency_logger.info(
                "model_call=model_id=%s, status=error, wall_ms=%.2f, thread_cpu_ms=%.2f, error_type=%s",
                candidate_id,
                call_wall_ms,
                call_cpu_ms,
                type(exc).__name__,
            )
            last_error = exc
            failures.append(f"{candidate_id}: {type(exc).__name__}: {exc}")
            logger.warning("모델 '%s' 추론 실패: %s", candidate_id, exc)
            continue

        fallback_used = candidate_id != requested_id
        fallback_reason = "; ".join(failures) if fallback_used else None
        if fallback_used:
            logger.warning(
                "요청 모델 '%s' 대신 '%s' 로 예측했습니다. 사유: %s",
                requested_id,
                candidate_id,
                fallback_reason,
            )
        return PredictionOutcome(
            predicted_rate=predicted_rate,
            requested_model=requested_id,
            actual_model=candidate_id,
            fallback_used=fallback_used,
            fallback_reason=fallback_reason,
        )

    if last_error:
        raise last_error
    raise ValueError(f"모델 '{requested_id}'을 찾을 수 없습니다. (후보: {'; '.join(failures)})")


def predict_optimal_price(model_id, features_dict, full_map=None):
    """점 추정만 돌려주는 기존 계약입니다.

    출처가 필요한 호출부는 `predict_optimal_price_with_provenance` 를 쓰십시오.
    이 얇은 래퍼를 남기는 이유는 float 를 그대로 pandas 프레임이나 문자열
    포매팅에 넣는 호출부가 여럿 있어, 반환형을 바꾸면 그쪽 동작이 조용히
    달라질 수 있기 때문입니다. full_map 은 provenance 로 그대로 전달됩니다.
    """
    return predict_optimal_price_with_provenance(
        model_id, features_dict, full_map=full_map
    ).predicted_rate


def predict_optimal_price_batch(model_id, features_dicts, full_maps=None):
    """동일한 Joblib 모델에 대한 요청 묶음을 한 번에 추론합니다.

    이 함수는 predictor 의 짧은 마이크로배치 전용입니다. 모델 호출이
    배치를 지원하지 않거나 요청 모델이 서로 다르면 호출부가 기존 단건
    provenance 경로로 되돌아가므로 fallback 의미와 응답 계약을 바꾸지 않습니다.
    """
    if not features_dicts:
        return []
    for item in features_dicts:
        _require_supported_category(item)
    requested_ids = [
        _resolve_model_id(model_id or _preferred_model_for_features(item))
        for item in features_dicts
    ]
    preferred_ids = [_preferred_model_for_features(item) for item in features_dicts]
    if len(set(preferred_ids)) != 1:
        raise ValueError("배치 요청의 기본 모델이 서로 다릅니다.")
    requested_ids = [
        select_model_for_features(
            _resolve_model_id(model_id or _preferred_model_for_features(item)),
            preferred_id,
            item,
        )
        for item, preferred_id in zip(features_dicts, preferred_ids, strict=True)
    ]
    if len(set(requested_ids)) != 1:
        raise ValueError("배치 요청의 모델 식별자가 서로 다릅니다.")
    requested_id = requested_ids[0]
    wrapper = ModelRegistry.get_model(requested_id)
    if wrapper is None or not hasattr(wrapper, "predict_batch"):
        raise ValueError(f"모델 '{requested_id}'이 배치 추론을 지원하지 않습니다.")
    maps = full_maps or [None] * len(features_dicts)
    frames = [
        _prepare_full_frame(features, full_map=full_map)
        for features, full_map in zip(features_dicts, maps, strict=True)
    ]
    call_start = time.perf_counter()
    call_cpu_start = time.thread_time()
    raw_predictions = wrapper.predict_batch(frames)
    latency_logger.info(
        "model_call=model_id=%s, status=success, batch_size=%d, wall_ms=%.2f, thread_cpu_ms=%.2f",
        requested_id,
        len(frames),
        (time.perf_counter() - call_start) * 1000.0,
        (time.thread_time() - call_cpu_start) * 1000.0,
    )
    return [
        PredictionOutcome(
            predicted_rate=float(_normalize_prediction_rate(raw_prediction)),
            requested_model=requested_id,
            actual_model=requested_id,
            fallback_used=False,
            fallback_reason=None,
        )
        for raw_prediction in raw_predictions
    ]
