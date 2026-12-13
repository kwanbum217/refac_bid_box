"""4개 업종 잔여 21건 행 키 규칙(R-A~R-H) 시험 (2026-12-13).

시·도 일반용역 적격심사 기준명만 인용하고 별표·세부유형 표기가 없어 rule_key 가 비어
있던 4개 업종 공고 21건(.orca/evidence/core4_remaining_bc_20261213.tsv)에 행 키가
붙는지 고정합니다. 규칙 근거와 공고별 기대 행은 같은 이름의 조사 문서 5장에 있습니다.

가드 세 가지를 함께 단언합니다.

- 모든 규칙은 문서 기준 키가 하나도 확정되지 않은 문서에만 적용합니다. 이미 키가 있는
  공고의 키가 그대로인지 확인합니다.
- 서울·인천 2억원 미만처럼 두 행의 인쇄 하한율·산식이 같은 구간은 단순노무 행 지목이
  없으면 키를 만들지 않습니다.
- 인쇄 하한율이 어떤 행과도 맞지 않으면 별표·금액 구간 지목과 업무 목록이 한 행을
  가리킬 때만 키를 만듭니다.

새 함수·심볼은 시험 함수 안에서 import 하지 않고 공개 진입점(judge_notice_texts)만
호출합니다. 기준 코드에서는 아래 행 기대값 시험 일부가 단언 실패로 떨어지고 이
브랜치에서 통과합니다.
"""

from __future__ import annotations

from datetime import date

import pytest

from src.app.services.method_reclass_rules import TextSegment, judge_notice_texts

BUSAN_SIMPLE = "SERVC_LOCAL_BUSAN_20250626_SIMPLE_LABOR"
SEOUL_GENERAL = "SERVC_LOCAL_SEOUL_20240812_ATTACH_01"
SEOUL_SIMPLE = "SERVC_LOCAL_SEOUL_20240812_SIMPLE_LABOR"
INCHEON_OLD_SIMPLE = "SERVC_LOCAL_INCHEON_20241204_SIMPLE_LABOR"
INCHEON_GENERAL = "SERVC_LOCAL_INCHEON_20251224_ATTACH_01"
INCHEON_SIMPLE = "SERVC_LOCAL_INCHEON_20251224_SIMPLE_LABOR"
CB_SIMPLE = "SERVC_LOCAL_CB_20231020_SIMPLE_LABOR"

# 공고문 본문의 적격심사 양성 문장입니다. 판정(verdict)이 qualification 이 되게 하는
# 최소 문장이며, 행 판정에는 쓰이지 않습니다.
_POSITIVE = "종합평점이 95점 이상인 자를 낙찰자로 결정합니다."


def _judge(notice_date: date, segments: tuple[tuple[str, str, str], ...]) -> object:
    return judge_notice_texts(
        [TextSegment(*segment) for segment in segments], notice_date=notice_date
    )


def _notice(title: str, citation: str, *, file_name: str = "입찰공고문.hwp"):
    """공고명 줄과 기준 인용 줄 두 문단을 만듭니다."""
    return (
        (file_name, "문단 0", f"용역명: {title}, {_POSITIVE}"),
        (file_name, "문단 5", citation),
    )


# --------------------------------------------------------------------------- #
# 21건 대상 공고: 기대 행 키
#
# 21건 중 18건은 규칙 R-A~R-G 로 키가 붙습니다. 나머지 3건은 다음과 같이 비웁니다.
# - R26BK01423835_000(제주공항): 기관 자체 기준이라 시·도 규칙 대상이 아니고, 공고일에
#   효력이 있는 한국공항공사 판본이 기관 레지스트리에 없습니다.
# - R25BK01218149_000, R26BK01307975_000: 인쇄율은 단순노무 행과 같지만 과업지시서가
#   설비 운전관리·기술 자격 배치를 요구해 기존 ANREV3 가드가 행 확정을 막습니다
#   (test_technical_work_list_blocks_rate_only_simple_row).
# --------------------------------------------------------------------------- #

