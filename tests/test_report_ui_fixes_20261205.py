"""공고분석 보고서·공고 상세 화면 결함 회귀 시험.

2026-12-05 운영 화면(1440px) 점검에서 나온 결함을 고정합니다.

1. 낙찰 예상금액 범위 차트의 금액 라벨이 viewBox 밖으로 잘리던 문제
2. 보고서 상단과 1장이 같은 공고 정보 표를 두 번 찍던 문제
3. 심사 메모가 두 번 찍히고 마침표가 두 번 붙던 문제
4. 경쟁 강도 차트 제목이 위로 잘리고 x축 구간 라벨이 겹치던 문제
5. 발주처 추이 차트의 '최근' 라벨과 '낙찰하한율' 라벨이 겹치던 문제
6. 독소조항 값이 `1096days` 처럼 영어 단위로 찍히던 문제
7. 생성 시각이 ISO 문자열 그대로 찍히던 문제
8. 상세 분위 곡선의 세로선 라벨이 서로 겹치던 문제

새 심볼은 시험 함수 안에서 import 합니다.
"""

from __future__ import annotations

import importlib
import re
from itertools import pairwise
from pathlib import Path
from types import ModuleType
from typing import Any

REPORT_TEMPLATE = Path("src/app/templates/bids/notice_report.html")
QUANTILE_SCRIPT = Path("src/app/static/js/bid-quantile-curve.js")

PREDICTION: dict[str, Any] = {
    "ai_price": 181_673_161,
    "base_amount": 206_438_760,
    "lower_limit_price": 181_585_602,
    "lower_limit_rate_percent": 87.995,
    "interval_low_price": 180_987_654,
    "interval_high_price": 182_345_678,
    "predicted_rate_percent": 88.0374,
}

DISTRIBUTION: dict[str, Any] = {
    "quantile_percentiles": [5, 10, 25, 50, 75, 90, 95],
    "quantile_rates_percent": [86.1, 86.5, 87.2, 88.0, 88.6, 89.1, 89.5],
    "band_low_rate_percent": 87.2,
    "band_high_rate_percent": 88.6,
    "sample_count": 412,
    "scope": "institution",
    "scope_name": "서울특별시",
    "window_days": 365,
}

HISTORY: dict[str, Any] = {
    "institution_name": "서울특별시",
    "window_years": 3,
    "lower_limit_rate_percent": 87.9,
    "points": [
        {"date": "2024-01-05", "rate_percent": 87.4},
        {"date": "2024-02-12", "rate_percent": 88.9},
        {"date": "2024-03-20", "rate_percent": 87.2},
        {"date": "2024-05-02", "rate_percent": 89.3},
        {"date": "2024-06-18", "rate_percent": 87.9},
    ],
}

# 사정률 표본을 촘촘히 넣어 구간 라벨이 좁은 칸에 겹치는 상황을 만듭니다.
COMPETITION: dict[str, Any] = {
    "participant_counts": [2, 3, 3, 4, 4, 4, 5, 5, 6, 7, 8, 12],
    "participant_summary": {"n": 12, "mean": 4.75, "median": 4.0},
    "sajeong_rates_percent": [95.0 + 0.31 * index for index in range(64)],
    "sajeong_range": {"low_percent": 95.0, "high_percent": 114.5},
}

TEXT_RE = re.compile(r"<text\b([^>]*)>([^<]*)</text>")
VIEWBOX_RE = re.compile(r'viewBox="0 0 ([\d.]+) ([\d.]+)"')
SIZE_RE = re.compile(r"font-size:\s*([\d.]+)px")


def _charts() -> ModuleType:
    return importlib.import_module("src.app.services.report.charts")


def _estimate_width(text: str, size: float) -> float:
    """SVG 텍스트 폭을 대략 계산합니다. 한글은 1em, 나머지는 0.56em 으로 봅니다."""
    width = 0.0
    for char in text:
        width += size if ord(char) > 0x2000 else size * 0.56
    return width


def _svg_texts(svg: str) -> tuple[float, float, list[tuple[str, float, float, float, float]]]:
    """SVG 문자열에서 (viewBox 폭, 높이, [(문장, x, y, 글자크기, 추정폭)]) 를 뽑습니다."""
    box = VIEWBOX_RE.search(svg)
    assert box is not None, "SVG 에 viewBox 가 없습니다."
    view_width, view_height = float(box.group(1)), float(box.group(2))
    items: list[tuple[str, float, float, float, float]] = []
    for attrs, body in TEXT_RE.findall(svg):
        x_match = re.search(r'\bx="(-?[\d.]+)"', attrs)
        y_match = re.search(r'\by="(-?[\d.]+)"', attrs)
        size_match = SIZE_RE.search(attrs)
        if x_match is None or y_match is None or size_match is None:
            raise AssertionError(f"SVG text 속성을 해석하지 못했습니다: {attrs}")
        text = body.strip()
        size = float(size_match.group(1))
        items.append(
            (
                text,
                float(x_match.group(1)),
                float(y_match.group(1)),
                size,
                _estimate_width(text, size),
            )
        )
    return view_width, view_height, items


