"""2026-12-25 key29 B수정: 지방자치단체·산하기관 6건 등록 지역 기준 키 배정 회귀 시험."""

from __future__ import annotations

from datetime import date

from src.app.services.method_reclass_rules import TextSegment, judge_notice_texts

LOWER_METHOD = "제한적최저가(낙찰하한율)-제한적최저가(낙찰하한율)"


def _judge(segments, notice_date, lower_rate):
    return judge_notice_texts(
        segments,
        notice_date=notice_date,
        registration_method_name=LOWER_METHOD,
        registration_lower_rate=lower_rate,
    )


def test_seoul_service_notice_without_notice_filename_gets_equivalent_key():
    segments = [
        TextSegment(
            "2026년도 가로정비(사후관리) 용역.hwp",
            "문단 19",
            "낙찰자 결정은 지방자치단체를 당사자로 하는 계약에 관한법률 및 "
            "서울특별시일반용역적격심사세부기준에 의거 평가하며, 예정가격이하로서 "
            "낙찰하한율이상(87.745%) 최저가로 입찰한자 순으로 심사하여 종합평점이 "
            "95점 이상을 얻은 자를 낙찰자로 결정합니다.",
        ),
        TextSegment("2026년도 가로정비(사후관리) 용역.hwp", "표 1 셀 7", "추정가격"),
        TextSegment("2026년도 가로정비(사후관리) 용역.hwp", "표 1 셀 8", "186,778,181원"),
    ]

    verdict = _judge(segments, date(2026, 1, 12), "87.745")

    assert verdict.rule_key == "SERVC_LOCAL_SEOUL_20240812_ATTACH_01"
    assert verdict.quote_basis == "두 행 동치"


def test_gwangju_contact_and_issuer_note_do_not_split_region():
    from src.app.services.method_reclass_rules import _dedupe_segments, _remaining_rule_region

    segments = [
        TextSegment(
            "2027년도 전남광주통합특별시장애인국민체육센터 청소 및 경비용역 입찰공고문.hwp",
            "문단 32",
            "나. 낙찰자 결정은 예정가격 이하로 87.745%이상으로 입찰한자 중 최저가로 "
            "입찰한자 순으로 전남광주통합특별시 일반용역적격심사세부기준에 의거 "
            "적격심사한 후 종합평점이 95점 이상인 자를 낙찰자로 결정 합니다.",
        ),
        TextSegment(
            "2027년도 전남광주통합특별시장애인국민체육센터 청소 및 경비용역 입찰공고문.hwp",
            "문단 61",
            "(6) 전남광주통합특별시 일반용역 적격심사세부기준(광주광역시 예규)",
        ),
        TextSegment(
            "2027년도 전남광주통합특별시장애인국민체육센터 청소 및 경비용역 입찰공고문.hwp",
            "문단 71",
            "기타 용역내용(과업지시서 및 물량내역서 등)의 열람 및 문의사항, "
            "입찰·적격심사 및 계약체결에 관한 사항은 광주광역시장애인체육회 "
            "기획총무팀으로 문의하시기 바랍니다.",
        ),
    ]

    prepared = _dedupe_segments(segments)
    assert _remaining_rule_region(prepared) == "전남광주통합특별시"

    verdict = _judge(segments, date(2026, 11, 9), "87.745")

    assert verdict.rule_key == "SERVC_LOCAL_JNGJ_20260716_ATTACH_01"


def test_remaining_rule_region_keeps_genuine_two_region_citation_unresolved():
    from src.app.services.method_reclass_rules import _dedupe_segments, _remaining_rule_region

    segments = [
        TextSegment(
            "공고문.hwp",
            "문단 10",
            "서울특별시 일반용역 적격심사 세부기준과 부산광역시 일반용역 "
            "적격심사 세부기준을 함께 적용합니다.",
        )
    ]

    assert _remaining_rule_region(_dedupe_segments(segments)) is None


def test_chungnam_edition_number_with_ho_between_year_and_serial_is_read():
    from src.app.services.method_reclass_rules import _local_edition_numbers

    assert _local_edition_numbers("충청남도공고제2026호-1235호") == {("공고", "2026-1235")}


def test_asan_youth_center_cleaning_notice_gets_chungnam_facility_key():
    segments = [
        TextSegment(
            "27년 청소용역 입찰공고문.pdf",
            "쪽 3",
            "나. 낙찰자 결정은 「충청남도 일반용역 적격심사 세부기준」"
            "(충청남도 공고 제2026호-1235호)에 따라 예정가격 이하로서 "
            "낙찰하한율 87.995% 이상으로 입찰한 자 중 최저가격으로 입찰한 자부터 "
            "순서대로 적격심사를 실시하여 종합평점 85점 이상인 자를 낙찰자로 결정합니다.",
        ),
        TextSegment("27년 청소용역 입찰공고문.pdf", "문단 12", "기초금액 154,403,000원"),
    ]

    verdict = _judge(segments, date(2026, 12, 16), "87.995")

    assert verdict.rule_key == "SERVC_LOCAL_CHUNGNAM_20260713_ATTACH_01"


