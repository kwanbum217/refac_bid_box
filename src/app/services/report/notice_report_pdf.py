"""공고분석 보고서 통합 조립 모듈.

`notice_facts`(데이터)·`charts`(그래프)·`report_text`(문장) 세 모듈을 묶어
웹 화면과 PDF 가 같은 구성을 쓰도록 절·표·그래프 목록을 만듭니다. 세 하위
모듈은 서로를 import 하지 않으며, 이 모듈만이 셋을 함께 참조합니다.

PDF 는 reportlab platypus 로 A4 문서를 요청 시점에 만들고 저장하지 않습니다.
한글 글꼴은 저장소에 넣지 않으며 `COPILOT_PDF_FONT_PATH` 가 가리키는 파일을
서브셋으로 임베딩합니다. 글꼴이 없으면 PDF 라우트가 404 로 기능을 끄지만,
이 모듈의 렌더러 자체는 Helvetica 대체 글꼴로도 유효한 PDF 바이트를 만듭니다.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from io import BytesIO
from pathlib import Path
from typing import Any

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import (
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)

from src.app.core.config import PROJECT_ROOT
from src.app.services.report import charts
from src.app.services.report.report_text import SECTION_LABELS, section_texts

REPORT_EYEBROW = "공고분석 보고서"
REPORT_TITLE = "공고분석 보고서"
DEFAULT_DISCLAIMER = (
    "이 보고서는 나라장터 공개 데이터와 과거 낙찰 통계를 바탕으로 자동 계산한 "
    "참고 자료입니다. 입찰 참가 판단과 그 결과의 책임은 사용자에게 있습니다."
)

CHART_SPECS: tuple[tuple[str, str], ...] = (
    ("price", "낙찰 예상금액 범위"),
    ("quantile", "과거 낙찰 분위 곡선"),
    ("institution", "발주처 과거 낙찰률 추이"),
    ("competition", "경쟁 강도·사정률 분포"),
)

CONTENT_WIDTH = A4[0] - 30 * mm


class PdfFontUnavailable(RuntimeError):
    """PDF 생성에 쓸 한글 글꼴 경로가 비었거나 파일이 없을 때 납니다."""


def resolve_font_path(font_path: str | Path | None) -> Path | None:
    """설정값을 실제 글꼴 파일 경로로 바꿉니다. 쓸 수 없으면 None 입니다."""
    if font_path is None:
        return None
    text = str(font_path).strip()
    if not text:
        return None
    candidate = Path(text).expanduser()
    if not candidate.is_absolute():
        candidate = PROJECT_ROOT / candidate
    return candidate if candidate.is_file() else None


def chart_drawings(facts: Mapping[str, Any]) -> list[dict[str, Any]]:
    """절별 그래프 Drawing 을 계약 dict 에서 만듭니다. 값이 없으면 None 입니다."""
    prediction = _mapping(facts.get("prediction"))
    distribution = _mapping(facts.get("distribution"))
    history = _mapping(facts.get("institution_history"))
    competition = _mapping(facts.get("competition"))
    drawings = {
        "price": charts.price_range_chart(prediction),
        "quantile": charts.quantile_curve_chart(distribution, prediction),
        "institution": charts.institution_trend_chart(history),
        "competition": charts.competition_chart(competition),
    }
    return [{"key": key, "title": title, "drawing": drawings[key]} for key, title in CHART_SPECS]


def render_notice_report_pdf(
    facts: Mapping[str, Any],
    *,
    summary_lines: Sequence[str],
    font_path: str | Path | None,
    disclaimer: str | None = None,
) -> bytes:
    """공고분석 보고서를 A4 PDF 바이트로 만듭니다."""
    font = _register_font(resolve_font_path(font_path))
    styles = _build_styles(font)
    texts = section_texts(facts)
    notice = _mapping(facts.get("notice")) or {}
    evaluation = _mapping(facts.get("evaluation")) or {}
    prediction = _mapping(facts.get("prediction")) or {}
    risk = _mapping(facts.get("risk")) or {}
    missing = _mapping(facts.get("missing")) or {}

    story: list[Any] = [
        Paragraph(REPORT_EYEBROW, styles["eyebrow"]),
        Paragraph(_xml(notice.get("bid_ntce_nm") or "공고명 없음"), styles["title"]),
        Spacer(1, 3 * mm),
        _meta_table(facts, notice, styles),
        Spacer(1, 4 * mm),
        Paragraph("3줄 요약", styles["heading"]),
    ]
    story.extend(_summary_story(summary_lines, styles))

    story.append(Spacer(1, 2 * mm))
    story.extend(
        _section_story(
            "1. 공고내용", _rows_story(notice.get("rows"), styles), texts["notice"], styles
        )
    )

    story.append(Spacer(1, 2 * mm))
    story.extend(
        _section_story(
            "2. 심사방법",
            _rows_story(evaluation.get("rows"), styles),
            [*texts["evaluation"], *_note_lines(evaluation)],
            styles,
        )
    )

    story.append(Spacer(1, 2 * mm))
    prediction_not_applicable = prediction.get("code") == "PREDICTION_NOT_APPLICABLE"
    price_chart = _drawing_for(facts, "price")
    story.extend(
        _section_story(
            "3. 예측 안내" if prediction_not_applicable else "3. AI 예측가",
            _prediction_rows(prediction, styles),
            [] if prediction_not_applicable else texts["prediction"],
            styles,
            chart=price_chart,
        )
    )

    story.append(Spacer(1, 2 * mm))
    basis_blocks: list[Any] = []
    for key in ("quantile", "institution", "competition"):
        basis_blocks.extend(_chart_block(facts, key, styles))
    basis_texts = texts["distribution"] + texts["institution_history"] + texts["competition"]
    story.extend(_section_story("4. AI 추천근거", basis_blocks, basis_texts, styles))

    story.append(Spacer(1, 2 * mm))
    story.extend(
        _section_story(
            "5. 독소조항",
            _risk_story(risk, styles),
            texts["risk"],
            styles,
        )
    )

    notes = _notes_story(missing, texts["limits"], styles)
    if notes:
        story.append(Spacer(1, 2 * mm))
        story.extend(notes)

    buffer = BytesIO()
    document = SimpleDocTemplate(
        buffer,
        pagesize=A4,
        leftMargin=15 * mm,
        rightMargin=15 * mm,
        topMargin=12 * mm,
        bottomMargin=18 * mm,
        title=f"공고분석 보고서 {notice.get('bid_ntce_no', '')}",
        author="AI 입찰 코파일럿",
    )

    disclaimer_text = disclaimer or DEFAULT_DISCLAIMER

    def draw_footer(canvas: Any, _document: Any) -> None:
        _draw_disclaimer_footer(canvas, styles, disclaimer_text)

    document.build(story, onFirstPage=draw_footer, onLaterPages=draw_footer)
    return buffer.getvalue()


def _drawing_for(facts: Mapping[str, Any], key: str) -> Any:
    for entry in chart_drawings(facts):
        if entry["key"] == key:
            return entry["drawing"]
    return None


def _register_font(path: Path | None) -> str:
    if path is None:
        return charts.FALLBACK_FONT
    name = f"NoticeReport-{path.stem}"
    if name not in pdfmetrics.getRegisteredFontNames():
        try:
            pdfmetrics.registerFont(TTFont(name, str(path)))
        except Exception:
            return charts.FALLBACK_FONT
    return name


def _build_styles(font: str) -> dict[str, ParagraphStyle]:
    base = ParagraphStyle(
        name="NoticeReportBase",
        fontName=font,
        fontSize=9.5,
        leading=13,
        wordWrap="CJK",
        textColor=colors.HexColor("#1f2937"),
    )
    return {
        "eyebrow": ParagraphStyle(
            "NoticeReportEyebrow",
            parent=base,
            fontSize=8.5,
            leading=12,
            textColor=colors.HexColor("#4b5563"),
        ),
        "title": ParagraphStyle("NoticeReportTitle", parent=base, fontSize=16, leading=22),
        "heading": ParagraphStyle(
            "NoticeReportHeading",
            parent=base,
            fontSize=11.5,
            leading=15,
            spaceBefore=2,
            spaceAfter=3,
        ),
        "subheading": ParagraphStyle(
            "NoticeReportSubheading",
            parent=base,
            fontSize=9.5,
            leading=13,
            textColor=colors.HexColor("#1e3a8a"),
        ),
        "body": ParagraphStyle("NoticeReportBody", parent=base),
        "bullet": ParagraphStyle(
            "NoticeReportBullet",
            parent=base,
            leftIndent=10,
            bulletIndent=2,
        ),
        "small": ParagraphStyle(
            "NoticeReportSmall",
            parent=base,
            fontSize=8.5,
            leading=12,
            textColor=colors.HexColor("#4b5563"),
        ),
        "cell": ParagraphStyle("NoticeReportCell", parent=base, fontSize=8.5, leading=11),
        "cell_key": ParagraphStyle(
            "NoticeReportCellKey",
            parent=base,
            fontSize=8.5,
            leading=11,
            textColor=colors.HexColor("#374151"),
        ),
        "empty": ParagraphStyle(
            "NoticeReportEmpty",
            parent=base,
            textColor=colors.HexColor("#6b7280"),
        ),
        "footer": ParagraphStyle(
            "NoticeReportFooter",
            parent=base,
            fontSize=8.5,
            leading=12,
            textColor=colors.HexColor("#6b7280"),
        ),
        "warning": ParagraphStyle(
            "NoticeReportWarning",
            parent=base,
            fontSize=9,
            leading=13,
            textColor=colors.HexColor("#b91c1c"),
        ),
        "disclaimer": ParagraphStyle(
            "NoticeReportDisclaimer",
            parent=base,
            fontSize=7.5,
            leading=10,
            textColor=colors.HexColor("#6b7280"),
            rightIndent=18 * mm,
        ),
    }


def _table_style() -> TableStyle:
    return TableStyle(
        [
            ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#d1d5db")),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("LEFTPADDING", (0, 0), (-1, -1), 5),
            ("RIGHTPADDING", (0, 0), (-1, -1), 5),
            ("TOPPADDING", (0, 0), (-1, -1), 3),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
            ("BACKGROUND", (0, 0), (0, -1), colors.HexColor("#f3f4f6")),
        ]
    )


def _two_column_table(rows: Sequence[tuple[str, str]], styles: dict[str, ParagraphStyle]) -> Table:
    data = [
        [Paragraph(_xml(key), styles["cell_key"]), Paragraph(_xml(value), styles["cell"])]
        for key, value in rows
    ]
    table = Table(data, colWidths=[38 * mm, CONTENT_WIDTH - 38 * mm])
    table.setStyle(_table_style())
    return table


def _meta_table(
    facts: Mapping[str, Any],
    notice: Mapping[str, Any],
    styles: dict[str, ParagraphStyle],
) -> Table:
    number = str(notice.get("bid_ntce_no") or "-")
    order = str(notice.get("bid_ntce_ord") or "").strip()
    if order:
        number = f"{number}-{order}"
    rows = [
        ("공고번호-차수", number),
        ("수요기관", str(notice.get("dminstt_nm") or notice.get("ntce_instt_nm") or "-")),
        ("분야", str(notice.get("category") or "-")),
        ("생성 시각", _stamp(facts.get("generated_at"))),
        ("데이터 기준일", _stamp(facts.get("data_as_of"))),
    ]
    return _two_column_table(rows, styles)


def _stamp(value: Any) -> str:
    """ISO 시각 문자열을 화면 표기(`YYYY-MM-DD HH:MM`)로 줄입니다."""
    text = str(value or "").strip()
    if not text or text == "-":
        return "-"
    text = text.replace("T", " ")
    return text[:16] if len(text) >= 16 else text


def _note_lines(evaluation: Mapping[str, Any]) -> list[str]:
    """심사 메모를 PDF 목록 문장으로 바꿉니다."""
    notes = evaluation.get("notes")
    if not isinstance(notes, list):
        return []
    return [str(note).strip() for note in notes if str(note).strip()]


def _summary_story(summary_lines: Sequence[str], styles: dict[str, ParagraphStyle]) -> list[Any]:
    lines = [line for line in summary_lines if str(line).strip()]
    if not lines:
        return [Paragraph("요약 문장을 만들지 못했습니다.", styles["empty"])]
    return [
        Paragraph(f"{index}. {_xml(line)}", styles["body"])
        for index, line in enumerate(lines[:3], start=1)
    ]


def _section_story(
    title: str,
    blocks: Sequence[Any],
    texts: Sequence[str],
    styles: dict[str, ParagraphStyle],
    *,
    chart: Any = None,
) -> list[Any]:
    story: list[Any] = [Paragraph(_xml(title), styles["heading"])]
    story.extend(blocks)
    for line in texts:
        if str(line).strip():
            story.append(Paragraph(_xml(line), styles["body"], bulletText="·"))
    if chart is not None:
        story.append(Spacer(1, 2 * mm))
        story.append(chart)
    if len(story) == 1:
        story.append(Paragraph("표시할 내용이 없습니다.", styles["empty"]))
    return story


def _rows_story(rows: Any, styles: dict[str, ParagraphStyle]) -> list[Any]:
    if not isinstance(rows, list) or not rows:
        return []
    data: list[tuple[str, str]] = []
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        label = str(row.get("label") or "")
        values = row.get("value_lines")
        if not label or not isinstance(values, list):
            continue
        data.append((label, " / ".join(str(value) for value in values if value)))
    if not data:
        return []
    return [_two_column_table(data, styles), Spacer(1, 2 * mm)]


def _lower_limit_warning(prediction: Mapping[str, Any]) -> str:
    """하한가 미만 예측일 때 PDF 에 넣을 경고 한 문장을 만듭니다."""
    warning = str(prediction.get("lower_limit_warning") or "").strip()
    if not warning:
        return ""
    minimum = prediction.get("minimum_bid_price")
    if minimum is not None:
        return f"{warning} 최소 투찰 금액은 {_won(minimum)}입니다."
    return warning


def _prediction_rows(prediction: Mapping[str, Any], styles: dict[str, ParagraphStyle]) -> list[Any]:
    if not prediction:
        return []
    if prediction.get("code") == "PREDICTION_NOT_APPLICABLE":
        notice_rows = [
            ("유형", str(prediction.get("method_family") or "-")),
            ("사유", str(prediction.get("message") or "-")),
        ]
        return [_two_column_table(notice_rows, styles), Spacer(1, 2 * mm)]
    rows: list[tuple[str, str]] = []
    ai_price = prediction.get("ai_price")
    if ai_price is not None:
        rows.append(("AI 예측가", _won(ai_price)))
    rate = prediction.get("predicted_rate_percent")
    if rate is not None:
        if prediction.get("floor_applied"):
            rows.append(("AI 예측 낙찰률", f"{float(rate):.3f}%"))
        else:
            rows.append(("AI 예측 낙찰률", f"{rate}%"))
    if prediction.get("floor_applied"):
        raw_rate = prediction.get("raw_predicted_rate_percent")
        raw_price = prediction.get("raw_ai_price")
        if raw_rate is not None and raw_price is not None:
            rows.append(("모델 원래 계산값", f"{raw_rate}% / {_won(raw_price)}"))
    if prediction.get("floor_notice"):
        rows.append(("하한 적용 안내", str(prediction.get("floor_notice"))))
    if prediction.get("floor_interval_notice"):
        rows.append(("예상 범위 보정", str(prediction.get("floor_interval_notice"))))
    if prediction.get("unit_price_notice"):
        rows.append(("단가 기준 안내", str(prediction.get("unit_price_notice"))))
        comparison = prediction.get("comparison_amount")
        comparison_label = prediction.get("comparison_label") or "예산금액"
        if comparison is not None:
            rows.append((comparison_label, _won(comparison)))
    if prediction.get("base_amount_notice"):
        rows.append(("기준 금액 안내", str(prediction.get("base_amount_notice"))))
    low = prediction.get("interval_low_price")
    high = prediction.get("interval_high_price")
    if low is not None and high is not None:
        rows.append(("예상 범위", f"{_won(low)} ~ {_won(high)}"))
    lower = prediction.get("lower_limit_price")
    if lower is not None:
        rows.append(("낙찰하한가", _won(lower)))
    minimum = prediction.get("minimum_bid_price")
    if prediction.get("below_lower_limit") and minimum is not None:
        rows.append(("최소 투찰 금액", _won(minimum)))
    diff = prediction.get("diff_amount")
    if diff is not None:
        rows.append(("하한가 대비", f"{int(diff):+,}원"))
    model = prediction.get("model_name")
    if model:
        rows.append(("예측 모델", str(model)))
    base_amount = prediction.get("base_amount")
    if base_amount is not None:
        base_label = str(prediction.get("base_amount_source_label") or "기준 금액")
        rows.append(("기준 금액", f"{base_label} {_won(base_amount)}"))
    formula = prediction.get("formula_text")
    if formula:
        rows.append(("계산식", str(formula)))
    if not rows:
        return []
    blocks: list[Any] = [_two_column_table(rows, styles), Spacer(1, 2 * mm)]
    warning = _lower_limit_warning(prediction)
    if warning:
        blocks.append(Paragraph(_xml(warning), styles["warning"]))
        blocks.append(Spacer(1, 2 * mm))
    return blocks


def _chart_block(
    facts: Mapping[str, Any], key: str, styles: dict[str, ParagraphStyle]
) -> list[Any]:
    entry = next((item for item in chart_drawings(facts) if item["key"] == key), None)
    if entry is None:
        return []
    story: list[Any] = [Paragraph(_xml(entry["title"]), styles["subheading"])]
    drawing = entry["drawing"]
    if drawing is None:
        story.append(Paragraph("자료 부족", styles["empty"]))
    else:
        story.append(drawing)
    story.append(Spacer(1, 2 * mm))
    return story


def _risk_story(risk: Mapping[str, Any], styles: dict[str, ParagraphStyle]) -> list[Any]:
    if not risk:
        return []
    story: list[Any] = []
    findings = risk.get("risk_findings", risk.get("items")) or []
    if not findings and risk.get("empty_notice"):
        story.append(Paragraph(_xml(risk["empty_notice"]), styles["empty"]))
    if findings:
        rows = [
            (str(item.get("clause_label") or "조항"), str(item.get("value_text") or ""))
            for item in findings
            if isinstance(item, Mapping)
        ]
        if rows:
            story.append(_two_column_table(rows, styles))
    terms = risk.get("contract_terms")
    if isinstance(terms, list) and terms:
        story.append(Spacer(1, 2 * mm))
        story.append(Paragraph("계약 조건 정보", styles["subheading"]))
        rows = [
            (str(item.get("clause_label") or "조항"), str(item.get("value_text") or ""))
            for item in terms
            if isinstance(item, Mapping)
        ]
        if rows:
            story.append(_two_column_table(rows, styles))
    return story


def _notes_story(
    missing: Mapping[str, Any],
    limit_texts: Sequence[str],
    styles: dict[str, ParagraphStyle],
) -> list[Any]:
    story: list[Any] = []
    for line in limit_texts:
        if str(line).strip():
            story.append(Paragraph(_xml(line), styles["small"], bulletText="·"))
    for key, reason in missing.items():
        label = SECTION_LABELS.get(key, "기타")
        story.append(Paragraph(f"{_xml(label)}: {_xml(reason)}", styles["small"], bulletText="·"))
    return story


def _draw_disclaimer_footer(canvas: Any, styles: dict[str, ParagraphStyle], text: str) -> None:
    """면책 문구를 본문 흐름이 아니라 모든 쪽 아래 여백에 그립니다.

    흐름 마지막에 두면 앞 쪽이 꽉 찼을 때 면책만 있는 쪽이 새로 생깁니다.
    쪽 여백에 그리면 문구 길이가 쪽 수를 늘리지 않습니다. 생성 시각·데이터
    기준일은 첫 쪽 머리 표에 이미 있으므로 본문 끝에 다시 찍지 않습니다.
    """
    paragraph = Paragraph(_xml(text), styles["disclaimer"])
    paragraph.wrapOn(canvas, CONTENT_WIDTH, 20 * mm)
    paragraph.drawOn(canvas, 15 * mm, 6 * mm)
    canvas.saveState()
    canvas.setFont(styles["disclaimer"].fontName, 7.5)
    canvas.setFillColor(colors.HexColor("#6b7280"))
    canvas.drawRightString(A4[0] - 15 * mm, 6 * mm, f"{canvas.getPageNumber()}쪽")
    canvas.restoreState()


def _won(value: Any) -> str:
    try:
        return f"{int(value):,}원"
    except (TypeError, ValueError):
        return f"{value}원"


def _mapping(value: Any) -> Mapping[str, Any] | None:
    return value if isinstance(value, Mapping) else None


def _xml(value: Any) -> str:
    """Paragraph 마크업에 넣기 전에 XML 특수 문자를 이스케이프합니다."""
    text = str(value if value is not None else "")
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
