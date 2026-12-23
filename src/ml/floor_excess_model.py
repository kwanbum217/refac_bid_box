"""4개 업종·낙찰하한율 보유 용역 공고의 하한율 초과분 모델 지원.

근거 실험: docs/analysis/servc_positive_excess_20261223.md 의 (사) 전체.
타깃은 log(max(낙찰률 - 하한율, 0.001)), 점 예측은 하한율 + exp(출력)이다.
사후 max, clip, 하한율 대체를 쓰지 않는다.
"""

from __future__ import annotations

import contextvars
import math
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from typing import Any

import numpy as np

from src.ml import model_wrappers as _wrappers
from src.ml.conformal import (
    FLOOR_EXCESS_INTERVAL_METHOD,
    floor_excess_interval_delta,
    restore_floor_excess_interval,
)
from src.ml.model_wrappers import JoblibModelWrapper

CORE4_FLOOR_MODEL_ID = "servc_core4_floor_v1"
CORE4_FLOOR_MODEL_TYPE = "floor_excess_joblib"
CORE4_FLOOR_TARGET_TRANSFORM = "floor_excess_log"
CORE4_FLOOR_APPLICABLE_KEY = "_servc_core4_floor_applicable"
CORE4_FLOOR_FEATURE = "lwlt_rate"
CORE4_FLOOR_MIN_EXCESS = 0.001
CORE4_FLOOR_INTERVAL_METHOD = FLOOR_EXCESS_INTERVAL_METHOD

_CORE4_FLOOR_SELECTION_SUPPRESSED: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "core4_floor_selection_suppressed", default=False
)


@contextmanager
def suppress_core4_floor_selection() -> Iterator[None]:
    """기존 모델을 직접 지정해 평가하는 동안만 기본 모델 치환을 끕니다."""
    token = _CORE4_FLOOR_SELECTION_SUPPRESSED.set(True)
    try:
        yield
    finally:
        _CORE4_FLOOR_SELECTION_SUPPRESSED.reset(token)


def visible_registry_models(items):
    """스위치가 꺼져 있으면 사용자 모델 목록에서 코어4 하한율 모델을 숨깁니다."""
    from src.app.core import config

    if config.ML_CORE4_FLOOR_MODEL_ENABLED:
        return list(items)
    return [item for item in items if item[0] != CORE4_FLOOR_MODEL_ID]


def core4_industry_codes() -> tuple[str, ...]:
    """BID_INDUSTRY_GROUPS 의 4개 업종 면허 코드를 펼칩니다."""
    from src.app.services.bid_queries import BID_INDUSTRY_GROUPS

    codes: list[str] = []
    for _key, _label, group_codes in BID_INDUSTRY_GROUPS:
        codes.extend(group_codes)
    return tuple(codes)


def bid_matches_core4_industry(
    db: Any,
    bid_ntce_no: str | None,
    bid_ntce_ord: str | None,
) -> bool:
    """공고의 면허 제한이 4개 업종 중 하나에 해당하는지 license_match_clause 로 봅니다."""
    if db is None or not bid_ntce_no:
        return False
    from sqlalchemy import literal, select

    from src.app.services.bid_queries import license_match_clause

    clause = license_match_clause(
        core4_industry_codes(),
        bid_ntce_no_column=literal(str(bid_ntce_no)),
        bid_ntce_ord_column=literal(str(bid_ntce_ord or "000")),
    )
    return db.execute(select(literal(1)).where(clause)).first() is not None


def core4_floor_applicable(
    *,
    category: Any,
    raw_data: Mapping[str, Any] | None,
    db: Any,
    bid_ntce_no: str | None,
    bid_ntce_ord: str | None,
) -> bool:
    """4개 업종·하한율 보유·대상 낙찰방법 공고인지 판정합니다."""
    if str(category or "").strip() != "Servc":
        return False
    from src.app.services.prediction_applicability import lowest_bid_floor_terms

    _method_code, floor_rate = lowest_bid_floor_terms(dict(raw_data or {}))
    if floor_rate is None or floor_rate <= 0:
        return False
    return bid_matches_core4_industry(db, bid_ntce_no, bid_ntce_ord)


def is_floor_excess_applicable_features(features_dict: Mapping[str, Any] | None) -> bool:
    return bool(features_dict and features_dict.get(CORE4_FLOOR_APPLICABLE_KEY))


def resolve_model_for_features(
    requested_model_id: str,
    default_model_id: str,
    features_dict: Mapping[str, Any] | None,
    *,
    enabled: bool,
) -> str:
    """대상 공고의 기본 모델 요청만 새 모델로 바꿉니다.

    사용자가 기본값이 아닌 다른 모델을 직접 고른 요청은 바꾸지 않습니다.
    플래그가 꺼져 있으면 아무것도 하지 않습니다.
    """
    if not enabled:
        return requested_model_id
    if requested_model_id != default_model_id:
        return requested_model_id
    if not is_floor_excess_applicable_features(features_dict):
        return requested_model_id
    return CORE4_FLOOR_MODEL_ID


