"""선택형 3줄 요약의 후보 문장·선택 파싱·토큰 상한을 확인합니다."""

from __future__ import annotations

import json
import re
from typing import Any

NUMBER_RE = re.compile(r"\d[\d,]*(?:\.\d+)?")

TOTAL_TOKEN_CAP = 120


def _facts() -> dict[str, Any]:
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
            "pass_score": 95.0,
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


class _FakeBackend:
    def __init__(self, response: Any = None) -> None:
        self.response = response
        self.calls: list[tuple[str, list[dict[str, str]]]] = []

    def generate(self, system_prompt: str, messages: list[dict[str, str]]) -> str:
        self.calls.append((system_prompt, messages))
        if isinstance(self.response, Exception):
            raise self.response
        return str(self.response or "")


def _module() -> Any:
    import src.app.services.report.report_text as report_text

    assert hasattr(report_text, "summary_candidates"), "선택형 후보 생성이 없습니다"
    return report_text


def test_candidates_use_only_fact_numbers() -> None:
    report_text = _module()
    facts = _facts()
    candidates = report_text.summary_candidates(facts)
    assert 10 <= len(candidates) <= 15
    assert all(len(candidate) <= 50 for candidate in candidates)

    known = re.sub(r"[,\s]", "", json.dumps(facts, ensure_ascii=False))
    unknown = [
        (candidate, number)
        for candidate in candidates
        for number in NUMBER_RE.findall(candidate)
        if number.replace(",", "") not in known
    ]
    assert unknown == [], f"facts 에 없는 숫자: {unknown}"


def test_selected_candidate_numbers_become_lines() -> None:
    report_text = _module()
    facts = _facts()
    backend = _FakeBackend("2,5,9")
    result = report_text.llm_summary(facts, backend)

    candidates = report_text.summary_candidates(facts)
    assert result.source == "llm"
    assert result.reason is None
    assert result.lines == [candidates[1], candidates[4], candidates[8]]
    assert result.output_tokens_est == report_text.estimate_tokens("2,5,9")


def test_invalid_selection_falls_back_to_template() -> None:
    report_text = _module()
    for raw in ("2,2,9", "0,1,2", "13,14,15", "두번째", "2,5,9입니다"):
        backend = _FakeBackend(raw)
        result = report_text.llm_summary(_facts(), backend)
        assert result.source == "template", raw
        assert result.reason == "invalid_selection", raw
        assert len(result.lines) == 3, raw


def test_too_few_candidates_skips_llm() -> None:
    report_text = _module()
    sparse = {"notice": {"bid_ntce_nm": "2026년 시설관리 용역"}}
    assert len(report_text.summary_candidates(sparse)) <= 3

    backend = _FakeBackend("1,2,3")
    result = report_text.llm_summary(sparse, backend)
    assert backend.calls == []
    assert result.source == "template"
    assert result.reason == "too_few_candidates"


def test_estimated_tokens_stay_under_cap() -> None:
    report_text = _module()
    normal = _facts()
    extreme = _facts()
    extreme["notice"]["bid_ntce_nm"] = "긴 공고명 " * 30
    extreme["notice"]["dminstt_nm"] = "서울특별시" * 60
    extreme["institution_history"]["institution_name"] = "기관" * 80
    extreme["risk"]["items"] = [
        {"clause_label": f"조항{index}", "value_text": "세부 내용 " * 10, "level": "high"}
        for index in range(8)
    ]

    for facts in (normal, extreme):
        result = report_text.llm_summary(facts, _FakeBackend("1,2,3"))
        assert result.source == "llm"
        assert result.input_tokens_est + result.output_tokens_est <= TOTAL_TOKEN_CAP


def test_fixed_system_prompt_is_identical_across_facts() -> None:
    report_text = _module()
    first = _facts()
    second = _facts()
    second["notice"]["bid_ntce_nm"] = "다른 공고 " * 5
    second["notice"]["dminstt_nm"] = "부산광역시"
    second["prediction"]["ai_price"] = 190000000

    backend_first = _FakeBackend("1,2,3")
    backend_second = _FakeBackend("1,2,3")
    report_text.llm_summary(first, backend_first)
    report_text.llm_summary(second, backend_second)

    prompt_first = backend_first.calls[0][0]
    prompt_second = backend_second.calls[0][0]
    assert prompt_first == prompt_second
    assert "\n" not in prompt_first
    assert len(prompt_first) <= 25
    assert backend_first.calls[0][1] != backend_second.calls[0][1]
