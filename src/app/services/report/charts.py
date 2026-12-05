"""공고분석 보고서용 벡터 차트 4종.

같은 `reportlab.graphics.shapes.Drawing` 을 PDF 캔버스에 그대로 넣고
`drawing_to_svg` 로 웹 화면용 SVG 문자열로도 내보냅니다. 입력은
`notice_report_facts.v1` 계약의 해당 절 dict 이며, 값이 비면 None 을
돌려주어 호출부가 그래프를 생략할 수 있게 합니다.

좌표는 reportlab 기본 규약대로 왼쪽 아래가 원점입니다. 축 범위는 데이터
최소·최대에 3% 여백을 두며 0 부터 강제로 시작하지 않습니다. 단, 막대
분포의 세로축만 0 부터 시작합니다.
"""

from __future__ import annotations

import math
import os
from collections.abc import Mapping, Sequence
from datetime import date
from pathlib import Path
from typing import Any

from reportlab.graphics import renderSVG
from reportlab.graphics.shapes import Circle, Drawing, Line, PolyLine, Rect, String
from reportlab.lib import colors
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont

from src.app.core.config import PROJECT_ROOT

CHART_WIDTH = 170 * mm
CHART_HEIGHT = 62 * mm
PRICE_CHART_HEIGHT = 60 * mm
COMPETITION_CHART_HEIGHT = 64 * mm

FONT_ENV_VAR = "COPILOT_PDF_FONT_PATH"
DEFAULT_FONT_PATH = PROJECT_ROOT / "data" / "fonts" / "NanumGothic-Regular.ttf"
FALLBACK_FONT = "Helvetica"

BLUE = colors.HexColor("#1d4ed8")
BLUE_DARK = colors.HexColor("#1e3a8a")
BLUE_SOFT = colors.HexColor("#dbeafe")
BLUE_LINE = colors.HexColor("#93c5fd")
RED = colors.HexColor("#dc2626")
GRAY = colors.HexColor("#4b5563")
GRAY_LIGHT = colors.HexColor("#9ca3af")
GRAY_SOFT = colors.HexColor("#e5e7eb")
INK = colors.HexColor("#111827")
WHITE = colors.white

TICK_SIZE = 7.5
LABEL_SIZE = 8.0
TITLE_SIZE = 10.5
SMALL_SIZE = 7.0

# 제목 기준선을 그림 위쪽에서 이만큼 내립니다. 브라우저가 SVG 상단에서 글자
# 위쪽을 잘라 그리는 경우가 있어 글자 높이보다 넉넉한 여백을 둡니다.
TITLE_TOP_GAP = 20
# 라벨끼리 겹칠 때 한 줄 밀어내는 간격입니다.
LABEL_LINE_GAP = 11

_FONT_CACHE: dict[str, str] = {}