TARGET_CASES = (
    # 부산광역시 (공고 제2025-1981호, 시행 2025-06-26): 5억원 미만 단순노무 87.745%
    (
        "R25BK01211020_000",
        date(2025, 12, 8),
        BUSAN_SIMPLE,
        _notice(
            "청소·경비·소방 용역",
            "부산광역시일반용역적격심사세부기준(공고 제2025-1981호, 2025.06.10.)"
            "(추정가격5억원미만2억원이상), 낙찰하한율 87.745%",
        ),
    ),
    (
        "R25BK01250964_000",
        date(2025, 12, 29),
        BUSAN_SIMPLE,
        _notice(
            "시설(설비·경비·미화) 관리 용역",
            "부산광역시일반용역적격심사세부기준(추정가격5억원미만2억원이상)을 적용; "
            "낙찰하한율 87.745%(단순노무에의한일반용역)",
        ),
    ),
    (
        "R26BK01260607_000",
        date(2026, 1, 6),
        BUSAN_SIMPLE,
        _notice(
            "시설(설비·경비·미화) 관리 용역",
            "부산광역시일반용역적격심사세부기준(추정가격5억원미만2억원이상)을 적용; "
            "낙찰하한율 87.745%(단순노무에의한일반용역)",
        ),
    ),
    (
        "R26BK01869825_000",
        date(2026, 12, 1),
        BUSAN_SIMPLE,
        _notice(
            "청소·경비·소방 용역",
            "부산광역시일반용역적격심사세부기준(공고 제2025-1981호)"
            "(추정가격5억원미만2억원이상), 낙찰하한율 87.745%",
        ),
    ),
    # 서울특별시 (시행 2024-08-12): 별표1 3. 단순노무 87.745%
    #
    # R25BK01218149_000 과 R26BK01307975_000 은 인쇄 87.745% 가 단순노무 행 구간 율과
    # 같지만, 첨부 과업지시서가 보일러·공조·전기설비 운전과 기술 자격자 배치를 요구해
    # 2026-12-12 ANREV3 가드가 행 확정을 막습니다. 두 공고는 아래
    # test_technical_work_list_blocks_rate_only_simple_row 에서 None 을 단언합니다.
    # 서울 별표1 3. 단순노무 외 86.745%(R-D: 별표 표기 없이 인쇄율만 일치)
    (
        "R26BK01299125_001",
        date(2026, 1, 27),
        SEOUL_GENERAL,
        _notice(
            "119구급차·감염관리실 방역소독 용역",
            "서울특별시일반용역적격심사세부기준에 따라, 낙찰하한율 86.745%",
        ),
    ),
    (
        "R26BK01345978_000",
        date(2026, 2, 20),
        SEOUL_SIMPLE,
        _notice(
            "사옥 보안(경비) 용역",
            "서울특별시일반용역적격심사세부기준에 따라, 낙찰하한율 87.745%(10억원 미만)",
        ),
    ),
    # R-E: '서울시 … 적격심사 세부기준' 약칭도 서울특별시 기준으로 읽습니다.
    (
        "R26BK01583765_000",
        date(2026, 6, 16),
        SEOUL_SIMPLE,
        _notice(
            "정동 청사 시설유지관리·서초 본원 경비 용역",
            "서울시일반용역적격심사세부기준 〈별표1〉3.추정가격5억원미만2억원이상인용역, "
            "낙찰하한율 87.745%",
        ),
    ),
    # 인쇄 율 87.745% 는 10억원 이상 구간의 단순노무 행만 냅니다. 추정가격은 공고문이
    # 직접 적은 값으로 구간을 정합니다.
    (
        "R26BK01803141_000",
        date(2026, 11, 3),
        SEOUL_SIMPLE,
        (
            (
                "입찰공고문.pdf",
                "문단 0",
                f"용역명: 시설관리(장기계속) 용역, 추정가격 15억 6,551만원, {_POSITIVE}",
            ),
            (
                "입찰공고문.pdf",
                "문단 5",
                "서울특별시일반용역적격심사세부기준에 따라, 낙찰하한율 87.745%",
            ),
        ),
    ),
    (
        "R26BK01831642_001",
        date(2026, 11, 19),
        SEOUL_SIMPLE,
        (
            (
                "입찰공고문.hwpx",
                "문단 0",
                "용역명: 27년 꿈의숲아트센터 시설·청소·경비(주차) 용역, "
                f"추정가격 14억 2,707만원, {_POSITIVE}",
            ),
            (
                "입찰공고문.hwpx",
                "문단 5",
                "서울특별시일반용역적격심사세부기준(2024.8.개정), 낙찰하한율 87.745%",
            ),
        ),
    ),
    # 인천광역시 예규 제484호(시행 2024-12-04): 별표1 1. 10억원 이상 단순노무
    (
        "R25BK01225000_000",
        date(2025, 12, 12),
        INCHEON_OLD_SIMPLE,
        (
            ("과업지시서.hwp", "문단 0", f"용역명: 송도컨벤시아 시설관리 용역, {_POSITIVE}"),
            (
                "입찰공고문.hwp",
                "문단 5",
                "인천광역시일반용역적격심사세부기준 [별표1] "
                "'1.추정가격10억원이상인일반용역', 낙찰하한율 87.745%",
            ),
        ),
    ),
    # 인천 예규 제488호(시행 2025-12-24)
    (
        "R26BK01353986_001",
        date(2026, 2, 24),
        INCHEON_SIMPLE,
        _notice(
            "시설관리·환경미화 용역",
            "인천광역시일반용역적격심사세부기준<별표1>"
            "추정가격5억원미만2억원이상인일반용역, 낙찰하한율 87.745%",
        ),
    ),
    (
        "R26BK01456290_000",
        date(2026, 4, 10),
        INCHEON_SIMPLE,
        _notice(
            "수경시설 청소 용역",
            "인천광역시일반용역적격심사세부기준(예규 제488호, 2025.12.8.), "
            "낙찰하한율 87.745%(단순노무에의한일반용역)",
        ),
    ),
    (
        "R26BK01527935_000",
        date(2026, 5, 18),
        INCHEON_SIMPLE,
        _notice(
            "연수행복체육센터 청소 용역",
            "인천광역시일반용역적격심사세부기준(예규 제488호, 2025.12.8.), "
            "낙찰하한율 87.745%(단순노무용역)",
        ),
    ),
    # 인쇄 89.995% 는 등록 구간 율과 맞지 않습니다. 공고문이 '[별표1 중 3.'으로 행을
    # 지목했고 과업이 청소뿐이므로 그 구간의 단순노무 행으로 확정합니다(R-A).
    (
        "R26BK01851765_000",
        date(2026, 11, 25),
        INCHEON_SIMPLE,
        _notice(
            "옹암체육센터 청소 용역",
            "인천광역시일반용역적격심사세부기준(2025.12.8.) "
            "[별표1 중 3.추정가격5억원미만2억원이상인일반용역], 낙찰하한율 89.995%",
        ),
    ),
    (
        "R26BK01851771_000",
        date(2026, 11, 25),
        INCHEON_SIMPLE,
        _notice(
            "연수행복체육센터 청소 용역",
            "인천광역시일반용역적격심사세부기준(2025.12.8.) "
            "[별표1 중 3.추정가격5억원미만2억원이상인일반용역], 낙찰하한율 89.995%",
        ),
    ),
    (
        "R26BK01864198_000",
        date(2026, 11, 30),
        INCHEON_SIMPLE,
        (
            (
                "과업지시서.pdf",
                "문단 0",
                f"용역명: 시설관리·환경미화 용역, 추정가격 5억원 미만, {_POSITIVE}",
            ),
            (
                "입찰공고문.hwp",
                "문단 5",
                "인천광역시일반용역적격심사세부기준에 의하여, 낙찰하한율 87.745%",
            ),
        ),
    ),
    # 인천 5억원 미만 단순노무 외 86.745%: 별표 표기 없이 인쇄율이 한 행만 가리킵니다.
    (
        "R26BK01323294_000",
        date(2026, 2, 6),
        INCHEON_GENERAL,
        (
            ("입찰공고문.hwp", "문단 0", f"용역명: 무인경비시스템 유지관리 용역, {_POSITIVE}"),
            (
                "입찰공고문.hwp",
                "문단 4",
                "낙찰하한율(86.745%)이상 최저가격으로 입찰한 업체순위로 적격심사하여 "
                "종합평점이 95점 이상",
            ),
            (
                "입찰공고문.hwp",
                "문단 5",
                "인천광역시 일반용역 등 적격심사 세부기준",
            ),
        ),
    ),
    # 충청북도 (공고 제2023-1428호, 시행 2023-10-20): 2억원 미만은 두 행의 율이 같아
    # 인쇄율로 갈리지 않습니다. 별표1 구간 지목과 업무 목록이 시설물경비뿐이므로
    # 단순노무 행을 고릅니다(R-A·R-F).
    (
        "R26BK01268609_000",
        date(2026, 1, 12),
        CB_SIMPLE,
        _notice(
            "보안인력(시설물경비) 용역",
            "충청북도일반용역적격심사세부기준(충청북도공고 제2023-1428호, 2023.10.19.) "
            "<별표1> 추정가격2억원미만, 낙찰하한율 87.745%",
        ),
    ),
)


