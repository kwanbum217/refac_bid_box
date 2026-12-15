"""core4 NEWGAP2: FETCHNEW 재판정 키 없음 2건의 원인과 첨부 OCR 렌더 배율 계약 시험.

정본:
 - .orca/capsules/task_69bae32016d3/capsule.yaml
 - docs/analysis/core4_textgap_20261215.md 3단계 절

이 파일이 고정하는 것:

 (a) 첨부 PDF 의 OCR 렌더 배율은 A4 쪽을 OCR 렌더 상한(2200px)까지 키운다.
     기존 기본 배율 2.0 은 A4 쪽을 1684px 로 그려, 강조 표시된 작은 인용 블록을
     통째로 놓쳤다(대구 시설물경비용역 공고문 3쪽의 예규 제223호·별표 1 인용).
 (b) 긴 쪽도 쪽 이미지 상한을 넘지 않는다.
 (c) 그 인용 문장이 확보되면 판정이 대구광역시 구판 별표 1 키를 붙인다.
 (d) 환경부고시 건설폐기물처리용역 기준처럼 레지스트리에 없는 기준은 근거가
     있어도 키를 지어내지 않는다.

원문 문장은 공유 텍스트 저장소에 실제로 저장된 OCR 문단을 그대로 옮겼습니다.
실물 모델·Redis·MySQL·OCR 엔진은 호출하지 않습니다.
"""

from __future__ import annotations

from datetime import date


def test_attachment_ocr_renders_a4_page_at_the_render_side_cap() -> None:
    from src.app.services.attachments.extract import (
        ATTACHMENT_OCR_MAX_RENDER_SIDE,
        _ocr_render_scale,
    )

    scale = _ocr_render_scale(595.0, 842.0)

    assert round(842.0 * scale) == ATTACHMENT_OCR_MAX_RENDER_SIDE
    assert scale > 2.0


def test_attachment_ocr_render_scale_keeps_long_page_within_the_side_cap() -> None:
    from src.app.services.attachments.extract import (
        ATTACHMENT_OCR_MAX_RENDER_SIDE,
        ATTACHMENT_OCR_RENDER_SCALE,
        _ocr_render_scale,
    )

    assert _ocr_render_scale(20000.0, 1000.0) * 20000.0 <= ATTACHMENT_OCR_MAX_RENDER_SIDE
    assert _ocr_render_scale(0.0, 0.0) == ATTACHMENT_OCR_RENDER_SCALE


def test_daegu_security_notice_citation_attaches_the_annex1_rule_key() -> None:
    from src.app.services.method_reclass_rules import TextSegment, judge_notice_texts

    segments = [
        TextSegment(
            "1. 입찰공고문(안).pdf",
            "쪽 3",
            "다.적격심사기준은 [대구광역시 일반용역 적격심사 세부기준(예규 제223호)\n"
            "[별표1] 단순노무 일반용역 적격심사 평가 기준 추정가격 2억원 이상 심사\n"
            "를 낙찰자로 선정합니다.",
        )
    ]

    verdict = judge_notice_texts(
        segments,
        notice_date=date(2026, 12, 14),
        estimated_price=787_700_702,
    )

    assert verdict.verdict == "qualification"
    assert verdict.rule_key == "SERVC_LOCAL_DAEGU_20220930_ATTACH_01"
    assert verdict.standard_ref == "별표 1"


def test_moe_construction_waste_standard_does_not_invent_a_rule_key() -> None:
    from src.app.services.method_reclass_rules import TextSegment, judge_notice_texts

    segments = [
        TextSegment(
            "1.공고서(심청소하천).hwpx",
            "문단 28",
            "가. 낙찰자 결정은「건설폐기물처리용역 적격업체 평가기준」(환경부고시)에 의거"
            "【추정가격 5억원 미만 2억원 이상인 용역】용역기준을 적용하며, 예정가격 이하로서"
            " 최저가 입찰자(낙찰하한율 86.745%)순으로 적격심사하여 종합평점이 95점 이상인 자를"
            " 낙찰자로 결정합니다.",
        )
    ]

    verdict = judge_notice_texts(
        segments,
        notice_date=date(2026, 12, 14),
        estimated_price=280_520_000,
    )

    assert verdict.rule_key is None
