"""공고분석 보고서 실기 확인 결함 4건의 회귀 시험 (2026-12-07).

1. 3줄 요약이 운영 소형 모델에서 항상 문장 틀로 대체되던 문제
   (구조화 출력 경로로 후보 번호 JSON 을 받는다)
2. AI 예측가가 낙찰하한가 미만인데 경고 없이 표시되고 예상 범위가 예측가를
   포함하지 않던 문제
3. 5~95 분위를 '중앙 구간' 으로 부르던 문구
4. PDF 마지막 쪽이 면책 문구만 남던 쪽 낭비

운영 Ollama·DB·네트워크에 닿지 않습니다. 가짜 백엔드와 합성 계약 dict 만
씁니다. 새 심볼은 시험 함수 안에서 import 하므로 기준 코드에서는 수집 오류가
아니라 단언 실패로 떨어집니다.
"""

from __future__ import annotations

import re
from pathlib import Path
from types import SimpleNamespace
from typing import Any

REPORT_TEMPLATE = Path("src/app/templates/bids/notice_report.html")
PDF_MODULE = Path("src/app/services/report/notice_report_pdf.py")
PAGE_RE = re.compile(rb"/Type\s*/Page[^s]")


def _facts() -> dict[str, Any]:
    return {
        "schema": "notice_report_facts.v1",
        "generated_at": "2026-12-07T10:00:00+09:00",
        "data_as_of": "2026-12-07T08:30:00+09:00",
        "notice": {
            "bid_id": 10467107,
            "bid_ntce_no": "R26BK01857212",
            "bid_ntce_ord": "000",
            "bid_ntce_nm": "통영리스타트플랫폼 통합시설관리 위탁 용역",
            "ntce_instt_nm": "경상남도 통영시",
            "dminstt_nm": "경상남도 통영시",
            "category": "Servc",
            "rows": [
                {"label": "공고명", "value_lines": ["통영리스타트플랫폼 통합시설관리 위탁 용역"]},
                {"label": "공고번호", "value_lines": ["R26BK01857212-000"]},
                {"label": "기초금액", "value_lines": ["559,637,000원"]},
            ],
        },
        "evaluation": {
            "rule_name": "적격심사",
            "rule_basis": "지방자치단체 입찰시 낙찰자 결정기준",
            "pass_score": 95.0,
            "lower_limit_rate_percent": 87.745,
            "rows": [{"label": "적용 규칙", "value_lines": ["적격심사"]}],
            "notes": [],
        },
        "prediction": {
            "model_name": "servc_lgbm",
            "fallback_used": False,
            "predicted_rate_percent": 87.7283,
            "ai_price": 490_927_437,
            "base_amount": 559_500_000,
            "lower_limit_rate_percent": 87.745,
            "lower_limit_price": 491_021_020,
            "minimum_bid_price": 491_021_020,
            "below_lower_limit": True,
            "lower_limit_warning": "낙찰하한가 미만 금액은 적격심사에서 낙찰될 수 없습니다.",
            "diff_amount": -93_583,
            "diff_percent_point": -0.0167,
            "interval_low_price": 490_927_437,
            "interval_high_price": 491_418_330,
            "formula_text": ("기준금액 559,500,000원 x AI 예측 낙찰률 87.7283% = 490,927,437원"),
        },
        "distribution": {
            "quantile_percentiles": [5, 10, 25, 50, 75, 90, 95],
            "quantile_rates_percent": [86.7793, 87.0, 87.9, 88.1, 88.6, 89.0, 89.2387],
            "band_low_rate_percent": 86.7793,
            "band_high_rate_percent": 89.2387,
            "sample_count": 412,
            "scope": "institution",
            "scope_name": "경상남도 통영시",
            "window_days": 365,
        },
        "institution_history": {
            "institution_name": "경상남도 통영시",
            "window_years": 3,
            "points": [
                {"date": "2024-01-05", "rate_percent": 87.4},
                {"date": "2025-06-11", "rate_percent": 88.1},
            ],
            "monthly": [{"month": "2025-06", "median_rate_percent": 88.1, "count": 2}],
            "lower_limit_rate_percent": 87.745,
        },
        "competition": {
            "scope": "institution",
            "scope_name": "경상남도 통영시",
            "participant_counts": [3, 4, 5, 3, 4, 6, 2, 4],
            "participant_summary": {"n": 8, "mean": 3.88, "median": 4.0},
            "sajeong_rates_percent": [99.1, 99.5, 100.2, 98.9],
            "sajeong_range": {"low_percent": 98.5, "high_percent": 100.8, "source": "measured"},
        },
        "risk": {
            "rule_version": "risk_v3",
            "items": [{"clause_label": "지체상금률", "value_text": "0.1%", "level": "warn"}],
            "risk_findings": [
                {"clause_label": "지체상금률", "value_text": "0.1%", "level": "warn"}
            ],
            "contract_terms": [],
        },
        "missing": {},
    }