@pytest.mark.parametrize(
    ("notice_id", "notice_date", "expected_key", "segments"),
    TARGET_CASES,
    ids=[case[0] for case in TARGET_CASES],
)
def test_remaining_notice_gets_expected_row_key(
    notice_id: str,
    notice_date: date,
    expected_key: str,
    segments: tuple[tuple[str, str, str], ...],
) -> None:
    verdict = _judge(notice_date, segments)
    assert verdict.verdict == "qualification", notice_id
    assert verdict.rule_key == expected_key, notice_id


def test_institution_row_without_registered_edition_keeps_key_empty() -> None:
    """제주공항 한국공항공사 별표2 인쇄 하한율 87.995% 는 시·도 규칙 대상이 아닙니다.

    공고일(2026-03-26)에 효력이 있는 한국공항공사 판본(지침 제777호)의 별표2 시설분야용역
    규칙은 아직 기관 레지스트리에 없고, 등록된 2026-08-14 판본의 같은 별표는 89.995% 라
    인쇄값과 다릅니다. 시·도 규칙(R-A~R-H)으로 키를 만들지 않고 비워 둡니다.
    """
    verdict = _judge(
        date(2026, 3, 26),
        (
            (
                "입찰공고문.hwp",
                "문단 0",
                "용역명: 항공유 급유시설 저장탱크 내부청소 용역 (국내입찰, 적격심사 낙찰제), "
                "추정가격 62,852,651원, 낙찰하한율 87.995%, 종합평점이 85점 이상인 자를 "
                "낙찰자로 결정합니다.",
            ),
            (
                "붙임4. 적격심사 세부기준.hwpx",
                "문단 1",
                "한국공항공사 일반용역 적격심사 세부기준 [별표2] 시설분야용역 5억원 미만 "
                "입찰가격 70점 낙찰하한율 87.995%",
            ),
        ),
    )
    assert verdict.verdict == "qualification"
    assert verdict.rule_key is None