def test_price_chart_amount_labels_stay_inside_viewbox() -> None:
    charts = _charts()
    svg = charts.drawing_to_svg(charts.price_range_chart(PREDICTION))

    view_width, _, items = _svg_texts(svg)
    for text, x, _y, _size, width in items:
        assert x >= -0.5, f"왼쪽으로 넘친 라벨: {text} x={x}"
        assert x + width <= view_width + 1.5, f"오른쪽으로 넘친 라벨: {text}"

    base_label = next(item for item in items if item[0].startswith("기초금액"))
    assert base_label[1] + base_label[4] <= view_width + 1.5
    assert any(item[0].startswith("낙찰하한가") for item in items)


def test_competition_chart_titles_sit_inside_drawing() -> None:
    charts = _charts()
    svg = charts.drawing_to_svg(charts.competition_chart(COMPETITION))

    _, view_height, items = _svg_texts(svg)
    titles = [item for item in items if item[0] in {"참가업체 수 분포", "사정률 분포"}]
    assert len(titles) == 2
    for text, _x, y, size, _width in titles:
        assert view_height - y >= size + 6, f"제목이 위쪽에 너무 붙었습니다: {text}"


def test_competition_chart_axis_labels_do_not_overlap() -> None:
    charts = _charts()
    svg = charts.drawing_to_svg(charts.competition_chart(COMPETITION))

    _, _, items = _svg_texts(svg)
    bottom = 42.0
    labels = sorted(
        (item for item in items if abs(item[2] - (bottom - 12)) < 0.6),
        key=lambda item: item[1],
    )
    assert len(labels) >= 3, "막대 구간 라벨이 너무 적습니다."
    for left, right in pairwise(labels):
        gap = right[1] - (left[1] + left[4])
        assert gap > -1.0, f"구간 라벨이 겹칩니다: {left[0]} / {right[0]}"


def test_institution_chart_recent_label_avoids_lower_limit_label() -> None:
    charts = _charts()
    svg = charts.drawing_to_svg(charts.institution_trend_chart(HISTORY))

    _, _, items = _svg_texts(svg)
    recent = next(item for item in items if item[0].startswith("최근 "))
    lwlt = next(item for item in items if item[0].startswith("낙찰하한율 "))

    gap = abs(recent[2] - lwlt[2])
    assert gap >= 10.0, f"'최근' 라벨과 '낙찰하한율' 라벨이 겹칩니다: {gap:.1f}"


def _institution_label_ys(history: dict[str, Any]) -> tuple[float, float]:
    charts = _charts()
    svg = charts.drawing_to_svg(charts.institution_trend_chart(history))
    _, _, items = _svg_texts(svg)
    recent = next(item for item in items if item[0].startswith("최근 "))
    lwlt = next(item for item in items if item[0].startswith("낙찰하한율 "))
    return recent[2], lwlt[2]


def test_institution_chart_label_gap_holds_at_plot_edges() -> None:
    """상단·하단 경계와 같은 값에서도 두 라벨 간격이 유지되고 plot 안에 남습니다."""
    charts = _charts()
    plot_bottom = 40.0
    plot_top = charts.CHART_HEIGHT - charts.TITLE_TOP_GAP - 25
    cases: dict[str, list[dict[str, Any]]] = {
        "상단 경계": [
            {"date": "2024-01-05", "rate_percent": 89.0},
            {"date": "2024-06-18", "rate_percent": 90.0},
        ],
        "하단 경계": [
            {"date": "2024-01-05", "rate_percent": 91.0},
            {"date": "2024-06-18", "rate_percent": 90.0},
        ],
        "같은 값": [
            {"date": "2024-01-05", "rate_percent": 90.0},
            {"date": "2024-06-18", "rate_percent": 90.0},
        ],
    }
    for name, points in cases.items():
        history = {
            "institution_name": "서울특별시",
            "window_years": 3,
            "lower_limit_rate_percent": 90.0,
            "points": points,
        }
        recent_y, lwlt_y = _institution_label_ys(history)
        gap = abs(recent_y - lwlt_y)
        assert gap >= charts.LABEL_LINE_GAP - 0.01, (
            f"{name} 에서 라벨 간격이 좁아집니다: {gap:.2f}px"
        )
        for label, y in (("최근", recent_y), ("낙찰하한율", lwlt_y)):
            assert plot_bottom <= y <= plot_top, (
                f"{name} 에서 {label} 라벨이 plot 영역을 벗어납니다: y={y:.2f}"
            )