def price_range_chart(prediction: Mapping[str, Any] | None) -> Drawing | None:
    """낙찰하한가·기초금액 축 위에 AI 예측가를 찍는 가로 막대 차트."""
    data = _mapping(prediction)
    if data is None:
        return None
    ai_price = _num(data.get("ai_price"))
    if ai_price is None:
        return None

    base_amount = _num(data.get("base_amount"))
    lower_limit = _num(data.get("lower_limit_price"))
    interval_low = _num(data.get("interval_low_price"))
    interval_high = _num(data.get("interval_high_price"))

    values = [
        v
        for v in (ai_price, base_amount, lower_limit, interval_low, interval_high)
        if v is not None
    ]
    low, high = _padded_range(values)
    font = _font_name()

    drawing = Drawing(CHART_WIDTH, PRICE_CHART_HEIGHT)
    plot_left = 22 * mm
    plot_right = CHART_WIDTH - 18 * mm
    axis_y = 38
    band_y = 105
    band_h = 15
    dot_radius = 4.0

    _text(
        drawing,
        plot_left,
        PRICE_CHART_HEIGHT - TITLE_TOP_GAP,
        "낙찰 예상금액 범위",
        font=font,
        size=TITLE_SIZE,
        color=INK,
    )
    _text(
        drawing,
        plot_right,
        PRICE_CHART_HEIGHT - TITLE_TOP_GAP,
        "단위: 원",
        font=font,
        size=SMALL_SIZE,
        color=GRAY_LIGHT,
        anchor="end",
    )

    if interval_low is not None and interval_high is not None and interval_high > interval_low:
        x0 = _scale(interval_low, low, high, plot_left, plot_right)
        x1 = _scale(interval_high, low, high, plot_left, plot_right)
        drawing.add(
            Rect(
                x0,
                band_y - band_h / 2,
                max(x1 - x0, 1.0),
                band_h,
                fillColor=BLUE_SOFT,
                strokeColor=None,
            )
        )
        _text(
            drawing,
            (x0 + x1) / 2,
            band_y + band_h / 2 + 5,
            "AI 예측 오차 범위",
            font=font,
            size=SMALL_SIZE,
            color=GRAY,
            anchor="middle",
        )

    drawing.add(
        Line(plot_left, axis_y, plot_right, axis_y, strokeColor=GRAY_LIGHT, strokeWidth=0.8)
    )
    for index in range(4):
        ratio = index / 3
        value = low + (high - low) * ratio
        x = plot_left + (plot_right - plot_left) * ratio
        drawing.add(Line(x, axis_y, x, axis_y - 4, strokeColor=GRAY_LIGHT, strokeWidth=0.8))
        _text(
            drawing,
            x,
            axis_y - 14,
            f"{value:,.0f}",
            font=font,
            size=TICK_SIZE,
            color=GRAY,
            anchor="middle",
        )
    _text(drawing, plot_right, 14, "금액(원)", font=font, size=SMALL_SIZE, color=GRAY, anchor="end")

    points: list[tuple[str, float, colors.Color]] = [("AI 예측가", ai_price, RED)]
    if lower_limit is not None:
        points.append(("낙찰하한가", lower_limit, BLUE))
    if base_amount is not None:
        points.append(("기초금액", base_amount, GRAY_LIGHT))

    for label, value, color in points:
        x = _scale(value, low, high, plot_left, plot_right)
        radius = 5.0 if label == "AI 예측가" else dot_radius
        drawing.add(Circle(x, band_y, radius, fillColor=color, strokeColor=WHITE, strokeWidth=1.0))
        if label == "AI 예측가":
            _amount_label(
                drawing,
                f"{label} {_amount(value)}",
                x,
                band_y + 24,
                font,
                color,
                anchor="middle",
                size=LABEL_SIZE + 0.5,
                plot_left=plot_left,
                plot_right=plot_right,
            )
        elif label == "낙찰하한가":
            _amount_label(
                drawing,
                f"{label} {_amount(value)}",
                x - 6,
                band_y - 26,
                font,
                color,
                anchor="end",
                size=LABEL_SIZE,
                plot_left=plot_left,
                plot_right=plot_right,
            )
        else:
            below_y = band_y - 26
            if lower_limit is not None:
                lower_x = _scale(lower_limit, low, high, plot_left, plot_right)
                gap = x - lower_x
                if (
                    gap
                    < _text_width("낙찰하한가 " + _amount(lower_limit), font, LABEL_SIZE) * 0.55
                    + 14
                ):
                    below_y = band_y - 40
            text = f"{label} {_amount(value)}"
            width = _text_width(text, font, LABEL_SIZE)
            if x + 6 + width > plot_right:
                label_x, anchor = x - 6, "end"
            else:
                label_x, anchor = x + 6, "start"
            _amount_label(
                drawing,
                text,
                label_x,
                below_y,
                font,
                color,
                anchor=anchor,
                size=LABEL_SIZE,
                plot_left=plot_left,
                plot_right=plot_right,
            )

    return drawing


