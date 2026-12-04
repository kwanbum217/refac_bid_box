"""공고분석 보고서 벡터 차트 시험.

새 모듈의 공개 함수를 시험 함수 안에서 import 합니다. 그래야 기준 코드처럼
모듈이 없을 때도 수집 오류가 아니라 단언 실패로 남습니다. 좌표는 축 눈금
문자열로 역산해 입력 값과 대조합니다.
"""

from __future__ import annotations

import importlib
import re
from types import ModuleType
from typing import Any

from reportlab.graphics.shapes import Circle, Drawing, Rect, String
from reportlab.lib.units import mm

PREDICTION: dict[str, Any] = {
    "model_name": "servc-ensemble",
    "fallback_used": False,
    "predicted_rate_percent": 88.623,
    "ai_price": 181_673_161,
    "base_amount": 205_000_000,
    "lower_limit_rate_percent": 87.995,
    "lower_limit_price": 180_400_000,
    "diff_amount": 1_273_161,
    "diff_percent_point": 0.628,
    "interval_low_price": 178_000_000,
    "interval_high_price": 189_000_000,
    "formula_text": "기초금액 x 예측 낙찰률",
}

DISTRIBUTION: dict[str, Any] = {
    "quantile_percentiles": [
        5,
        10,
        15,
        20,
        25,
        30,
        35,
        40,
        45,
        50,
        55,
        60,
        65,
        70,
        75,
        80,
        85,
        90,
        95,
    ],
    "quantile_rates_percent": [
        84.5,
        85.1,
        85.6,
        86.0,
        86.4,
        86.9,
        87.3,
        87.7,
        88.0,
        88.3,
        88.6,
        88.9,
        89.2,
        89.6,
        90.0,
        90.5,
        91.1,
        91.8,
        92.6,
    ],
    "band_low_rate_percent": 86.4,
    "band_high_rate_percent": 90.0,
    "sample_count": 240,
    "scope": "institution",
    "scope_name": "서울특별시",
    "window_days": 730,
    "lower_limit_rate_percent": 87.995,
}

HISTORY: dict[str, Any] = {
    "institution_name": "서울특별시",
    "window_years": 2,
    "points": [
        {"date": "2024-02-11", "rate_percent": 88.1},
        {"date": "2024-06-20", "rate_percent": 89.7},
        {"date": "2024-11-05", "rate_percent": 87.4},
        {"date": "2025-03-14", "rate_percent": 90.2},
        {"date": "2025-09-01", "rate_percent": 88.9},
        {"date": "2026-01-22", "rate_percent": 89.4},
    ],
    "monthly": [
        {"month": "2024-06", "median_rate_percent": 89.2, "count": 4},
        {"month": "2024-12", "median_rate_percent": 88.4, "count": 5},
        {"month": "2025-06", "median_rate_percent": 89.1, "count": 6},
        {"month": "2025-12", "median_rate_percent": 89.0, "count": 5},
    ],
    "lower_limit_rate_percent": 87.995,
}

COMPETITION: dict[str, Any] = {
    "scope": "region",
    "scope_name": "서울",
    "participant_counts": [2, 3, 3, 4, 4, 4, 5, 5, 6, 7, 8, 12],
    "participant_summary": {"n": 12, "mean": 4.75, "median": 4.0},
    "sajeong_rates_percent": [87.2, 88.0, 90.5, 92.1, 94.4, 96.0, 97.3, 99.1, 101.5, 102.0],
    "sajeong_range": {"low_percent": 87.2, "high_percent": 102.0, "source": "measured"},
}


def _charts() -> ModuleType:
    return importlib.import_module("src.app.services.report.charts")


def _strings(drawing: Drawing) -> list[String]:
    return [shape for shape in drawing.contents if isinstance(shape, String)]


def _circles(drawing: Drawing) -> list[Circle]:
    return [shape for shape in drawing.contents if isinstance(shape, Circle)]


