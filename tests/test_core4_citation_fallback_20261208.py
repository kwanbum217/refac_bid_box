"""시·도 일반용역 세부기준 인용 폴백 시험.

원인 C 257건은 시·도 일반용역 적격심사 세부기준을 인용했지만 인용 문장에
세부유형(단순노무/일반)이 없어 rule_key 를 받지 못했습니다. 별표 표기, 인용
문장의 구분 표기, 공고명 업무 낱말로 세부유형을 보충하는 마지막 폴백이
(1) 이미 있는 별표 매핑, (2) 레지스트리에 없는 별표, (3) 별표 없는 기준명
인용을 각각 회수하는지, 반대로 후보가 둘이거나 번호·시행 구간이 어긋나면
키를 주지 않는지 확인합니다. 폴백은 기존 키가 없는 문서에서만 돌므로
이미 확정된 키를 바꾸지 않습니다.
"""

from __future__ import annotations

from datetime import date

DECISION = (
    " 예정가격 이하로서 낙찰하한율 87.745% 이상 최저가격으로 입찰한 자 순으로 "
    "적격심사하여 종합평점이 95점 이상인 자를 낙찰자로 결정합니다."
)


def _judge(segments: list[tuple[str, str, str]], notice_date: date | None):
    from src.app.services.method_reclass_rules import TextSegment, judge_notice_texts

    return judge_notice_texts(
        [TextSegment(file_name, location, text) for file_name, location, text in segments],
        notice_date=notice_date,
    )


def test_annex_mapping_recovers_without_work_words() -> None:
    """(1) 별표 1-1 매핑이 있는 경기도는 공고명 업무 낱말 없이도 키를 냅니다."""
    verdict = _judge(
        [
            ("입찰공고문.hwp", "문단 1", "입찰공고문"),
            (
                "입찰공고문.hwp",
                "문단 20",
                "적격심사는 「경기도 일반용역 적격심사 세부기준」"
                "(경기도 예규 제748호) [별표 1-1]에 따라 심사합니다." + DECISION,
            ),
        ],
        date(2026, 3, 1),
    )

    assert verdict.rule_key == "SERVC_LOCAL_GG_20250808_ATTACH_1_1"


def test_annex_override_maps_daejeon_1_1_to_simple_labor() -> None:
    """(1) 레지스트리에 없는 대전 별표 1-1 은 원문 별표 목록으로 보충합니다."""
    verdict = _judge(
        [
            (
                "공고문[2026년 동구청사 청소 용역].hwp",
                "문단 2",
                "적격심사는 「대전광역시 일반용역 적격심사 세부기준」"
                "(대전광역시 공고 제2025-9528호) [별표 1-1]에 따라 심사합니다." + DECISION,
            )
        ],
        date(2026, 5, 1),
    )

    assert verdict.rule_key == "SERVC_LOCAL_DAEJEON_20260101_SIMPLE_LABOR"


def test_gb_edition_reads_annex_one_as_simple_labor() -> None:
    """(1) 경북 1571 판은 별표 1 이 단순노무용역입니다."""
    verdict = _judge(
        [
            (
                "공고문[2026년 도서관 청소 용역].hwp",
                "문단 2",
                "적격심사는 「경상북도 일반용역 등 적격심사 세부기준」"
                "(경상북도 예규 제1571호) [별표 1]에 따라 심사합니다." + DECISION,
            )
        ],
        date(2026, 5, 1),
    )

    assert verdict.rule_key == "SERVC_LOCAL_GB_20260108_ATTACH_01"


def test_unmapped_annex_falls_back_to_notice_work_words() -> None:
    """(2) 서울 별표 1 은 두 세부유형에 걸리므로 공고명 청소로 단순노무를 고릅니다."""
    verdict = _judge(
        [
            (
                "[2026년 구청사 청소 용역] 공고문.hwp",
                "문단 2",
                "적격심사는 「서울특별시 일반용역 적격심사 세부기준」"
                " [별표 1]에 따라 심사합니다." + DECISION,
            )
        ],
        date(2026, 5, 1),
    )

    assert verdict.rule_key == "SERVC_LOCAL_SEOUL_20240812_SIMPLE_LABOR"


