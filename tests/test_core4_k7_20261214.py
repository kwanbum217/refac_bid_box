"""K7 인용 보완 시험 (K7, 2026-12-14).

`docs/analysis/core4_last22_20261214.md` 4절의 K 7건 가운데 원문이 기준과 별표·금액 구간을
지목한 4건이 원문 근거 키를 얻는지, 두 행이 동치라 행을 지목할 수 없는 3건이 키를 얻지
않는지 고정합니다. 문단은 모두 읽기 전용 원문(.cache/k2/texts/*.json.gz)에서 그대로 옮겨
적었습니다. 양성 시험은 공개 진입점(judge_notice_texts)을 쓰므로 기준 코드(main)에서 키가
비어 단언 실패하고 이 브랜치에서 통과합니다. 규칙 단위 시험은 새 심볼을 시험 함수 안에서
import 합니다.
"""

# 원문 문단을 그대로 옮겨 적어 원문에 쓰인 꺾쇠·가운뎃점 같은 유니코드 문자를 그대로 씁니다.

from __future__ import annotations

from datetime import date

from src.app.services.method_reclass_rules import TextSegment, judge_notice_texts

GG_SIMPLE = "SERVC_LOCAL_GG_20250808_ATTACH_1_1"
PPS_PRE_FACILITY = "SERVC_QUAL_PRE_20250901_ATTACH_01"
PPS_POST_DEMAND = "SERVC_QUAL_POST_20260526_ATTACH_20"
KRC_FACILITY = "SERVC_INST_KRC_20260624_FACILITY"

GH_NOTICE = "01. 2026~2027년 GH융복합센터 종합방재실 등 시설물 관리용역_입찰공고문_v정정3.hwp"
GH_GUIDE = "03. 경기도 일반용역 적격심사 세부기준 지침(2025.07.18. 개정, 2025. 8. 8. 시행).hwpx"
KRC_NOTICE = "(제2026-23호)2027년도 아산(평택)호 준설사업(3단계) 현장관리 용역.pdf"
KRC_CONDITION = "안전보건수준평가 관련 첨부자료(공고용).hwp"
ND_NOTICE = "붙임1. 공고문_국방전직교육원 2027년도 객실관리(운영) 및 청소용역.hwp"
ND_TASK = "붙임2. 과업지시서_'27년 국방전직교육원 객실관리(운영) 및 청소용역.hwp"
IC_NOTICE = "[공고문] 2026년 음식물류 폐기물 전용수거용기 세척대행 용역(최종).hwp"
SE_NOTICE = "공고문(안전보안관).hwpx"
DJ_TASK = "2027 유교전통의례관 한옥스테이 관리용역 과업지시서.hwp"

# 경기주택도시공사 R26BK01389436_004: 기준명 문단(공고문 hwp#문단 26)과 별표·용역유형
# 문단(hwp#문단 53)이 떨어져 있고, 첨부 지침 본문(hwpx#문단 7·13)에 생활폐기물 별표 1-1
# 문장이 따로 있습니다.
GH_SEGMENTS = (
    (
        GH_NOTICE,
        f"{GH_NOTICE}#문단 26",
        "- 적격심사 기준은 현행 「경기도 일반용역 적격심사 세부기준 지침」"
        "(2025.07.18 경기도예규 제748호)(이하 “평가기준”이라 함)이 적용됩니다.",
    ),
    (
        GH_NOTICE,
        f"{GH_NOTICE}#문단 27",
        "나. 본 입찰은 총액입찰, 전자입찰, 제한입찰 대상입니다.",
    ),
    (
        GH_NOTICE,
        f"{GH_NOTICE}#문단 28",
        "다. 청렴계약제 및 인권존중서약제가 적용되는 용역입니다.",
    ),
    (
        GH_NOTICE,
        f"{GH_NOTICE}#문단 53",
        "나. 입찰참가대상 업체를 대상으로 가격입찰을 실시하여 예정가격 대비 입찰금액이 당해 "
        "낙찰하한율(87.995%) 이상 예정가격 이하 최저가격 입찰자 순으로 “평가기준 [별표 1-1] "
        "단순노무 용역 적격심사 세부기준”에 의거 심사하여 종합평점이 95점 이상인 자를 낙찰자로 "
        "결정합니다.",
    ),
    (
        GH_NOTICE,
        f"{GH_NOTICE}#문단 56",
        "가. 적격심사 대상자는 통보를 받은 날로부터 7일 이내에「평가기준」별지 서식에 따라 "
        "적격심사 서류를 제출하여야 합니다.",
    ),
    (
        GH_GUIDE,
        f"{GH_GUIDE}#문단 7",
        "제1조(목적) 이 지침은 「지방자치단체를 당사자로 하는 계약에 관한 법률 시행령」 "
        "제42조제4항에 따라 경기도(소속 행정기관 및 시·군을 포함한다)가 집행하는 일반용역 "
        "입찰에서 낙찰자 결정에 적용할 적격심사 세부기준을 정함을 목적으로 한다.",
    ),
    (
        GH_GUIDE,
        f"{GH_GUIDE}#문단 13",
        "4. 제3호에도 불구하고 생활폐기물 수집·운반 용역은 별표 1-1을, 음식물류 폐기물 "
        "처리용역은 「경기도 음식물류 폐기물 처리용역 적격심사 세부기준」을, 건설폐기물 "
        "처리용역은 「건설폐기물처리용역 적격업체 평가기준」에 따른다.",
    ),
)