def _texts(drawing: Drawing) -> str:
    return "\n".join(shape.text for shape in _strings(drawing) if isinstance(shape.text, str))


def _interpolate(ticks: list[tuple[float, float]], position: float) -> float:
    (pos_low, value_low), (pos_high, value_high) = ticks[0], ticks[-1]
    return value_low + (position - pos_low) / (pos_high - pos_low) * (value_high - value_low)


def test_price_range_chart_draws_three_amounts() -> None:
    charts = _charts()
    drawing = charts.price_range_chart(PREDICTION)

    assert isinstance(drawing, Drawing)
    assert drawing.width == 170 * mm
    assert 55 * mm <= drawing.height <= 70 * mm
    text = _texts(drawing)
    assert "AI 예측가 181,673,161원" in text
    assert "낙찰하한가 180,400,000원" in text
    assert "기초금액 205,000,000원" in text
    assert "금액(원)" in text
    assert len(_circles(drawing)) == 3
    assert any(
        isinstance(shape, Rect) and shape.fillColor is not None for shape in drawing.contents
    )


def test_price_range_chart_axis_matches_amounts() -> None:
    charts = _charts()
    drawing = charts.price_range_chart(PREDICTION)
    strings = _strings(drawing)

    ticks = [
        (shape.x, float(shape.text.replace(",", "")))
        for shape in strings
        if isinstance(shape.text, str) and re.fullmatch(r"\d{1,3}(?:,\d{3})+", shape.text)
    ]
    ticks.sort()
    assert len(ticks) >= 2
    assert ticks[0][1] <= PREDICTION["interval_low_price"]
    assert ticks[-1][1] >= PREDICTION["base_amount"]

    expected = {
        PREDICTION["ai_price"],
        PREDICTION["base_amount"],
        PREDICTION["lower_limit_price"],
    }
    measured = {
        round(_interpolate(ticks, circle.cx), -3) for circle in _circles(drawing) if circle.r >= 3
    }
    for value in expected:
        assert any(abs(candidate - value) <= value * 0.004 for candidate in measured), (
            value,
            measured,
        )


def test_price_range_chart_missing_values_returns_none() -> None:
    charts = _charts()

    assert charts.price_range_chart(None) is None
    assert charts.price_range_chart({}) is None
    assert charts.price_range_chart({"ai_price": None, "base_amount": 1}) is None


def test_quantile_curve_chart_draws_curve_and_markers() -> None:
    charts = _charts()
    drawing = charts.quantile_curve_chart(DISTRIBUTION, PREDICTION)

    assert isinstance(drawing, Drawing)
    assert 55 * mm <= drawing.height <= 70 * mm
    text = _texts(drawing)
    assert "낙찰하한율 87.995%" in text
    assert "AI 예측 낙찰률 88.623%" in text
    assert "낙찰 가능 구간 25~75%" in text
    assert "표본 240건" in text
    assert "투찰률(%)" in text
    assert len(_circles(drawing)) == len(DISTRIBUTION["quantile_percentiles"])


def test_quantile_curve_chart_percentiles_match_axis() -> None:
    charts = _charts()
    drawing = charts.quantile_curve_chart(DISTRIBUTION, PREDICTION)
    strings = _strings(drawing)

    ticks = sorted(
        (shape.y, float(shape.text))
        for shape in strings
        if isinstance(shape.text, str) and re.fullmatch(r"\d{1,2}", shape.text) and shape.y > 25
    )
    assert len(ticks) == 5
    measured = sorted(round(_interpolate(ticks, circle.cy - 2.5)) for circle in _circles(drawing))
    assert measured == DISTRIBUTION["quantile_percentiles"]


def test_quantile_curve_chart_missing_values_returns_none() -> None:
    charts = _charts()

    assert charts.quantile_curve_chart(None) is None
    assert charts.quantile_curve_chart({}) is None
    assert (
        charts.quantile_curve_chart({"quantile_percentiles": [], "quantile_rates_percent": []})
        is None
    )
    assert (
        charts.quantile_curve_chart({"quantile_percentiles": [5], "quantile_rates_percent": [88.0]})
        is None
    )