# --------------------------------------------------------------------------- #
# 규칙별 시험: R-A ~ R-H
# --------------------------------------------------------------------------- #


def test_rule_a_annex_band_and_work_select_simple_row() -> None:
    """R-A: 별표·금액 구간 지목 + 청소 업무로 인쇄율이 맞지 않아도 행을 확정합니다.

    같은 문서의 다른 인용 문장이 별표1만 적어 '단순노무 외' 키를 내면 경합으로 키가
    비던 문서입니다. 공고일 기준 두 행 규칙이 모두 있고, 인쇄 89.995% 가 어느 행의
    구간 율과도 맞지 않으므로 업무 목록으로 행을 정합니다.
    """
    verdict = _judge(
        date(2026, 11, 25),
        (
            ("입찰공고문.hwp", "문단 0", f"용역명: 옹암체육센터 청소 용역, {_POSITIVE}"),
            (
                "입찰공고문.hwp",
                "문단 2",
                "인천광역시일반용역적격심사세부기준(2025.12.8.) "
                "[별표1 중 3.추정가격5억원미만2억원이상인일반용역], 낙찰하한율 89.995%",
            ),
            (
                "입찰공고문.hwp",
                "문단 3",
                "적용 기준은 인천광역시일반용역적격심사세부기준 [별표1]에 의합니다.",
            ),
        ),
    )
    assert verdict.verdict == "qualification"
    assert verdict.rule_key == INCHEON_SIMPLE


def test_rule_b_printed_rate_unique_match_selects_row() -> None:
    """R-B: 공고일 판본의 두 행 가운데 인쇄율과 맞는 행이 하나면 그 행을 고릅니다."""
    verdict = _judge(
        date(2026, 2, 20),
        _notice(
            "사옥 보안(경비) 용역",
            "서울특별시일반용역적격심사세부기준에 따라, 낙찰하한율 87.745%(10억원 미만)",
        ),
    )
    assert verdict.verdict == "qualification"
    assert verdict.rule_key == SEOUL_SIMPLE


