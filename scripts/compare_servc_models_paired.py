#!/usr/bin/env python3
"""
두 모델을 운영 API 경로에서 **쌍대 비교**합니다.

기존 `eval_servc_api_path.py` 는 모델을 하나씩 따로 돌려 요약값만 비교했습니다.
그 방식으로는 판정이 불가능하다는 것이 2026-08-05 에 드러났습니다. 용역 낙찰률
오차는 산포가 커서(RMSE 3.12) 1,000건 표본의 MAE 표준오차가 약 0.099 인데,
리프 63 대 127 의 관측 차이는 0.0015 였습니다. **표준오차의 1.5% 를 읽고 우열을
단정한 것입니다.**

같은 공고에 두 모델을 돌리면 공고별 오차 차이를 직접 볼 수 있습니다. 두 모델은
같은 특징을 같은 공고에서 보므로 오차가 강하게 상관되고, 차이의 분산은 오차
자체의 분산보다 훨씬 작습니다. 그래서 같은 표본으로도 훨씬 작은 효과를 잡아냅니다.

전제: 비교할 두 모델이 **서빙 루트(`data/model_files/`)에 각각 다른 ID 로**
올라가 있어야 합니다. 승격본과 백업을 겨룰 때는 백업을 임시 ID 로 복제하십시오.

사용법:
    .venv/bin/python scripts/compare_servc_models_paired.py \\
        --base servc_prev_63leaf --challenger servc_institution_v1
"""

from __future__ import annotations

import argparse
import sys
import warnings
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

warnings.filterwarnings("ignore")

import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

from scripts.eval_servc_api_path import _script_predict_request, collect  # noqa: E402
from src.app.api.v1.predictions import predict_price_api  # noqa: E402
from src.app.core.db import SessionLocal  # noqa: E402
from src.app.models.bids import BidAnnouncement  # noqa: E402
from src.app.schemas.predictions import PredictPriceRequest  # noqa: E402
from src.ml.dataset import announcement_feature_payload  # noqa: E402
from src.ml.model_registry import ModelRegistry  # noqa: E402
from src.ml.paired_evaluation import (  # noqa: E402
    EXCLUSION_CATEGORIES,
    FAIL_CLOSED_API_ERROR_VERDICT,
    FAIL_CLOSED_VERDICT,
    PAIRED_COLUMNS,
    PROVENANCE_CATEGORIES,
    T_THRESHOLD,
    _evaluate_scope,
    _ratio,
    _valid_fallback_flag,
    _valid_model_id,
    classify_pair,
    evaluate_paired_samples,
    paired_stats,
    print_paired_evaluation,
)
from src.ml.paired_evaluation import covered as _covered  # noqa: E402
from src.ml.paired_evaluation import empty_paired_frame as _empty_paired_frame  # noqa: E402

__all__ = [
    "EXCLUSION_CATEGORIES",
    "FAIL_CLOSED_API_ERROR_VERDICT",
    "FAIL_CLOSED_VERDICT",
    "PAIRED_COLUMNS",
    "PROVENANCE_CATEGORIES",
    "T_THRESHOLD",
    "_bind_registry_model_root",
    "_covered",
    "_empty_paired_frame",
    "_evaluate_scope",
    "_ratio",
    "_valid_fallback_flag",
    "_valid_model_id",
    "classify_pair",
    "collect",
    "evaluate_paired_samples",
    "main",
    "paired_stats",
    "predict_one",
    "predict_price_api",
    "print_paired_evaluation",
]


def _bind_registry_model_root(root: Path) -> None:
    """비교용 모델 루트를 이 프로세스에서만 ModelRegistry 가 보도록 고정합니다."""
    root_str = str(root)

    def _get_model_root(cls: type[ModelRegistry]) -> str:
        return root_str

    # object.__setattr__ 는 type 객체에 쓸 수 없어 TypeError 로 실패합니다.
    type.__setattr__(ModelRegistry, "_get_model_root", classmethod(_get_model_root))