def test_institution_trend_chart_draws_points_and_baseline() -> None:
    charts = _charts()
    drawing = charts.institution_trend_chart(HISTORY)

    assert isinstance(drawing, Drawing)
    assert 55 * mm <= drawing.height <= 70 * mm
    text = _texts(drawing)
    assert "발주처 과거 낙찰률 추이" in text
    assert "낙찰하한율 87.995%" in text
    assert "월별 중앙값" in text
    assert "최근 89.400%" in text
    assert len(_circles(drawing)) == len(HISTORY["points"])


def test_institution_trend_chart_rates_match_axis() -> None:
    charts = _charts()
    drawing = charts.institution_trend_chart(HISTORY)
    strings = _strings(drawing)

    ticks = sorted(
        (shape.y, float(shape.text))
        for shape in strings
        if isinstance(shape.text, str) and re.fullmatch(r"\d+\.\d{2}", shape.text) and shape.y < 160
    )
    assert len(ticks) >= 2
    measured = [_interpolate(ticks, circle.cy - 2.5) for circle in _circles(drawing)]
    expected = [point["rate_percent"] for point in HISTORY["points"]]
    for rate in expected:
        assert any(abs(candidate - rate) < 0.05 for candidate in measured), (rate, measured)


def test_institution_trend_chart_missing_values_returns_none() -> None:
    charts = _charts()

    assert charts.institution_trend_chart(None) is None
    assert charts.institution_trend_chart({}) is None
    assert charts.institution_trend_chart({"points": []}) is None
    assert (
        charts.institution_trend_chart({"points": [{"date": "잘못된 날짜", "rate_percent": 90.0}]})
        is None
    )


def test_competition_chart_draws_two_panels() -> None:
    charts = _charts()
    drawing = charts.competition_chart(COMPETITION)

    assert isinstance(drawing, Drawing)
    assert 55 * mm <= drawing.height <= 70 * mm
    text = _texts(drawing)
    assert "참가업체 수 분포" in text
    assert "사정률 분포" in text
    assert "표본 12건" in text
    assert "표본 10건" in text
    assert "참가업체 수" in text
    assert "사정률(%)" in text

    bars = [
        shape
        for shape in drawing.contents
        if isinstance(shape, Rect) and shape.width > 4 and shape.height > 0
    ]
    assert 1 < len(bars) <= 24
    bottoms = {round(bar.y, 3) for bar in bars}
    assert bottoms == {42.0}


def test_competition_chart_missing_values_returns_none() -> None:
    charts = _charts()

    assert charts.competition_chart(None) is None
    assert charts.competition_chart({}) is None
    assert charts.competition_chart({"participant_counts": [], "sajeong_rates_percent": []}) is None


def test_drawing_to_svg_contains_labels_and_numbers() -> None:
    charts = _charts()
    drawing = charts.price_range_chart(PREDICTION)

    svg = charts.drawing_to_svg(drawing)

    assert isinstance(svg, str)
    assert svg.startswith("<?xml")
    assert "<svg" in svg
    assert "AI 예측가" in svg
    assert "낙찰하한가" in svg
    assert "181,673,161원" in svg
    assert "205,000,000" in svg


def test_svg_export_works_for_every_chart() -> None:
    charts = _charts()
    drawings = [
        charts.price_range_chart(PREDICTION),
        charts.quantile_curve_chart(DISTRIBUTION, PREDICTION),
        charts.institution_trend_chart(HISTORY),
        charts.competition_chart(COMPETITION),
    ]

    for drawing in drawings:
        svg = charts.drawing_to_svg(drawing)
        assert "<svg" in svg
        assert "Helvetica" in svg or "ReportChart" in svg