def test_rule_c_declaration_after_printed_rate_selects_simple_row() -> None:
    """R-C: 인쇄 하한율 괄호의 '(단순노무에의한일반용역)' 표기를 행 지목으로 읽습니다.

    2억원 미만처럼 두 행의 율이 같은 구간에서도 공고문이 단순노무 행 적용을 밝히면
    단순노무 행을 고릅니다.
    """
    verdict = _judge(
        date(2026, 1, 6),
        _notice(
            "시설(설비·경비·미화) 관리 용역",
            "부산광역시일반용역적격심사세부기준(추정가격2억원미만), "
            "낙찰하한율 87.745%(단순노무에의한일반용역)",
        ),
    )
    assert verdict.verdict == "qualification"
    assert verdict.rule_key == BUSAN_SIMPLE


def test_rule_d_general_row_allowed_when_printed_rate_matches() -> None:
    """R-D: 별표 표기가 없어도 인쇄율이 단순노무 외 행 구간 율과 일치하면 그 행을 씁니다."""
    seoul = _judge(
        date(2026, 1, 27),
        _notice(
            "119구급차·감염관리실 방역소독 용역",
            "서울특별시일반용역적격심사세부기준에 따라, 낙찰하한율 86.745%",
        ),
    )
    incheon = _judge(
        date(2026, 2, 6),
        (
            ("입찰공고문.hwp", "문단 0", f"용역명: 무인경비시스템 유지관리 용역, {_POSITIVE}"),
            (
                "입찰공고문.hwp",
                "문단 4",
                "낙찰하한율(86.745%)이상 최저가격으로 입찰한 업체순위로 적격심사하여 "
                "종합평점이 95점 이상",
            ),
            ("입찰공고문.hwp", "문단 5", "인천광역시 일반용역 등 적격심사 세부기준"),
        ),
    )
    assert seoul.verdict == "qualification"
    assert seoul.rule_key == SEOUL_GENERAL
    assert incheon.verdict == "qualification"
    assert incheon.rule_key == INCHEON_GENERAL


def test_rule_e_seoul_shorthand_is_read_as_seoul_metropolitan() -> None:
    """R-E: '서울시 일반용역 적격심사 세부기준' 약칭을 서울특별시 기준으로 읽습니다."""
    verdict = _judge(
        date(2026, 6, 16),
        _notice(
            "청소 용역",
            "서울시일반용역적격심사세부기준 추정가격5억원미만2억원이상인용역, 낙찰하한율 87.745%",
        ),
    )
    assert verdict.verdict == "qualification"
    assert verdict.rule_key == SEOUL_SIMPLE


def test_rule_f_conflict_resolved_by_band_and_work_row() -> None:
    """R-F: 같은 별표가 두 행을 실은 판본에서 구간 지목 + 업무 목록으로 행을 확정합니다.

    충북 2억원 미만은 두 행의 율이 같고 공고가 '단순노무 외' 행을 지목하지 않았으며
    과업이 시설물경비뿐이므로 단순노무 행을 고릅니다. 인쇄율만으로 행을 고르는 경로가
    없다는 점도 함께 고정합니다.
    """
    verdict = _judge(
        date(2026, 1, 12),
        _notice(
            "보안인력(시설물경비) 용역",
            "충청북도일반용역적격심사세부기준(충청북도공고 제2023-1428호, 2023.10.19.) "
            "<별표1> 추정가격2억원미만, 낙찰하한율 87.745%",
        ),
    )
    assert verdict.verdict == "qualification"
    assert verdict.rule_key == CB_SIMPLE


def test_rule_g_work_word_collision_resolved_by_printed_rate() -> None:
    """R-G: 업무 낱말이 두 갈래로 읽혀도 인쇄율이 한 행을 가리키면 그 행을 씁니다.

    부산 '청소·경비·소방' 공고는 단순노무와 전문 업무 낱말이 함께 있어 종전에는 행을
    확정하지 않았습니다. 5억원 미만 단순노무 87.745% / 단순노무 외 86.745% 이므로
    인쇄 87.745% 가 단순노무 행을 가리킵니다.
    """
    verdict = _judge(
        date(2025, 12, 8),
        _notice(
            "청소·경비·소방 용역",
            "부산광역시일반용역적격심사세부기준(공고 제2025-1981호, 2025.06.10.)"
            "(추정가격5억원미만2억원이상), 낙찰하한율 87.745%",
        ),
    )
    assert verdict.verdict == "qualification"
    assert verdict.rule_key == BUSAN_SIMPLE