class _StructuredBackend:
    """구조화 출력 포트를 가진 가짜 백엔드입니다. 운영 Ollama 를 부르지 않습니다."""

    def __init__(self, response: str) -> None:
        self.response = response
        self.structured_calls = 0
        self.legacy_calls = 0
        self.last_schema: dict[str, Any] | None = None

    def generate(self, system_prompt: str, messages: list[dict[str, str]]) -> str:
        self.legacy_calls += 1
        return "제공해주신 정보를 바탕으로 설명드리면 다음과 같습니다."

    def generate_structured(
        self,
        system_prompt: str,
        messages: list[dict[str, str]],
        *,
        schema: dict[str, Any] | None = None,
        max_tokens: int | None = None,
    ) -> str:
        self.structured_calls += 1
        self.last_schema = schema
        return self.response


def _heavy_facts() -> dict[str, Any]:
    """실기 공고처럼 절마다 행이 찬 계약 dict 입니다. 쪽 수 판정에 씁니다."""
    facts = _facts()
    facts["notice"]["rows"] = [
        {"label": f"항목 {index}", "value_lines": [f"값 {index} 입니다"]} for index in range(12)
    ]
    facts["evaluation"]["notes"] = ["수기심사는 발주기관 자체 기준이 적용되므로 계산을 차단합니다."]
    facts["risk"]["risk_findings"] = [
        {"clause_label": f"조항 {index}", "value_text": "계약금액의 0.1%입니다", "level": "warn"}
        for index in range(8)
    ]
    facts["risk"]["contract_terms"] = [
        {"clause_label": f"조건 {index}", "value_text": "세부 내용 " * 4, "level": "info"}
        for index in range(4)
    ]
    facts["institution_history"]["points"] = [
        {"date": f"2024-{month:02d}-05", "rate_percent": 90.0 + month / 10}
        for month in range(1, 13)
    ]
    facts["competition"]["participant_counts"] = list(range(1, 21))
    return facts


def test_risk_texts_list_only_displayed_findings() -> None:
    """설명 문장은 화면·PDF 표와 같은 독소조항만 적고 계약 조건 정보는 넣지 않습니다."""
    from src.app.services.report.report_text import section_texts

    facts = _facts()
    facts["risk"]["items"] = [
        {"clause_label": "일방 변경", "value_text": "문구 존재", "level": "high"},
        {"clause_label": "지체상금률", "value_text": "0.1%", "level": "high"},
    ]
    facts["risk"]["risk_findings"] = facts["risk"]["items"][:1]

    joined = " ".join(section_texts(facts)["risk"])

    assert "일방 변경" in joined
    assert "지체상금률" not in joined


def test_ollama_backend_structured_call_sets_json_format() -> None:
    """Ollama 백엔드가 스키마·온도 0·사고 끔으로 구조화 출력을 요청한다."""
    from src.rag.llm import OllamaBackend

    backend = OllamaBackend(
        base_url="http://ollama.test",
        model="gemma4:e2b",
        timeout=1.0,
        keep_alive="30m",
        thinking=True,
    )
    captured: dict[str, Any] = {}

    def fake_post(payload: dict[str, Any]) -> str:
        captured["payload"] = payload
        return '{"picks": [1, 2, 3]}'

    backend._post_chat = fake_post  # type: ignore[method-assign]
    schema = {
        "type": "object",
        "properties": {"picks": {"type": "array", "items": {"type": "integer"}}},
        "required": ["picks"],
    }

    assert hasattr(backend, "generate_structured"), "구조화 출력 경로가 없습니다."
    raw = backend.generate_structured(
        "후보 번호 3개만 고르세요",
        [{"role": "user", "content": "1 예측가"}],
        schema=schema,
        max_tokens=40,
    )

    payload = captured["payload"]
    assert raw == '{"picks": [1, 2, 3]}'
    assert payload["format"] == schema
    assert payload["think"] is False
    assert payload["options"]["temperature"] == 0
    assert payload["options"]["num_predict"] == 40


def test_llm_summary_uses_json_picks_from_structured_backend() -> None:
    """흉내 백엔드가 JSON picks 를 돌려주면 source=llm 이고 그 후보 문장을 쓴다."""
    from src.app.services.report.report_text import llm_summary, summary_candidates

    facts = _facts()
    backend = _StructuredBackend('{"picks": [2, 5, 9]}')
    result = llm_summary(facts, backend)

    candidates = summary_candidates(facts)
    assert result.source == "llm"
    assert result.reason is None
    assert backend.structured_calls == 1
    assert backend.legacy_calls == 0
    assert result.lines == [candidates[1], candidates[4], candidates[8]]
    assert backend.last_schema is not None
    picks = backend.last_schema["properties"]["picks"]
    assert picks["maxItems"] == 3
    assert picks["minItems"] == 3
    assert picks["items"]["maximum"] == len(candidates)
    assert result.input_tokens_est + result.output_tokens_est <= 120