def quantile_curve_chart(
    distribution: Mapping[str, Any] | None,
    prediction: Mapping[str, Any] | None = None,
) -> Drawing | None:
    """가로 투찰률, 세로 분위의 과거 낙찰 분위 곡선."""
    data = _mapping(distribution)
    if data is None:
        return None
    percentiles = [_num(v) for v in _seq(data.get("quantile_percentiles"))]
    rates = [_num(v) for v in _seq(data.get("quantile_rates_percent"))]
    pairs = [
        (p, r) for p, r in zip(percentiles, rates, strict=False) if p is not None and r is not None
    ]
    if len(pairs) < 2:
        return None
    pairs.sort(key=lambda item: item[0])

    band_low = _num(data.get("band_low_rate_percent"))
    band_high = _num(data.get("band_high_rate_percent"))
    predicted = _mapping(prediction)
    predicted_rate = _num(predicted.get("predicted_rate_percent")) if predicted else None
    lower_limit_rate = _num(data.get("lower_limit_rate_percent"))
    if lower_limit_rate is None and predicted is not None:
        lower_limit_rate = _num(predicted.get("lower_limit_rate_percent"))

    rate_values = [rate for _, rate in pairs]
    for extra in (band_low, band_high, predicted_rate, lower_limit_rate):
        if extra is not None:
            rate_values.append(extra)
    x_low, x_high = _padded_range(rate_values)
    y_low, y_high = 5.0, 95.0
    font = _font_name()

    drawing = Drawing(CHART_WIDTH, CHART_HEIGHT)
    plot_left = 14 * mm
    plot_right = CHART_WIDTH - 10 * mm
    plot_bottom = 40
    plot_top = CHART_HEIGHT - TITLE_TOP_GAP - 21

    def y_of(percentile: float) -> float:
        return _scale(percentile, y_low, y_high, plot_bottom, plot_top)

    _text(
        drawing,
        plot_left,
        CHART_HEIGHT - TITLE_TOP_GAP,
        "과거 낙찰 분위 곡선",
        font=font,
        size=TITLE_SIZE,
        color=INK,
    )
    scope_name = str(data.get("scope_name") or "").strip()
    window_days = _num(data.get("window_days"))
    subtitle_parts = [
        part for part in (scope_name, f"최근 {window_days:.0f}일" if window_days else "") if part
    ]
    if subtitle_parts:
        _text(
            drawing,
            plot_right,
            CHART_HEIGHT - TITLE_TOP_GAP,
            " · ".join(subtitle_parts),
            font=font,
            size=SMALL_SIZE,
            color=GRAY_LIGHT,
            anchor="end",
        )

    band_top = y_of(75)
    band_bottom = y_of(25)
    drawing.add(
        Rect(
            plot_left,
            band_bottom,
            plot_right - plot_left,
            band_top - band_bottom,
            fillColor=BLUE_SOFT,
            strokeColor=None,
        )
    )
    _text(
        drawing,
        plot_left + 6,
        band_top - 10,
        "낙찰 가능 구간 25~75%",
        font=font,
        size=SMALL_SIZE,
        color=GRAY,
    )

    for tick_percentile in (5, 25, 50, 75, 95):
        y = y_of(tick_percentile)
        drawing.add(Line(plot_left, y, plot_right, y, strokeColor=GRAY_SOFT, strokeWidth=0.6))
        _text(
            drawing,
            plot_left - 5,
            y - 2.5,
            f"{tick_percentile}",
            font=font,
            size=TICK_SIZE,
            color=GRAY,
            anchor="end",
        )
    _text(drawing, 8, plot_top + 4, "분위", font=font, size=SMALL_SIZE, color=GRAY)
    _text(
        drawing, plot_right, 14, "투찰률(%)", font=font, size=SMALL_SIZE, color=GRAY, anchor="end"
    )

    for index in range(4):
        ratio = index / 3
        value = x_low + (x_high - x_low) * ratio
        x = plot_left + (plot_right - plot_left) * ratio
        drawing.add(
            Line(x, plot_bottom, x, plot_bottom - 4, strokeColor=GRAY_LIGHT, strokeWidth=0.8)
        )
        _text(
            drawing,
            x,
            plot_bottom - 14,
            f"{value:.3f}",
            font=font,
            size=TICK_SIZE,
            color=GRAY,
            anchor="middle",
        )

    drawing.add(
        Line(
            plot_left, plot_bottom, plot_right, plot_bottom, strokeColor=GRAY_LIGHT, strokeWidth=0.8
        )
    )
    drawing.add(
        Line(plot_left, plot_bottom, plot_left, plot_top, strokeColor=GRAY_LIGHT, strokeWidth=0.8)
    )

    curve_points: list[float] = []
    for percentile, rate in pairs:
        curve_points.extend([_scale(rate, x_low, x_high, plot_left, plot_right), y_of(percentile)])
    drawing.add(PolyLine(curve_points, strokeColor=BLUE, strokeWidth=1.8, strokeLineJoin=1))
    for percentile, rate in pairs:
        drawing.add(
            Circle(
                _scale(rate, x_low, x_high, plot_left, plot_right),
                y_of(percentile),
                2.2,
                fillColor=BLUE,
                strokeColor=None,
            )
        )
    if band_low is not None and band_high is not None:
        for value in (band_low, band_high):
            x = _scale(value, x_low, x_high, plot_left, plot_right)
            drawing.add(
                Line(
                    x,
                    plot_bottom,
                    x,
                    plot_top,
                    strokeColor=BLUE_LINE,
                    strokeWidth=1.0,
                    strokeDashArray=[3, 2],
                )
            )

    marker_rows = (plot_top - 10, plot_top - 24)
    markers = [
        ("낙찰하한율", lower_limit_rate, GRAY),
        ("AI 예측 낙찰률", predicted_rate, RED),
    ]
    present_markers = [
        (label, value, color) for label, value, color in markers if value is not None
    ]
    marker_positions: list[float] = []
    for label, value, color in present_markers:
        assert value is not None
        x = _scale(value, x_low, x_high, plot_left, plot_right)
        drawing.add(
            Line(
                x,
                plot_bottom,
                x,
                plot_top,
                strokeColor=color,
                strokeWidth=1.1,
                strokeDashArray=[4, 3],
            )
        )
        anchor = "start"
        label_x = x + 4
        if label_x + _text_width(f"{label} {_rate(value)}", font, SMALL_SIZE) > plot_right:
            anchor = "end"
            label_x = x - 4
        row = 0
        if any(abs(x - other) < 70 for other in marker_positions):
            row = 1
        marker_positions.append(x)
        _text(
            drawing,
            label_x,
            marker_rows[row],
            f"{label} {_rate(value)}",
            font=font,
            size=SMALL_SIZE,
            color=color,
            anchor=anchor,
        )

    sample_count = _num(data.get("sample_count"))
    if sample_count is not None:
        _text(
            drawing,
            plot_left,
            14,
            f"표본 {sample_count:,.0f}건",
            font=font,
            size=SMALL_SIZE,
            color=GRAY_LIGHT,
            anchor="start",
        )

    return drawing


