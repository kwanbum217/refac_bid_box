"""2025년 4개 업종 공고 3건의 기준표 키 배정과 조달청 시설분야 키 차단 시험입니다."""

from datetime import date

import pytest

from src.app.services.method_reclass_rules import TextSegment, judge_notice_texts


def _segments(*docs: tuple[str, list[str]]) -> list[TextSegment]:
    return [
        TextSegment(file_name=name, location=f"문단 {index}", text=text)
        for name, texts in docs
        for index, text in enumerate(texts, start=1)
    ]


def _judge(
    segments: list[TextSegment],
    notice_date: date,
    price: int,
    lower_rate: str = "87.745",
):
    return judge_notice_texts(
        segments,
        notice_date=notice_date,
        estimated_price=price,
        registration_lower_rate=lower_rate,
    )


def test_quoted_short_local_citation_gets_key() -> None:
    segments = _segments(
        (
            "2026년 청사 및 청소 관리 용역.xlsx",
            [
                "청사관리 및 청소 경비 용역 입찰공고",
                "나. 본 입찰은 적격심사 대상용역이며, 예정가격이하 낙찰하한율(87.745%) 이상 최저가 "
                "입찰자를 대상으로 「광주광역시 일반용역 적격심사」기준에 따라 낙찰자를 결정합니다.",
            ],
        ),
        (
            "2026년 청사관리 및 청소경비 용역 과업지시서.hwp",
            ["청사관리 및 청소, 경비 용역 과업지시서", "청소 및 경비 업무를 수행합니다."],
        ),
    )

    verdict = _judge(segments, date(2025, 12, 2), 198_854_231)

    assert verdict.rule_key == "SERVC_LOCAL_GWANGJU_20221115_ATTACH_1_1"


def test_attached_mois_annex_conflict_does_not_hide_local_key() -> None:
    annex = "[개정전문] 지방자치단체 입찰시 낙찰자 결정기준.hwpx"
    heading = "■ 지방자치단체 입찰시 낙찰자 결정기준 제2장의2 기술·학술연구 용역 적격심사 세부기준"
    segments = _segments(
        (
            "청소경비용역 입찰공고문.hwp",
            [
                "청소경비 용역 입찰 공고",
                "가. 예정가격이하 낙찰하한률(87.745%) 이상 최저가격으로 입찰한 자 순으로 "
                "『경상북도 일반용역 등 적격심사 세부기준』에 의거 평가한 결과 종합평점이 "
                "95점 이상인 자를 낙찰자로 결정합니다.",
                "가.「지방자치단체 입찰 및 계약 집행기준」에 따라 단순노무용역계약의 노무비 "
                "구분 관리제가 적용됩니다.",
            ],
        ),
        (
            annex,
            [
                f"{heading} [별표 1]",
                "기술 관련법령에 따라 사업수행능력평가(P.Q)를 하는 기술용역 평가기준",
                "1. 추정가격이 10억원 이상 P.Q 대상 기술용역의 평가기준",
                "구분 평가항목 배점",
                "주) 세부 평가방법은 따로 정합니다.",
                f"{heading} [별표 3]",
                "사업수행능력평가(P.Q) 대상이 아닌 재난복구 기술용역 평가기준",
                "1. 추정가격이 1억원 이상 평가기준",
            ],
        ),
    )

    verdict = _judge(segments, date(2025, 12, 8), 126_532_645)

    assert verdict.rule_key == "SERVC_LOCAL_GB_20241212_ATTACH_02"


def _seoul_segments(extra: str = "") -> list[TextSegment]:
    return _segments(
        (
            "송파구청 민원안내도우미 위탁 용역.hwp",
            [
                "민원안내도우미 위탁 용역 입찰공고",
                "추정가격",
                "183,272,727원",
                "◦ 낙찰자 결정은 지방자치단체를 당사자로 하는 계약에 관한법률 및 "
                "서울특별시일반용역적격심사세부기준 으로 평가하며, 예정가격이하로서 "
                "낙찰하한율이상 최저가로 입찰한자 순으로 심사하여 종합평점이 95점 이상을 "
                "얻은 자를 낙찰자로 결정합니다." + extra,
            ],
        )
    )


def test_equivalent_band_without_printed_rate_gets_general_key() -> None:
    verdict = _judge(_seoul_segments(), date(2025, 12, 1), 183_272_727)

    assert verdict.rule_key == "SERVC_LOCAL_SEOUL_20240812_ATTACH_01"


def test_equivalent_band_with_other_stated_rate_has_no_key() -> None:
    segments = _seoul_segments(" 낙찰하한율 87.995%이상")

    verdict = _judge(segments, date(2025, 12, 1), 183_272_727, lower_rate="87.995")

    assert verdict.rule_key is None


_PPS_FACILITY_RULE = "SERVC_QUAL_PRE_20250901_ATTACH_01"
_PPS_PLEDGE = (
    "1. 인건비는 조달청 일반용역 적격심사 세부기준 [별표 2] '3. 근로조건 이행계획의 적정성 "
    "평가기준'에 따라 예정가격 산정시 적용한 노임에 낙찰률을 곱한 수준 이상의 임금을 "
    "지급하겠습니다."
)