def test_llm_summary_structured_garbage_falls_back_to_template() -> None:
    """구조화 경로가 JSON 이 아닌 출력을 내면 문장 틀로 대체한다."""
    from src.app.services.report.report_text import llm_summary

    backend = _StructuredBackend("후보를 고르면 2, 5, 9 입니다.")
    result = llm_summary(_facts(), backend)

    assert backend.structured_calls == 1
    assert result.source == "template"
    assert result.reason == "invalid_selection"
    assert len(result.lines) == 3


def test_below_lower_limit_prediction_warns_and_interval_contains_price(
    monkeypatch: Any,
) -> None:
    """하한가 미만 예측에는 경고·최소 투찰 금액이 붙고 범위가 예측가를 포함한다."""
    from src.app.services.report import notice_facts

    outcome = SimpleNamespace(predicted_rate=0.875, actual_model="fake_model", fallback_used=False)
    monkeypatch.setattr(notice_facts, "build_serving_features", lambda *_a, **_k: {})
    monkeypatch.setattr(
        notice_facts, "predict_optimal_price_with_provenance", lambda *_a, **_k: outcome
    )
    monkeypatch.setattr(notice_facts, "predict_interval", lambda *_a, **_k: (87.9, 88.2, 0.8))
    monkeypatch.setattr(notice_facts.ModelRegistry, "get_model", staticmethod(lambda _id: None))

    bid = SimpleNamespace(id=10467107, category="Servc")
    section = notice_facts._prediction_section(None, bid, 99_999_999, 88.0)

    assert section.get("ai_price") == 87_499_999, "AI 예측가 값 자체를 바꾸면 안 됩니다."
    assert section.get("below_lower_limit") is True
    assert section.get("minimum_bid_price") == 88_000_000
    assert section.get("lower_limit_price") == 87_999_999
    assert section.get("minimum_bid_price") >= section.get("lower_limit_price")
    assert "낙찰하한가 미만" in (section.get("lower_limit_warning") or "")

    low = section.get("interval_low_price")
    high = section.get("interval_high_price")
    assert low is not None
    assert high is not None
    assert low <= section["ai_price"] <= high, "예상 범위가 예측가를 포함하지 않습니다."


def test_distribution_wording_matches_five_to_ninety_five_percentiles() -> None:
    """5~95 분위는 '대부분 구간' 이고 '중앙 구간' 은 25~75 분위에만 쓴다."""
    from src.app.services.report.report_text import (
        section_texts,
        summary_candidates,
        template_summary,
    )

    facts = _facts()
    texts = section_texts(facts)
    distribution = texts["distribution"]
    assert any("대부분 구간(5~95분위)" in line for line in distribution)
    assert any("중앙 구간(25~75분위)" in line for line in distribution)
    assert not any("중앙 구간" in line for line in distribution if "25~75분위" not in line)

    candidates = summary_candidates(facts)
    assert any("대부분 구간(5~95분위)" in line for line in candidates)
    assert not any("중앙 구간" in candidate for candidate in candidates)

    for line in template_summary(facts):
        assert "중앙 구간" not in line
        assert len(line) <= 50


def test_report_template_renames_prediction_and_shows_warning() -> None:
    """웹 템플릿이 'AI 예측가' 로 표기하고 하한가 경고 블록을 둔다."""
    template = REPORT_TEMPLATE.read_text(encoding="utf-8")

    assert "3. AI 예측가" in template
    assert "AI 추천금액" not in template
    assert "below_lower_limit" in template
    assert "lower_limit_warning" in template
    assert "detail-report-warning" in template


def test_pdf_module_renames_prediction_and_builds_warning() -> None:
    """PDF 표 행 이름과 경고 문장이 웹과 같은 사실을 쓴다."""
    from src.app.services.report import notice_report_pdf

    source = PDF_MODULE.read_text(encoding="utf-8")
    assert '"AI 예측가"' in source
    assert "AI 추천금액" not in source

    builder = getattr(notice_report_pdf, "_lower_limit_warning", None)
    assert callable(builder), "하한가 경고 문장 생성기가 없습니다."
    prediction = _facts()["prediction"]
    warning = builder(prediction)
    assert "낙찰하한가 미만" in warning
    assert "491,021,020원" in warning


def test_pdf_stays_within_three_pages_for_full_notice() -> None:
    """절마다 값이 찬 공고도 면책 문구 때문에 쪽이 늘지 않는다."""
    from src.app.services.report.notice_report_pdf import render_notice_report_pdf

    pdf_bytes = render_notice_report_pdf(
        _heavy_facts(),
        summary_lines=["첫째 요약입니다.", "둘째 요약입니다.", "셋째 요약입니다."],
        font_path=None,
        disclaimer=(
            "이 보고서는 나라장터 공개 데이터와 과거 낙찰 통계를 바탕으로 자동 계산한 "
            "참고 자료입니다. 입찰 참가 판단과 그 결과의 책임은 사용자에게 있습니다."
        ),
    )

    assert pdf_bytes.startswith(b"%PDF-")
    assert b"%%EOF" in pdf_bytes[-2048:]
    assert len(PAGE_RE.findall(pdf_bytes)) <= 3