# 경인권역재활병원 R26BK01365979_000: 기준명(입찰공고서 hwp#문단 10)과 적용 구간·하한율·
# 통과점수(hwp#문단 39)가 다른 문단에 있고 별표 번호는 원문에 없습니다.
KY_SEGMENTS = (
    (
        "1. 입찰공고서.hwp",
        "1. 입찰공고서.hwp#문단 10",
        "(조달청 일반용역 적격심사 세부기준 조달청공고 제2025-257호, 2025.6.26. 일부개정)",
    ),
    (
        "1. 입찰공고서.hwp",
        "1. 입찰공고서.hwp#문단 39",
        "◦ 국가를 당사자로 하는 계약에 관한 법률 시행령 제42조 제1항 및 「조달청 일반용역 "
        "적격심사 세부기준 」에 따른 추정가격 5억원 이상 일반용역 적격심사 기준에 의거 예정가격 "
        "이하로서 낙찰하한율(87.995%) 이상 최저가격으로 입찰한 자 순으로 적격심사를 실시하여 "
        "종합평점이 85점 이상인 자를 낙찰자로 결정",
    ),
)

# 조달청 판본 정보만 있고 별표·적용 구간 지목이 없는 공고(R26BK01338106_000 공고문#문단 169)는
# 인쇄율·통과점수만으로 행을 확정하지 않습니다.
PPS_RATE_ONLY_SEGMENTS = (
    (
        "공고문",
        "문단 169",
        "나. 예정가격 이하로서 87.995%이상 최저가격으로 입찰한 자의 순으로「조달청 "
        "일반용역 적격심사 세부기준」(조달청공고 제2026-15호, 2026. 1. 8.)에 의"
        "거 심사하여 종합평점이 85점 이상인 자를 낙찰자로 결정합니다.",
    ),
)