def institution_trend_chart(history: Mapping[str, Any] | None) -> Drawing | None:
    """발주처의 날짜별 낙찰률 점과 월별 중앙값 선."""
    data = _mapping(history)
    if data is None:
        return None
    raw_points = _seq(data.get("points"))
    points: list[tuple[date, float]] = []
    for item in raw_points:
        entry = _mapping(item)
        if entry is None:
            continue
        parsed = _parse_date(entry.get("date"))
        rate = _num(entry.get("rate_percent"))
        if parsed is not None and rate is not None:
            points.append((parsed, rate))
    if not points:
        return None
    points.sort(key=lambda item: item[0])

    monthly: list[tuple[date, float]] = []
    for item in _seq(data.get("monthly")):
        entry = _mapping(item)
        if entry is None:
            continue
        parsed = _parse_month(entry.get("month"))
        median = _num(entry.get("median_rate_percent"))
        if parsed is not None and median is not None:
            monthly.append((parsed, median))
    monthly.sort(key=lambda item: item[0])

    lower_limit = _num(data.get("lower_limit_rate_percent"))
    all_rates = [rate for _, rate in points] + [rate for _, rate in monthly]
    if lower_limit is not None:
        all_rates.append(lower_limit)
    y_low, y_high = _padded_range(all_rates)

    day_values = [item[0].toordinal() for item in points] + [
        item[0].toordinal() for item in monthly
    ]
    x_low, x_high = _padded_range([float(value) for value in day_values])
    if x_high - x_low < 1:
        x_low -= 7
        x_high += 7

    font = _font_name()
    drawing = Drawing(CHART_WIDTH, CHART_HEIGHT)
    plot_left = 15 * mm
    plot_right = CHART_WIDTH - 8 * mm
    plot_bottom = 40
    plot_top = CHART_HEIGHT - TITLE_TOP_GAP - 25

    def x_of(day: date) -> float:
        return _scale(float(day.toordinal()), x_low, x_high, plot_left, plot_right)

    def y_of(rate: float) -> float:
        return _scale(rate, y_low, y_high, plot_bottom, plot_top)

    _text(
        drawing,
        plot_left,
        CHART_HEIGHT - TITLE_TOP_GAP,
        "발주처 과거 낙찰률 추이",
        font=font,
        size=TITLE_SIZE,
        color=INK,
    )
    institution_name = str(data.get("institution_name") or "").strip()
    if institution_name:
        _text(
            drawing,
            plot_right,
            CHART_HEIGHT - TITLE_TOP_GAP,
            institution_name[:40],
            font=font,
            size=SMALL_SIZE,
            color=GRAY_LIGHT,
            anchor="end",
        )

    for index in range(4):
        ratio = index / 3
        value = y_low + (y_high - y_low) * ratio
        y = plot_bottom + (plot_top - plot_bottom) * ratio
        drawing.add(Line(plot_left, y, plot_right, y, strokeColor=GRAY_SOFT, strokeWidth=0.6))
        _text(
            drawing,
            plot_left - 5,
            y - 2.5,
            f"{value:.2f}",
            font=font,
            size=TICK_SIZE,
            color=GRAY,
            anchor="end",
        )
    _text(
        drawing, plot_right, 14, "낙찰률(%)", font=font, size=SMALL_SIZE, color=GRAY, anchor="end"
    )

    drawing.add(
        Line(
            plot_left, plot_bottom, plot_right, plot_bottom, strokeColor=GRAY_LIGHT, strokeWidth=0.8
        )
    )
    drawing.add(
        Line(plot_left, plot_bottom, plot_left, plot_top, strokeColor=GRAY_LIGHT, strokeWidth=0.8)
    )

    for index in range(4):
        ratio = index / 3
        ordinal = x_low + (x_high - x_low) * ratio
        x = plot_left + (plot_right - plot_left) * ratio
        _text(
            drawing,
            x,
            plot_bottom - 14,
            date.fromordinal(round(ordinal)).isoformat(),
            font=font,
            size=TICK_SIZE - 0.5,
            color=GRAY,
            anchor="middle",
        )

    if len(monthly) >= 2:
        line_values: list[float] = []
        for month, median in monthly:
            line_values.extend([x_of(month), y_of(median)])
        drawing.add(PolyLine(line_values, strokeColor=BLUE_DARK, strokeWidth=1.8))

    for day, rate in points:
        drawing.add(Circle(x_of(day), y_of(rate), 2.1, fillColor=BLUE, strokeColor=None))

    # 라벨 기준선을 plot 안에 두는 상·하한입니다. 위쪽 글자는 기준선보다 위로
    # 올라가므로 상한을 조금 내리고, 아래쪽은 축선에서 띄웁니다.
    label_top = plot_top - 4
    label_bottom = plot_bottom + 6

    def _inside_plot(y: float) -> float:
        return min(max(y, label_bottom), label_top)

    lwlt_span: tuple[float, float] | None = None
    lwlt_label_y: float | None = None
    if lower_limit is not None:
        y = y_of(lower_limit)
        drawing.add(
            Line(
                plot_left,
                y,
                plot_right,
                y,
                strokeColor=RED,
                strokeWidth=1.0,
                strokeDashArray=[4, 3],
            )
        )
        lwlt_text = f"낙찰하한율 {_rate(lower_limit)}"
        lwlt_label_y = _inside_plot(y + 4)
        lwlt_span = (plot_right - _text_width(lwlt_text, font, SMALL_SIZE), plot_right)
        _text(
            drawing,
            plot_right,
            lwlt_label_y,
            lwlt_text,
            font=font,
            size=SMALL_SIZE,
            color=RED,
            anchor="end",
        )

    legend_y = CHART_HEIGHT - TITLE_TOP_GAP - 13
    drawing.add(
        Line(
            plot_left + 210,
            legend_y + 2,
            plot_left + 228,
            legend_y + 2,
            strokeColor=BLUE_DARK,
            strokeWidth=1.8,
        )
    )
    _text(drawing, plot_left + 232, legend_y, "월별 중앙값", font=font, size=SMALL_SIZE, color=GRAY)
    drawing.add(
        Line(
            plot_left + 300,
            legend_y + 2,
            plot_left + 318,
            legend_y + 2,
            strokeColor=RED,
            strokeWidth=1.0,
            strokeDashArray=[4, 3],
        )
    )
    _text(drawing, plot_left + 322, legend_y, "낙찰하한율", font=font, size=SMALL_SIZE, color=GRAY)

    last_day, last_rate = points[-1]
    recent_text = f"최근 {_rate(last_rate)}"
    recent_x = min(x_of(last_day) + 4, plot_right)
    recent_anchor = "end" if x_of(last_day) > plot_right - 60 else "start"
    recent_y = _inside_plot(min(y_of(last_rate) + 8, plot_top - 8))
    if lwlt_span is not None and lwlt_label_y is not None:
        recent_width = _text_width(recent_text, font, SMALL_SIZE)
        if recent_anchor == "end":
            recent_span = (recent_x - recent_width, recent_x)
        else:
            recent_span = (recent_x, recent_x + recent_width)
        if (
            recent_span[0] < lwlt_span[1]
            and lwlt_span[0] < recent_span[1]
            and abs(recent_y - lwlt_label_y) < LABEL_LINE_GAP
        ):
            # 한쪽 방향으로만 밀면 경계에 다시 붙어 간격이 좁아지므로, plot
            # 안에 들어가는 방향 중 원래 위치에 가까운 쪽으로 비켜 놓습니다.
            candidates = [
                value
                for value in (lwlt_label_y + LABEL_LINE_GAP, lwlt_label_y - LABEL_LINE_GAP)
                if label_bottom <= value <= label_top
            ]
            if candidates:
                recent_y = min(candidates, key=lambda value: abs(value - recent_y))
            else:
                recent_y = _inside_plot(lwlt_label_y + LABEL_LINE_GAP)
    _text(
        drawing,
        recent_x,
        recent_y,
        recent_text,
        font=font,
        size=SMALL_SIZE,
        color=BLUE_DARK,
        anchor=recent_anchor,
    )

    return drawing