def predict_one(session, bid_id: int, model_id: str) -> dict | None:
    try:
        response = predict_price_api(
            PredictPriceRequest(bid_id=int(bid_id), user_price="0", selected_model=model_id),
            _script_predict_request(),
            db=session,
        )
    except Exception:
        return None
    if response.prediction_rate is None:
        return None

    act_model_id = _valid_model_id(getattr(response, "model_id", None))
    req_model = _valid_model_id(getattr(response, "requested_model", None))
    fb_used = _valid_fallback_flag(getattr(response, "fallback_used", None))

    missing_prov = act_model_id is None or req_model is None or fb_used is None

    return {
        "pred": float(response.prediction_rate),
        "model": response.model_name,
        "low": response.rate_low,
        "high": response.rate_high,
        "model_id": act_model_id or "",
        "requested_model": req_model or "",
        "fallback_used": bool(fb_used),
        "missing_provenance": missing_prov,
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", required=True, help="기준 모델 ID (서빙 루트 디렉터리명)")
    parser.add_argument("--challenger", required=True, help="비교 모델 ID")
    parser.add_argument("--samples", type=int, default=1000)
    parser.add_argument("--year", type=int, default=2025)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--category", default="Servc", help="업무구분 코드")
    parser.add_argument(
        "--since",
        default=None,
        help="이 개찰일(YYYY-MM-DD) 이상만 표본으로 씁니다. --year 와 함께 적용됩니다",
    )
    parser.add_argument("--require-lwlt", action="store_true", help="하한율 보유 건만 채점")
    parser.add_argument(
        "--model-root",
        default=None,
        help="비교용 모델 디렉터리 루트. 지정하면 이 프로세스에서만 사용",
    )
    args = parser.parse_args()

    if args.require_lwlt and args.category != "Servc":
        print("--require-lwlt는 Servc 평가에서만 지원합니다.")
        return 1

    if args.model_root:
        model_root = Path(args.model_root).resolve()
        if not model_root.is_dir():
            print(f"비교용 모델 루트가 없습니다: {model_root}")
            return 1
        _bind_registry_model_root(model_root)
        ModelRegistry.load_all_models()

    session = SessionLocal()
    try:
        pool = args.samples * 4 if args.require_lwlt else args.samples
        frame = collect(session, args.year, pool, args.seed, args.category, since=args.since)
        if frame.empty:
            print("표본이 없습니다. DB 연결과 연도를 확인하십시오.")
            return 1

        if args.require_lwlt:
            keep = []
            for row in frame.itertuples():
                bid = session.get(BidAnnouncement, int(row.bid_id))
                if bid and announcement_feature_payload(bid).get("lwlt_rate"):
                    keep.append(row.bid_id)
                if len(keep) >= args.samples:
                    break
            frame = frame[frame["bid_id"].isin(keep)]
            print(f"하한율 보유 건만 사용합니다 ({len(frame):,}건).")

        print(f"{args.year}년 {args.category} {len(frame):,}건에 두 모델을 같은 순서로 호출합니다.")
        print(f"  base       {args.base}")
        print(f"  challenger {args.challenger}\n")

        requested_pairs = len(frame)
        records = []
        api_error_count = 0
        for row in frame.itertuples():
            a = predict_one(session, row.bid_id, args.base)
            b = predict_one(session, row.bid_id, args.challenger)
            if a is None or b is None:
                api_error_count += 1
                continue

            actual = float(row.actual_rate)
            records.append(
                {
                    "actual": actual,
                    "base_err": abs(a["pred"] - actual),
                    "chal_err": abs(b["pred"] - actual),
                    "base_width": (a["high"] - a["low"]) if a["low"] is not None else np.nan,
                    "chal_width": (b["high"] - b["low"]) if b["low"] is not None else np.nan,
                    "base_covered": _covered(a, actual),
                    "chal_covered": _covered(b, actual),
                    **classify_pair(a, b),
                }
            )
    finally:
        session.close()

    df = pd.DataFrame(records) if records else _empty_paired_frame()

    try:
        eval_result = evaluate_paired_samples(
            df, requested_pairs=requested_pairs, api_error_count=api_error_count
        )
    except ValueError as e:
        print(f"오류: {e}")
        return 1

    print_paired_evaluation(eval_result)
    if eval_result["fail_closed"]:
        return 1
    if eval_result["valid_pairs"] == 0:
        return 1
    if eval_result["decision"]["n"] == 0:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