# 한국농어촌공사 평택지사 R26BK01889564_000: 기관명·자기 지칭('우리공사')과 기준명·별표 2
# 지목이 같은 문단에 있고 인쇄 하한율 89.995%·통과점수 85점이 그 별표 구간과 맞습니다.
KRC_SEGMENTS = (
    (
        KRC_NOTICE,
        f"{KRC_NOTICE}#쪽 1",
        """일반용역 입찰 공고
한국농어촌공사 평택지사 공고 제2026-23호.
입찰에 부치고자 다음과 같이 공고합니다.
2026. 12. 8.
한국농어촌공사 평택지사장""",
    ),
    (
        KRC_CONDITION,
        f"{KRC_CONDITION}#문단 175",
        "제1조(목적) 본 조건은 한국농어촌공사(이하 “공사”이라 한다)과 계약상대자간의 입찰 및 "
        "계약 조건으로 산업안전보건법 및 안전관리규정에 근거하여 물건의 제조·건설·수리 또는 "
        "서비스의 제공, 그 밖의 업무를 타인에게 맡기는 계약(이하 “도급사업”) 체결 시 안전관리에 "
        "관한 사항을 규정함을 목적으로 한다.",
    ),
    (
        KRC_NOTICE,
        f"{KRC_NOTICE}#쪽 5",
        """2) (적격심사 평가기준)
① 우리공사 일반용역 적격심사 세부기준(입찰공고일 현재용) 제4조 제1항 제2호의 [별표 2]추정가격
5억원 미만에 의하여 평가합니다.
② 낙찰하한율 : 89.995%(낙찰하한율은 입찰가격과 다른 심사분야의 배점한도(만점)를 합산한 경우
종합평점이 적격심사 통과점수에 해당하는 최저투찰률 이오니 관련기준을 숙지하시고 입찰에 참여
하시기 바랍니다.)
③ 예정가격이하로서 낙찰하한율 이상인 자를 대상으로, 최저가격 입찰자 순으로 적격심사하여 종합
평점이 85점 이상인 자를 낙찰자로 결정합니다.""",
    ),
)

# 국방전직교육원 R26BK01891031_000: 공고문이 조달청 일반용역(수요기관 지정형 평가) 기준만
# 적고, 과업지시서가 별표 9 를 지목합니다. 인쇄 하한율 82.495%는 별표 9 의 고시금액 이상
# 구간 값입니다(사업예산 302,000,000원은 고시금액 2.3억원 이상).
ND_SEGMENTS = (
    (
        ND_NOTICE,
        f"{ND_NOTICE}#문단 27",
        "○ 낙찰자 결정은 「조달청 일반용역(수요기관 지정형 평가) 적격심사 세부기준」을 적용.",
    ),
    (
        ND_NOTICE,
        f"{ND_NOTICE}#문단 29",
        "○ 적격심사는 낙찰하한율(82.495%)이상 예정가격이하 최저가 입찰자순으로 실시하며, "
        "심사결과 종합평점이 85점 이상인 자를 낙찰자로 결정   [붙임]",
    ),
    (
        ND_NOTICE,
        f"{ND_NOTICE}#문단 30",
        "○ 적격심사기준은 조달청 일반용역(수요기관 지정형 평가) 적격심사 세부기준을 적용합니다.",
    ),
    (
        ND_TASK,
        f"{ND_TASK}#문단 327",
        "4. 적격심사 기준(조달청 일반용역 적격심사 세부기준 별표9)           【참 고1】",
    ),
)

# 인천광역시 연수구 R26BK01416919_000: 원문이 '일반용역(추정가격 2억원 미만)' 행을 적었지만,
# 같은 구간에서 일반용역 행과 단순노무 행의 하한율·통과점수가 같아 행을 가릴 근거가 없습니다.
IC_SEGMENTS = (
    (
        IC_NOTICE,
        f"{IC_NOTICE}#문단 29",
        "○ 낙찰자 결정은『인천광역시 일반용역 적격심사 세부기준』[인천광역시 예규] "
        "(추정가격 2억원 미만인 일반용역)에 의하여 심사합니다.",
    ),
    (
        IC_NOTICE,
        f"{IC_NOTICE}#문단 31",
        "○ 낙찰자 결정은 예정가격이하로서 낙찰하한율(87.745%) 이상 투찰자 중 최저가로",
    ),
    (
        IC_NOTICE,
        f"{IC_NOTICE}#문단 32",
        "입찰한 자 순으로 적격심사를 하여 종합평점 95점 이상인 자를 낙찰자로 선정하며, 동일가격 "
        "입찰자로서 용역수행능력 평가점수도 동일한 경우에는 자동추첨에 의하여 낙찰자를 "
        "결정합니다.",
    ),
)