def _string_span(shape: String) -> tuple[float, float]:
    width = float(shape.fontSize or 0) * len(str(shape.text)) * 0.6
    anchor = getattr(shape, "textAnchor", "start") or "start"
    if anchor == "end":
        return shape.x - width, shape.x
    if anchor == "middle":
        return shape.x - width / 2, shape.x + width / 2
    return shape.x, shape.x + width


def _assert_texts_do_not_overlap(drawing: Drawing) -> None:
    strings = _strings(drawing)
    for index, first in enumerate(strings):
        for second in strings[index + 1 :]:
            if abs(first.y - second.y) > 2:
                continue
            left_a, right_a = _string_span(first)
            left_b, right_b = _string_span(second)
            assert left_a >= right_b or left_b >= right_a, (
                first.text,
                second.text,
                (first.x, first.y),
                (second.x, second.y),
            )


def test_no_chart_draws_overlapping_text() -> None:
    charts = _charts()
    price_inputs = [
        PREDICTION,
        {**PREDICTION, "ai_price": 205_000_000, "lower_limit_price": 203_000_000},
        {
            "ai_price": 100_000_000,
            "base_amount": 120_000_000,
            "lower_limit_price": 95_000_000,
            "interval_low_price": 98_000_000,
            "interval_high_price": 102_000_000,
        },
    ]
    quantile_inputs = [
        (DISTRIBUTION, PREDICTION),
        (
            {
                **DISTRIBUTION,
                "sample_count": 12345,
                "quantile_rates_percent": [
                    value + 1.0 for value in DISTRIBUTION["quantile_rates_percent"]
                ],
            },
            {**PREDICTION, "predicted_rate_percent": 92.123},
        ),
        (
            {
                **DISTRIBUTION,
                "sample_count": 7,
                "scope_name": "",
                "window_days": None,
            },
            None,
        ),
    ]
    history_inputs = [
        HISTORY,
        {
            **HISTORY,
            "institution_name": "아주 긴 발주처 이름을 가진 기관",
            "points": HISTORY["points"] + [{"date": "2026-03-02", "rate_percent": 91.2}],
        },
        {
            "institution_name": "부산광역시",
            "points": [
                {"date": "2024-01-05", "rate_percent": 88.0},
                {"date": "2025-06-05", "rate_percent": 89.0},
            ],
            "monthly": [],
            "lower_limit_rate_percent": 87.995,
        },
    ]
    competition_inputs = [
        COMPETITION,
        {
            **COMPETITION,
            "participant_counts": [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14],
            "sajeong_rates_percent": [86.5, 88.4, 91.2, 94.8, 97.5, 100.2, 103.1],
        },
        {
            "scope_name": "전국",
            "participant_counts": [4],
            "participant_summary": {"mean": 4.0, "median": 4.0},
            "sajeong_rates_percent": [90.0],
            "sajeong_range": {"low_percent": 90.0, "high_percent": 90.0},
        },
    ]

    drawings = (
        [charts.price_range_chart(value) for value in price_inputs]
        + [
            charts.quantile_curve_chart(distribution, prediction)
            for distribution, prediction in quantile_inputs
        ]
        + [charts.institution_trend_chart(value) for value in history_inputs]
        + [charts.competition_chart(value) for value in competition_inputs]
    )

    for drawing in drawings:
        assert isinstance(drawing, Drawing)
        _assert_texts_do_not_overlap(drawing)


def test_missing_korean_font_falls_back_without_error(monkeypatch: Any, tmp_path: Any) -> None:
    charts = _charts()
    monkeypatch.delenv(charts.FONT_ENV_VAR, raising=False)
    monkeypatch.setattr(charts, "DEFAULT_FONT_PATH", tmp_path / "NanumGothic-Regular.ttf")

    drawing = charts.price_range_chart(PREDICTION)

    assert isinstance(drawing, Drawing)
    assert {shape.fontName for shape in _strings(drawing)} == {"Helvetica"}
    assert "AI 예측가 181,673,161원" in _texts(drawing)