def test_rule_h_reference_guideline_negation_not_document_negative() -> None:
    """R-H: 예규 전문의 공법선정 문장을 공고 전체 부정으로 읽지 않습니다.

    공고문 본문에 적격심사 양성 문장이 있고 업무가 4개 업종(청사 시설·설비 관리)이면
    첨부한 지방자치단체 입찰 및 계약집행기준의 공법선정 문장은 그 공고의 방식이
    아닙니다.
    """
    verdict = _judge(
        date(2026, 11, 26),
        (
            (
                "입찰공고문.hwp",
                "문단 0",
                f"용역명: 배수지 청사 시설 설비 유지관리 용역, {_POSITIVE}",
            ),
            (
                "입찰공고문.hwp",
                "문단 1",
                "적격심사 기준은 서울특별시 일반용역 적격심사 세부기준에 따릅니다.",
            ),
            (
                "지방자치단체 입찰 및 계약집행기준.hwp",
                "문단 1",
                "지방자치단체 입찰 및 계약집행기준에 따라 최고점수를 받은 자를 "
                "공법선정자로 선정한다",
            ),
        ),
    )
    assert verdict.verdict == "qualification"


def test_rule_h_keeps_negative_when_work_is_not_core4() -> None:
    """R-H 가드: 4개 업종 업무가 아닌 공고의 부정 판정은 그대로 둡니다."""
    verdict = _judge(
        date(2026, 11, 26),
        (
            (
                "입찰공고문.hwp",
                "문단 0",
                f"용역명: 계측기 데이터 분석 용역, {_POSITIVE}",
            ),
            (
                "입찰공고문.hwp",
                "문단 1",
                "적격심사 기준은 서울특별시 일반용역 적격심사 세부기준에 따릅니다.",
            ),
            (
                "지방자치단체 입찰 및 계약집행기준.hwp",
                "문단 1",
                "지방자치단체 입찰 및 계약집행기준에 따라 최고점수를 받은 자를 "
                "공법선정자로 선정한다",
            ),
        ),
    )
    assert verdict.verdict == "not_qualification"


# --------------------------------------------------------------------------- #
# 음성 시험: 키를 만들면 안 되는 경로
# --------------------------------------------------------------------------- #


def test_under_two_eok_equal_rate_keeps_key_empty() -> None:
    """서울·인천 2억원 미만 동일율 구간은 단순노무 행 지목이 없으면 키를 만들지 않습니다.

    인천 무인경비 통합관리 공고는 별표1 4. 2억원 미만을 지목하고 87.745% 를 인쇄하지만,
    이 구간은 두 행의 산식·통과점수·율이 같아 어느 행인지 원문으로 가릴 수 없습니다.
    """
    verdict = _judge(
        date(2026, 11, 25),
        _notice(
            "무인경비시스템 통합관리 용역",
            "인천광역시일반용역적격심사세부기준(2025.12.8.) [별표1] 4. 추정가격 2억원 미만인 "
            "일반용역, 낙찰하한율 87.745%",
        ),
    )
    assert verdict.verdict == "qualification"
    assert verdict.rule_key is None


def test_printed_rate_matching_no_row_keeps_key_empty() -> None:
    """인쇄율이 두 행 어느 구간 율과도 맞지 않고 별표 지목도 없으면 키를 만들지 않습니다."""
    verdict = _judge(
        date(2026, 11, 25),
        _notice(
            "자동제어설비 정비 용역",
            "인천광역시일반용역적격심사세부기준(2025.12.8.), 낙찰하한율 89.995%",
        ),
    )
    assert verdict.verdict == "qualification"
    assert verdict.rule_key is None