def test_asan_youth_culture_house_facility_cleaning_gets_chungnam_facility_key():
    segments = [
        TextSegment(
            "붙임1 2027년 아산시청소년문화의집 시설 청소용역 공고.hwp",
            "문단 32",
            "나. 낙찰자 결정은「지방자치단체를 당사자로 하는 계약에 관한 법률 시행령」"
            "제42조 및 「충청남도 일반용역 적격심사 세부기준」(충청남도 공고 "
            "제2026호-1235호)에 따라 예정가격 이하로서 낙찰하한율 87.995% 이상으로 "
            "입찰한 자 중 최저가격으로 입찰한 자부터 순서대로 적격심사를 실시하여 "
            "종합평점 85점 이상인 자를 낙찰자로 결정합니다.",
        ),
        TextSegment(
            "붙임1 2027년 아산시청소년문화의집 시설 청소용역 공고.hwp",
            "문단 8",
            "기초금액 126,720,000원",
        ),
    ]

    verdict = _judge(segments, date(2026, 12, 21), "87.995")

    assert verdict.rule_key == "SERVC_LOCAL_CHUNGNAM_20260713_ATTACH_01"


def test_cheonan_welfare_center_operation_notice_gets_chungnam_facility_key():
    segments = [
        TextSegment(
            "2027년 입찰공고문.hwp",
            "문단 28",
            "가. 위 “2”조에서 정한 입찰참가 적격자로 인정되고 예정가격 이하로서 "
            "유효하게 입찰한 업체 중 최저가 입찰자 순으로(낙찰 하한율 87.995%) "
            "충청남도 일반용역 적격심사 세부 기준에 의거 심사하여 85점 이상인 "
            "업체를 낙찰자로 결정합니다.",
        ),
        TextSegment(
            "2027년 입찰공고문.hwp",
            "쪽 1",
            "용역명: 시설운영관리 용역 (청소, 경비, 시설관리)",
        ),
    ]

    verdict = _judge(segments, date(2026, 11, 16), "87.995")

    assert verdict.rule_key == "SERVC_LOCAL_CHUNGNAM_20260713_ATTACH_01"


def test_chungbuk_under_two_hundred_million_gets_equivalent_general_key():
    segments = [
        TextSegment(
            "1. 2027년 유네스코국제무예센터 건물 위탁관리 용역_입찰공고.hwp",
            "문단 34",
            "본 용역의 적격심사는 충청북도 일반용역 적격심사 세부기준(충청북도 공고 "
            "제2023-1428호, 2023.10.18.)에 따라 예정가격 이하로서 낙찰하한율(87.745%)"
            "이상 최저가 입찰자 순으로 적격심사하여 종합평점이 95점 이상인 "
            "입찰자를 낙찰자로 결정합니다.",
        ),
        TextSegment(
            "1. 2027년 유네스코국제무예센터 건물 위탁관리 용역_입찰공고.hwp",
            "문단 10",
            "적격심사 대상 추정가격은 2억원 미만입니다.",
        ),
    ]

    verdict = _judge(segments, date(2026, 12, 4), "87.745")

    assert verdict.rule_key == "SERVC_LOCAL_CB_20231020_ATTACH_01"
    assert verdict.quote_basis == "두 행 동치"


def test_geumsan_without_province_standard_stays_blank():
    segments = [
        TextSegment(
            "공고문(원본)_제44회 금산세계인삼축제 질서유지 및 안전관리 용역.hwpx",
            "문단 13",
            "기초금액 : 56,400,000원 (추정가격: 51,272,727원)",
        ),
        TextSegment(
            "공고문(원본)_제44회 금산세계인삼축제 질서유지 및 안전관리 용역.hwpx",
            "문단 20",
            "나. 낙찰자 결정은 「지방자치단체를 당사자로 하는 계약에 관한 법률 시행령」 "
            "제42조에 따라 예정가격 이하로서 낙찰하한율 87.745% 이상으로 입찰한 자 중 "
            "최저가격으로 입찰한 자부터 적격심사를 실시하여 85점 이상인 자를 "
            "낙찰자로 결정합니다.",
        ),
    ]

    verdict = _judge(segments, date(2026, 9, 8), "87.745")

    assert verdict.verdict == "qualification"
    assert verdict.rule_key is None


def test_bupyeong_explicit_simple_labor_standard_without_rule_stays_blank():
    segments = [
        TextSegment(
            "2026년 11월 26일 2027년 시설관리용역 입찰공고문.pdf",
            "문단 25",
            "- 적격심사 기준 : 인천광역시 단순 노무 용역 적격심사 세부 기준",
        ),
        TextSegment(
            "2026년 11월 26일 2027년 시설관리용역 입찰공고문.pdf",
            "문단 29",
            "다. 낙찰자 결정 : 예정가격 이하로서 낙찰하한가격(89.995%) 이상 투찰한 "
            "입찰자 중 최저가로 입찰한 자 순으로 적격심사를 실시하며 적격 심사결과 "
            "종합평점이 95점 이상인 자를 낙찰자로 결정합니다.",
        ),
        TextSegment(
            "2026년 11월 26일 2027년 시설관리용역 입찰공고문.pdf",
            "문단 9",
            "기초금액 : 309,445,000원(부가세 포함)",
        ),
        TextSegment(
            "2026년 11월 26일 2027년 시설관리용역 입찰공고문.pdf",
            "쪽 1",
            "2027년 부평구청소년수련관 시설관리 및 경비·청소용역",
        ),
    ]

    verdict = _judge(segments, date(2026, 12, 9), "89.995")

    assert verdict.verdict == "qualification"
    assert verdict.rule_key is None