def competition_chart(competition: Mapping[str, Any] | None) -> Drawing | None:
    """왼쪽 참가업체 수 분포, 오른쪽 사정률 분포를 나란히 그린 막대 차트."""
    data = _mapping(competition)
    if data is None:
        return None
    participant_counts = [_num(v) for v in _seq(data.get("participant_counts"))]
    participants = [value for value in participant_counts if value is not None]
    sajeong_rates = [_num(v) for v in _seq(data.get("sajeong_rates_percent"))]
    rates = [value for value in sajeong_rates if value is not None]
    if not participants and not rates:
        return None

    font = _font_name()
    drawing = Drawing(CHART_WIDTH, COMPETITION_CHART_HEIGHT)
    gap = 26
    panel_width = (CHART_WIDTH - 32 - gap) / 2
    left_x0 = 16
    right_x0 = left_x0 + panel_width + gap
    plot_bottom = 42
    plot_top = COMPETITION_CHART_HEIGHT - TITLE_TOP_GAP - 34
    title_y = COMPETITION_CHART_HEIGHT - TITLE_TOP_GAP
    subtitle_y = COMPETITION_CHART_HEIGHT - TITLE_TOP_GAP - 13

    _text(drawing, left_x0, title_y, "참가업체 수 분포", font=font, size=TITLE_SIZE, color=INK)
    _text(drawing, right_x0, title_y, "사정률 분포", font=font, size=TITLE_SIZE, color=INK)

    summary = _mapping(data.get("participant_summary"))
    if participants:
        mean = _num(summary.get("mean")) if summary else None
        median = _num(summary.get("median")) if summary else None
        parts = [f"표본 {len(participants):,}건"]
        if mean is not None:
            parts.append(f"평균 {mean:.1f}곳")
        if median is not None:
            parts.append(f"중앙값 {median:.1f}곳")
        _text(
            drawing, left_x0, subtitle_y, " · ".join(parts), font=font, size=SMALL_SIZE, color=GRAY
        )
    if rates:
        rate_range = _mapping(data.get("sajeong_range"))
        low = _num(rate_range.get("low_percent")) if rate_range else None
        high = _num(rate_range.get("high_percent")) if rate_range else None
        parts = [f"표본 {len(rates):,}건"]
        if low is not None and high is not None:
            parts.append(f"사정률 {low:.1f}~{high:.1f}%")
        _text(
            drawing, right_x0, subtitle_y, " · ".join(parts), font=font, size=SMALL_SIZE, color=GRAY
        )

    if participants:
        _bar_panel(
            drawing,
            x0=left_x0,
            width=panel_width,
            bottom=plot_bottom,
            top=plot_top,
            bins=_bins(participants),
            font=font,
            x_label="참가업체 수",
        )
    if rates:
        _bar_panel(
            drawing,
            x0=right_x0,
            width=panel_width,
            bottom=plot_bottom,
            top=plot_top,
            bins=_bins(rates),
            font=font,
            x_label="사정률(%)",
        )

    return drawing