# 서울특별시 관악구 R26BK01897061_000: 기준명과 인쇄율만 있고 행 지목이 없습니다.
SE_SEGMENTS = (
    (
        SE_NOTICE,
        f"{SE_NOTICE}#문단 50",
        "❍ 본 용역은 적격심사대상 용역으로, 「지방자치단체를 당사자로 하는 계약에 관한 법률 "
        "시행령」 제42조, 「서울특별시 일반용역 적격심사 세부기준」에 의하며, 예정가격 이하로서 "
        "낙찰하한율(87.745%) 이상 최저가격으로 입찰한 순으로 적격심사하여 종합평점이 95점 이상을 "
        "얻은 자를 낙찰자로 결정하며, 95점을 얻지 못하면 차 순위 입찰자를 같은 방식으로 심사결정 "
        "합니다.",
    ),
)

# 재단법인 대전문화재단 R26BK01889880_000: 기준명과 인쇄율만 있고 행 지목이 없습니다.
DJ_SEGMENTS = (
    (
        DJ_TASK,
        f"{DJ_TASK}#쪽 4",
        """나. 「지방자치단체를 당사자로 하는 계약에 관한 법률 시행령」,「지방자치단체
입찰 시 낙찰자결정기준」,「대전광역시 일반용역 적격심사 세부기준」에 의하
여 예정가격 이하로서 최저가격(87.745%이상)으로 입찰한 자 순으로 적격심사
하여 종합평점 95점 이상 획득한 자를 낙찰자로 결정 합니다.""",
    ),
)


def _judge(notice_date: date, segments: tuple[tuple[str, str, str], ...]) -> object:
    return judge_notice_texts(
        [TextSegment(*segment) for segment in segments], notice_date=notice_date
    )


def test_gg_document_pair_recovers_simple_labor_row() -> None:
    """경기: 기준명 문단과 별표 1-1 문단을 문서 단위로 이어 단순노무 별표 키를 얻습니다."""
    verdict = _judge(date(2026, 3, 20), GH_SEGMENTS)
    assert verdict.verdict == "qualification"
    assert verdict.rule_key == GG_SIMPLE
    from src.app.services.method_reclass_rules import (
        _dedupe_segments,
        _local_document_pair_rule_key,
    )

    guide_only = _dedupe_segments(
        [TextSegment(*segment) for segment in GH_SEGMENTS if segment[0] == GH_GUIDE]
    )
    assert _local_document_pair_rule_key(guide_only, date(2026, 3, 20)) is None


def test_pps_pre_facility_row_by_rate_and_pass_score() -> None:
    """경인권역: 적용 구간·87.995%·85점이 함께 인쇄되면 조달청 별표 2 시설분야 행입니다."""
    verdict = _judge(date(2026, 3, 4), KY_SEGMENTS)
    assert verdict.verdict == "qualification"
    assert verdict.rule_key == PPS_PRE_FACILITY
    from src.app.services.method_reclass_rules import (
        _dedupe_segments,
        _pps_facility_rate_score_rule_key,
    )

    rate_only = _dedupe_segments([TextSegment(*segment) for segment in PPS_RATE_ONLY_SEGMENTS])
    assert _pps_facility_rate_score_rule_key(rate_only, date(2026, 2, 13)) is None


def test_krc_annex_row_by_institution_self_reference() -> None:
    """농어촌공사: 자기 지칭과 별표 2 지목, 인쇄율 89.995%로 시설분야 별표를 확정합니다."""
    verdict = _judge(date(2026, 12, 8), KRC_SEGMENTS)
    assert verdict.verdict == "qualification"
    assert verdict.rule_key == KRC_FACILITY


def test_pps_demand_agency_annex_band() -> None:
    """국방전직교육원: 별표 9 지목과 인쇄율 82.495%는 고시금액 이상 구간의 별표입니다."""
    verdict = _judge(date(2026, 12, 9), ND_SEGMENTS)
    assert verdict.verdict == "qualification"
    assert verdict.rule_key == PPS_POST_DEMAND


def test_equivalent_band_notices_keep_key_empty() -> None:
    """인천·서울·대전: 원문이 행을 지목하지 않아 두 행이 동치이므로 키를 붙이지 않습니다."""
    assert _judge(date(2026, 3, 24), IC_SEGMENTS).rule_key is None
    assert _judge(date(2026, 12, 10), SE_SEGMENTS).rule_key is None
    assert _judge(date(2026, 12, 9), DJ_SEGMENTS).rule_key is None
