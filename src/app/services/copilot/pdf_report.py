"""AI 입찰 코파일럿 4단계 서버 PDF 리포트(설계서 8.6).

인쇄용 리포트(6.4)와 같은 카드 데이터를 reportlab platypus 로 A4 문서에
배치합니다. 생성물은 저장하지 않고 요청마다 만듭니다. 한글 글꼴은 저장소에
넣지 않으며 `COPILOT_PDF_FONT_PATH` 가 가리키는 TTF/OTF 를 서브셋으로
임베딩합니다. 경로가 비었거나 파일이 없으면 PDF 기능을 끄고 라우트가
404 를 돌려줍니다.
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
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from src.app.core.config import PROJECT_ROOT
from src.app.services.copilot.labels import STATUS_LABELS

CARD_LABELS: tuple[tuple[str, str], ...] = (
    ("qualification", "01 자격 요건"),
    ("risk", "02 원문 리스크"),
    ("market", "03 발주처 성향"),
)

EYEBROW = "AI 입찰 코파일럿 리포트"
CONTRACT_TERMS_LABEL = "계약 조건 정보"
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


def render_strategy_pdf(
    *,
    notice: Mapping[str, Any],
    summary: Sequence[Mapping[str, Any]],
    cards: Mapping[str, Mapping[str, Any]],
    generated_at: str,
    data_as_of: str,
    font_path: str | Path | None,
    disclaimer: str | None = None,
) -> bytes:
    """인쇄용 리포트와 같은 내용을 A4 PDF 바이트로 만듭니다."""
    resolved = resolve_font_path(font_path)
    if resolved is None:
        raise PdfFontUnavailable("PDF 리포트에 쓸 한글 글꼴이 설정되지 않았습니다.")
    font = _register_font(resolved)
    styles = _build_styles(font)

    story: list[Any] = []
    story.append(Paragraph(EYEBROW, styles["eyebrow"]))
    story.append(Paragraph(_xml(notice.get("bid_ntce_nm") or "공고명 없음"), styles["title"]))
    story.append(Spacer(1, 4 * mm))
    story.append(_notice_table(notice, styles))

    story.append(Spacer(1, 5 * mm))
    story.append(Paragraph("3줄 요약", styles["heading"]))
    for index, line in enumerate(summary, start=1):
        label = _xml(line.get("label", ""))
        text = _xml(line.get("text", ""))
        story.append(Paragraph(f"{index}. <b>{label}</b> {text}", styles["body"]))

    story.append(Spacer(1, 5 * mm))
    for card_key, card_label in CARD_LABELS:
        card = cards.get(card_key)
        if not card:
            continue
        story.extend(_card_story(card_label, card, styles))

    story.append(Spacer(1, 5 * mm))
    story.append(Paragraph("근거 목록", styles["heading"]))
    story.append(_evidence_table(cards, styles))

    story.append(Spacer(1, 5 * mm))
    story.append(_disclaimer_box(styles, disclaimer or str(notice.get("disclaimer") or "")))
    story.append(Spacer(1, 4 * mm))
    story.append(
        Paragraph(
            f"생성 시각: {_xml(generated_at)} (Asia/Seoul) · 데이터 기준일: {_xml(data_as_of)}",
            styles["footer"],
        )
    )

    buffer = BytesIO()
    document = SimpleDocTemplate(
        buffer,
        pagesize=A4,
        leftMargin=15 * mm,
        rightMargin=15 * mm,
        topMargin=15 * mm,
        bottomMargin=15 * mm,
        title=f"AI 입찰 코파일럿 리포트 {notice.get('bid_ntce_no', '')}",
        author="AI 입찰 코파일럿",
    )
    document.build(story)
    return buffer.getvalue()


def _register_font(path: Path) -> str:
    name = f"Copilot-{path.stem}"
    if name not in pdfmetrics.getRegisteredFontNames():
        pdfmetrics.registerFont(TTFont(name, str(path)))
    return name


def _build_styles(font: str) -> dict[str, ParagraphStyle]:
    base = ParagraphStyle(
        name="CopilotBase",
        fontName=font,
        fontSize=9.5,
        leading=14,
        wordWrap="CJK",
        textColor=colors.HexColor("#1f2937"),
    )
    return {
        "eyebrow": ParagraphStyle(
            "CopilotEyebrow",
            parent=base,
            fontSize=8.5,
            leading=12,
            textColor=colors.HexColor("#4b5563"),
        ),
        "title": ParagraphStyle("CopilotTitle", parent=base, fontSize=16, leading=22),
        "heading": ParagraphStyle(
            "CopilotHeading",
            parent=base,
            fontSize=12,
            leading=17,
            spaceAfter=4,
        ),
        "body": ParagraphStyle("CopilotBody", parent=base),
        "small": ParagraphStyle(
            "CopilotSmall",
            parent=base,
            fontSize=8.5,
            leading=12,
            textColor=colors.HexColor("#4b5563"),
        ),
        "cell": ParagraphStyle("CopilotCell", parent=base, fontSize=8.5, leading=12),
        "cell_key": ParagraphStyle(
            "CopilotCellKey",
            parent=base,
            fontSize=8.5,
            leading=12,
            textColor=colors.HexColor("#374151"),
        ),
        "empty": ParagraphStyle(
            "CopilotEmpty",
            parent=base,
            textColor=colors.HexColor("#6b7280"),
        ),
        "footer": ParagraphStyle(
            "CopilotFooter",
            parent=base,
            fontSize=8.5,
            leading=12,
            textColor=colors.HexColor("#6b7280"),
        ),
    }


def _table_style() -> TableStyle:
    return TableStyle(
        [
            ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#d1d5db")),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("LEFTPADDING", (0, 0), (-1, -1), 5),
            ("RIGHTPADDING", (0, 0), (-1, -1), 5),
            ("TOPPADDING", (0, 0), (-1, -1), 4),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
            ("BACKGROUND", (0, 0), (0, -1), colors.HexColor("#f3f4f6")),
        ]
    )


def _notice_table(notice: Mapping[str, Any], styles: dict[str, ParagraphStyle]) -> Table:
    rows = [
        ("공고번호-차수", f"{notice.get('bid_ntce_no', '')}-{notice.get('bid_ntce_ord', '')}"),
        ("수요기관", notice.get("dminstt_nm") or "-"),
        ("게시일", notice.get("notice_at") or "-"),
        ("마감일", notice.get("close_at") or "-"),
        ("개찰일", notice.get("open_at") or "-"),
        ("추정가격", _won(notice.get("presmpt_prce"))),
    ]
    data = [
        [Paragraph(_xml(key), styles["cell_key"]), Paragraph(_xml(value), styles["cell"])]
        for key, value in rows
    ]
    table = Table(data, colWidths=[38 * mm, CONTENT_WIDTH - 38 * mm])
    table.setStyle(_table_style())
    return table


def _card_story(
    card_label: str,
    card: Mapping[str, Any],
    styles: dict[str, ParagraphStyle],
) -> list[Any]:
    verdict = card.get("verdict") or {}
    verdict_label = _xml(verdict.get("label", ""))
    story: list[Any] = [
        Paragraph(f"{card_label} · {verdict_label}", styles["heading"]),
    ]
    items = card.get("items") or []
    terms = card.get("contract_terms") or []
    if not items and not terms:
        story.append(Paragraph("표시할 항목이 없습니다.", styles["empty"]))
        return story
    story.extend(_card_items(items, styles))
    if terms:
        story.append(Paragraph(CONTRACT_TERMS_LABEL, styles["heading"]))
        story.extend(_card_items(terms, styles))
    details = card.get("details")
    if details:
        story.append(Spacer(1, 2 * mm))
        story.append(_market_table(details, styles))
    story.append(Spacer(1, 4 * mm))
    return story


def _card_items(
    items: Sequence[Mapping[str, Any]],
    styles: dict[str, ParagraphStyle],
) -> list[Any]:
    """카드 항목을 상태 배지·근거와 함께 문단 목록으로 만듭니다.

    값 정보(계약 조건 정보) 항목에는 상태가 없으므로 배지를 붙이지 않습니다.
    """
    story: list[Any] = []
    for item in items:
        text = _xml(item.get("text", ""))
        status = str(item.get("status", ""))
        if status:
            label = STATUS_LABELS.get(status, status)
            text = f"[{_xml(label)}] {text}"
        story.append(Paragraph(text, styles["body"]))
        for evidence in item.get("evidence") or []:
            story.append(
                Paragraph(
                    f"{_xml(evidence.get('source', ''))} · "
                    f"{_xml(evidence.get('ref', ''))} · "
                    f"{_xml(evidence.get('value', ''))}",
                    styles["small"],
                )
            )
    return story


def _market_table(details: Mapping[str, Any], styles: dict[str, ParagraphStyle]) -> Table:
    representative = _percent_text(details.get("representative"))
    low = _percent_text(details.get("frequent_low"))
    high = _percent_text(details.get("frequent_high"))
    frequent = f"{low} ~ {high}" if low and high else "-"
    competition = details.get("competition_average")
    competition_text = f"평균 참가 {competition}개사" if competition else "-"
    winners = details.get("winner_top") or []
    winner_text = (
        ", ".join(
            f"{winner.get('bidwinnr_nm', '')}({winner.get('count', 0)}건)" for winner in winners[:5]
        )
        or "-"
    )
    rows = [
        ("대표값", representative or "-"),
        ("빈출 구간", frequent),
        ("평균 참가 경쟁사", competition_text),
        ("최근 낙찰사", winner_text),
    ]
    data = [
        [Paragraph(_xml(key), styles["cell_key"]), Paragraph(_xml(value), styles["cell"])]
        for key, value in rows
    ]
    table = Table(data, colWidths=[38 * mm, CONTENT_WIDTH - 38 * mm])
    table.setStyle(_table_style())
    return table


def _evidence_table(
    cards: Mapping[str, Mapping[str, Any]],
    styles: dict[str, ParagraphStyle],
) -> Table:
    header = ["카드", "출처", "참조", "값"]
    data: list[list[Any]] = [[Paragraph(_xml(cell), styles["cell_key"]) for cell in header]]
    for card_key, card_label in CARD_LABELS:
        card = cards.get(card_key) or {}
        groups = (
            (card_label, card.get("items") or []),
            (CONTRACT_TERMS_LABEL, card.get("contract_terms") or []),
        )
        for group_label, items in groups:
            for item in items:
                for evidence in item.get("evidence") or []:
                    data.append(
                        [
                            Paragraph(_xml(group_label), styles["cell"]),
                            Paragraph(_xml(evidence.get("source", "")), styles["cell"]),
                            Paragraph(_xml(evidence.get("ref", "")), styles["cell"]),
                            Paragraph(_xml(evidence.get("value", "")), styles["cell"]),
                        ]
                    )
    if len(data) == 1:
        data.append(
            [
                Paragraph("표시할 근거가 없습니다.", styles["empty"]),
                Paragraph("", styles["cell"]),
                Paragraph("", styles["cell"]),
                Paragraph("", styles["cell"]),
            ]
        )
    widths = [28 * mm, 30 * mm, 38 * mm, CONTENT_WIDTH - 96 * mm]
    table = Table(data, colWidths=widths, repeatRows=1)
    table.setStyle(_table_style())
    return table


def _disclaimer_box(styles: dict[str, ParagraphStyle], text: str) -> Table:
    table = Table(
        [[Paragraph(_xml(text or "이 정보는 자동 계산한 참고 자료입니다."), styles["small"])]],
        colWidths=[CONTENT_WIDTH],
    )
    table.setStyle(
        TableStyle(
            [
                ("BOX", (0, 0), (-1, -1), 0.5, colors.HexColor("#d1d5db")),
                ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#f9fafb")),
                ("LEFTPADDING", (0, 0), (-1, -1), 6),
                ("RIGHTPADDING", (0, 0), (-1, -1), 6),
                ("TOPPADDING", (0, 0), (-1, -1), 5),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
            ]
        )
    )
    return table


def _percent_text(value: Any) -> str | None:
    if value is None or value == "":
        return None
    return f"{value}%"


def _won(value: Any) -> str:
    if value is None or value == "":
        return "-"
    try:
        return f"{int(value):,}원"
    except (TypeError, ValueError):
        return f"{value}원"


def _xml(value: Any) -> str:
    """Paragraph 마크업에 넣기 전에 XML 특수 문자를 이스케이프합니다."""
    text = str(value if value is not None else "")
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