TECHNICAL_WORK_CASES = (
    (
        "R25BK01218149_000",
        date(2025, 12, 10),
        "서울시교통문화교육원 시설관리용역 공개입찰 공고문.hwp",
        "서울시교통문화교육원 시설관리용역 과업지시서.hwp",
        "서울시교통문화교육원 시설관리용역",
        "❍ 본 용역은 적격심사대상 용역으로, 서울특별시 일반용역 적격심사 세부기준"
        "(2024.8.시행, 2024.8.12.) 추정가격 5억 원 미만 2억 원 이상 용역에 의하며,"
        "예정가격 이하로서 낙찰하한율(87.745%) 이상 최저가격으로 입찰한 순으로"
        "적격심사하여 종합평점이 95점 이상을 얻은 자를 낙찰자로 결정합니다.",
        (
            "소 장 : 기계설비, 보일러, 냉난방기, 공기조화기, 팬코일, 배관설비, 가스설비",
            "소 장 : 보일러취급(가스) 기능사 이상 자격 소지자 또는 해당 실무 경력 5년 이상",
            "전 기 원 : 전기 기능사 이상 자격 소지자 또는 해당 실무 경력 2년 이상",
        ),
    ),
    (
        "R26BK01307975_000",
        date(2026, 2, 2),
        "(공고문) [긴급]서울특별시교육청 신청사 시설관리 용역.hwp",
        "과업지시서 및 특수조건(시설관리).hwp",
        "서울특별시교육청 신청사 시설관리 용역",
        "나.적격심사는「서울특별시일반용역적격심사세부기준」<별표1>의1. 추정가격 구간 "
        "10억 원 이상인 용역의 평가기준에 따라, 예정가격 이하로서 예정가격 대비 "
        "낙찰하한율(87.745%) 이상인 최저가 입찰자 순으로 심사하여 종합평점이 95점 이상인 "
        "자를 낙찰자로 결정합니다.",
        (
            "가. 공조, 전력, 조명, 소방·방재 등의 24시간 감시·운전체계 구축 및 설비 운전",
            "다. 냉온수기, 보일러 운전 및 지열 등 열원설비 유지관리",
            "제16조(전기설비 관리) 수·배전설비, 비상발전설비, 전력감시제어설비 등 전기계통",
        ),
    ),
)


@pytest.mark.parametrize(
    ("notice_id", "notice_date", "notice_file", "task_file", "title", "quote", "work"),
    TECHNICAL_WORK_CASES,
    ids=[case[0] for case in TECHNICAL_WORK_CASES],
)
def test_technical_work_list_blocks_rate_only_simple_row(
    notice_id: str,
    notice_date: date,
    notice_file: str,
    task_file: str,
    title: str,
    quote: str,
    work: tuple[str, ...],
) -> None:
    """과업 목록이 설비 운전관리·기술 자격을 요구하면 인쇄율만으로 단순노무 행을 고르지 않습니다.

    두 공고의 인쇄 87.745% 는 단순노무 행 구간 율과 같지만, 과업지시서가 보일러·공조·
    전기설비 운전과 기술 자격자 배치를 요구합니다. 인쇄율 근거와 업무 목록 근거가
    어긋나므로 행을 확정하지 않습니다(2026-12-12 ANREV3 가드 유지). 증거 문서 4.2절이
    두 공고를 단순노무 행으로 적었지만, 같은 저장소의 기존 가드 시험과 충돌하므로 가드를
    지키고 여기에서 None 을 고정합니다.
    """
    segments = [
        (notice_file, "문단 0", f"가. 용 역 명 : {title}"),
        (notice_file, "문단 1", quote),
        *((task_file, f"문단 {index}", text) for index, text in enumerate(work)),
    ]
    verdict = _judge(notice_date, tuple(segments))
    assert verdict.verdict == "qualification", notice_id
    assert verdict.rule_key is None, notice_id


def test_existing_row_key_is_not_changed() -> None:
    """이미 키가 있는 공고의 행 판정은 그대로입니다(서울·인천 기존 경로)."""
    seoul_general = _judge(
        date(2026, 5, 13),
        (
            (
                "공고문.hwp",
                "문단 0",
                "라. 본 입찰은 적격심사 대상 용역으로 서울특별시 일반용역 적격심사 세부기준의 "
                "추정가격 2억원 미만인 용역을 적용하며, 낙찰하한율(87.745%) 이상 최저가격으로 "
                "입찰한 자 중 종합평점이 95점 이상인 자를 낙찰자로 결정합니다.",
            ),
        ),
    )
    seoul_simple = _judge(
        date(2026, 2, 2),
        _notice(
            "신청사 시설관리 용역",
            "서울특별시일반용역적격심사세부기준 <별표1>의 1.추정가격10억원이상인용역, "
            "낙찰하한율 87.745%",
        ),
    )
    assert seoul_general.verdict == "qualification"
    assert seoul_general.rule_key == SEOUL_GENERAL
    assert seoul_simple.verdict == "qualification"
    assert seoul_simple.rule_key == SEOUL_SIMPLE