def select_model_for_features(
    requested_model_id: str,
    default_model_id: str,
    features_dict: Mapping[str, Any] | None,
) -> str:
    """플래그를 읽어 대상 공고의 기본 모델 요청만 새 모델로 바꿉니다."""
    if _CORE4_FLOOR_SELECTION_SUPPRESSED.get():
        return requested_model_id
    from src.app.core import config

    return resolve_model_for_features(
        requested_model_id,
        default_model_id,
        features_dict,
        enabled=bool(config.ML_CORE4_FLOOR_MODEL_ENABLED),
    )


def floor_rate_from_features(features: Mapping[str, Any] | None) -> float:
    """서빙 특징에서 낙찰하한율(%)을 꺼냅니다. 없으면 예측하지 않고 실패합니다."""
    if not features:
        raise ValueError("하한율 특징이 없어 하한율 초과분 모델을 실행할 수 없습니다.")
    if features.get("lwlt_rate_missing"):
        raise ValueError("하한율이 없는 공고라 하한율 초과분 모델을 실행할 수 없습니다.")
    raw = features.get(CORE4_FLOOR_FEATURE)
    if raw is None:
        raise ValueError("하한율 특징(lwlt_rate)이 없어 하한율 초과분 모델을 실행할 수 없습니다.")
    try:
        floor_rate = float(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"하한율 특징이 숫자가 아닙니다: {raw!r}") from exc
    if not math.isfinite(floor_rate) or floor_rate <= 0:
        raise ValueError(f"하한율 특징이 비정상입니다: {raw!r}")
    return floor_rate


def log_excess_target(
    winning_rate: Any,
    floor_rate: Any,
    epsilon: float = CORE4_FLOOR_MIN_EXCESS,
) -> float:
    """log(max(낙찰률 - 하한율, epsilon)) 학습 타깃을 만듭니다."""
    excess = float(winning_rate) - float(floor_rate)
    return math.log(max(excess, float(epsilon)))


def restore_floor_excess_prediction(floor_rate: float, raw_log_prediction: float) -> float:
    """로그 공간 출력을 하한율 + exp 출력으로 되돌립니다."""
    return float(floor_rate) + math.exp(float(raw_log_prediction))


class FloorExcessModelWrapper(JoblibModelWrapper):
    """하한율 초과분(로그) 모델 어댑터.

    메타데이터의 target_transform 이 floor_excess_log 일 때만 동작합니다.
    점 예측은 하한율 + exp(출력)으로 되돌리고, 하한율 특징이 없으면 예측하지
    않고 실패합니다(호출부가 현재 모델로 폴백). 사후 max/clip/하한율 대체를
    쓰지 않습니다.
    """

    def _target_transform(self) -> dict:
        transform = self.metadata.get("target_transform") or {}
        if transform.get("type") != CORE4_FLOOR_TARGET_TRANSFORM:
            raise ValueError("하한율 초과분 변환 메타데이터가 올바르지 않습니다.")
        return transform

    def _floor_rate(self, values: dict, defaults: dict | None) -> float:
        return floor_rate_from_features({**(defaults or {}), **values})

    def predict(self, df):
        self._target_transform()
        values = df.iloc[0].to_dict()
        defaults = df.attrs.get("feature_defaults")
        floor_rate = self._floor_rate(values, defaults)
        columns = self.get_serving_columns()
        input_df = (
            _wrappers._prepare_input_frame(
                values,
                columns,
                self.get_category_levels(),
                defaults=defaults,
            )
            if columns
            else df
        )
        raw = float(np.asarray(self.model.predict(input_df)).reshape(-1)[0])
        return restore_floor_excess_prediction(floor_rate, raw)

    def predict_interval(self, df):
        self._target_transform()
        if floor_excess_interval_delta(self.metadata) is None:
            return None
        models = self._load_quantile_models()
        q90_model = models.get(0.9)
        if q90_model is None:
            return None
        values = df.iloc[0].to_dict()
        defaults = df.attrs.get("feature_defaults")
        floor_rate = self._floor_rate(values, defaults)
        columns = self.get_serving_columns()
        if not columns:
            return None
        frame = _wrappers._prepare_input_frame(
            values,
            columns,
            self.get_category_levels(),
            defaults=defaults,
        )
        q90_log = float(np.asarray(q90_model.predict(frame)).reshape(-1)[0])
        return restore_floor_excess_interval(floor_rate, q90_log, self.metadata)