def drawing_to_svg(drawing: Drawing) -> str:
    """Drawing 을 웹 화면에 넣을 SVG 문자열로 바꿉니다."""
    if not isinstance(drawing, Drawing):
        raise TypeError("SVG 로 바꿀 대상은 reportlab Drawing 이어야 합니다.")
    return str(renderSVG.drawToString(drawing))


def _mapping(value: Any) -> Mapping[str, Any] | None:
    return value if isinstance(value, Mapping) else None


def _seq(value: Any) -> Sequence[Any]:
    return value if isinstance(value, (list, tuple)) else ()


def _num(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        result = float(value)
        return result if math.isfinite(result) else None
    if isinstance(value, str):
        try:
            result = float(value.replace(",", "").strip())
        except ValueError:
            return None
        return result if math.isfinite(result) else None
    return None


def _parse_date(value: Any) -> date | None:
    if not isinstance(value, str):
        return None
    try:
        return date.fromisoformat(value.strip()[:10])
    except ValueError:
        return None


def _parse_month(value: Any) -> date | None:
    if not isinstance(value, str):
        return None
    parts = value.strip().split("-")
    if len(parts) < 2:
        return None
    try:
        return date(int(parts[0]), int(parts[1]), 1)
    except ValueError:
        return None


def _padded_range(values: Sequence[float], *, zero_floor: bool = False) -> tuple[float, float]:
    clean = [value for value in values if math.isfinite(value)]
    if not clean:
        return 0.0, 1.0
    low = min(clean)
    high = max(clean)
    if zero_floor:
        low = 0.0
    span = high - low
    if span <= 0:
        pad = max(abs(high) * 0.03, 1.0)
        return low - pad, high + pad
    pad = span * 0.03
    return low - pad, high + pad


def _scale(value: float, low: float, high: float, start: float, end: float) -> float:
    if high <= low:
        return (start + end) / 2
    return start + (value - low) / (high - low) * (end - start)


def _amount(value: float) -> str:
    return f"{value:,.0f}원"


def _rate(value: float) -> str:
    return f"{value:.3f}%"


def _font_name() -> str:
    for candidate in (os.environ.get(FONT_ENV_VAR, ""), str(DEFAULT_FONT_PATH)):
        text = candidate.strip()
        if not text:
            continue
        path = Path(text).expanduser()
        if not path.is_absolute():
            path = PROJECT_ROOT / path
        if not path.is_file():
            continue
        key = str(path)
        cached = _FONT_CACHE.get(key)
        if cached is not None:
            return cached
        name = f"ReportChart-{path.stem}"
        try:
            if name not in pdfmetrics.getRegisteredFontNames():
                pdfmetrics.registerFont(TTFont(name, key))
        except Exception:
            return FALLBACK_FONT
        _FONT_CACHE[key] = name
        return name
    return FALLBACK_FONT


def _text_width(text: str, font: str, size: float) -> float:
    if font != FALLBACK_FONT:
        try:
            return float(pdfmetrics.stringWidth(text, font, size))
        except Exception:
            return sum(size if ord(char) > 127 else size * 0.55 for char in text)
    return sum(size if ord(char) > 127 else size * 0.55 for char in text)


def _text(
    drawing: Drawing,
    x: float,
    y: float,
    text: str,
    *,
    font: str,
    size: float,
    color: colors.Color,
    anchor: str = "start",
) -> None:
    drawing.add(
        String(x, y, text, fontName=font, fontSize=size, fillColor=color, textAnchor=anchor)
    )


def _amount_label(
    drawing: Drawing,
    text: str,
    x: float,
    y: float,
    font: str,
    color: colors.Color,
    *,
    anchor: str,
    size: float,
    plot_left: float,
    plot_right: float,
) -> None:
    width = _text_width(text, font, size)
    if anchor == "middle":
        if x - width / 2 < plot_left:
            anchor = "start"
            x = plot_left
        elif x + width / 2 > plot_right:
            anchor = "end"
            x = plot_right
    if anchor == "end":
        x = min(max(x, width + 1.0), CHART_WIDTH - 1.0)
    else:
        x = min(max(x, 1.0), max(CHART_WIDTH - 1.0 - width, 1.0))
    _text(drawing, x, y, text, font=font, size=size, color=color, anchor=anchor)


def _bins(values: Sequence[float], max_bins: int = 12) -> list[tuple[str, int]]:
    """값 목록을 막대 구간으로 묶습니다. 정수값은 값별로, 연속값은 균등 구간으로."""
    ordered = sorted(values)
    distinct = sorted(set(ordered))
    if len(distinct) <= max_bins and all(float(value).is_integer() for value in distinct):
        counts = [(value, ordered.count(value)) for value in distinct]
        return [(f"{value:.0f}", count) for value, count in counts]
    if len(distinct) == 1:
        return [(f"{ordered[0]:.1f}", len(ordered))]

    count = min(max_bins, max(1, math.ceil(math.log2(len(ordered))) + 1))
    low = ordered[0]
    high = ordered[-1]
    width = (high - low) / count
    buckets = [0] * count
    for value in ordered:
        index = min(count - 1, int((value - low) / width))
        buckets[index] += 1
    labels: list[tuple[str, int]] = []
    for index, bucket_count in enumerate(buckets):
        start = low + width * index
        end = start + width
        labels.append((f"{start:.1f}~{end:.1f}", bucket_count))
    return labels


def _bar_panel(
    drawing: Drawing,
    *,
    x0: float,
    width: float,
    bottom: float,
    top: float,
    bins: Sequence[tuple[str, int]],
    font: str,
    x_label: str,
) -> None:
    if not bins:
        return
    peak = max(count for _, count in bins)
    top_value = max(peak, 1)
    plot_left = x0 + 14
    plot_right = x0 + width - 2

    for index in range(3):
        ratio = index / 2
        y = bottom + (top - bottom) * ratio
        drawing.add(Line(plot_left, y, plot_right, y, strokeColor=GRAY_SOFT, strokeWidth=0.6))
        _text(
            drawing,
            plot_left - 4,
            y - 2.5,
            f"{top_value * ratio:.0f}",
            font=font,
            size=TICK_SIZE,
            color=GRAY,
            anchor="end",
        )

    drawing.add(
        Line(plot_left, bottom, plot_right, bottom, strokeColor=GRAY_LIGHT, strokeWidth=0.8)
    )
    drawing.add(Line(plot_left, bottom, plot_left, top, strokeColor=GRAY_LIGHT, strokeWidth=0.8))

    slot = (plot_right - plot_left) / len(bins)
    bar_width = slot * 0.62
    label_size = TICK_SIZE - 0.8
    widest = max(_text_width(label, font, label_size) for label, _ in bins)
    step = max(1, math.ceil((widest + 3) / slot))
    drawn_right = -math.inf
    for index, (label, count) in enumerate(bins):
        height = (count / top_value) * (top - bottom)
        x = plot_left + slot * index + (slot - bar_width) / 2
        drawing.add(
            Rect(
                x,
                bottom,
                bar_width,
                max(height, 0.8 if count else 0.0),
                fillColor=BLUE,
                strokeColor=None,
            )
        )
        if index % step:
            continue
        center = x + bar_width / 2
        half = _text_width(label, font, label_size) / 2
        if center - half < drawn_right + 2:
            continue
        _text(
            drawing,
            center,
            bottom - 12,
            label,
            font=font,
            size=label_size,
            color=GRAY,
            anchor="middle",
        )
        drawn_right = center + half

    _text(
        drawing,
        plot_right,
        bottom - 24,
        x_label,
        font=font,
        size=SMALL_SIZE,
        color=GRAY,
        anchor="end",
    )