def test_no_annex_uses_work_words_and_citation_number() -> None:
    """(3) 별표 없이 기준명만 인용해도 업무 낱말과 예규 번호가 맞으면 키를 냅니다."""
    verdict = _judge(
        [
            (
                "[2026년 정수시설물 청소용역] 공고문.hwp",
                "문단 2",
                "적격심사는 「인천광역시 일반용역 적격심사 세부기준」"
                "(인천광역시 예규 제488호)에 따라 심사합니다." + DECISION,
            )
        ],
        date(2026, 5, 1),
    )

    assert verdict.rule_key == "SERVC_LOCAL_INCHEON_20251224_SIMPLE_LABOR"


def test_two_regions_give_no_key() -> None:
    """후보 규칙이 둘로 갈리면 하나를 고르지 않습니다."""
    verdict = _judge(
        [
            (
                "[2026년 구청사 청소 용역] 공고문.hwp",
                "문단 2",
                "적격심사는 「서울특별시 일반용역 적격심사 세부기준」"
                " [별표 1]에 따라 심사합니다." + DECISION,
            ),
            (
                "[2026년 구청사 청소 용역] 공고문.hwp",
                "문단 30",
                "적격심사는 「부산광역시 일반용역 적격심사 세부기준」"
                " [별표 1]에 따라 심사합니다." + DECISION,
            ),
        ],
        date(2026, 5, 1),
    )

    assert verdict.rule_key is None


def test_citation_number_mismatch_gives_no_key() -> None:
    """인용 예규 번호가 후보 규칙의 번호와 다르면 키를 주지 않습니다."""
    verdict = _judge(
        [
            (
                "[2026년 구청사 청소 용역] 공고문.hwp",
                "문단 2",
                "적격심사는 「서울특별시 일반용역 적격심사 세부기준」"
                "(서울특별시 예규 제9999호) [별표 1]에 따라 심사합니다." + DECISION,
            )
        ],
        date(2026, 5, 1),
    )

    assert verdict.rule_key is None


def test_notice_date_outside_edition_window_gives_no_key() -> None:
    """공고일이 후보 규칙의 시행 전이면 키를 주지 않습니다."""
    verdict = _judge(
        [
            (
                "[2026년 구청사 청소 용역] 공고문.hwp",
                "문단 2",
                "적격심사는 「서울특별시 일반용역 적격심사 세부기준」"
                " [별표 1]에 따라 심사합니다." + DECISION,
            )
        ],
        date(2024, 1, 1),
    )

    assert verdict.rule_key is None


def test_missing_notice_date_disables_work_word_fallback() -> None:
    """공고일이 없으면 업무 낱말 폴백은 키를 주지 않습니다."""
    verdict = _judge(
        [
            (
                "[2026년 구청사 청소 용역] 공고문.hwp",
                "문단 2",
                "적격심사는 「서울특별시 일반용역 적격심사 세부기준」"
                " [별표 1]에 따라 심사합니다." + DECISION,
            )
        ],
        None,
    )

    assert verdict.rule_key is None


def test_explicit_service_marker_keeps_existing_key() -> None:
    """인용 문장이 세부유형을 밝힌 기존 경로의 키는 그대로 유지됩니다."""
    verdict = _judge(
        [
            (
                "[2026년 구청사 청소 용역] 공고문.hwp",
                "문단 2",
                "적격심사는 「서울특별시 일반용역 적격심사 세부기준」"
                " [별표 1] 단순노무용역에 따라 심사합니다." + DECISION,
            )
        ],
        date(2026, 5, 1),
    )

    assert verdict.rule_key == "SERVC_LOCAL_SEOUL_20240812_SIMPLE_LABOR"
