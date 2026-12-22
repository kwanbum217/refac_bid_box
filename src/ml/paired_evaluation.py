"""운영 경로 쌍대 비교의 순수 계산부.

scripts/compare_servc_models_paired.py 에서 쓰던 통계·판정 계산을
src/ml/auto_promotion.py 에서도 재사용할 수 있도록 옮긴 모듈입니다.
DB, API, 파일 시스템에 의존하지 않습니다.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from src.ml.dataset import MAX_WINNING_RATE, MIN_WINNING_RATE

# 유의 판정 기준. 쌍대 t 통계량의 절댓값이 이보다 커야 방향을 말합니다.
T_THRESHOLD = 2.0

# 제외 사유로 출력할 수 있는 유일한 범주입니다. 임의 문자열(예외 원문, fallback_reason,
# 파일 경로)은 어떤 경로로도 stdout 에 싣지 않습니다.
PROVENANCE_CATEGORIES = (
    "base_fallback",
    "challenger_fallback",
    "same_actual_model",
    "missing_provenance",
)
EXCLUSION_CATEGORIES = (*PROVENANCE_CATEGORIES, "api_error")

PAIRED_COLUMNS = (
    "actual",
    "base_err",
    "chal_err",
    "base_width",
    "chal_width",
    "base_covered",
    "chal_covered",
)

FAIL_CLOSED_VERDICT = "판정 불가 (대체 모델 발생)"
FAIL_CLOSED_API_ERROR_VERDICT = "판정 불가 (API 오류)"


def _ratio(numerator: float, denominator: float) -> float:
    return float(numerator) / float(denominator) if denominator else 0.0


def _valid_model_id(value: object) -> str | None:
    """출처 계약상 model_id 는 공백이 아닌 문자열이어야 합니다."""
    if not isinstance(value, str):
        return None
    cleaned = value.strip()
    return cleaned or None


def _valid_fallback_flag(value: object) -> bool | None:
    """fallback_used 는 bool 만 유효합니다. 0/1 이나 문자열은 계약 위반입니다."""
    return value if isinstance(value, bool) else None


def classify_pair(base: dict, challenger: dict) -> dict[str, bool]:
    """두 예측 결과의 출처 계약으로 제외·동일 모델 여부를 분류합니다."""
    base_missing = bool(base.get("missing_provenance", True))
    chal_missing = bool(challenger.get("missing_provenance", True))
    missing = base_missing or chal_missing

    def _fallback(arm: dict, arm_missing: bool) -> bool:
        if arm_missing:
            return False
        return bool(arm.get("fallback_used")) or arm.get("model_id") != arm.get("requested_model")

    return {
        "missing_provenance": missing,
        "base_fallback": _fallback(base, base_missing),
        "challenger_fallback": _fallback(challenger, chal_missing),
        "same_actual_model": (not missing) and base.get("model_id") == challenger.get("model_id"),
    }


def paired_raw_stats(diff: np.ndarray) -> tuple[float, float, float]:
    """쌍대 차이의 (평균, 표준오차, t) 원값을 반올림 없이 돌려줍니다."""
    values = np.asarray(diff, dtype=float)
    values = values[np.isfinite(values)]
    n = len(values)
    if n == 0:
        return float("nan"), float("nan"), float("nan")
    mean = float(values.mean())
    se = float(values.std(ddof=1) / np.sqrt(n)) if n > 1 else float("inf")
    t = mean / se if se > 0 else 0.0
    return mean, se, t


def paired_stats(diff: np.ndarray, label: str, lower_is_better: bool = True) -> dict:
    """쌍대 차이의 평균과 표준오차를 냅니다. diff = challenger - base 입니다."""
    diff = np.asarray(diff, dtype=float)
    diff = diff[np.isfinite(diff)]
    n = len(diff)
    if n == 0:
        return {
            "지표": label,
            "평균 차이": np.nan,
            "표준오차": np.nan,
            "t": np.nan,
            "판정": "측정 불가",
        }
    mean, se, t = paired_raw_stats(diff)
    if abs(t) < T_THRESHOLD:
        verdict = "판별 불가"
    elif (mean < 0) == lower_is_better:
        verdict = "challenger 우세"
    else:
        verdict = "base 우세"
    return {
        "지표": label,
        "평균 차이": round(mean, 5),
        "표준오차": round(se, 5),
        "t": round(t, 2),
        "판정": verdict,
    }


def evaluate_paired_samples(
    frame: pd.DataFrame,
    requested_pairs: int = 0,
    api_error_count: int = 0,
    max_exclusion_ratio: float | None = None,
) -> dict:
    """전량 보고와 학습 범위 내 판정을 함께 계산합니다.

    max_exclusion_ratio 가 None 이면 기존처럼 제외가 하나라도 있을 때 판정 불가로
    처리합니다. 값을 주면 제외 비율이 그 상한을 넘을 때만 판정 불가로 처리합니다.
    """
    missing = sorted(set(PAIRED_COLUMNS) - set(frame.columns))
    if missing:
        raise ValueError(f"쌍대 평가 컬럼이 없습니다: {missing}")

    df = frame.copy()
    # 출처 열이 없는 프레임은 신뢰할 수 없으므로 fail-closed 기본값을 씁니다.
    for column in PROVENANCE_CATEGORIES:
        if column not in df.columns:
            df[column] = True

    invalid_prov = (
        df["missing_provenance"]
        | df["base_fallback"]
        | df["challenger_fallback"]
        | df["same_actual_model"]
    ).astype(bool)
    df["provenance_valid"] = ~invalid_prov

    invalid_provenance_count = int(invalid_prov.sum())
    total_complete_pairs = len(df)

    if requested_pairs == 0:
        requested_pairs = total_complete_pairs + api_error_count

    valid_frame = df.loc[df["provenance_valid"]]
    valid_count = len(valid_frame)

    actual = pd.to_numeric(valid_frame["actual"], errors="coerce")
    inside = actual.between(MIN_WINNING_RATE, MAX_WINNING_RATE)
    outside_count = int((~inside).sum())
    reporting = _evaluate_scope(valid_frame, "보고용(전량)")
    decision = _evaluate_scope(valid_frame.loc[inside], "판정용(학습 범위 내)")

    counts = {name: int(df[name].sum()) for name in PROVENANCE_CATEGORIES}
    counts["api_error"] = int(api_error_count)

    total_excluded = invalid_provenance_count + int(api_error_count)
    exclusion_ratio = _ratio(total_excluded, requested_pairs)
    if max_exclusion_ratio is None:
        fail_closed = total_excluded > 0
    else:
        fail_closed = exclusion_ratio > max_exclusion_ratio
    if fail_closed:
        verdict = (
            FAIL_CLOSED_VERDICT if invalid_provenance_count > 0 else FAIL_CLOSED_API_ERROR_VERDICT
        )
        decision["verdict"] = verdict
        reporting["verdict"] = verdict

    return {
        "requested_pairs": requested_pairs,
        "complete_pairs": total_complete_pairs,
        "valid_pairs": valid_count,
        "api_error_count": int(api_error_count),
        "api_error_ratio": _ratio(api_error_count, requested_pairs),
        "exclusion_counts": counts,
        "excluded_count": int(total_excluded),
        "exclusion_ratio": exclusion_ratio,
        "missing_provenance_count": counts["missing_provenance"],
        "invalid_provenance_count": invalid_provenance_count,
        "invalid_provenance_ratio": _ratio(invalid_provenance_count, requested_pairs),
        "base_fallback_count": counts["base_fallback"],
        "challenger_fallback_count": counts["challenger_fallback"],
        "same_actual_model_count": counts["same_actual_model"],
        "fail_closed": fail_closed,
        "outside_count": outside_count,
        "outside_ratio": _ratio(outside_count, valid_count),
        "reporting": reporting,
        "decision": decision,
        "verdict_mismatch": reporting["verdict"] != decision["verdict"],
    }


def decision_scope_frame(frame: pd.DataFrame) -> pd.DataFrame:
    """evaluate_paired_samples 판정용 범위와 같은 규칙으로 필터한 프레임을 돌려줍니다."""
    df = frame.copy()
    for column in PROVENANCE_CATEGORIES:
        if column not in df.columns:
            df[column] = True
    invalid_prov = (
        df["missing_provenance"]
        | df["base_fallback"]
        | df["challenger_fallback"]
        | df["same_actual_model"]
    ).astype(bool)
    valid_frame = df.loc[~invalid_prov]
    actual = pd.to_numeric(valid_frame["actual"], errors="coerce")
    return valid_frame.loc[actual.between(MIN_WINNING_RATE, MAX_WINNING_RATE)]


def _evaluate_scope(frame: pd.DataFrame, label: str) -> dict:
    summary = pd.DataFrame(
        [
            _model_summary(frame, "base", "base"),
            _model_summary(frame, "challenger", "chal"),
        ]
    )
    stats = pd.DataFrame(
        [
            paired_stats((frame["chal_err"] - frame["base_err"]).to_numpy(), "절대오차"),
            paired_stats(
                (frame["chal_err"] ** 2 - frame["base_err"] ** 2).to_numpy(),
                "제곱오차",
            ),
            paired_stats(
                (frame["chal_width"] - frame["base_width"]).dropna().to_numpy(),
                "구간 폭",
            ),
            paired_stats(
                (
                    frame["chal_covered"].astype(float) - frame["base_covered"].astype(float)
                ).to_numpy(),
                "피복률",
                lower_is_better=False,
            ),
        ]
    )
    mae_diff = frame["chal_err"] - frame["base_err"]
    n = len(mae_diff)
    detectable = T_THRESHOLD * float(mae_diff.std(ddof=1) / np.sqrt(n)) if n > 1 else float("nan")
    return {
        "label": label,
        "n": n,
        "summary": summary,
        "stats": stats,
        "better_ratio": float((frame["chal_err"] < frame["base_err"]).mean()),
        "detectable": detectable,
        "observed": abs(float(mae_diff.mean())),
        "verdict": stats.iloc[0]["판정"],
    }


def _model_summary(frame: pd.DataFrame, model: str, prefix: str) -> dict:
    errors = frame[f"{prefix}_err"]
    return {
        "모델": model,
        "MAE": round(float(errors.mean()), 4),
        "RMSE": round(float(np.sqrt((errors**2).mean())), 4),
        "0.5%p 적중": round(float((errors <= 0.5).mean()), 4),
        "구간 폭": round(float(frame[f"{prefix}_width"].median()), 4),
        "피복률": round(float(frame[f"{prefix}_covered"].mean()), 4),
    }


def print_paired_evaluation(evaluation: dict) -> None:
    req = evaluation["requested_pairs"]
    comp = evaluation["complete_pairs"]
    val = evaluation["valid_pairs"]

    print(f"요청 쌍: {req:,}건")
    print(f"완전 쌍(Complete): {comp:,}건 ({_ratio(comp, req):.1%})")
    print(f"유효 쌍(Valid): {val:,}건 ({_ratio(val, req):.1%})")
    print()

    counts = evaluation.get("exclusion_counts") or {}
    excluded_total = evaluation.get("invalid_provenance_count", 0) + evaluation.get(
        "api_error_count", 0
    )
    if excluded_total > 0:
        print("대체 모델/동일 모델/출처 누락/API 오류 표본을 정상 비교에서 제외합니다.")
        for category in EXCLUSION_CATEGORIES:
            count = int(counts.get(category, 0))
            print(f"  - {category}: {count:,}건 ({_ratio(count, req):.1%})")

    if val == 0:
        print("\n유효 쌍이 없어 쌍대 통계를 계산하지 않습니다.")
    outside_count = evaluation["outside_count"]
    outside_ratio = evaluation["outside_ratio"]
    print(
        f"학습 범위 밖 {outside_count:,}건({outside_ratio:.3%})은 판정에서 제외하고 "
        "보고에는 유지합니다."
    )
    for key in ("reporting", "decision"):
        scope = evaluation[key]
        print(f"\n{'=' * 92}\n{scope['label']} {scope['n']:,}건\n{'=' * 92}")
        print(scope["summary"].to_string(index=False))
        print("\n쌍대 비교 (challenger - base)")
        print(scope["stats"].to_string(index=False))
        print(f"challenger 가 더 정확한 공고 비율: {scope['better_ratio']:.2%}")
        print(f"이 표본이 잡아낼 수 있는 최소 MAE 차이: {scope['detectable']:.5f}")
        print(f"관측된 차이: {scope['observed']:.5f}")

    reporting_verdict = evaluation["reporting"]["verdict"]
    decision_verdict = evaluation["decision"]["verdict"]
    print(f"\n최종 판정(학습 범위 내): {decision_verdict}")
    if evaluation.get("fail_closed", False):
        print("주의: 출처 오류 또는 API 오류로 승격 판정이 차단(fail-closed)되었습니다.")
    if evaluation["verdict_mismatch"]:
        print(
            f"주의: 판정이 어긋납니다: 전량 '{reporting_verdict}' -> 범위 내 '{decision_verdict}'"
        )


def empty_paired_frame() -> pd.DataFrame:
    """표본이 하나도 남지 않아도 같은 출력 경로를 타도록 빈 프레임을 만듭니다."""
    columns = {name: pd.Series(dtype="float64") for name in PAIRED_COLUMNS}
    columns.update({name: pd.Series(dtype="bool") for name in PROVENANCE_CATEGORIES})
    return pd.DataFrame(columns)


def covered(result: dict, actual: float) -> bool:
    if result["low"] is None or result["high"] is None:
        return False
    return result["low"] <= actual <= result["high"]
