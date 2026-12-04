"""보고서 요약 토큰 사용량을 추정해 현행 챗봇 분석과 비교합니다.

기본 실행은 LLM·DB 를 부르지 않습니다. 계약 형식의 합성 facts 3종으로
선택형 llm_summary 의 추정 입력·출력 토큰을 출력하고, 현행 낙찰 상세 분석
요청과 일반적인 응답 길이를 같은 추정 함수로 계산해 배율을 보여 줍니다. 실제
LLM 호출은 --live 를 줄 때만 하며, 이때 Ollama 가 보고한 prompt_eval_count 와
eval_count 도 함께 출력합니다.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

# python scripts/x.py 로 실행하면 sys.path[0] 이 scripts/ 이므로 저장소 루트를 먼저 넣습니다.
# 컨테이너 표준입력 실행에는 __file__ 이 없어 이 분기를 건너뜁니다.
if "__file__" in globals():
    _PROJECT_ROOT = Path(__file__).resolve().parent.parent
    if str(_PROJECT_ROOT) not in sys.path:
        sys.path.insert(0, str(_PROJECT_ROOT))

try:
    from scripts.measurement_quiet_guard import require_quiet_host
except (ModuleNotFoundError, ImportError):  # 컨테이너 표준입력 실행 등에서는 불러올 수 없습니다
    require_quiet_host = None  # type: ignore[assignment]

from src.app.services.report.report_text import estimate_tokens, llm_summary

MAX_TOTAL_TOKENS = 120
DEFAULT_BASELINE_OUTPUT_TOKENS = 1500

BASELINE_PROMPT = "\n".join(
    [
        "다음 낙찰 결과 상세를 기준으로 AI 인텔리전스 분석을 시작해 주세요.",
        "낙찰 결과의 가격 적정성, 경쟁 강도, 유사 사례와 향후 투찰 전략을 구체적으로 분석해 주세요.",
        "",
        "- 결과 ID: 1234567",
        "- 공고번호: 20261204123-000",
        "- 공고명: 2026년 시설관리 용역",
        "- 업무구분: 용역",
        "- 수요기관: 서울특별시",
        "- 낙찰업체: 예시 주식회사",
        "- 낙찰금액: 181673161원",
        "- 낙찰률: 88.0374%",
        "- 개찰일시: 2026-12-04 11:00:00",
    ]
)


def _base_facts() -> dict[str, Any]:
    return {
        "schema": "notice_report_facts.v1",
        "generated_at": "2026-12-04T12:00:00+09:00",
        "data_as_of": "2026-12-04T00:00:00+09:00",
        "notice": {
            "bid_id": 1234567,
            "bid_ntce_no": "20261204123",
            "bid_ntce_ord": "000",
            "bid_ntce_nm": "2026년 시설관리 용역",
            "ntce_instt_nm": "서울특별시",
            "dminstt_nm": "서울특별시",
            "category": "용역",
            "rows": [
                {"label": "공고명", "value_lines": ["2026년 시설관리 용역"]},
                {"label": "기초금액", "value_lines": ["206,438,760원"]},
            ],
        },
        "evaluation": {
            "rule_name": "적격심사",
            "rule_basis": "지방자치단체 입찰시 낙찰자 결정기준",
            "pass_score": 95.0,  # nosec B105 - 심사 점수 값이며 비밀번호가 아닙니다.
            "lower_limit_rate_percent": 87.995,
            "rows": [],
            "notes": ["최저가 입찰자는 심사 대상에서 제외됩니다."],
        },
        "prediction": {
            "model_name": "servc_lgbm",
            "fallback_used": False,
            "predicted_rate_percent": 88.0374,
            "ai_price": 181673161,
            "base_amount": 206438760,
            "lower_limit_rate_percent": 87.995,
            "lower_limit_price": 181585602,
            "diff_amount": 87559,
            "diff_percent_point": 0.0424,
            "interval_low_price": 180987654,
            "interval_high_price": 182345678,
            "formula_text": "기초금액에 예측 낙찰률을 곱해 산출했습니다",
        },
        "distribution": {
            "quantile_percentiles": [5, 10, 25, 50, 75, 90, 95],
            "quantile_rates_percent": [86.1, 86.5, 87.2, 88.0, 88.6, 89.1, 89.5],
            "band_low_rate_percent": 87.2,
            "band_high_rate_percent": 88.6,
            "sample_count": 412,
            "scope": "institution",
            "scope_name": "서울특별시",
            "window_days": 365,
        },
        "institution_history": {
            "institution_name": "서울특별시",
            "window_years": 3,
            "points": [
                {"date": "2025-03-04", "rate_percent": 87.4},
                {"date": "2026-02-11", "rate_percent": 88.1},
            ],
            "monthly": [
                {"month": "2026-01", "median_rate_percent": 87.9, "count": 12},
                {"month": "2026-02", "median_rate_percent": 88.1, "count": 9},
            ],
            "lower_limit_rate_percent": 87.995,
        },
        "competition": {
            "scope": "institution",
            "scope_name": "서울특별시",
            "participant_counts": [3, 4, 5],
            "participant_summary": {"n": 3, "mean": 4.0, "median": 4.0},
            "sajeong_rates_percent": [98.1, 99.2, 100.0],
            "sajeong_range": {"low_percent": 98.1, "high_percent": 100.0, "source": "measured"},
        },
        "risk": {
            "rule_version": "risk_v3",
            "items": [
                {"clause_label": "지체상금", "value_text": "계약금액의 0.1%", "level": "warn"}
            ],
        },
        "missing": {},
    }


def _synthetic_cases() -> list[tuple[str, dict[str, Any]]]:
    normal = _base_facts()

    no_distribution = json.loads(json.dumps(normal))
    no_distribution["distribution"] = None
    no_distribution["missing"] = {"distribution": "표본이 5건 미만이라 분포를 만들지 않았습니다."}

    no_prediction = json.loads(json.dumps(normal))
    no_prediction["prediction"] = None
    no_prediction["missing"] = {"prediction": "서빙 모델이 없어 예측값을 만들지 않았습니다."}
    return [
        ("정상", normal),
        ("분포 없음", no_distribution),
        ("예측 없음", no_prediction),
    ]


def _report_tokens(
    facts: dict[str, Any], live: bool, timeout_s: float
) -> tuple[int, int, str, str | None]:
    backend = None
    if live:
        from src.rag.llm import build_backend

        backend = build_backend()
    result = llm_summary(facts, backend, max_total_tokens=MAX_TOTAL_TOKENS, timeout_s=timeout_s)
    usage = getattr(backend, "last_usage", None) if backend is not None else None
    if usage:
        print(
            f"  실제 토큰: prompt_eval_count={usage.get('prompt_eval_count')}, "
            f"eval_count={usage.get('eval_count')}"
        )
    return (
        result.input_tokens_est,
        result.output_tokens_est,
        result.source,
        result.reason,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--baseline-output-tokens",
        type=int,
        default=DEFAULT_BASELINE_OUTPUT_TOKENS,
        help="현행 챗봇 분석 응답의 기준 출력 토큰 수",
    )
    parser.add_argument("--live", action="store_true", help="실제 LLM 백엔드로 요약을 실행합니다")
    parser.add_argument("--timeout", type=float, default=8.0, help="LLM 호출 시간 상한(초)")
    parser.add_argument(
        "--allow-concurrent-load",
        action="store_true",
        help="호스트에 다른 작업이 있어도 측정을 진행합니다",
    )
    args = parser.parse_args(argv)

    if require_quiet_host is not None:
        require_quiet_host(allow_concurrent=args.allow_concurrent_load)

    baseline_input = estimate_tokens(BASELINE_PROMPT)
    baseline_total = baseline_input + max(0, args.baseline_output_tokens)
    print(f"현행 분석 요청 추정: 입력 {baseline_input}토큰, 출력 {args.baseline_output_tokens}토큰")
    print(f"현행 분석 합계 추정: {baseline_total}토큰")

    worst_total = 0
    for label, facts in _synthetic_cases():
        input_est, output_est, source, reason = _report_tokens(facts, args.live, args.timeout)
        total = input_est + output_est
        worst_total = max(worst_total, total)
        reason_text = f", 사유 {reason}" if reason else ""
        print(
            f"[{label}] 입력 {input_est}토큰 + 출력 {output_est}토큰 = {total}토큰 "
            f"(source={source}{reason_text})"
        )

    multiplier = baseline_total / max(1, worst_total)
    print(f"보고서 최대 추정 토큰: {worst_total}토큰 (상한 {MAX_TOTAL_TOKENS}토큰)")
    print(f"현행 대비 배율: {multiplier:.1f}배 절감")
    if worst_total > MAX_TOTAL_TOKENS:
        print("상한 초과: 보고서 토큰 상한을 넘었습니다.")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