def test_distribution_chart_keeps_labels_inside_viewbox() -> None:
    charts = _charts()
    svg = charts.drawing_to_svg(charts.quantile_curve_chart(DISTRIBUTION, PREDICTION))

    view_width, _, items = _svg_texts(svg)
    for text, x, _y, _size, width in items:
        assert x >= -0.5, f"왼쪽으로 넘친 라벨: {text}"
        assert x + width <= view_width + 1.5, f"오른쪽으로 넘친 라벨: {text}"


class _Finding:
    """위험 판정 객체 대역입니다. `_risk_item` 이 쓰는 필드만 가집니다."""

    def __init__(self, *, clause: str, value: Any, unit: str, quote: str = "") -> None:
        self.clause = clause
        self.value = value
        self.unit = unit
        self.quote = quote
        self.level = "info"
        self.rule_version = "v1"


def test_risk_value_text_uses_korean_units() -> None:
    notice_facts = importlib.import_module("src.app.services.report.notice_facts")

    days = notice_facts._risk_item(_Finding(clause="contract_period", value=1096, unit="days"))
    assert days["value_text"] == "1,096일"

    months = notice_facts._risk_item(_Finding(clause="defect_period", value=24, unit="months"))
    assert months["value_text"] == "24개월"

    rate = notice_facts._risk_item(
        _Finding(clause="delay_penalty", value=1.5, unit="per_mille_per_day")
    )
    assert rate["value_text"] == "1.5‰/일"

    for item in (days, months, rate):
        assert "days" not in item["value_text"]
        assert "months" not in item["value_text"]


def test_evaluation_notes_are_not_duplicated_in_section_text() -> None:
    report_text = importlib.import_module("src.app.services.report.report_text")
    note = "적격심사제-관리규정외 수기심사는 발주기관 자체 기준이 적용되므로 계산을 차단합니다."
    facts: dict[str, Any] = {
        "evaluation": {
            "rule_name": "적격심사",
            "rule_basis": "지방자치단체 입찰시 낙찰자 결정기준",
            "pass_score": 95.0,
            "lower_limit_rate_percent": 87.995,
            "rows": [],
            "notes": [note],
        }
    }

    texts = report_text.section_texts(facts)

    joined = " ".join(texts["evaluation"])
    assert note.removesuffix(".") not in joined, "심사 메모가 본문 문장에도 들어갔습니다."
    assert ".." not in joined


def test_report_template_prints_notice_rows_once() -> None:
    template = REPORT_TEMPLATE.read_text(encoding="utf-8")

    header = template.split("</header>", 1)[0]
    assert "facts.notice.rows" not in header, "상단 머리말이 공고 정보 표를 또 찍습니다."
    assert template.count("{% for row in facts.notice.rows %}") == 1
    assert "detail-report-meta" not in template
    assert template.count("{% for note in facts.evaluation.notes %}") == 1


def test_report_template_formats_timestamps_for_display() -> None:
    template = REPORT_TEMPLATE.read_text(encoding="utf-8")

    assert "stamp(generated_at)" in template
    assert "stamp(data_as_of)" in template
    footer = template.split("detail-report-footer", 1)[1]
    assert "{{ generated_at }}" not in footer
    assert 'T" ' not in footer


def test_pdf_timestamp_helper_formats_iso_values() -> None:
    notice_report_pdf = importlib.import_module("src.app.services.report.notice_report_pdf")

    assert notice_report_pdf._stamp("2026-12-05T22:34:56") == "2026-12-05 22:34"
    assert notice_report_pdf._stamp("2026-12-05T22:34:56+09:00") == "2026-12-05 22:34"
    assert notice_report_pdf._stamp("2026-12-01T08:10:12Z") == "2026-12-01 08:10"
    assert notice_report_pdf._stamp(None) == "-"
    assert notice_report_pdf._stamp("-") == "-"


def test_quantile_script_places_every_label_through_one_occupancy_list() -> None:
    script = QUANTILE_SCRIPT.read_text(encoding="utf-8")

    assert "placeLabel(" in script
    assert "* 0.62" not in script, "내 추천 라벨이 고정 높이에 놓여 다른 라벨과 겹칩니다."

    band_block = script.split("label.kind === 'band'")[1].split("return;", 1)[0]
    assert "placeLabel(" in band_block, "띠 라벨이 줄 점유 목록에 들어가지 않습니다."

    mine_block = script.split("label.kind === 'mine'")[1].split("return;", 1)[0]
    assert "placeLabel(" in mine_block, "내 추천 라벨이 줄 점유 목록을 쓰지 않습니다."