def _pps_segments(
    decision: str, *attachments: tuple[str, list[str]], rate: str = "87.995"
) -> list[TextSegment]:
    return _segments(
        (
            "시설물 청소용역 입찰공고문.hwp",
            [
                "시설물 청소 및 경비 용역 입찰공고",
                f"적격심사 대상용역이며 낙찰하한율({rate}%) 이상 최저가 입찰자부터 심사하여 "
                "종합평점이 85점 이상인 자를 낙찰자로 결정합니다.",
                decision,
                _PPS_PLEDGE,
            ],
        ),
        *attachments,
    )


def _pps_judge(segments: list[TextSegment]):
    return _judge(segments, date(2025, 6, 18), 90_000_000, lower_rate="87.995")


_OWN_DECISION = "(우리 사무소 2025년 시설분야 청소용역 사업수행능력 세부평가기준(안))"
_DERIVED_SENTENCE = (
    "이 기준은 조달청 일반용역 적격심사 세부기준(2023. 3. 2.)을 기초로 "
    "국토관리사무소에서 집행하는 청소용역에 적용할 적격심사 세부기준을 정한다."
)
_PPS_POST_RULE = "SERVC_QUAL_POST_20260526_ATTACH_01"


def _annex(*texts: str) -> tuple[str, list[str]]:
    return ("청소용역 평가기준(안).hwp", [_DERIVED_SENTENCE, *texts])


def _cap(ratio: int) -> str:
    return f"입찰가격이 예정가격의 {ratio}% 이상인 경우의 평점은 55점으로 한다."


def test_own_standard_blocks_pps_facility_key() -> None:
    segments = _pps_segments(_OWN_DECISION, _annex(_cap(96)))

    assert _pps_judge(segments).rule_key is None


def test_standard_derived_from_pps_blocks_pps_facility_key() -> None:
    segments = _pps_segments("세부기준은 첨부를 확인하시기 바랍니다.", _annex(_cap(96)))

    assert _pps_judge(segments).rule_key is None


@pytest.mark.parametrize(
    ("notice_date", "cap", "lower_rate", "expected"),
    [
        (date(2025, 9, 18), 94, "87.995", _PPS_FACILITY_RULE),
        (date(2025, 9, 18), 96, "87.995", None),
        (date(2026, 6, 18), 96, "89.995", _PPS_POST_RULE),
        (date(2026, 6, 18), 94, "89.995", None),
    ],
)
def test_own_standard_cap_decides_pps_key_by_notice_date(
    notice_date: date, cap: int, lower_rate: str, expected: str | None
) -> None:
    segments = _pps_segments(_OWN_DECISION, _annex(_cap(cap)), rate=lower_rate)

    assert _judge(segments, notice_date, 90_000_000, lower_rate=lower_rate).rule_key == expected


def test_derived_standard_base_ratio_of_other_edition_blocks_key() -> None:
    segments = _pps_segments(
        "세부기준은 첨부를 확인하시기 바랍니다.",
        _annex("평점 = 60 - 5 * |(93/100 - 입찰가격/예정가격) * 100|"),
    )

    assert _pps_judge(segments).rule_key is None


def test_unreadable_formula_keeps_pps_key() -> None:
    segments = _pps_segments(_OWN_DECISION, _annex("입찰가격 평점 산식은 별표를 따른다."))

    assert _pps_judge(segments).rule_key == _PPS_FACILITY_RULE


def test_mixed_declaration_with_derived_annex_follows_formula() -> None:
    decision = (
        "본 용역은 「조달청 일반용역 적격심사 세부기준」 및 우리 사무소에서 자체 마련한 "
        "세부기준이 적용되는 입찰입니다."
    )

    same = _pps_segments(decision, _annex(_cap(94)))
    other = _pps_segments(decision, _annex(_cap(96)))

    assert _pps_judge(same).rule_key == _PPS_FACILITY_RULE
    assert _pps_judge(other).rule_key is None


@pytest.mark.parametrize("word", ["해당 청소용역", "해당 공사", "해당 기관", "담당 기관"])
def test_words_ending_in_dang_are_not_own_standard(word: str) -> None:
    decision = f"{word}은 조달청 일반용역 적격심사 세부기준에 따라 심사합니다."
    segments = _pps_segments(decision, ("평가 참고.hwp", [_cap(96)]))

    assert _pps_judge(segments).rule_key == _PPS_FACILITY_RULE


def test_applied_local_standard_blocks_pps_facility_key() -> None:
    segments = _pps_segments(
        "「경기도 일반용역 적격심사 세부기준」에 의하여 적격심사하여 낙찰자를 결정합니다."
    )

    assert _pps_judge(segments).rule_key is None


def test_pps_standard_quoted_by_own_office_keeps_key() -> None:
    segments = _pps_segments("우리 사무소 “조달청 일반용역 적격심사 세부기준”(아래첨부) 참조")

    assert _pps_judge(segments).rule_key == _PPS_FACILITY_RULE


def test_institution_certificate_sentence_is_not_own_standard() -> None:
    segments = _pps_segments("당 기관에서 발행한 실적증명서를 제출하여야 세부기준상 인정합니다.")

    assert _pps_judge(segments).rule_key == _PPS_FACILITY_RULE
