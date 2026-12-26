"""보고서 문장·요약 모듈의 계약과 토큰 상한을 확인합니다."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
NUMBER_RE = re.compile(r"\d[\d,]*(?:\.\d+)?")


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


def test_section_texts_use_only_facts_numbers() -> None:
    from src.app.services.report.report_text import section_texts

    facts = _facts()
    texts = section_texts(facts)
    assert set(texts) == {
        "notice",
        "evaluation",
        "prediction",
        "distribution",
        "institution_history",
        "competition",
        "risk",
        "limits",
    }
    for key, lines in texts.items():
        assert 1 <= len(lines) <= 4, key

    joined = " ".join(line for lines in texts.values() for line in lines)
    known = re.sub(r"[,\s]", "", json.dumps(facts, ensure_ascii=False))
    unknown = [
        number for number in NUMBER_RE.findall(joined) if number.replace(",", "") not in known
    ]
    assert unknown == [], f"facts 에 없는 숫자: {unknown}"

    prediction_text = " ".join(texts["prediction"])
    assert "181,673,161" in prediction_text
    assert "88.0374" in prediction_text
    assert "87,559" in prediction_text


def test_missing_section_uses_missing_reason() -> None:
    from src.app.services.report.report_text import section_texts

    facts = _facts()
    facts["prediction"] = None
    reason = "서빙 모델이 없어 예측값을 만들지 않았습니다."
    facts["missing"] = {"prediction": reason}

    texts = section_texts(facts)
    assert texts["prediction"] == [reason]
    assert "missing" not in " ".join(texts["limits"])

    facts["distribution"] = None
    facts["missing"] = {
        "prediction": reason,
        "distribution": "표본이 5건 미만이라 분포를 만들지 않았습니다.",
    }
    texts = section_texts(facts)
    assert "표본이 5건 미만" in " ".join(texts["distribution"])


def test_summary_facts_and_template_contract() -> None:
    from src.app.services.report.report_text import summary_facts, template_summary

    facts = _facts()
    lines = summary_facts(facts)
    assert 5 <= len(lines) <= 8
    assert all(len(line) <= 60 for line in lines)
    assert any("181673161" in line for line in lines)

    template = template_summary(facts)
    assert len(template) == 3
    assert all(len(line) <= 50 for line in template)
    assert "181,673,161" in " ".join(template)

    empty = _facts()
    empty["notice"] = None
    empty["prediction"] = None
    empty["distribution"] = None
    empty["institution_history"] = None
    empty["competition"] = None
    empty["missing"] = {"notice": "공고를 찾지 못했습니다."}
    assert len(template_summary(empty)) == 3


def test_llm_summary_uses_backend_for_normal_output() -> None:
    from src.app.services.report.report_text import llm_summary, summary_candidates

    backend = _FakeBackend("2,5,9")
    result = llm_summary(_facts(), backend)
    assert result.source == "llm"
    assert result.reason is None
    candidates = summary_candidates(_facts())
    assert result.lines == [candidates[1], candidates[4], candidates[8]]
    assert len(result.lines) == 3
    assert all(len(line) <= 50 for line in result.lines)
    assert len(backend.calls) == 1
    assert result.input_tokens_est + result.output_tokens_est <= 120


def test_llm_summary_rejects_free_text_with_numbers() -> None:
    from src.app.services.report.report_text import llm_summary

    backend = _FakeBackend("AI 예측가 999,999,999원\n낙찰률 88.0374%\n표본 412건")
    result = llm_summary(_facts(), backend)
    assert result.source == "template"
    assert result.reason == "invalid_selection"
    assert "999,999,999" not in " ".join(result.lines)


def test_llm_summary_selected_line_keeps_full_amount() -> None:
    from src.app.services.report.report_text import llm_summary

    facts = _facts()
    facts["prediction"]["ai_price"] = 123456789012
    backend = _FakeBackend("1,2,3")
    result = llm_summary(facts, backend)
    assert result.source == "llm"
    assert "123,456,789,012" in result.lines[0]


def test_llm_summary_selected_line_keeps_exact_amount() -> None:
    from src.app.services.report.report_text import llm_summary

    backend = _FakeBackend("1,2,3")
    result = llm_summary(_facts(), backend)
    assert result.source == "llm"
    assert "181,673,161" in result.lines[0]


def test_has_unknown_number_rejects_rounded_rate() -> None:
    from src.app.services.report.report_text import _has_unknown_number

    fact_lines = ["낙찰률 88.0374%"]
    assert _has_unknown_number(["낙찰률 88.037%입니다."], fact_lines) is True


def test_has_unknown_number_rejects_digit_prefix() -> None:
    from src.app.services.report.report_text import _has_unknown_number

    fact_lines = ["표본 12건"]
    assert _has_unknown_number(["표본 1건"], fact_lines) is True


def test_llm_summary_long_output_falls_back() -> None:
    from src.app.services.report.report_text import llm_summary

    long_line = "가" * 50
    backend = _FakeBackend("\n".join([long_line, long_line, long_line]))
    result = llm_summary(_facts(), backend)
    assert result.source == "template"
    assert result.reason == "invalid_selection"
    assert result.output_tokens_est <= 120


def test_llm_summary_exception_and_none_backend_fall_back() -> None:
    from src.app.services.report.report_text import llm_summary

    failing = _FakeBackend(RuntimeError("ollama down"))
    result = llm_summary(_facts(), failing)
    assert result.source == "template"
    assert result.reason == "backend_error"
    assert len(result.lines) == 3

    result_none = llm_summary(_facts(), None)
    assert result_none.source == "template"
    assert result_none.reason == "backend_unavailable"


def test_llm_summary_timeout_falls_back() -> None:
    import time

    from src.app.services.report.report_text import llm_summary

    class SlowBackend:
        def generate(self, system_prompt: str, messages: list[dict[str, str]]) -> str:
            time.sleep(0.3)
            return "AI 예측가 181,673,161원\n낙찰률 88.0374%\n표본 412건"

    result = llm_summary(_facts(), SlowBackend(), timeout_s=0.05)
    assert result.source == "template"
    assert result.reason == "timeout"


def test_llm_summary_enforces_token_caps_with_long_facts() -> None:
    from src.app.services.report.report_text import llm_summary, summary_facts

    facts = _facts()
    facts["notice"]["dminstt_nm"] = "서울특별시" * 60
    facts["notice"]["rows"] = [
        {"label": "공고명", "value_lines": ["긴 공고명 " * 30]},
        {"label": "기초금액", "value_lines": ["206,438,760원"]},
        {"label": "낙찰하한가", "value_lines": ["181,585,602원"]},
    ]
    facts["institution_history"]["institution_name"] = "기관" * 80
    facts["risk"]["items"] = [
        {"clause_label": f"조항{index}", "value_text": "세부 내용 " * 10, "level": "high"}
        for index in range(8)
    ]

    backend = _FakeBackend("AI 예측가 999,999,999원\n요약 둘째 줄\n요약 셋째 줄")
    result = llm_summary(facts, backend)
    assert result.input_tokens_est <= 110
    assert result.input_tokens_est + result.output_tokens_est <= 120
    assert result.source == "template"
    assert result.reason == "invalid_selection"
    assert all(len(line) <= 60 for line in summary_facts(facts))

    from src.app.services.report.report_text import estimate_tokens

    system_prompt, messages = backend.calls[0]
    prompt_tokens = estimate_tokens(system_prompt) + estimate_tokens(messages[0]["content"])
    assert prompt_tokens <= 110


def test_llm_summary_short_output_falls_back() -> None:
    from src.app.services.report.report_text import llm_summary

    backend = _FakeBackend("한 줄만 있는 요약")
    result = llm_summary(_facts(), backend)
    assert result.source == "template"
    assert result.reason == "invalid_selection"


def test_measure_script_runs_without_llm() -> None:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(ROOT)
    process = subprocess.run(
        [sys.executable, "scripts/measure_report_tokens.py", "--allow-concurrent-load"],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert process.returncode == 0, process.stderr
    assert "배율" in process.stdout
    assert "source=template" in process.stdout
    assert "상한 120토큰" in process.stdout
