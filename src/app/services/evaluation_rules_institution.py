"""
src/app/services/evaluation_rules_institution.py

기관(중앙부처·공기업·공단) 자체 적격심사 세부기준 규칙 레지스트리.
수요기관 코드·이름으로 매칭하는 기관 규칙과 구간별 배점 도우미를 담습니다.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from datetime import date
from decimal import Decimal

from src.app.services.evaluation_rules_core import (
    QUANT_BASIS_AGENCY_DOCUMENT_NOT_LOADED,
    RULE_SCOPE_INSTITUTION,
    EvaluationRule,
    NonPriceItem,
    NonPriceTier,
    PriceBand,
    PriceRankScore,
    ThresholdBand,
)
from src.ml.notice_amount import notice_amount_for_year

# 기관(중앙부처·공기업·공단) 자체 적격심사 세부기준의 정량평가 배점표를 반영한 규칙입니다.
# 배점표 값은 src/app/services/evaluation_quant_institution.py(생성본)에 rule_id 키로 둡니다.
QUANT_BASIS_INSTITUTION = "INSTITUTION"

# =============================================================================
# 기관(중앙부처·공기업·공단) 자체 적격심사 세부기준 규칙
# =============================================================================
#
# 정본은 data/reference/institution_rules_20261013.yaml 이며, status=confirmed 기관 12곳의
# bands 를 값을 추정하지 않고 상수로 옮겼습니다(규칙 레지스트리는 코드가 정본). partial 5곳
# (방위사업청·한국철도공사·한국도로공사·한국전력기술·한국수자원공사)과 unresolved 3곳(한국
# 토지주택공사·한전 전력연구원·한전KPS)은 넣지 않아 종전 조달청 규칙 경로를 그대로 씁니다.
#
# 기관 축은 수요기관(dminsttNm·dminsttCd)입니다. 규칙과 공고 양쪽에 코드가 있으면 코드
# 일치로만, 한쪽이라도 없으면 공백 제거 이름(또는 name_aliases) 일치로 판정합니다.
# 수요기관 코드는 DB g2b_demand_institutions 로 확인한 값을 썼고(한국수력원자력은 기관표에
# 본청 코드가 없어 이름만), 지역본부·지사처럼 이름과 코드가 다른 하위 조직은 대상이 아닙니다.
# 고시금액 경계는 2026년 고시금액을 쓰며, 원문이 마지막 구간의 상한까지 인쇄한 규칙은 그
# 유한 상한을 그대로 두어 그보다 큰 추정가격은 구간을 고르지 못해 차단됩니다.
_SRC_INST_CENTRAL = "docs/analysis/servc_formula_collection_central_20261004.md"
_SRC_INST_AGENCY = "docs/analysis/servc_formula_userfiles_agency_20261004.md"
_SRC_INST_RECOVER_A = "docs/analysis/servc_formula_recover_a_20261005.md"
_SRC_INST_KOGAS = "docs/analysis/servc_formula_kogas_qualification_20261004.md"
_SRC_INST_KOEM = "docs/analysis/forest_koem_registry_survey_20261015.md"
_SRC_INST_KAC = "docs/analysis/kac_regulation_followup_20261015.md"
# 4개 업종(파견·경비·위생관리·유료직업소개) 기관 자체 기준(E) 26건 조사표입니다. 아래
# 대구교통공사·안산도시개발(주)·한국마사회 규칙의 배점·통과점수·낙찰하한율과
# 판본 시행일은 이 조사표 3절과 그 원문(첨부 추출 텍스트)에서만 옮겼습니다.
_SRC_INST_CORE4_E = "docs/analysis/core4_inst_b_job_20261212.md"
# 한국농어촌공사 20251001판과 한국공항공사 10차판 구판 규칙의 인쇄값 근거입니다.
_SRC_INST_REGIME_PREDECESSOR = "docs/analysis/inst_regime_remaining_20261020.md"
# 2026-10-17 등록분(별표 3의 2 소프트웨어용역 중소기업자간 경쟁제품 대상)의 구간 근거입니다.
_SRC_INST_KAC_ANNEX32 = "docs/analysis/kac_annex_3_2_register_20261017.md"
# 한국지역난방공사 일반용역 적격심사세부기준 직전판(2023.07.19 시행) 별표 4 폐기물처리용역의
# 구간 근거입니다. 원문: 나라장터 공고 R25BK01166116 첨부 '4. 일반용역 적격심사세부기준(개정전문).hwp'
# (파일 .cache/kdhc/R25BK01166116/seq6_ord000.bin, sha256 132ff7b89ba5fdd782f3316bbe6d2dfdb156987c822826516643e549f8ee697b, 409600 bytes).
# 시행일 문구: "2023년 7월 19일부터 입찰공고되어 실시되는 용역계약의 적격심사 낙찰자 선정에 적용한다."
# 별표 4 위치: B(5억원 이상 60·5억원 미만 70), k(고시금액 이상 2·고시금액 미만 4), 기준비율 88,
# 가격점수 고정 구간 상한 투찰률(95.5/91.75), 통과점수 85. 낙찰하한율은 원문 미인쇄, 계산값:
# B70·k4: 필요 55, x<=3.75 -> 84.245 / B60·k2: 필요 45, x<=7.5 -> 80.495.
# 한국농어촌공사 별표 1·3·4·5의1·7·8 은 배점한도 B 를 "추정가격 5억원 이상/미만" 두 열로,
# 평점계수 k 를 "추정가격 고시금액 이상/미만" 두 행으로 인쇄합니다. 2026-11-07 결정 D08(A)로
# 5억원 미만 밴드를 고시금액 기준으로 둘로 나눴습니다.
_SRC_INST_KRC_BAND_AXIS = (
    f"{_SRC_INST_AGENCY}:4.2; docs/analysis/kdhc_krc_sources_20261107.md:3.3.1"
)
_SRC_INST_KDHC_PREDECESSOR = (
    "나라장터 공고 R25BK01166116 첨부 '4. 일반용역 적격심사세부기준(개정전문).hwp' "
    "(.cache/kdhc/R25BK01166116/seq6_ord000.bin, sha256 132ff7b89ba5fdd782f3316bbe6d2dfdb156987c822826516643e549f8ee697b, 409600 bytes); "
    "시행일 문구 '2023년 7월 19일부터 입찰공고되어 실시되는 용역계약의 적격심사 낙찰자 선정에 적용한다.'; "
    "별표 4 폐기물처리용역: B 5억원 이상 60/5억원 미만 70, k 고시금액 이상 2/고시금액 미만 4, "
    "기준비율 88, 가격점수 고정 구간 상한 투찰률 95.5/91.75, 통과점수 85; "
    "낙찰하한율 원문 미인쇄, 계산값: B70·k4: 필요 55, x<=3.75 -> 84.245; "
    "B60·k2: 필요 45, x<=7.5 -> 80.495"
)
# 한국지역난방공사 2023-07-19 시행판 별표 9 기타용역의 구간 근거입니다. 원문 파일은 위
# _SRC_INST_KDHC_PREDECESSOR 와 같은 R25BK01166116 seq6 이며, 별표 9 는 고시금액 미만
# B 80·k 5·84.995% / 고시금액 이상 B 50·k 2·80.495%, 기준비율 88, 통과점수 85 를 인쇄합니다.
# 2026-01-01 시행판도 같은 값을 인쇄합니다(docs/analysis/rule_not_found_32_source_20261106.md 2.4).
_SRC_INST_KDHC_PREDECESSOR_OTHER = (
    "나라장터 공고 R25BK01166116 첨부 '4. 일반용역 적격심사세부기준(개정전문).hwp' "
    "(.cache/kdhc/R25BK01166116/seq6_ord000.bin, sha256 132ff7b89ba5fdd782f3316bbe6d2dfdb156987c822826516643e549f8ee697b, 409600 bytes); "
    "별표 9 기타용역: B 고시금액 미만 80/고시금액 이상 50, k 고시금액 미만 5/고시금액 이상 2, "
    "기준비율 88, 통과점수 85, 낙찰하한율 84.995/80.495; "
    "docs/analysis/rule_not_found_32_source_20261106.md 2.4 (2026-01-01판도 같은 값)"
)
# 한국지역난방공사 2023-07-19 시행판 별표 5 여객 육상운송용역의 구간 근거입니다. 원문은 위
# _SRC_INST_KDHC_PREDECESSOR 와 같은 R25BK01166116 seq6 이며, 별표 5 는 B 를 인쇄하지 않고
# k 4(단일), 기준비율 91, 가격점수 고정 구간 상한 투찰률 94%, 통과점수 88 을 인쇄합니다.
# 낙찰하한율은 원문 미인쇄이며 계산값 91-(100-88)/4=88.0 -> 87.995 입니다. 공고
# R25BK01166116 이 인쇄한 87.995 와 같습니다.
# 근거: docs/analysis/inst_predecessor_attach_20261019.md 4절(54-61행),
#       docs/analysis/not_computable_9_trace_20261107.md 3.2, 4절 1
_SRC_INST_KDHC_PREDECESSOR_PASSENGER = (
    "나라장터 공고 R25BK01166116 첨부 '4. 일반용역 적격심사세부기준(개정전문).hwp' "
    "(.cache/kdhc/R25BK01166116/seq6_ord000.bin, sha256 132ff7b89ba5fdd782f3316bbe6d2dfdb156987c822826516643e549f8ee697b, 409600 bytes); "
    "별표 5 여객 육상운송용역: B 원문 미인쇄, k 4(단일), 기준비율 91, "
    "가격점수 고정 구간 상한 투찰률 94%, 통과점수 88; "
    "낙찰하한율 원문 미인쇄, 계산값 91-(100-88)/4=88.0 -> 87.995; "
    "공고 R25BK01166116 인쇄값 87.995; docs/analysis/inst_predecessor_attach_20261019.md 4절"
)
# 한국지역난방공사 2026-08-18 시행판의 구간 근거입니다. 원문은 나라장터 공고 R26BK01730527
# 첨부 PDF 72쪽(개정 2026. 8. 18.)과 R26BK01793057 첨부 HWP 이며, 부칙이 2026-08-18 부터
# 입찰공고되는 용역에 적용하고 2026-04-13판을 폐지한다고 적습니다. 2026-04-13판 HWP
# (sha256 5da49919018...)는 별표 3·4·8 값이 2026-01-01판과 같아 별도 규칙으로 등록하지
# 않습니다(D07 A).
# 근거: docs/analysis/kdhc_krc_sources_20261107.md 3.2.1, 3.2.2, 4.1
_SRC_INST_KDHC_20260818 = (
    "나라장터 공고 R26BK01730527 첨부 '5. 일반용역적격심사세부기준(260818).pdf' "
    "(60ea20722555c39898dfc4ed07c11fc8d62259173a47aeb9a4285ff57c3beda0, 912748 bytes, 72쪽) "
    "및 R26BK01793057 첨부 '일반용역적격심사세부기준(26.8.18).hwp' "
    "(2b55300798d0be844c1dbd5ab17e35393b35e8efb931db7a1d9d201549495200, 425984 bytes); "
    "부칙 '2026년 8월 18일부터 입찰공고되어 실시되는 용역계약의 적격심사 낙찰자 선정에 적용한다', "
    "2026-04-13판 폐지; 기준비율 90(별표 2·3의2·5·6 제외), "
    "docs/analysis/kdhc_krc_sources_20261107.md 3.2.1, 3.2.2"
)
# 한국지역난방공사 세부기준 원문(data/sources/qualification/files/kdhc, 2023-07-19·2026-01-01·
# 2026-08-18판)에는 폐기물처리용역 정의·적용 범위에 '건설폐기물' 제외 문구가 없습니다
# (grep '건설폐기물' 0건). 다만 건설폐기물처리용역 공고문이 환경부고시를 직접 인용하므로,
# 그 공고에는 공사 별표 4 대신 환경부고시 경로를 씁니다(cdw_exclusion="notice_cited").
# 공고문 인용:
# - R26BK01621293 첨부 '1. 입찰공고문(불연성).pdf'(sha256 3f91db9ef432defae2e3ca22a94112227a12010b8babe82bd39a10acfa3ad910, 1132801 bytes):
#   "가. 기후에너지환경부 “건설폐기물처리용역 적격업체 평가기준”에 의하여 낙찰자를
#   결정하므로 동 기준을 반드시 사전에 열람하여야 합니다."
# - R26BK01629748 첨부 '0.입찰공고문.pdf'(sha256 0f294575cdcfd854b6a851c4f98134f72da5da121a533f9075370145ee82be78, 943668 bytes):
#   "가. 적격심사 낙찰제로서 환경부고시 “건설폐기물처리용역 적격업체 평가기준”에 의하여
#   낙찰자를 결정하므로 동 기준을 반드시 사전 열람하여야 합니다."
# - R26BK01644144 첨부 '1. 입찰공고문(PDF).pdf'(sha256 3e129290cb3d74106fc325b6a94b0761668a896783d82a76fbab47e1a98a3262, 834112 bytes):
#   "가. 적격심사 낙찰제로서 건설폐기물처리용역 적격업체 평가기준(환경부고시 제2025-165호)
#   에 의하여 낙찰자를 결정하므로 동 기준을 반드시 사전 열람하여야 합니다."
# 위 공고의 sucsfbidLwltRate 는 87.745·86.745 로 환경부고시 제4호·제3호 값과 같습니다.
_KDHC_CDW_CITATION = (
    "공고문 R26BK01621293 '1. 입찰공고문(불연성).pdf'"
    "(sha256 3f91db9ef432defae2e3ca22a94112227a12010b8babe82bd39a10acfa3ad910): "
    "'가. 기후에너지환경부 \"건설폐기물처리용역 적격업체 평가기준\"에 의하여 낙찰자를 결정'; "
    "R26BK01629748 '0.입찰공고문.pdf'"
    "(sha256 0f294575cdcfd854b6a851c4f98134f72da5da121a533f9075370145ee82be78): "
    "'적격심사 낙찰제로서 환경부고시 \"건설폐기물처리용역 적격업체 평가기준\"에 의하여 낙찰자를 결정'; "
    "R26BK01644144 '1. 입찰공고문(PDF).pdf'"
    "(sha256 3e129290cb3d74106fc325b6a94b0761668a896783d82a76fbab47e1a98a3262): "
    "'건설폐기물처리용역 적격업체 평가기준(환경부고시 제2025-165호)에 의하여 낙찰자를 결정'; "
    "공고 sucsfbidLwltRate 87.745·86.745 는 환경부고시 제4호·제3호 값과 일치"
)
# 한국지역난방공사 지사·사업소 수요기관 코드입니다. 2026-11-06 읽기 전용 DB 조회로
# RULE_NOT_FOUND 32건 중 기타용역 17건의 dminsttCd 를 확인했고, 2026-11-07 결정 D29 로
# regime_lag_65 4.3절 지사 공고의 코드(D325103·D325105·D325117)를 더했습니다. 2026-11-15
# 읽기 전용 DB 조회로 용인지사 D325100·파주지사 D325101·고양사업소 D325111 을 더했습니다
# (appstd_vs_pps_default_20261115.md 3.6절). 대역 접두가 아니라 명시 목록이므로 다른 기관
# 코드에는 적용되지 않습니다.
# 근거: docs/analysis/rule_not_found_32_source_20261106.md 2.4, 3.1, 4.1;
#       docs/analysis/regime_lag_65_check_20261107.md 3.1, 3.2, 4.3;
#       docs/analysis/appstd_vs_pps_default_20261115.md 3.6
_KDHC_BRANCH_CODES: frozenset[str] = frozenset(
    {
        "D325100",
        "D325101",
        "D325102",
        "D325103",
        "D325104",
        "D325105",
        "D325107",
        "D325109",
        "D325111",
        "D325112",
        "D325114",
        "D325115",
        "D325116",
        "D325117",
        "D325150",
        "D325152",
        "D325156",
        "D325160",
    }
)

# 규칙 ID 별 정확한 수요기관 코드 목록입니다. 코드가 있는 공고는 _axis_matches 가 이 목록을
# 먼저 대조하고, 목록 밖 코드는 종전처럼 기관 코드 불일치로 봅니다. 판본마다 규칙 ID 를
# 따로 두므로(D09 A) 같은 지사 코드를 판본별 규칙 ID 에 모두 붙입니다.
_KDHC_RULE_IDS: tuple[str, ...] = (
    "SERVC_INST_KDHC_20230719_WASTE",
    "SERVC_INST_KDHC_20230719_OTHER",
    "SERVC_INST_KDHC_20230719_PASSENGER",
    "SERVC_INST_KDHC_20260101_ACADEMIC",
    "SERVC_INST_KDHC_20260101_FACILITY",
    "SERVC_INST_KDHC_20260101_SW",
    "SERVC_INST_KDHC_20260101_SW_TARGET",
    "SERVC_INST_KDHC_20260101_WASTE",
    "SERVC_INST_KDHC_20260101_PASSENGER",
    "SERVC_INST_KDHC_20260101_FREIGHT",
    "SERVC_INST_KDHC_20260101_INSURANCE",
    "SERVC_INST_KDHC_20260101_REPAIR",
    "SERVC_INST_KDHC_20260101_LEASE",
    "SERVC_INST_KDHC_20260101_OTHER",
    "SERVC_INST_KDHC_20260818_ACADEMIC",
    "SERVC_INST_KDHC_20260818_FACILITY",
    "SERVC_INST_KDHC_20260818_SW",
    "SERVC_INST_KDHC_20260818_SW_TARGET",
    "SERVC_INST_KDHC_20260818_WASTE",
    "SERVC_INST_KDHC_20260818_PASSENGER",
    "SERVC_INST_KDHC_20260818_FREIGHT",
    "SERVC_INST_KDHC_20260818_INSURANCE",
    "SERVC_INST_KDHC_20260818_REPAIR",
    "SERVC_INST_KDHC_20260818_LEASE",
    "SERVC_INST_KDHC_20260818_OTHER",
)
INSTITUTION_RULE_EXACT_CODES: dict[str, frozenset[str]] = dict.fromkeys(
    _KDHC_RULE_IDS, _KDHC_BRANCH_CODES
)

# 한국공항공사의 수요기관 하위 조직 표기입니다. db_readonly_query.py 로 한국공항공사 적격심사
# 용역 공고의 dminsttCd·dminsttNm 을 조회해 나온 정확 일치 이름만 담았고, 접두 확장은 쓰지
# 않습니다. 하위 조직 공고는 코드가 Z0038xx·D067524 대역이라 규칙 코드(B551178)와 달라
# 코드가 있는 공고에서는 매칭되지 않습니다.
_KAC_INSTITUTION_ALIASES: tuple[str, ...] = (
    "한국공항공사 김포공항",
    "한국공항공사 제주공항",
    "한국공항공사 김해공항",
    "한국공항공사 항로시설본부 인천항공교통시설단",
    "한국공항공사 청주공항",
    "한국공항공사대구공항",
    "한국공항공사 항공기술훈련원",
    "한국공항공사 포항경주공항",
    "한국공항공사 여수공항",
    "한국공항공사 울산공항",
    "한국공항공사 무안공항",
    "한국공항공사 원주지사",
    "한국공항공사 광주공항",
    "한국공항공사 군산지사",
    "한국공항공사 양양공항",
    "한국공항공사 사천지사",
    "한국공항공사 항로시설본부",
)
# 정적 규칙 데이터의 기준값입니다. 해석 단계에서 공고일 연도의 고시금액으로 다시
# 계산하므로(past year 는 종전 정적값 유지), 이 상수는 정적 표와 지문 호환에만 씁니다.
_INSTITUTION_NOTICE_AMOUNT = Decimal(str(notice_amount_for_year(2026)))

# (상한, 배점한도 B, 평점계수 k, 기준비율, 통과점수, 하한율, 구간 라벨, 구간 근거,
#  평탄 비율, 평탄 점수)
# 상한 "고시금액" 은 2026년 고시금액, None 은 상한 없음을 뜻합니다. B None 은 원문이 B 를
# 용역 유형(계량화 정도)별 여러 값으로 인쇄해 하나로 확정하지 않은 구간입니다.
# 평탄 비율·점수는 원문이 "입찰가격이 일정 비율 이상이면 평점 X점"을 인쇄한 구간에만 적고,
# 나머지 구간은 둘 다 None 입니다.
_InstitutionBand = tuple[
    str | None,
    str | None,
    str,
    str,
    str,
    str | None,
    str,
    str,
    str | None,
    str | None,
]


def _inst_band(
    upper: str | None,
    b: str | None,
    k: str,
    base_ratio: str,
    pass_score: str,
    lwlt_rate: str | None,
    label: str,
    source: str,
    flat_ratio: str | None = None,
    flat_score: str | None = None,
) -> _InstitutionBand:
    return (
        upper,
        b,
        k,
        base_ratio,
        pass_score,
        lwlt_rate,
        label,
        source,
        flat_ratio,
        flat_score,
    )


def _institution_band_bound(upper: str | None) -> Decimal | None:
    if upper is None:
        return None
    if upper == "고시금액":
        return _INSTITUTION_NOTICE_AMOUNT
    return Decimal(upper)


def _institution_band_order(spec: _InstitutionBand) -> tuple[bool, Decimal]:
    bound = _institution_band_bound(spec[0])
    return (bound is None, bound if bound is not None else Decimal("0"))


def _institution_rule(
    rule_id: str,
    *,
    institution_name: str,
    service_type: str,
    table_name: str,
    description: str,
    effective_date: str,
    source: str,
    patterns: tuple[str, ...],
    bands: Sequence[_InstitutionBand],
    institution_code: str | None = None,
    institution_aliases: tuple[str, ...] = (),
    subunit_name_prefixes: tuple[str, ...] = (),
    subunit_code_prefixes: tuple[str, ...] = (),
    quant_table: bool = True,
    superseded_date: str | None = None,
    cdw_exclusion: str | None = None,
    bare_citation: bool = False,
) -> EvaluationRule:
    """기관 규칙 하나를 구간별 price_bands·threshold_bands 로 만듭니다.

    명세(YAML) 순서와 무관하게 구간을 추정가격 오름차순으로 정렬해 선언합니다. 정량평가
    배점표가 확정된 규칙은 quant_basis=INSTITUTION 으로 두어 evaluation_quant_institution 의
    기관 배점표를 씁니다. 명세가 부분이라 배점표를 반영할 수 없는 규칙(한국가스공사)은
    quant_table=False 로 두어 종전처럼 정량점수 직접 입력을 유지합니다. 구간 하한율은 원문
    인쇄값을 그대로 쓰고, 규칙 대표 하한율·기준비율은 가장 낮은 구간 값을 쓰며 실제 계산은
    추정가격으로 고른 구간값이 정합니다.
    """
    ordered = sorted(bands, key=_institution_band_order)
    price_bands: list[PriceBand] = []
    threshold_bands: list[ThresholdBand] = []
    for (
        upper,
        b,
        k,
        base_ratio,
        pass_score,
        lwlt_rate,
        label,
        band_source,
        flat_ratio,
        flat_score,
    ) in ordered:
        bound = _institution_band_bound(upper)
        price_bands.append(
            PriceBand(
                upper_bound=bound,
                max_price_score=Decimal(b) if b is not None else None,
                multiplier=Decimal(k),
                base_rate=Decimal(base_ratio) / Decimal("100"),
                flat_ratio=Decimal(flat_ratio) if flat_ratio is not None else None,
                flat_score=Decimal(flat_score) if flat_score is not None else None,
                label=label,
                source=band_source,
                lwlt_rate=Decimal(lwlt_rate) if lwlt_rate is not None else None,
            )
        )
        threshold_bands.append(
            ThresholdBand(
                upper_bound=bound,
                pass_threshold=Decimal(pass_score),
                label=label,
                source=band_source,
            )
        )
    return EvaluationRule(
        rule_id=rule_id,
        service_type=service_type,
        table_name=table_name,
        description=description,
        effective_date=effective_date,
        source=source,
        patterns=patterns,
        # 별표가 낙찰하한율을 인쇄하지 않은 구판은 대표값도 None 으로 두어 하한율을 비웁니다.
        lwlt_rate=Decimal(ordered[0][5]) if ordered[0][5] is not None else None,
        base_rate=Decimal(ordered[0][3]) / Decimal("100"),
        price_bands=tuple(price_bands),
        threshold_bands=tuple(threshold_bands),
        bounded_price_top=ordered[-1][0] is not None,
        quant_basis=(
            QUANT_BASIS_INSTITUTION if quant_table else QUANT_BASIS_AGENCY_DOCUMENT_NOT_LOADED
        ),
        score_table_source=source,
        institution_scope=RULE_SCOPE_INSTITUTION,
        institution_code=institution_code,
        institution_name=institution_name,
        institution_aliases=institution_aliases,
        subunit_name_prefixes=subunit_name_prefixes,
        subunit_code_prefixes=subunit_code_prefixes,
        superseded_date=superseded_date,
        cdw_exclusion=cdw_exclusion,
        bare_citation=bare_citation,
    )


INSTITUTION_RULES: tuple[EvaluationRule, ...] = (
    # 국토교통부 (국토교통부훈령 제965호, 2018-01-04 시행). band 1 은 원문 표기가
    # "고시금액 미만"이고 명세 lower 에 고시금액이 적혀 있어 상한을 고시금액으로 옮겼습니다.
    # 제2조(적용범위)가 적용 주체를 "국토교통부 본부 및 소속기관"으로 명시해 소속기관
    # (지방국토관리청·국토관리사무소 등, 코드 대역 1613)까지 확장합니다
    # (docs/analysis/institution_subunit_scope_20261013.md 5절).
    _institution_rule(
        "SERVC_INST_MOLIT_20180104_GENERAL",
        institution_name="국토교통부",
        institution_code="1613000",
        subunit_name_prefixes=("국토교통부 ",),
        subunit_code_prefixes=("1613",),
        service_type="GENERAL",
        table_name="국토교통부 용역적격심사 (일반용역)",
        description="국토교통부훈령 제965호 별표 1 일반용역 4구간",
        effective_date="2018-01-04",
        source=f"{_SRC_INST_CENTRAL}:66-111",
        patterns=("일반용역",),
        bands=(
            _inst_band(
                "고시금액",
                "70",
                "20",
                "88",
                "95",
                "87.745",
                "별표 1 · 고시금액 미만 일반용역",
                f"{_SRC_INST_CENTRAL}:88,100,104",
            ),
            _inst_band(
                "1000000000",
                "30",
                "2",
                "88",
                "90",
                "82.995",
                "별표 1 · 고시금액 이상 10억원 미만 일반용역",
                f"{_SRC_INST_CENTRAL}:89,101,103",
            ),
            _inst_band(
                "3000000000",
                "20",
                "2",
                "88",
                "90",
                "82.995",
                "별표 1 · 10억원 이상 30억원 미만 일반용역",
                f"{_SRC_INST_CENTRAL}:90,103,104",
            ),
            _inst_band(
                None,
                "20",
                "2",
                "88",
                "85",
                "80.495",
                "별표 1 · 30억원 이상 일반용역",
                f"{_SRC_INST_CENTRAL}:91,104",
            ),
        ),
    ),
    _institution_rule(
        "SERVC_INST_MOLIT_20180104_SUPERVISION",
        institution_name="국토교통부",
        institution_code="1613000",
        subunit_name_prefixes=("국토교통부 ",),
        subunit_code_prefixes=("1613",),
        service_type="SUPERVISION",
        table_name="국토교통부 용역적격심사 (감리용역)",
        description="국토교통부훈령 제965호 별표 1 감리용역 (고시금액 이상 10억원 미만)",
        effective_date="2018-01-04",
        source=f"{_SRC_INST_CENTRAL}:66-111",
        patterns=("감리용역",),
        # 원문이 감리용역 구간의 상한(10억원)까지 인쇄해 마지막 구간이 유한 상한입니다.
        bands=(
            _inst_band(
                "1000000000",
                "30",
                "2",
                "88",
                "95",
                "85.495",
                "별표 1 · 고시금액 이상 10억원 미만 감리용역",
                f"{_SRC_INST_CENTRAL}:89,102,103",
            ),
        ),
    ),
    # 국가유산청 (국가유산청고시 제2024-6호, 2024-05-17 시행). 매장유산 조사용역 전용입니다.
    _institution_rule(
        "SERVC_INST_KHS_20240517_BURIAL",
        institution_name="국가유산청",
        institution_code="1833100",
        institution_aliases=("문화재청",),
        service_type="BURIAL",
        table_name="국가유산청 매장유산 조사용역 적격심사",
        description="국가유산청고시 제2024-6호 별표 1~5 매장유산 조사용역 5구간",
        effective_date="2024-05-17",
        source=(
            f"{_SRC_INST_CENTRAL}:115-158; "
            "docs/analysis/servc_formula_userfiles_existing_20261004.md:5"
        ),
        patterns=("매장유산조사용역", "매장유산"),
        bands=(
            _inst_band(
                "100000000",
                "50",
                "48",
                "88",
                "88",
                "87.745",
                "별표 5 · 1억원 미만 매장유산 조사용역",
                f"{_SRC_INST_CENTRAL}:142,150",
            ),
            _inst_band(
                "250000000",
                "45",
                "9.6",
                "88",
                "88",
                "86.745",
                "별표 4 · 2.5억원 미만 1억원 이상 매장유산 조사용역",
                f"{_SRC_INST_CENTRAL}:141,149",
            ),
            _inst_band(
                "500000000",
                "40",
                "3",
                "88",
                "85",
                "82.995",
                "별표 3 · 5억원 미만 2.5억원 이상 매장유산 조사용역",
                f"{_SRC_INST_CENTRAL}:140,148",
            ),
            _inst_band(
                "1000000000",
                "30",
                "2.5",
                "88",
                "85",
                "81.995",
                "별표 2 · 10억원 미만 5억원 이상 매장유산 조사용역",
                f"{_SRC_INST_CENTRAL}:139,147",
            ),
            _inst_band(
                None,
                "30",
                "1.875",
                "88",
                "85",
                "79.995",
                "별표 1 · 10억원 이상 매장유산 조사용역",
                f"{_SRC_INST_CENTRAL}:138,146",
            ),
        ),
    ),
    # 환경부 (기후에너지환경부훈령 제4호, 2025-11-11 시행). 기술용역 기준입니다.
    # band 1 은 원문 표기가 "고시금액 미만"이고 명세 lower 에 고시금액이 적혀 있어 상한을
    # 고시금액으로 옮겼습니다. 제2조(적용범위)가 적용 주체를 "기후에너지환경부 본부 및
    # 소속기관"으로 명시해 소속기관(유역환경청·지방환경청 등)까지 확장합니다. 코드 대역은
    # 현행 1482 와 옛 환경부 소속기관 대역 1481 을 함께 씁니다. 옛 1481xxx(국가미세먼지
    # 정보센터·국립환경과학원 물환경연구부 센터 등)와 1482xxx 가 모두 환경부 소속기관임을
    # DB 기관표로 확인했습니다(docs/analysis/institution_subunit_followup_20261013.md 3절).
    _institution_rule(
        "SERVC_INST_ME_20251111_TECH",
        institution_name="환경부",
        institution_code="1482000",
        institution_aliases=("기후에너지환경부",),
        subunit_name_prefixes=("기후에너지환경부 ", "환경부 "),
        subunit_code_prefixes=("1482", "1481"),
        service_type="TECH",
        table_name="환경부 기술용역 적격심사",
        description="기후에너지환경부훈령 제4호 별표 1 기술용역 4구간",
        effective_date="2025-11-11",
        source=f"{_SRC_INST_CENTRAL}:160-196",
        patterns=("기술용역",),
        bands=(
            _inst_band(
                "고시금액",
                "70",
                "20",
                "88",
                "95",
                "87.745",
                "별표 1 · 고시금액 미만 기술용역",
                f"{_SRC_INST_CENTRAL}:188",
            ),
            _inst_band(
                "1000000000",
                "30",
                "2",
                "88",
                "95",
                "85.495",
                "별표 1 · 고시금액 이상 10억원 미만 기술용역",
                f"{_SRC_INST_CENTRAL}:189",
            ),
            _inst_band(
                "3000000000",
                "20",
                "2",
                "88",
                "90",
                "82.995",
                "별표 1 · 10억원 이상 30억원 미만 기술용역",
                f"{_SRC_INST_CENTRAL}:190",
            ),
            _inst_band(
                None,
                "20",
                "2",
                "88",
                "85",
                "80.495",
                "별표 1 · 30억원 이상 기술용역",
                f"{_SRC_INST_CENTRAL}:191",
            ),
        ),
    ),
    # 한국농어촌공사 (부칙 2026-06-24 이후 입찰공고분 적용).
    _institution_rule(
        "SERVC_INST_KRC_20260624_ACADEMIC",
        institution_name="한국농어촌공사",
        institution_code="B552149",
        institution_aliases=("KRC",),
        service_type="ACADEMIC",
        table_name="한국농어촌공사 일반용역 적격심사 (학술연구용역)",
        description="한국농어촌공사 별표 1 학술연구용역 2구간",
        effective_date="2026-06-24",
        source=f"{_SRC_INST_AGENCY}:4",
        patterns=("학술연구용역", "학술연구"),
        bands=(
            _inst_band(
                "고시금액",
                "70",
                "4",
                "90",
                "85",
                "86.245",
                "별표 1 학술연구용역 · 고시금액 미만",
                _SRC_INST_KRC_BAND_AXIS,
            ),
            _inst_band(
                "500000000",
                "70",
                "2",
                "90",
                "85",
                "82.495",
                "별표 1 학술연구용역 · 고시금액 이상 5억원 미만",
                _SRC_INST_KRC_BAND_AXIS,
            ),
            _inst_band(
                None,
                "60",
                "2",
                "90",
                "85",
                "82.495",
                "별표 1 학술연구용역 · 5억원 이상",
                _SRC_INST_KRC_BAND_AXIS,
            ),
        ),
    ),
    _institution_rule(
        "SERVC_INST_KRC_20260624_FACILITY",
        institution_name="한국농어촌공사",
        institution_code="B552149",
        institution_aliases=("KRC",),
        service_type="FACILITY",
        table_name="한국농어촌공사 일반용역 적격심사 (시설분야용역)",
        description="한국농어촌공사 별표 2 시설분야용역 2구간",
        effective_date="2026-06-24",
        source=f"{_SRC_INST_AGENCY}:4",
        patterns=("시설분야용역", "시설분야"),
        bands=(
            _inst_band(
                None,
                "60",
                "5",
                "93",
                "85",
                "89.995",
                "별표 2 시설분야용역 · 5억원 이상",
                f"{_SRC_INST_AGENCY}:4.2",
            ),
            _inst_band(
                "500000000",
                "70",
                "5",
                "93",
                "85",
                "89.995",
                "별표 2 시설분야용역 · 5억원 미만",
                f"{_SRC_INST_AGENCY}:4.2",
            ),
        ),
    ),
    _institution_rule(
        "SERVC_INST_KRC_20260624_SW",
        institution_name="한국농어촌공사",
        institution_code="B552149",
        institution_aliases=("KRC",),
        service_type="SW",
        table_name="한국농어촌공사 일반용역 적격심사 (소프트웨어용역 경쟁제품 비대상)",
        description="한국농어촌공사 별표 3 소프트웨어용역(경쟁제품 비대상) 2구간",
        effective_date="2026-06-24",
        source=f"{_SRC_INST_AGENCY}:4",
        patterns=("소프트웨어용역중소기업자간경쟁제품비대상", "소프트웨어용역경쟁제품비대상"),
        bands=(
            _inst_band(
                "고시금액",
                "70",
                "4",
                "90",
                "85",
                "86.245",
                "별표 3 소프트웨어용역(경쟁제품 비대상) · 고시금액 미만",
                _SRC_INST_KRC_BAND_AXIS,
            ),
            _inst_band(
                "500000000",
                "70",
                "2",
                "90",
                "85",
                "82.495",
                "별표 3 소프트웨어용역(경쟁제품 비대상) · 고시금액 이상 5억원 미만",
                _SRC_INST_KRC_BAND_AXIS,
            ),
            _inst_band(
                None,
                "60",
                "2",
                "90",
                "85",
                "82.495",
                "별표 3 소프트웨어용역(경쟁제품 비대상) · 5억원 이상",
                _SRC_INST_KRC_BAND_AXIS,
            ),
        ),
    ),
    _institution_rule(
        "SERVC_INST_KRC_20260624_SW_TARGET",
        institution_name="한국농어촌공사",
        institution_code="B552149",
        institution_aliases=("KRC",),
        service_type="SW_SME",
        table_name="한국농어촌공사 일반용역 적격심사 (소프트웨어용역 경쟁제품 대상)",
        description="한국농어촌공사 별표 3의1 소프트웨어용역(경쟁제품 대상) 2구간",
        effective_date="2026-06-24",
        source=f"{_SRC_INST_AGENCY}:4",
        patterns=("소프트웨어용역중소기업자간경쟁제품대상", "소프트웨어용역경쟁제품대상"),
        bands=(
            _inst_band(
                None,
                "60",
                "4",
                "91",
                "88",
                "87.995",
                "별표 3의1 소프트웨어용역(경쟁제품 대상) · 5억원 이상",
                f"{_SRC_INST_AGENCY}:4.2",
            ),
            _inst_band(
                "500000000",
                "70",
                "4",
                "91",
                "88",
                "87.995",
                "별표 3의1 소프트웨어용역(경쟁제품 대상) · 5억원 미만",
                f"{_SRC_INST_AGENCY}:4.2",
            ),
        ),
    ),
    _institution_rule(
        "SERVC_INST_KRC_20260624_WASTE",
        institution_name="한국농어촌공사",
        institution_code="B552149",
        institution_aliases=("KRC",),
        service_type="WASTE",
        table_name="한국농어촌공사 일반용역 적격심사 (폐기물처리용역)",
        description="한국농어촌공사 별표 4 폐기물처리용역 2구간",
        effective_date="2026-06-24",
        source=f"{_SRC_INST_AGENCY}:4",
        patterns=("폐기물처리용역", "폐기물처리"),
        bands=(
            _inst_band(
                "고시금액",
                "70",
                "4",
                "90",
                "85",
                "86.245",
                "별표 4 폐기물처리용역 · 고시금액 미만",
                _SRC_INST_KRC_BAND_AXIS,
            ),
            _inst_band(
                "500000000",
                "70",
                "2",
                "90",
                "85",
                "82.495",
                "별표 4 폐기물처리용역 · 고시금액 이상 5억원 미만",
                _SRC_INST_KRC_BAND_AXIS,
            ),
            _inst_band(
                None,
                "60",
                "2",
                "90",
                "85",
                "82.495",
                "별표 4 폐기물처리용역 · 5억원 이상",
                _SRC_INST_KRC_BAND_AXIS,
            ),
        ),
    ),
    _institution_rule(
        "SERVC_INST_KRC_20260624_PASSENGER",
        institution_name="한국농어촌공사",
        institution_code="B552149",
        institution_aliases=("KRC",),
        service_type="PASSENGER_TRANSPORT",
        table_name="한국농어촌공사 일반용역 적격심사 (여객 육상운송용역)",
        description="한국농어촌공사 별표 5 여객 육상운송용역 2구간",
        effective_date="2026-06-24",
        source=f"{_SRC_INST_AGENCY}:4",
        patterns=("여객육상운송용역", "여객육상운송"),
        bands=(
            _inst_band(
                None,
                "60",
                "4",
                "91",
                "88",
                "87.995",
                "별표 5 여객 육상운송용역 · 5억원 이상",
                f"{_SRC_INST_AGENCY}:4.2",
            ),
            _inst_band(
                "500000000",
                "70",
                "4",
                "91",
                "88",
                "87.995",
                "별표 5 여객 육상운송용역 · 5억원 미만",
                f"{_SRC_INST_AGENCY}:4.2",
            ),
        ),
    ),
    _institution_rule(
        "SERVC_INST_KRC_20260624_FREIGHT",
        institution_name="한국농어촌공사",
        institution_code="B552149",
        institution_aliases=("KRC",),
        service_type="FREIGHT",
        table_name="한국농어촌공사 일반용역 적격심사 (화물 육상운송용역)",
        description="한국농어촌공사 별표 5의1 화물 육상운송용역 2구간",
        effective_date="2026-06-24",
        source=f"{_SRC_INST_AGENCY}:4",
        patterns=("화물육상운송용역", "화물육상운송"),
        bands=(
            _inst_band(
                "고시금액",
                "70",
                "4",
                "90",
                "85",
                "86.245",
                "별표 5의1 화물 육상운송용역 · 고시금액 미만",
                _SRC_INST_KRC_BAND_AXIS,
            ),
            _inst_band(
                "500000000",
                "70",
                "2",
                "90",
                "85",
                "82.495",
                "별표 5의1 화물 육상운송용역 · 고시금액 이상 5억원 미만",
                _SRC_INST_KRC_BAND_AXIS,
            ),
            _inst_band(
                None,
                "60",
                "2",
                "90",
                "85",
                "82.495",
                "별표 5의1 화물 육상운송용역 · 5억원 이상",
                _SRC_INST_KRC_BAND_AXIS,
            ),
        ),
    ),
    _institution_rule(
        "SERVC_INST_KRC_20260624_INSURANCE",
        institution_name="한국농어촌공사",
        institution_code="B552149",
        institution_aliases=("KRC",),
        service_type="INSURANCE",
        table_name="한국농어촌공사 일반용역 적격심사 (보험용역)",
        description="한국농어촌공사 별표 6 보험용역 2구간",
        effective_date="2026-06-24",
        source=f"{_SRC_INST_AGENCY}:4",
        patterns=("보험용역", "보험"),
        bands=(
            _inst_band(
                None,
                "60",
                "0.375",
                "88",
                "85",
                "47.995",
                "별표 6 보험용역 · 5억원 이상",
                f"{_SRC_INST_AGENCY}:4.2",
            ),
            _inst_band(
                "500000000",
                "70",
                "0.375",
                "88",
                "85",
                "47.995",
                "별표 6 보험용역 · 5억원 미만",
                f"{_SRC_INST_AGENCY}:4.2",
            ),
        ),
    ),
    _institution_rule(
        "SERVC_INST_KRC_20260624_REPAIR",
        institution_name="한국농어촌공사",
        institution_code="B552149",
        institution_aliases=("KRC",),
        service_type="REPAIR_INSPECTION",
        table_name="한국농어촌공사 일반용역 적격심사 (수리·점검용역)",
        description="한국농어촌공사 별표 7 수리·점검용역 2구간",
        effective_date="2026-06-24",
        source=f"{_SRC_INST_AGENCY}:4",
        patterns=("수리점검용역", "수리점검"),
        bands=(
            _inst_band(
                "고시금액",
                "70",
                "4",
                "90",
                "85",
                "86.245",
                "별표 7 수리·점검용역 · 고시금액 미만",
                _SRC_INST_KRC_BAND_AXIS,
            ),
            _inst_band(
                "500000000",
                "70",
                "2",
                "90",
                "85",
                "82.495",
                "별표 7 수리·점검용역 · 고시금액 이상 5억원 미만",
                _SRC_INST_KRC_BAND_AXIS,
            ),
            _inst_band(
                None,
                "60",
                "2",
                "90",
                "85",
                "82.495",
                "별표 7 수리·점검용역 · 5억원 이상",
                _SRC_INST_KRC_BAND_AXIS,
            ),
        ),
    ),
    _institution_rule(
        "SERVC_INST_KRC_20260624_LEASE",
        institution_name="한국농어촌공사",
        institution_code="B552149",
        institution_aliases=("KRC",),
        service_type="LEASE",
        table_name="한국농어촌공사 일반용역 적격심사 (임대차)",
        description="한국농어촌공사 별표 8 임대차 2구간",
        effective_date="2026-06-24",
        source=f"{_SRC_INST_AGENCY}:4",
        patterns=("임대차용역", "임대차"),
        bands=(
            _inst_band(
                "고시금액",
                "70",
                "4",
                "90",
                "85",
                "86.245",
                "별표 8 임대차 · 고시금액 미만",
                _SRC_INST_KRC_BAND_AXIS,
            ),
            _inst_band(
                "500000000",
                "70",
                "2",
                "90",
                "85",
                "82.495",
                "별표 8 임대차 · 고시금액 이상 5억원 미만",
                _SRC_INST_KRC_BAND_AXIS,
            ),
            _inst_band(
                None,
                "70",
                "2",
                "90",
                "85",
                "82.495",
                "별표 8 임대차 · 5억원 이상",
                _SRC_INST_KRC_BAND_AXIS,
            ),
        ),
    ),
    # 한국농어촌공사 구판 (일반용역 적격심사 세부기준 20251001판, 시행 2025-10-01,
    # 2026-06-24판 시행과 동시에 폐지). 별표 인쇄값만 넣고, 원문에 인쇄되지 않은
    # 낙찰하한율은 0 이나 역산값을 넣지 않고 None 으로 둡니다.
    _institution_rule(
        "SERVC_INST_KRC_20251001_INSURANCE",
        institution_name="한국농어촌공사",
        institution_code="B552149",
        institution_aliases=("KRC",),
        service_type="INSURANCE",
        table_name="한국농어촌공사 일반용역 적격심사 (보험용역, 20251001판)",
        description="한국농어촌공사 별표 6 보험용역 2구간 (20251001판)",
        effective_date="2025-10-01",
        superseded_date="2026-06-24",
        source=f"{_SRC_INST_REGIME_PREDECESSOR}:3.4",
        patterns=("보험용역", "보험"),
        bands=(
            _inst_band(
                None,
                "60",
                "0.375",
                "88",
                "85",
                None,
                "별표 6 보험용역 · 5억원 이상 (20251001판)",
                f"{_SRC_INST_REGIME_PREDECESSOR}:3.4",
            ),
            _inst_band(
                "500000000",
                "70",
                "0.375",
                "88",
                "85",
                None,
                "별표 6 보험용역 · 5억원 미만 (20251001판)",
                f"{_SRC_INST_REGIME_PREDECESSOR}:3.4",
            ),
        ),
        quant_table=False,
    ),
    _institution_rule(
        "SERVC_INST_KRC_20251001_LEASE",
        institution_name="한국농어촌공사",
        institution_code="B552149",
        institution_aliases=("KRC",),
        service_type="LEASE",
        table_name="한국농어촌공사 일반용역 적격심사 (임대차, 20251001판)",
        description="한국농어촌공사 별표 8 임대차 2구간 (20251001판)",
        effective_date="2025-10-01",
        superseded_date="2026-06-24",
        source=f"{_SRC_INST_REGIME_PREDECESSOR}:3.4",
        patterns=("임대차용역", "임대차"),
        bands=(
            _inst_band(
                "고시금액",
                "70",
                "4",
                "88",
                "85",
                None,
                "별표 8 임대차 · 고시금액 미만 (20251001판)",
                f"{_SRC_INST_REGIME_PREDECESSOR}:3.4",
            ),
            _inst_band(
                None,
                "70",
                "2",
                "88",
                "85",
                None,
                "별표 8 임대차 · 고시금액 이상 (20251001판)",
                f"{_SRC_INST_REGIME_PREDECESSOR}:3.4",
            ),
        ),
        quant_table=False,
    ),
    _institution_rule(
        "SERVC_INST_KRC_20251001_PASSENGER",
        institution_name="한국농어촌공사",
        institution_code="B552149",
        institution_aliases=("KRC",),
        service_type="PASSENGER_TRANSPORT",
        table_name="한국농어촌공사 일반용역 적격심사 (여객 육상운송용역, 20251001판)",
        description="한국농어촌공사 별표 5 여객 육상운송용역 2구간 (20251001판)",
        effective_date="2025-10-01",
        superseded_date="2026-06-24",
        source=f"{_SRC_INST_REGIME_PREDECESSOR}:3.4",
        patterns=("여객육상운송용역", "여객육상운송"),
        bands=(
            _inst_band(
                None,
                "60",
                "4",
                "91",
                "88",
                None,
                "별표 5 여객 육상운송용역 · 5억원 이상 (20251001판)",
                f"{_SRC_INST_REGIME_PREDECESSOR}:3.4",
            ),
            _inst_band(
                "500000000",
                "70",
                "4",
                "91",
                "88",
                None,
                "별표 5 여객 육상운송용역 · 5억원 미만 (20251001판)",
                f"{_SRC_INST_REGIME_PREDECESSOR}:3.4",
            ),
        ),
        quant_table=False,
    ),
    # 한국가스공사 (개정 2026-07-08, 시행 2026-07-09). B 는 용역수행능력 계량화 정도
    # (제16조①)에 따라 30/50/70 으로 갈려 한 값으로 확정하지 않고 None 과 사유를 남깁니다.
    # k·기준비율·통과점수·하한율은 추정가격 구간(제17조) 값으로 확정입니다.
    _institution_rule(
        "SERVC_INST_KOGAS_20260709_GENERAL",
        institution_name="한국가스공사",
        institution_code="B551210",
        institution_aliases=("KOGAS",),
        service_type="GENERAL",
        table_name="한국가스공사 용역 적격심사 (종합심사낙찰제 3유형 외)",
        description="한국가스공사 제17조 용역 4구간 (B 30/50/70 미확정)",
        effective_date="2026-07-09",
        # 별표 9 가 배점한도 숫자를 인쇄하지 않고 B 가 용역유형 축으로 갈려 배점표를 확정할
        # 수 없습니다. 종전처럼 정량점수 직접 입력을 유지합니다.
        quant_table=False,
        source=f"{_SRC_INST_KOGAS}:4-8",
        patterns=("용역",),
        bands=(
            _inst_band(
                "고시금액",
                None,
                "5",
                "90",
                "85",
                "86.995",
                "제17조 · 고시금액 미만",
                f"{_SRC_INST_KOGAS}:5.3,5.4; B 30/50/70 은 용역수행능력 계량화 정도에 따라 선택",
            ),
            _inst_band(
                "1000000000",
                None,
                "3",
                "90",
                "85",
                "84.995",
                "제17조 · 10억원 미만 고시금액 이상",
                f"{_SRC_INST_KOGAS}:5.3,5.4; B 30/50/70 은 용역수행능력 계량화 정도에 따라 선택",
            ),
            _inst_band(
                "3000000000",
                None,
                "2",
                "90",
                "85",
                "82.495",
                "제17조 · 30억원 미만 10억원 이상",
                f"{_SRC_INST_KOGAS}:5.3,5.4; B 30/50/70 은 용역수행능력 계량화 정도에 따라 선택",
            ),
            _inst_band(
                None,
                None,
                "1.5",
                "90",
                "85",
                "79.995",
                "제17조 · 30억원 이상",
                f"{_SRC_INST_KOGAS}:5.3,5.4; B 30/50/70 은 용역수행능력 계량화 정도에 따라 선택",
            ),
        ),
    ),
    _institution_rule(
        "SERVC_INST_KOGAS_20260709_FACILITY",
        institution_name="한국가스공사",
        institution_code="B551210",
        institution_aliases=("KOGAS",),
        service_type="FACILITY",
        table_name="한국가스공사 용역 적격심사 (시설분야용역)",
        description="한국가스공사 제17조② 시설분야용역 단일 구간",
        effective_date="2026-07-09",
        # 시설분야도 별표 9 의 배점한도 미확정이라 정량점수 직접 입력을 유지합니다.
        quant_table=False,
        source=f"{_SRC_INST_KOGAS}:4-8",
        patterns=("시설분야용역", "시설분야"),
        bands=(
            _inst_band(
                None,
                "50",
                "5",
                "92",
                "90",
                "89.995",
                "제17조② 시설분야용역",
                f"{_SRC_INST_KOGAS}:5.3,5.4",
            ),
        ),
    ),
    # 한국수력원자력 (일부개정 2026-06-19). 기관표에 본청 코드가 없어 이름으로만 판정합니다.
    # DB 실측 본사 표기 "한국수력원자력(주)"·"한국수력원자력주식회사" 를 별칭으로 두고,
    # "한국수력원자력(주) 한울원자력본부" 같은 하위 조직 표기는 넣지 않습니다.
    _institution_rule(
        "SERVC_INST_KHNP_20260619_CLEANING",
        institution_name="한국수력원자력",
        institution_aliases=("한수원", "KHNP", "한국수력원자력(주)", "한국수력원자력주식회사"),
        service_type="SIMPLE_LABOR",
        table_name="한국수력원자력 일반용역 적격심사 (청소용역)",
        description="한국수력원자력 별표 1 청소용역 2구간",
        effective_date="2026-06-19",
        source=f"{_SRC_INST_AGENCY}:6",
        patterns=("청소용역", "청소"),
        bands=(
            _inst_band(
                None,
                "60",
                "5",
                "93",
                "85",
                "89.995",
                "별표 1 청소용역 · 5억원 이상",
                f"{_SRC_INST_AGENCY}:6.2",
            ),
            _inst_band(
                "500000000",
                "70",
                "5",
                "93",
                "85",
                "89.995",
                "별표 1 청소용역 · 5억원 미만",
                f"{_SRC_INST_AGENCY}:6.2",
            ),
        ),
    ),
    _institution_rule(
        "SERVC_INST_KHNP_20260619_MAINTENANCE",
        institution_name="한국수력원자력",
        institution_aliases=("한수원", "KHNP", "한국수력원자력(주)", "한국수력원자력주식회사"),
        service_type="MAINTENANCE",
        table_name="한국수력원자력 일반용역 적격심사 (사옥사택 경상보수용역)",
        description="한국수력원자력 별표 2 사옥사택 경상보수용역 2구간",
        effective_date="2026-06-19",
        source=f"{_SRC_INST_AGENCY}:6",
        patterns=("경상보수용역", "경상보수"),
        bands=(
            _inst_band(
                None,
                "60",
                "5",
                "93",
                "85",
                "89.995",
                "별표 2 사옥사택 경상보수용역 · 5억원 이상",
                f"{_SRC_INST_AGENCY}:6.2",
            ),
            _inst_band(
                "500000000",
                "70",
                "5",
                "93",
                "85",
                "89.995",
                "별표 2 사옥사택 경상보수용역 · 5억원 미만",
                f"{_SRC_INST_AGENCY}:6.2",
            ),
        ),
    ),
    _institution_rule(
        "SERVC_INST_KHNP_20260619_SECURITY",
        institution_name="한국수력원자력",
        institution_aliases=("한수원", "KHNP", "한국수력원자력(주)", "한국수력원자력주식회사"),
        service_type="SECURITY",
        table_name="한국수력원자력 일반용역 적격심사 (경비용역)",
        description="한국수력원자력 별표 3 경비용역 2구간",
        effective_date="2026-06-19",
        source=f"{_SRC_INST_AGENCY}:6",
        patterns=("경비용역", "경비"),
        bands=(
            _inst_band(
                None,
                "60",
                "5",
                "93",
                "85",
                "89.995",
                "별표 3 경비용역 · 5억원 이상",
                f"{_SRC_INST_AGENCY}:6.2",
            ),
            _inst_band(
                "500000000",
                "70",
                "5",
                "93",
                "85",
                "89.995",
                "별표 3 경비용역 · 5억원 미만",
                f"{_SRC_INST_AGENCY}:6.2",
            ),
        ),
    ),
    _institution_rule(
        "SERVC_INST_KHNP_20260619_SEWAGE",
        institution_name="한국수력원자력",
        institution_aliases=("한수원", "KHNP", "한국수력원자력(주)", "한국수력원자력주식회사"),
        service_type="SEWAGE",
        table_name="한국수력원자력 일반용역 적격심사 (하수처리시설 관리용역)",
        description="한국수력원자력 별표 4 하수처리시설 관리용역 2구간",
        effective_date="2026-06-19",
        source=f"{_SRC_INST_AGENCY}:6",
        patterns=("하수처리시설관리용역", "하수처리시설"),
        bands=(
            _inst_band(
                None,
                "60",
                "5",
                "93",
                "85",
                "89.995",
                "별표 4 하수처리시설 관리용역 · 5억원 이상",
                f"{_SRC_INST_AGENCY}:6.2",
            ),
            _inst_band(
                "500000000",
                "70",
                "5",
                "93",
                "85",
                "89.995",
                "별표 4 하수처리시설 관리용역 · 5억원 미만",
                f"{_SRC_INST_AGENCY}:6.2",
            ),
        ),
    ),
    _institution_rule(
        "SERVC_INST_KHNP_20260619_ACADEMIC",
        institution_name="한국수력원자력",
        institution_aliases=("한수원", "KHNP", "한국수력원자력(주)", "한국수력원자력주식회사"),
        service_type="ACADEMIC",
        table_name="한국수력원자력 일반용역 적격심사 (학술연구용역)",
        description="한국수력원자력 별표 5 학술연구용역 2구간",
        effective_date="2026-06-19",
        source=f"{_SRC_INST_AGENCY}:6",
        patterns=("학술연구용역", "학술연구"),
        bands=(
            _inst_band(
                None,
                "60",
                "2",
                "90",
                "85",
                "82.495",
                "별표 5 학술연구용역 · 5억원 이상",
                f"{_SRC_INST_AGENCY}:6.2",
            ),
            _inst_band(
                "500000000",
                "70",
                "4",
                "90",
                "85",
                "86.245",
                "별표 5 학술연구용역 · 5억원 미만",
                f"{_SRC_INST_AGENCY}:6.2",
            ),
        ),
    ),
    _institution_rule(
        "SERVC_INST_KHNP_20260619_SW",
        institution_name="한국수력원자력",
        institution_aliases=("한수원", "KHNP", "한국수력원자력(주)", "한국수력원자력주식회사"),
        service_type="SW",
        table_name="한국수력원자력 일반용역 적격심사 (소프트웨어용역 경쟁제품 비대상)",
        description="한국수력원자력 별표 6-㉮ 소프트웨어용역(경쟁제품 비대상) 2구간",
        effective_date="2026-06-19",
        source=f"{_SRC_INST_AGENCY}:6",
        patterns=("소프트웨어용역중소기업자간경쟁제품비대상", "소프트웨어용역경쟁제품비대상"),
        bands=(
            _inst_band(
                None,
                "60",
                "2",
                "90",
                "85",
                "82.495",
                "별표 6-㉮ 소프트웨어용역(경쟁제품 비대상) · 5억원 이상",
                f"{_SRC_INST_AGENCY}:6.2",
            ),
            _inst_band(
                "500000000",
                "70",
                "4",
                "90",
                "85",
                "86.245",
                "별표 6-㉮ 소프트웨어용역(경쟁제품 비대상) · 5억원 미만",
                f"{_SRC_INST_AGENCY}:6.2",
            ),
        ),
    ),
    _institution_rule(
        "SERVC_INST_KHNP_20260619_SW_TARGET",
        institution_name="한국수력원자력",
        institution_aliases=("한수원", "KHNP", "한국수력원자력(주)", "한국수력원자력주식회사"),
        service_type="SW_SME",
        table_name="한국수력원자력 일반용역 적격심사 (소프트웨어용역 경쟁제품 대상)",
        description="한국수력원자력 별표 6-㉯ 소프트웨어용역(경쟁제품 대상) 2구간",
        effective_date="2026-06-19",
        source=f"{_SRC_INST_AGENCY}:6",
        patterns=("소프트웨어용역중소기업자간경쟁제품대상", "소프트웨어용역경쟁제품대상"),
        bands=(
            _inst_band(
                None,
                "60",
                "4",
                "91",
                "88",
                "87.995",
                "별표 6-㉯ 소프트웨어용역(경쟁제품 대상) · 5억원 이상",
                f"{_SRC_INST_AGENCY}:6.2",
            ),
            _inst_band(
                "500000000",
                "70",
                "4",
                "91",
                "88",
                "87.995",
                "별표 6-㉯ 소프트웨어용역(경쟁제품 대상) · 5억원 미만",
                f"{_SRC_INST_AGENCY}:6.2",
            ),
        ),
    ),
    _institution_rule(
        "SERVC_INST_KHNP_20260619_WASTE",
        institution_name="한국수력원자력",
        institution_aliases=("한수원", "KHNP", "한국수력원자력(주)", "한국수력원자력주식회사"),
        service_type="WASTE",
        table_name="한국수력원자력 일반용역 적격심사 (폐기물처리용역)",
        description="한국수력원자력 별표 7 폐기물처리용역 2구간",
        effective_date="2026-06-19",
        source=f"{_SRC_INST_AGENCY}:6",
        patterns=("폐기물처리용역", "폐기물처리"),
        bands=(
            _inst_band(
                None,
                "60",
                "2",
                "90",
                "85",
                "82.495",
                "별표 7 폐기물처리용역 · 5억원 이상",
                f"{_SRC_INST_AGENCY}:6.2",
            ),
            _inst_band(
                "500000000",
                "70",
                "4",
                "90",
                "85",
                "86.245",
                "별표 7 폐기물처리용역 · 5억원 미만",
                f"{_SRC_INST_AGENCY}:6.2",
            ),
        ),
    ),
    _institution_rule(
        "SERVC_INST_KHNP_20260619_PASSENGER",
        institution_name="한국수력원자력",
        institution_aliases=("한수원", "KHNP", "한국수력원자력(주)", "한국수력원자력주식회사"),
        service_type="PASSENGER_TRANSPORT",
        table_name="한국수력원자력 일반용역 적격심사 (여객 육상운송용역)",
        description="한국수력원자력 별표 8-㉮ 여객 육상운송용역 2구간",
        effective_date="2026-06-19",
        source=f"{_SRC_INST_AGENCY}:6",
        patterns=("여객육상운송용역", "여객육상운송"),
        bands=(
            _inst_band(
                None,
                "60",
                "4",
                "91",
                "88",
                "87.995",
                "별표 8-㉮ 여객 육상운송용역 · 5억원 이상",
                f"{_SRC_INST_AGENCY}:6.2",
            ),
            _inst_band(
                "500000000",
                "70",
                "4",
                "91",
                "88",
                "87.995",
                "별표 8-㉮ 여객 육상운송용역 · 5억원 미만",
                f"{_SRC_INST_AGENCY}:6.2",
            ),
        ),
    ),
    _institution_rule(
        "SERVC_INST_KHNP_20260619_FREIGHT",
        institution_name="한국수력원자력",
        institution_aliases=("한수원", "KHNP", "한국수력원자력(주)", "한국수력원자력주식회사"),
        service_type="FREIGHT",
        table_name="한국수력원자력 일반용역 적격심사 (화물 육상운송용역)",
        description="한국수력원자력 별표 8-㉯ 화물 육상운송용역 2구간",
        effective_date="2026-06-19",
        source=f"{_SRC_INST_AGENCY}:6",
        patterns=("화물육상운송용역", "화물육상운송"),
        bands=(
            _inst_band(
                None,
                "60",
                "2",
                "90",
                "85",
                "82.495",
                "별표 8-㉯ 화물 육상운송용역 · 5억원 이상",
                f"{_SRC_INST_AGENCY}:6.2",
            ),
            _inst_band(
                "500000000",
                "70",
                "4",
                "90",
                "85",
                "86.245",
                "별표 8-㉯ 화물 육상운송용역 · 5억원 미만",
                f"{_SRC_INST_AGENCY}:6.2",
            ),
        ),
    ),
    # 별표 9(정비자재)와 별표 10(원전연료)은 구간 값이 같아 한 규칙으로 합쳤습니다.
    _institution_rule(
        "SERVC_INST_KHNP_20260619_TRANSPORT_AGENCY",
        institution_name="한국수력원자력",
        institution_aliases=("한수원", "KHNP", "한국수력원자력(주)", "한국수력원자력주식회사"),
        service_type="TRANSPORT_AGENCY",
        table_name="한국수력원자력 일반용역 적격심사 (국외운송주선용역)",
        description="한국수력원자력 별표 9·10 국외운송주선용역 3구간",
        effective_date="2026-06-19",
        source=f"{_SRC_INST_AGENCY}:6",
        patterns=("국외운송주선용역", "국외운송주선"),
        bands=(
            _inst_band(
                "1000000000",
                "50",
                "2",
                "90",
                "95",
                "87.495",
                "별표 9·10 국외운송주선용역 · 10억원 미만",
                f"{_SRC_INST_AGENCY}:6.2",
            ),
            _inst_band(
                "3000000000",
                "40",
                "2",
                "90",
                "90",
                "84.995",
                "별표 9·10 국외운송주선용역 · 30억원 미만 10억원 이상",
                f"{_SRC_INST_AGENCY}:6.2",
            ),
            _inst_band(
                None,
                "30",
                "2",
                "90",
                "85",
                "82.495",
                "별표 9·10 국외운송주선용역 · 30억원 이상",
                f"{_SRC_INST_AGENCY}:6.2",
            ),
        ),
    ),
    # 한국지역난방공사 (개정·시행 2026-01-01).
    _institution_rule(
        "SERVC_INST_KDHC_20260101_ACADEMIC",
        institution_name="한국지역난방공사",
        institution_code="B550373",
        institution_aliases=("KDHC",),
        service_type="ACADEMIC",
        table_name="한국지역난방공사 일반용역 적격심사 (학술연구용역)",
        description="한국지역난방공사 별표 1 학술연구용역 3구간",
        effective_date="2026-01-01",
        superseded_date="2026-08-18",
        source=f"{_SRC_INST_AGENCY}:5",
        patterns=("학술연구용역", "학술연구"),
        bands=(
            _inst_band(
                "고시금액",
                "70",
                "4",
                "88",
                "85",
                "84.245",
                "별표 1 학술연구용역 · 고시금액 미만",
                f"{_SRC_INST_AGENCY}:5.2",
            ),
            _inst_band(
                "500000000",
                "70",
                "2",
                "88",
                "85",
                "80.495",
                "별표 1 학술연구용역 · 고시금액 이상 5억원 미만",
                f"{_SRC_INST_AGENCY}:5.2",
            ),
            _inst_band(
                None,
                "60",
                "2",
                "88",
                "85",
                "80.495",
                "별표 1 학술연구용역 · 5억원 이상",
                f"{_SRC_INST_AGENCY}:5.2",
            ),
        ),
    ),
    _institution_rule(
        "SERVC_INST_KDHC_20260101_FACILITY",
        institution_name="한국지역난방공사",
        institution_code="B550373",
        institution_aliases=("KDHC",),
        service_type="FACILITY",
        table_name="한국지역난방공사 일반용역 적격심사 (시설분야용역)",
        description="한국지역난방공사 별표 2 시설분야용역 2구간",
        effective_date="2026-01-01",
        superseded_date="2026-08-18",
        source=f"{_SRC_INST_AGENCY}:5",
        patterns=("시설분야용역", "시설분야"),
        bands=(
            _inst_band(
                None,
                "60",
                "5",
                "91",
                "85",
                "87.995",
                "별표 2 시설분야용역 · 5억원 이상",
                f"{_SRC_INST_AGENCY}:5.2",
            ),
            _inst_band(
                "500000000",
                "70",
                "5",
                "91",
                "85",
                "87.995",
                "별표 2 시설분야용역 · 5억원 미만",
                f"{_SRC_INST_AGENCY}:5.2",
            ),
        ),
    ),
    _institution_rule(
        "SERVC_INST_KDHC_20260101_SW",
        institution_name="한국지역난방공사",
        institution_code="B550373",
        institution_aliases=("KDHC",),
        service_type="SW",
        table_name="한국지역난방공사 일반용역 적격심사 (소프트웨어용역 경쟁제품 비대상)",
        description="한국지역난방공사 별표 3 소프트웨어용역(경쟁제품 비대상) 3구간",
        effective_date="2026-01-01",
        superseded_date="2026-08-18",
        source=f"{_SRC_INST_AGENCY}:5",
        patterns=("소프트웨어용역중소기업자간경쟁제품비대상", "소프트웨어용역경쟁제품비대상"),
        bands=(
            _inst_band(
                "고시금액",
                "70",
                "4",
                "88",
                "85",
                "84.245",
                "별표 3 소프트웨어용역(경쟁제품 비대상) · 고시금액 미만",
                f"{_SRC_INST_AGENCY}:5.2",
            ),
            _inst_band(
                "500000000",
                "70",
                "2",
                "88",
                "85",
                "80.495",
                "별표 3 소프트웨어용역(경쟁제품 비대상) · 고시금액 이상 5억원 미만",
                f"{_SRC_INST_AGENCY}:5.2",
            ),
            _inst_band(
                None,
                "60",
                "2",
                "88",
                "85",
                "80.495",
                "별표 3 소프트웨어용역(경쟁제품 비대상) · 5억원 이상",
                f"{_SRC_INST_AGENCY}:5.2",
            ),
        ),
    ),
    _institution_rule(
        "SERVC_INST_KDHC_20260101_SW_TARGET",
        institution_name="한국지역난방공사",
        institution_code="B550373",
        institution_aliases=("KDHC",),
        service_type="SW_SME",
        table_name="한국지역난방공사 일반용역 적격심사 (소프트웨어용역 경쟁제품 대상)",
        description="한국지역난방공사 별표 3의2 소프트웨어용역(경쟁제품 대상) 2구간",
        effective_date="2026-01-01",
        superseded_date="2026-08-18",
        source=f"{_SRC_INST_AGENCY}:5",
        patterns=("소프트웨어용역중소기업자간경쟁제품대상", "소프트웨어용역경쟁제품대상"),
        bands=(
            _inst_band(
                None,
                "60",
                "4",
                "91",
                "88",
                "87.995",
                "별표 3의2 소프트웨어용역(경쟁제품 대상) · 5억원 이상",
                f"{_SRC_INST_AGENCY}:5.2",
            ),
            _inst_band(
                "500000000",
                "70",
                "4",
                "91",
                "88",
                "87.995",
                "별표 3의2 소프트웨어용역(경쟁제품 대상) · 5억원 미만",
                f"{_SRC_INST_AGENCY}:5.2",
            ),
        ),
    ),
    _institution_rule(
        "SERVC_INST_KDHC_20260101_WASTE",
        institution_name="한국지역난방공사",
        institution_code="B550373",
        institution_aliases=("KDHC",),
        service_type="WASTE",
        table_name="한국지역난방공사 일반용역 적격심사 (폐기물처리용역)",
        description="한국지역난방공사 별표 4 폐기물처리용역 3구간",
        effective_date="2026-01-01",
        superseded_date="2026-08-18",
        source=f"{_SRC_INST_AGENCY}:5",
        patterns=("폐기물처리용역", "폐기물처리"),
        cdw_exclusion="notice_cited",  # 공고문이 환경부고시를 인용: _KDHC_CDW_CITATION
        bands=(
            _inst_band(
                "고시금액",
                "70",
                "4",
                "88",
                "85",
                "84.245",
                "별표 4 폐기물처리용역 · 고시금액 미만",
                f"{_SRC_INST_AGENCY}:5.2",
            ),
            _inst_band(
                "500000000",
                "70",
                "2",
                "88",
                "85",
                "80.495",
                "별표 4 폐기물처리용역 · 고시금액 이상 5억원 미만",
                f"{_SRC_INST_AGENCY}:5.2",
            ),
            _inst_band(
                None,
                "60",
                "2",
                "88",
                "85",
                "80.495",
                "별표 4 폐기물처리용역 · 5억원 이상",
                f"{_SRC_INST_AGENCY}:5.2",
            ),
        ),
    ),
    _institution_rule(
        "SERVC_INST_KDHC_20260101_PASSENGER",
        institution_name="한국지역난방공사",
        institution_code="B550373",
        institution_aliases=("KDHC",),
        service_type="PASSENGER_TRANSPORT",
        table_name="한국지역난방공사 일반용역 적격심사 (여객 육상운송용역)",
        description="한국지역난방공사 별표 5 여객 육상운송용역 2구간",
        effective_date="2026-01-01",
        superseded_date="2026-08-18",
        source=f"{_SRC_INST_AGENCY}:5",
        patterns=("여객육상운송용역", "여객육상운송"),
        bands=(
            _inst_band(
                None,
                "60",
                "4",
                "91",
                "88",
                "87.995",
                "별표 5 여객 육상운송용역 · 5억원 이상",
                f"{_SRC_INST_AGENCY}:5.2",
            ),
            _inst_band(
                "500000000",
                "70",
                "4",
                "91",
                "88",
                "87.995",
                "별표 5 여객 육상운송용역 · 5억원 미만",
                f"{_SRC_INST_AGENCY}:5.2",
            ),
        ),
    ),
    _institution_rule(
        "SERVC_INST_KDHC_20260101_FREIGHT",
        institution_name="한국지역난방공사",
        institution_code="B550373",
        institution_aliases=("KDHC",),
        service_type="FREIGHT",
        table_name="한국지역난방공사 일반용역 적격심사 (화물 육상운송용역)",
        description="한국지역난방공사 별표 5의2 화물 육상운송용역 3구간",
        effective_date="2026-01-01",
        superseded_date="2026-08-18",
        source=f"{_SRC_INST_AGENCY}:5",
        patterns=("화물육상운송용역", "화물육상운송"),
        bands=(
            _inst_band(
                "고시금액",
                "70",
                "4",
                "88",
                "85",
                "84.245",
                "별표 5의2 화물 육상운송용역 · 고시금액 미만",
                f"{_SRC_INST_AGENCY}:5.2",
            ),
            _inst_band(
                "500000000",
                "70",
                "2",
                "88",
                "85",
                "80.495",
                "별표 5의2 화물 육상운송용역 · 고시금액 이상 5억원 미만",
                f"{_SRC_INST_AGENCY}:5.2",
            ),
            _inst_band(
                None,
                "60",
                "2",
                "88",
                "85",
                "80.495",
                "별표 5의2 화물 육상운송용역 · 5억원 이상",
                f"{_SRC_INST_AGENCY}:5.2",
            ),
        ),
    ),
    _institution_rule(
        "SERVC_INST_KDHC_20260101_INSURANCE",
        institution_name="한국지역난방공사",
        institution_code="B550373",
        institution_aliases=("KDHC",),
        service_type="INSURANCE",
        table_name="한국지역난방공사 일반용역 적격심사 (보험용역)",
        description="한국지역난방공사 별표 6 보험용역 2구간",
        effective_date="2026-01-01",
        superseded_date="2026-08-18",
        source=f"{_SRC_INST_AGENCY}:5",
        patterns=("보험용역", "보험"),
        bands=(
            _inst_band(
                None,
                "60",
                "0.375",
                "88",
                "85",
                "47.995",
                "별표 6 보험용역 · 5억원 이상",
                f"{_SRC_INST_AGENCY}:5.2",
            ),
            _inst_band(
                "500000000",
                "70",
                "0.375",
                "88",
                "85",
                "47.995",
                "별표 6 보험용역 · 5억원 미만",
                f"{_SRC_INST_AGENCY}:5.2",
            ),
        ),
    ),
    _institution_rule(
        "SERVC_INST_KDHC_20260101_REPAIR",
        institution_name="한국지역난방공사",
        institution_code="B550373",
        institution_aliases=("KDHC",),
        service_type="REPAIR_INSPECTION",
        table_name="한국지역난방공사 일반용역 적격심사 (수리·점검용역)",
        description="한국지역난방공사 별표 7 수리·점검용역 3구간",
        effective_date="2026-01-01",
        superseded_date="2026-08-18",
        source=f"{_SRC_INST_AGENCY}:5",
        patterns=("수리점검용역", "수리점검"),
        bands=(
            _inst_band(
                "고시금액",
                "70",
                "4",
                "88",
                "85",
                "84.245",
                "별표 7 수리·점검용역 · 고시금액 미만",
                f"{_SRC_INST_AGENCY}:5.2",
            ),
            _inst_band(
                "500000000",
                "70",
                "2",
                "88",
                "85",
                "80.495",
                "별표 7 수리·점검용역 · 고시금액 이상 5억원 미만",
                f"{_SRC_INST_AGENCY}:5.2",
            ),
            _inst_band(
                None,
                "60",
                "2",
                "88",
                "85",
                "80.495",
                "별표 7 수리·점검용역 · 5억원 이상",
                f"{_SRC_INST_AGENCY}:5.2",
            ),
        ),
    ),
    _institution_rule(
        "SERVC_INST_KDHC_20260101_LEASE",
        institution_name="한국지역난방공사",
        institution_code="B550373",
        institution_aliases=("KDHC",),
        service_type="LEASE",
        table_name="한국지역난방공사 일반용역 적격심사 (임대차)",
        description="한국지역난방공사 별표 8 임대차 3구간",
        effective_date="2026-01-01",
        superseded_date="2026-08-18",
        source=f"{_SRC_INST_AGENCY}:5",
        patterns=("임대차용역", "임대차"),
        bands=(
            _inst_band(
                "고시금액",
                "70",
                "4",
                "88",
                "85",
                "84.245",
                "별표 8 임대차 · 고시금액 미만",
                f"{_SRC_INST_AGENCY}:5.2",
            ),
            _inst_band(
                "500000000",
                "70",
                "2",
                "88",
                "85",
                "80.495",
                "별표 8 임대차 · 고시금액 이상 5억원 미만",
                f"{_SRC_INST_AGENCY}:5.2",
            ),
            _inst_band(
                None,
                "70",
                "2",
                "88",
                "85",
                "80.495",
                "별표 8 임대차 · 5억원 이상",
                f"{_SRC_INST_AGENCY}:5.2",
            ),
        ),
    ),
    _institution_rule(
        "SERVC_INST_KDHC_20260101_OTHER",
        institution_name="한국지역난방공사",
        institution_code="B550373",
        institution_aliases=("KDHC",),
        service_type="GENERAL",
        table_name="한국지역난방공사 일반용역 적격심사 (기타용역)",
        description="한국지역난방공사 별표 9 기타용역 2구간",
        effective_date="2026-01-01",
        superseded_date="2026-08-18",
        source=f"{_SRC_INST_AGENCY}:5",
        patterns=("기타용역", "기타"),
        bands=(
            _inst_band(
                "고시금액",
                "80",
                "5",
                "88",
                "85",
                "84.995",
                "별표 9 기타용역 고시금액 미만",
                f"{_SRC_INST_AGENCY}:5.2,5.3",
            ),
            _inst_band(
                None,
                "50",
                "2",
                "88",
                "85",
                "80.495",
                "별표 9 기타용역 고시금액 이상",
                f"{_SRC_INST_AGENCY}:5.2,5.3",
            ),
        ),
    ),
    # 한국지역난방공사 2026-08-18 시행판 (개정 2026. 8. 18., 2026-08-18 이후 입찰공고분 적용,
    # 2026-04-13판 폐지). 판본마다 규칙 ID 를 두는 방식(D09 A)에 따라 2026-01-01판 11개
    # 규칙을 superseded_date="2026-08-18" 로 끝내고 같은 별표를 새 ID 로 옮겼습니다.
    # 2026-04-13판은 2026-01-01판과 값이 같아 별도 등록하지 않습니다(D07 A).
    # 별표 1·2·3·4·5의2·7·8·9는 기준비율이 90(별표 2는 93, 별표 3의2·5는 91, 별표 6은 88)으로
    # 바뀌었고, 별표 3의2·5·6은 값이 그대로입니다. 심사항목 배점한도는 2026-08-18판 원문
    # 별표 1~9 가 2026-01-01판과 같으므로 두 판본이 같은 배점표를 씁니다(docs/analysis/
    # kdhc_quant_20260818_20261107.md). 그래서 quant_table=True 로 두어 기관 배점표를 씁니다.
    _institution_rule(
        "SERVC_INST_KDHC_20260818_ACADEMIC",
        institution_name="한국지역난방공사",
        institution_code="B550373",
        institution_aliases=("KDHC",),
        service_type="ACADEMIC",
        table_name="한국지역난방공사 일반용역 적격심사 (학술연구용역, 2026.08.18판)",
        description="한국지역난방공사 별표 1 학술연구용역 3구간 (2026.08.18판)",
        effective_date="2026-08-18",
        source=_SRC_INST_KDHC_20260818,
        patterns=("학술연구용역", "학술연구"),
        bands=(
            _inst_band(
                "고시금액",
                "70",
                "4",
                "90",
                "85",
                "86.245",
                "별표 1 학술연구용역 · 고시금액 미만 (2026.08.18판)",
                _SRC_INST_KDHC_20260818,
            ),
            _inst_band(
                "500000000",
                "70",
                "2",
                "90",
                "85",
                "82.495",
                "별표 1 학술연구용역 · 고시금액 이상 5억원 미만 (2026.08.18판)",
                _SRC_INST_KDHC_20260818,
            ),
            _inst_band(
                None,
                "60",
                "2",
                "90",
                "85",
                "82.495",
                "별표 1 학술연구용역 · 5억원 이상 (2026.08.18판)",
                _SRC_INST_KDHC_20260818,
            ),
        ),
        quant_table=True,
    ),
    _institution_rule(
        "SERVC_INST_KDHC_20260818_FACILITY",
        institution_name="한국지역난방공사",
        institution_code="B550373",
        institution_aliases=("KDHC",),
        service_type="FACILITY",
        table_name="한국지역난방공사 일반용역 적격심사 (시설분야용역, 2026.08.18판)",
        description="한국지역난방공사 별표 2 시설분야용역 2구간 (2026.08.18판)",
        effective_date="2026-08-18",
        source=_SRC_INST_KDHC_20260818,
        patterns=("시설분야용역", "시설분야"),
        bands=(
            _inst_band(
                "500000000",
                "70",
                "5",
                "93",
                "85",
                "89.995",
                "별표 2 시설분야용역 · 5억원 미만 (2026.08.18판)",
                _SRC_INST_KDHC_20260818,
            ),
            _inst_band(
                None,
                "60",
                "5",
                "93",
                "85",
                "89.995",
                "별표 2 시설분야용역 · 5억원 이상 (2026.08.18판)",
                _SRC_INST_KDHC_20260818,
            ),
        ),
        quant_table=True,
    ),
    _institution_rule(
        "SERVC_INST_KDHC_20260818_SW",
        institution_name="한국지역난방공사",
        institution_code="B550373",
        institution_aliases=("KDHC",),
        service_type="SW",
        table_name="한국지역난방공사 일반용역 적격심사 (소프트웨어용역 경쟁제품 비대상, 2026.08.18판)",
        description="한국지역난방공사 별표 3 소프트웨어용역(경쟁제품 비대상) 3구간 (2026.08.18판)",
        effective_date="2026-08-18",
        source=_SRC_INST_KDHC_20260818,
        patterns=("소프트웨어용역중소기업자간경쟁제품비대상", "소프트웨어용역경쟁제품비대상"),
        bands=(
            _inst_band(
                "고시금액",
                "70",
                "4",
                "90",
                "85",
                "86.245",
                "별표 3 소프트웨어용역(경쟁제품 비대상) · 고시금액 미만 (2026.08.18판)",
                _SRC_INST_KDHC_20260818,
            ),
            _inst_band(
                "500000000",
                "70",
                "2",
                "90",
                "85",
                "82.495",
                "별표 3 소프트웨어용역(경쟁제품 비대상) · 고시금액 이상 5억원 미만 (2026.08.18판)",
                _SRC_INST_KDHC_20260818,
            ),
            _inst_band(
                None,
                "60",
                "2",
                "90",
                "85",
                "82.495",
                "별표 3 소프트웨어용역(경쟁제품 비대상) · 5억원 이상 (2026.08.18판)",
                _SRC_INST_KDHC_20260818,
            ),
        ),
        quant_table=True,
    ),
    _institution_rule(
        "SERVC_INST_KDHC_20260818_SW_TARGET",
        institution_name="한국지역난방공사",
        institution_code="B550373",
        institution_aliases=("KDHC",),
        service_type="SW_SME",
        table_name="한국지역난방공사 일반용역 적격심사 (소프트웨어용역 경쟁제품 대상, 2026.08.18판)",
        description="한국지역난방공사 별표 3의2 소프트웨어용역(경쟁제품 대상) 2구간 (2026.08.18판)",
        effective_date="2026-08-18",
        source=_SRC_INST_KDHC_20260818,
        patterns=("소프트웨어용역중소기업자간경쟁제품대상", "소프트웨어용역경쟁제품대상"),
        bands=(
            _inst_band(
                "500000000",
                "70",
                "4",
                "91",
                "88",
                "87.995",
                "별표 3의2 소프트웨어용역(경쟁제품 대상) · 5억원 미만 (2026.08.18판)",
                _SRC_INST_KDHC_20260818,
            ),
            _inst_band(
                None,
                "60",
                "4",
                "91",
                "88",
                "87.995",
                "별표 3의2 소프트웨어용역(경쟁제품 대상) · 5억원 이상 (2026.08.18판)",
                _SRC_INST_KDHC_20260818,
            ),
        ),
        quant_table=True,
    ),
    _institution_rule(
        "SERVC_INST_KDHC_20260818_WASTE",
        institution_name="한국지역난방공사",
        institution_code="B550373",
        institution_aliases=("KDHC",),
        service_type="WASTE",
        table_name="한국지역난방공사 일반용역 적격심사 (폐기물처리용역, 2026.08.18판)",
        description="한국지역난방공사 별표 4 폐기물처리용역 3구간 (2026.08.18판)",
        effective_date="2026-08-18",
        source=_SRC_INST_KDHC_20260818,
        patterns=("폐기물처리용역", "폐기물처리"),
        cdw_exclusion="notice_cited",  # 공고문이 환경부고시를 인용: _KDHC_CDW_CITATION
        bands=(
            _inst_band(
                "고시금액",
                "70",
                "4",
                "90",
                "85",
                "86.245",
                "별표 4 폐기물처리용역 · 고시금액 미만 (2026.08.18판)",
                _SRC_INST_KDHC_20260818,
            ),
            _inst_band(
                "500000000",
                "70",
                "2",
                "90",
                "85",
                "82.495",
                "별표 4 폐기물처리용역 · 고시금액 이상 5억원 미만 (2026.08.18판)",
                _SRC_INST_KDHC_20260818,
            ),
            _inst_band(
                None,
                "60",
                "2",
                "90",
                "85",
                "82.495",
                "별표 4 폐기물처리용역 · 5억원 이상 (2026.08.18판)",
                _SRC_INST_KDHC_20260818,
            ),
        ),
        quant_table=True,
    ),
    _institution_rule(
        "SERVC_INST_KDHC_20260818_PASSENGER",
        institution_name="한국지역난방공사",
        institution_code="B550373",
        institution_aliases=("KDHC",),
        service_type="PASSENGER_TRANSPORT",
        table_name="한국지역난방공사 일반용역 적격심사 (여객 육상운송용역, 2026.08.18판)",
        description="한국지역난방공사 별표 5 여객 육상운송용역 2구간 (2026.08.18판)",
        effective_date="2026-08-18",
        source=_SRC_INST_KDHC_20260818,
        patterns=("여객육상운송용역", "여객육상운송"),
        bands=(
            _inst_band(
                "500000000",
                "70",
                "4",
                "91",
                "88",
                "87.995",
                "별표 5 여객 육상운송용역 · 5억원 미만 (2026.08.18판)",
                _SRC_INST_KDHC_20260818,
            ),
            _inst_band(
                None,
                "60",
                "4",
                "91",
                "88",
                "87.995",
                "별표 5 여객 육상운송용역 · 5억원 이상 (2026.08.18판)",
                _SRC_INST_KDHC_20260818,
            ),
        ),
        quant_table=True,
    ),
    _institution_rule(
        "SERVC_INST_KDHC_20260818_FREIGHT",
        institution_name="한국지역난방공사",
        institution_code="B550373",
        institution_aliases=("KDHC",),
        service_type="FREIGHT",
        table_name="한국지역난방공사 일반용역 적격심사 (화물 육상운송용역, 2026.08.18판)",
        description="한국지역난방공사 별표 5의2 화물 육상운송용역 3구간 (2026.08.18판)",
        effective_date="2026-08-18",
        source=_SRC_INST_KDHC_20260818,
        patterns=("화물육상운송용역", "화물육상운송"),
        bands=(
            _inst_band(
                "고시금액",
                "70",
                "4",
                "90",
                "85",
                "86.245",
                "별표 5의2 화물 육상운송용역 · 고시금액 미만 (2026.08.18판)",
                _SRC_INST_KDHC_20260818,
            ),
            _inst_band(
                "500000000",
                "70",
                "2",
                "90",
                "85",
                "82.495",
                "별표 5의2 화물 육상운송용역 · 고시금액 이상 5억원 미만 (2026.08.18판)",
                _SRC_INST_KDHC_20260818,
            ),
            _inst_band(
                None,
                "60",
                "2",
                "90",
                "85",
                "82.495",
                "별표 5의2 화물 육상운송용역 · 5억원 이상 (2026.08.18판)",
                _SRC_INST_KDHC_20260818,
            ),
        ),
        quant_table=True,
    ),
    _institution_rule(
        "SERVC_INST_KDHC_20260818_INSURANCE",
        institution_name="한국지역난방공사",
        institution_code="B550373",
        institution_aliases=("KDHC",),
        service_type="INSURANCE",
        table_name="한국지역난방공사 일반용역 적격심사 (보험용역, 2026.08.18판)",
        description="한국지역난방공사 별표 6 보험용역 2구간 (2026.08.18판)",
        effective_date="2026-08-18",
        source=_SRC_INST_KDHC_20260818,
        patterns=("보험용역", "보험"),
        bands=(
            _inst_band(
                "500000000",
                "70",
                "0.375",
                "88",
                "85",
                "47.995",
                "별표 6 보험용역 · 5억원 미만 (2026.08.18판)",
                _SRC_INST_KDHC_20260818,
            ),
            _inst_band(
                None,
                "60",
                "0.375",
                "88",
                "85",
                "47.995",
                "별표 6 보험용역 · 5억원 이상 (2026.08.18판)",
                _SRC_INST_KDHC_20260818,
            ),
        ),
        quant_table=True,
    ),
    _institution_rule(
        "SERVC_INST_KDHC_20260818_REPAIR",
        institution_name="한국지역난방공사",
        institution_code="B550373",
        institution_aliases=("KDHC",),
        service_type="REPAIR_INSPECTION",
        table_name="한국지역난방공사 일반용역 적격심사 (수리·점검용역, 2026.08.18판)",
        description="한국지역난방공사 별표 7 수리·점검용역 3구간 (2026.08.18판)",
        effective_date="2026-08-18",
        source=_SRC_INST_KDHC_20260818,
        patterns=("수리점검용역", "수리점검"),
        bands=(
            _inst_band(
                "고시금액",
                "70",
                "4",
                "90",
                "85",
                "86.245",
                "별표 7 수리·점검용역 · 고시금액 미만 (2026.08.18판)",
                _SRC_INST_KDHC_20260818,
            ),
            _inst_band(
                "500000000",
                "70",
                "2",
                "90",
                "85",
                "82.495",
                "별표 7 수리·점검용역 · 고시금액 이상 5억원 미만 (2026.08.18판)",
                _SRC_INST_KDHC_20260818,
            ),
            _inst_band(
                None,
                "60",
                "2",
                "90",
                "85",
                "82.495",
                "별표 7 수리·점검용역 · 5억원 이상 (2026.08.18판)",
                _SRC_INST_KDHC_20260818,
            ),
        ),
        quant_table=True,
    ),
    _institution_rule(
        "SERVC_INST_KDHC_20260818_LEASE",
        institution_name="한국지역난방공사",
        institution_code="B550373",
        institution_aliases=("KDHC",),
        service_type="LEASE",
        table_name="한국지역난방공사 일반용역 적격심사 (임대차, 2026.08.18판)",
        description="한국지역난방공사 별표 8 임대차 2구간 (2026.08.18판)",
        effective_date="2026-08-18",
        source=_SRC_INST_KDHC_20260818,
        patterns=("임대차용역", "임대차"),
        bands=(
            _inst_band(
                "고시금액",
                "70",
                "4",
                "90",
                "85",
                "86.245",
                "별표 8 임대차 · 고시금액 미만 (2026.08.18판)",
                _SRC_INST_KDHC_20260818,
            ),
            _inst_band(
                None,
                "70",
                "2",
                "90",
                "85",
                "82.495",
                "별표 8 임대차 · 고시금액 이상 (2026.08.18판)",
                _SRC_INST_KDHC_20260818,
            ),
        ),
        quant_table=True,
    ),
    _institution_rule(
        "SERVC_INST_KDHC_20260818_OTHER",
        institution_name="한국지역난방공사",
        institution_code="B550373",
        institution_aliases=("KDHC",),
        service_type="GENERAL",
        table_name="한국지역난방공사 일반용역 적격심사 (기타용역, 2026.08.18판)",
        description="한국지역난방공사 별표 9 기타용역 2구간 (2026.08.18판)",
        effective_date="2026-08-18",
        source=_SRC_INST_KDHC_20260818,
        patterns=("기타용역", "기타"),
        bands=(
            _inst_band(
                "고시금액",
                "80",
                "4",
                "90",
                "85",
                "86.245",
                "별표 9 기타용역 고시금액 미만 (2026.08.18판)",
                _SRC_INST_KDHC_20260818,
            ),
            _inst_band(
                None,
                "50",
                "2",
                "90",
                "85",
                "82.495",
                "별표 9 기타용역 고시금액 이상 (2026.08.18판)",
                _SRC_INST_KDHC_20260818,
            ),
        ),
        quant_table=True,
    ),
    # 한국지역난방공사 구판 (일반용역 적격심사세부기준, 시행 2023-07-19 입찰공고부터, superseded 2026-01-01).
    # 원문 .cache/kdhc/R25BK01166116/seq6_ord000.bin (sha256 132ff7b89ba5fdd782f3316bbe6d2dfdb156987c822826516643e549f8ee697b).
    # 별표 4 폐기물처리용역 3구간과 별표 5 여객 육상운송용역 1구간을 등록합니다.
    _institution_rule(
        "SERVC_INST_KDHC_20230719_WASTE",
        institution_name="한국지역난방공사",
        institution_code="B550373",
        institution_aliases=("KDHC",),
        service_type="WASTE",
        table_name="한국지역난방공사 일반용역 적격심사 (폐기물처리용역, 2023.07.19판)",
        description="한국지역난방공사 별표 4 폐기물처리용역 3구간 (2023.07.19판)",
        effective_date="2023-07-19",
        superseded_date="2026-01-01",
        source=_SRC_INST_KDHC_PREDECESSOR,
        patterns=("폐기물처리용역", "폐기물처리"),
        cdw_exclusion="notice_cited",  # 공고문이 환경부고시를 인용: _KDHC_CDW_CITATION
        bands=(
            _inst_band(
                "고시금액",
                "70",
                "4",
                "88",
                "85",
                "84.245",
                "별표 4 폐기물처리용역 · 고시금액 미만",
                _SRC_INST_KDHC_PREDECESSOR,
            ),
            _inst_band(
                "500000000",
                "70",
                "2",
                "88",
                "85",
                "80.495",
                "별표 4 폐기물처리용역 · 고시금액 이상 5억원 미만",
                _SRC_INST_KDHC_PREDECESSOR,
            ),
            _inst_band(
                None,
                "60",
                "2",
                "88",
                "85",
                "80.495",
                "별표 4 폐기물처리용역 · 5억원 이상",
                _SRC_INST_KDHC_PREDECESSOR,
            ),
        ),
        quant_table=False,
    ),
    # 한국석유공사 (제정 1995-09-18, 12차 개정 2019-09-30). 아래는 일반용역(별표 5~11)입니다.
    # 제2조⑤⑥이 집행 조직을 "본사 및 지사, 또는 사무소의 부서"로 정의하고 제3조①이 그
    # 용역에 이 기준을 적용한다고 정해, 지사·사무소 공고를 이름 접두("한국석유공사 ")로
    # 확장합니다. 공유 코드 대역은 없습니다
    # (docs/analysis/institution_subunit_scope_20261013.md 5절).
    _institution_rule(
        "SERVC_INST_KNOC_20190930_ACADEMIC",
        institution_name="한국석유공사",
        institution_code="B410005",
        institution_aliases=("KNOC",),
        subunit_name_prefixes=("한국석유공사 ",),
        service_type="ACADEMIC",
        table_name="한국석유공사 용역 적격심사 (학술연구용역)",
        description="한국석유공사 별표 5 학술연구용역 2구간",
        effective_date="2019-09-30",
        source=f"{_SRC_INST_RECOVER_A}:5",
        patterns=("학술연구용역", "학술연구"),
        bands=(
            _inst_band(
                "200000000",
                "70",
                "2",
                "88",
                "85",
                "80.495",
                "별표 5 학술연구용역 · 2억원 미만",
                f"{_SRC_INST_RECOVER_A}:5.2",
            ),
            _inst_band(
                None,
                "40",
                "2",
                "88",
                "85",
                "80.495",
                "별표 5 학술연구용역 · 2억원 이상",
                f"{_SRC_INST_RECOVER_A}:5.2",
            ),
        ),
    ),
    _institution_rule(
        "SERVC_INST_KNOC_20190930_FACILITY",
        institution_name="한국석유공사",
        institution_code="B410005",
        institution_aliases=("KNOC",),
        subunit_name_prefixes=("한국석유공사 ",),
        service_type="FACILITY",
        table_name="한국석유공사 용역 적격심사 (시설분야용역)",
        description="한국석유공사 별표 6 시설분야용역 2구간",
        effective_date="2019-09-30",
        source=f"{_SRC_INST_RECOVER_A}:5",
        patterns=("시설분야용역", "시설분야"),
        bands=(
            _inst_band(
                "500000000",
                "70",
                "5",
                "91",
                "85",
                "87.995",
                "별표 6 시설분야용역 · 5억원 미만",
                f"{_SRC_INST_RECOVER_A}:5.2",
            ),
            _inst_band(
                None,
                "60",
                "5",
                "91",
                "85",
                "87.995",
                "별표 6 시설분야용역 · 5억원 이상",
                f"{_SRC_INST_RECOVER_A}:5.2",
            ),
        ),
    ),
    _institution_rule(
        "SERVC_INST_KNOC_20190930_ICT",
        institution_name="한국석유공사",
        institution_code="B410005",
        institution_aliases=("KNOC",),
        subunit_name_prefixes=("한국석유공사 ",),
        service_type="ICT",
        table_name="한국석유공사 용역 적격심사 (정보통신용역 경쟁제품 비대상)",
        description="한국석유공사 별표 7 정보통신용역(경쟁제품 비대상) 2구간",
        effective_date="2019-09-30",
        source=f"{_SRC_INST_RECOVER_A}:5",
        patterns=("정보통신용역중소기업자간경쟁제품비대상", "정보통신용역경쟁제품비대상"),
        bands=(
            _inst_band(
                "500000000",
                "70",
                "2",
                "88",
                "85",
                "80.495",
                "별표 7 정보통신용역(경쟁제품 비대상) · 5억원 미만",
                f"{_SRC_INST_RECOVER_A}:5.2",
            ),
            _inst_band(
                None,
                "60",
                "2",
                "88",
                "85",
                "80.495",
                "별표 7 정보통신용역(경쟁제품 비대상) · 5억원 이상",
                f"{_SRC_INST_RECOVER_A}:5.2",
            ),
        ),
    ),
    _institution_rule(
        "SERVC_INST_KNOC_20190930_ICT_TARGET",
        institution_name="한국석유공사",
        institution_code="B410005",
        institution_aliases=("KNOC",),
        subunit_name_prefixes=("한국석유공사 ",),
        service_type="ICT_SME",
        table_name="한국석유공사 용역 적격심사 (정보통신용역 경쟁제품 대상)",
        description="한국석유공사 별표 8 정보통신용역(경쟁제품 대상) 2구간",
        effective_date="2019-09-30",
        source=f"{_SRC_INST_RECOVER_A}:5",
        patterns=("정보통신용역중소기업자간경쟁제품대상", "정보통신용역경쟁제품대상"),
        bands=(
            _inst_band(
                "500000000",
                "70",
                "4",
                "91",
                "88",
                "87.995",
                "별표 8 정보통신용역(경쟁제품 대상) · 5억원 미만",
                f"{_SRC_INST_RECOVER_A}:5.2",
            ),
            _inst_band(
                None,
                "60",
                "4",
                "91",
                "88",
                "87.995",
                "별표 8 정보통신용역(경쟁제품 대상) · 5억원 이상",
                f"{_SRC_INST_RECOVER_A}:5.2",
            ),
        ),
    ),
    _institution_rule(
        "SERVC_INST_KNOC_20190930_WASTE",
        institution_name="한국석유공사",
        institution_code="B410005",
        institution_aliases=("KNOC",),
        subunit_name_prefixes=("한국석유공사 ",),
        service_type="WASTE",
        table_name="한국석유공사 용역 적격심사 (폐기물처리용역)",
        description="한국석유공사 별표 9 폐기물처리용역 2구간",
        effective_date="2019-09-30",
        source=f"{_SRC_INST_RECOVER_A}:5",
        patterns=("폐기물처리용역", "폐기물처리"),
        bands=(
            _inst_band(
                "500000000",
                "70",
                "2",
                "88",
                "85",
                "80.495",
                "별표 9 폐기물처리용역 · 5억원 미만",
                f"{_SRC_INST_RECOVER_A}:5.2",
            ),
            _inst_band(
                None,
                "60",
                "2",
                "88",
                "85",
                "80.495",
                "별표 9 폐기물처리용역 · 5억원 이상",
                f"{_SRC_INST_RECOVER_A}:5.2",
            ),
        ),
    ),
    _institution_rule(
        "SERVC_INST_KNOC_20190930_TRANSPORT",
        institution_name="한국석유공사",
        institution_code="B410005",
        institution_aliases=("KNOC",),
        subunit_name_prefixes=("한국석유공사 ",),
        service_type="TRANSPORT",
        table_name="한국석유공사 용역 적격심사 (운송용역 경쟁제품 비대상)",
        description="한국석유공사 별표 10 운송용역(경쟁제품 비대상) 2구간",
        effective_date="2019-09-30",
        source=f"{_SRC_INST_RECOVER_A}:5",
        patterns=("운송용역중소기업자간경쟁제품비대상", "운송용역경쟁제품비대상"),
        bands=(
            _inst_band(
                "500000000",
                "70",
                "2",
                "88",
                "85",
                "80.495",
                "별표 10 운송용역(경쟁제품 비대상) · 5억원 미만",
                f"{_SRC_INST_RECOVER_A}:5.2",
            ),
            _inst_band(
                None,
                "60",
                "2",
                "88",
                "85",
                "80.495",
                "별표 10 운송용역(경쟁제품 비대상) · 5억원 이상",
                f"{_SRC_INST_RECOVER_A}:5.2",
            ),
        ),
    ),
    _institution_rule(
        "SERVC_INST_KNOC_20190930_TRANSPORT_TARGET",
        institution_name="한국석유공사",
        institution_code="B410005",
        institution_aliases=("KNOC",),
        subunit_name_prefixes=("한국석유공사 ",),
        service_type="TRANSPORT_SME",
        table_name="한국석유공사 용역 적격심사 (운송용역 경쟁제품 대상)",
        description="한국석유공사 별표 10의2 운송용역(경쟁제품 대상) 2구간",
        effective_date="2019-09-30",
        source=f"{_SRC_INST_RECOVER_A}:5",
        patterns=("운송용역중소기업자간경쟁제품대상", "운송용역경쟁제품대상"),
        bands=(
            _inst_band(
                "500000000",
                "70",
                "4",
                "91",
                "88",
                "87.995",
                "별표 10의2 운송용역(경쟁제품 대상) · 5억원 미만",
                f"{_SRC_INST_RECOVER_A}:5.2",
            ),
            _inst_band(
                None,
                "60",
                "4",
                "91",
                "88",
                "87.995",
                "별표 10의2 운송용역(경쟁제품 대상) · 5억원 이상",
                f"{_SRC_INST_RECOVER_A}:5.2",
            ),
        ),
    ),
    _institution_rule(
        "SERVC_INST_KNOC_20190930_OTHER",
        institution_name="한국석유공사",
        institution_code="B410005",
        institution_aliases=("KNOC",),
        subunit_name_prefixes=("한국석유공사 ",),
        service_type="GENERAL",
        table_name="한국석유공사 용역 적격심사 (기타용역)",
        description="한국석유공사 별표 11 기타용역 2구간",
        effective_date="2019-09-30",
        source=f"{_SRC_INST_RECOVER_A}:5",
        patterns=("기타용역", "기타"),
        bands=(
            _inst_band(
                "200000000",
                "70",
                "2",
                "88",
                "85",
                "80.495",
                "별표 11 기타용역 · 2억원 미만",
                f"{_SRC_INST_RECOVER_A}:5.2",
            ),
            _inst_band(
                None,
                "40",
                "2",
                "88",
                "85",
                "80.495",
                "별표 11 기타용역 · 2억원 이상",
                f"{_SRC_INST_RECOVER_A}:5.2",
            ),
        ),
    ),
    # 인천국제공항공사 (재무처-17529호, 2024-12-23 제정, 2025-01-01 시행).
    _institution_rule(
        "SERVC_INST_IIAC_20250101_ACADEMIC",
        institution_name="인천국제공항공사",
        institution_code="B551177",
        institution_aliases=("IIAC",),
        service_type="ACADEMIC",
        table_name="인천국제공항공사 일반용역 적격심사 (학술연구용역)",
        description="인천국제공항공사 별표 1 학술연구용역 2구간",
        effective_date="2025-01-01",
        source=f"{_SRC_INST_RECOVER_A}:4",
        patterns=("학술연구용역", "학술연구"),
        bands=(
            _inst_band(
                "고시금액",
                "70",
                "4",
                "88",
                "85",
                "84.245",
                "별표 1 학술연구용역 고시금액 미만",
                f"{_SRC_INST_RECOVER_A}:4.2",
            ),
            _inst_band(
                None,
                "60",
                "2",
                "88",
                "85",
                "80.495",
                "별표 1 학술연구용역 고시금액 이상",
                f"{_SRC_INST_RECOVER_A}:4.2",
            ),
        ),
    ),
    _institution_rule(
        "SERVC_INST_IIAC_20250101_OUTSOURCING_TECH",
        institution_name="인천국제공항공사",
        institution_code="B551177",
        institution_aliases=("IIAC",),
        service_type="OUTSOURCING_TECH",
        table_name="인천국제공항공사 일반용역 적격심사 (기술분야 아웃소싱용역)",
        description="인천국제공항공사 별표 2 기술분야 아웃소싱용역 단일 구간",
        effective_date="2025-01-01",
        source=f"{_SRC_INST_RECOVER_A}:4",
        patterns=("기술분야아웃소싱용역", "기술분야아웃소싱"),
        bands=(
            _inst_band(
                None,
                "30",
                "5",
                "91",
                "85",
                "87.995",
                "별표 2 기술분야 아웃소싱용역",
                f"{_SRC_INST_RECOVER_A}:4.2",
            ),
        ),
    ),
    _institution_rule(
        "SERVC_INST_IIAC_20250101_OUTSOURCING_GENERAL",
        institution_name="인천국제공항공사",
        institution_code="B551177",
        institution_aliases=("IIAC",),
        service_type="OUTSOURCING_GENERAL",
        table_name="인천국제공항공사 일반용역 적격심사 (일반분야 아웃소싱용역)",
        description="인천국제공항공사 별표 3 일반분야 아웃소싱용역 단일 구간",
        effective_date="2025-01-01",
        source=f"{_SRC_INST_RECOVER_A}:4",
        patterns=("일반분야아웃소싱용역", "일반분야아웃소싱"),
        bands=(
            _inst_band(
                None,
                "55",
                "5",
                "91",
                "85",
                "87.995",
                "별표 3 일반분야 아웃소싱용역",
                f"{_SRC_INST_RECOVER_A}:4.2",
            ),
        ),
    ),
    _institution_rule(
        "SERVC_INST_IIAC_20250101_WASTE",
        institution_name="인천국제공항공사",
        institution_code="B551177",
        institution_aliases=("IIAC",),
        service_type="WASTE",
        table_name="인천국제공항공사 일반용역 적격심사 (폐기물처리용역)",
        description="인천국제공항공사 별표 4 폐기물처리용역 2구간",
        effective_date="2025-01-01",
        source=f"{_SRC_INST_RECOVER_A}:4",
        patterns=("폐기물처리용역", "폐기물처리"),
        bands=(
            _inst_band(
                "고시금액",
                "70",
                "4",
                "88",
                "85",
                "84.245",
                "별표 4 폐기물처리용역 고시금액 미만",
                f"{_SRC_INST_RECOVER_A}:4.2",
            ),
            _inst_band(
                None,
                "60",
                "2",
                "88",
                "85",
                "80.495",
                "별표 4 폐기물처리용역 고시금액 이상",
                f"{_SRC_INST_RECOVER_A}:4.2",
            ),
        ),
    ),
    _institution_rule(
        "SERVC_INST_IIAC_20250101_PASSENGER",
        institution_name="인천국제공항공사",
        institution_code="B551177",
        institution_aliases=("IIAC",),
        service_type="PASSENGER_TRANSPORT",
        table_name="인천국제공항공사 일반용역 적격심사 (여객 육상운송용역)",
        description="인천국제공항공사 별표 5 여객 육상운송용역 2구간",
        effective_date="2025-01-01",
        source=f"{_SRC_INST_RECOVER_A}:4",
        patterns=("여객육상운송용역", "여객육상운송"),
        bands=(
            _inst_band(
                "500000000",
                "70",
                "4",
                "91",
                "88",
                "87.995",
                "별표 5 여객 육상운송용역 · 5억원 미만",
                f"{_SRC_INST_RECOVER_A}:4.2",
            ),
            _inst_band(
                None,
                "60",
                "4",
                "91",
                "88",
                "87.995",
                "별표 5 여객 육상운송용역 · 5억원 이상",
                f"{_SRC_INST_RECOVER_A}:4.2",
            ),
        ),
    ),
    _institution_rule(
        "SERVC_INST_IIAC_20250101_FREIGHT",
        institution_name="인천국제공항공사",
        institution_code="B551177",
        institution_aliases=("IIAC",),
        service_type="FREIGHT",
        table_name="인천국제공항공사 일반용역 적격심사 (화물 육상운송용역)",
        description="인천국제공항공사 별표 5의2 화물 육상운송용역 2구간",
        effective_date="2025-01-01",
        source=f"{_SRC_INST_RECOVER_A}:4",
        patterns=("화물육상운송용역", "화물육상운송"),
        bands=(
            _inst_band(
                "고시금액",
                "70",
                "4",
                "88",
                "85",
                "84.245",
                "별표 5의2 화물 육상운송용역 고시금액 미만",
                f"{_SRC_INST_RECOVER_A}:4.2",
            ),
            _inst_band(
                None,
                "60",
                "2",
                "88",
                "85",
                "80.495",
                "별표 5의2 화물 육상운송용역 고시금액 이상",
                f"{_SRC_INST_RECOVER_A}:4.2",
            ),
        ),
    ),
    _institution_rule(
        "SERVC_INST_IIAC_20250101_INSURANCE",
        institution_name="인천국제공항공사",
        institution_code="B551177",
        institution_aliases=("IIAC",),
        service_type="INSURANCE",
        table_name="인천국제공항공사 일반용역 적격심사 (보험용역)",
        description="인천국제공항공사 별표 6 보험용역 2구간",
        effective_date="2025-01-01",
        source=f"{_SRC_INST_RECOVER_A}:4",
        patterns=("보험용역", "보험"),
        bands=(
            _inst_band(
                "고시금액",
                "70",
                "0.375",
                "88",
                "85",
                "47.995",
                "별표 6 보험용역 고시금액 미만",
                f"{_SRC_INST_RECOVER_A}:4.2",
            ),
            _inst_band(
                None,
                "60",
                "0.375",
                "88",
                "85",
                "47.995",
                "별표 6 보험용역 고시금액 이상",
                f"{_SRC_INST_RECOVER_A}:4.2",
            ),
        ),
    ),
    _institution_rule(
        "SERVC_INST_IIAC_20250101_REPAIR",
        institution_name="인천국제공항공사",
        institution_code="B551177",
        institution_aliases=("IIAC",),
        service_type="REPAIR_INSPECTION",
        table_name="인천국제공항공사 일반용역 적격심사 (수리·점검용역)",
        description="인천국제공항공사 별표 7 수리·점검용역 2구간",
        effective_date="2025-01-01",
        source=f"{_SRC_INST_RECOVER_A}:4",
        patterns=("수리점검용역", "수리점검"),
        bands=(
            _inst_band(
                "고시금액",
                "70",
                "4",
                "88",
                "85",
                "84.245",
                "별표 7 수리·점검용역 고시금액 미만",
                f"{_SRC_INST_RECOVER_A}:4.2",
            ),
            _inst_band(
                None,
                "60",
                "2",
                "88",
                "85",
                "80.495",
                "별표 7 수리·점검용역 고시금액 이상",
                f"{_SRC_INST_RECOVER_A}:4.2",
            ),
        ),
    ),
    # 별표 8 임대차용역은 원문 ①입찰가격 계산식의 사업예산규모를 "추정가격 고시금액 이상/
    # 미만" 두 행으로 인쇄하고 계수를 k=2/k=4 로 달리 둡니다. B(입찰가격 배점한도)는 두 행
    # 모두 70 이라 고시금액 경계로 두 구간을 나눠 한 규칙으로 등록합니다.
    _institution_rule(
        "SERVC_INST_IIAC_20250101_LEASE",
        institution_name="인천국제공항공사",
        institution_code="B551177",
        institution_aliases=("IIAC",),
        service_type="LEASE",
        table_name="인천국제공항공사 일반용역 적격심사 (임대차용역)",
        description="인천국제공항공사 별표 8 임대차용역 (고시금액 미만 k=4 / 이상 k=2)",
        effective_date="2025-01-01",
        source=f"{_SRC_INST_RECOVER_A}:4",
        patterns=("임대차용역", "임대차"),
        bands=(
            _inst_band(
                "고시금액",
                "70",
                "4",
                "88",
                "85",
                "84.245",
                "별표 8 임대차용역 고시금액 미만",
                f"{_SRC_INST_RECOVER_A}:4.2",
            ),
            _inst_band(
                None,
                "70",
                "2",
                "88",
                "85",
                "80.495",
                "별표 8 임대차용역 고시금액 이상",
                f"{_SRC_INST_RECOVER_A}:4.2",
            ),
        ),
    ),
    _institution_rule(
        "SERVC_INST_IIAC_20250101_OTHER",
        institution_name="인천국제공항공사",
        institution_code="B551177",
        institution_aliases=("IIAC",),
        service_type="GENERAL",
        table_name="인천국제공항공사 일반용역 적격심사 (기타용역)",
        description="인천국제공항공사 별표 9 기타용역 2구간",
        effective_date="2025-01-01",
        source=f"{_SRC_INST_RECOVER_A}:4",
        patterns=("기타용역", "기타"),
        bands=(
            _inst_band(
                "고시금액",
                "70",
                "4",
                "88",
                "85",
                "84.245",
                "별표 9 기타용역 고시금액 미만",
                f"{_SRC_INST_RECOVER_A}:4.2",
            ),
            _inst_band(
                None,
                "60",
                "2",
                "88",
                "85",
                "80.495",
                "별표 9 기타용역 고시금액 이상",
                f"{_SRC_INST_RECOVER_A}:4.2",
            ),
        ),
    ),
    # 인천공항시설관리(주) (경영기획그룹-15248호, 2025-08-27 개정, 2025-09-01 이후 공고분).
    _institution_rule(
        "SERVC_INST_IIAFM_20250901_ACADEMIC",
        institution_name="인천공항시설관리",
        institution_code="Z043894",
        institution_aliases=("인천공항시설관리(주)",),
        service_type="ACADEMIC",
        table_name="인천공항시설관리 일반용역 적격심사 (학술연구용역)",
        description="인천공항시설관리 별표 1 학술연구용역 2구간",
        effective_date="2025-09-01",
        source=f"{_SRC_INST_AGENCY}:9",
        patterns=("학술연구용역", "학술연구"),
        bands=(
            _inst_band(
                "500000000",
                "70",
                "4",
                "88",
                "85",
                "84.245",
                "별표 1 학술연구용역 · 5억원 미만",
                f"{_SRC_INST_AGENCY}:9.2",
            ),
            _inst_band(
                None,
                "60",
                "2",
                "88",
                "85",
                "80.495",
                "별표 1 학술연구용역 · 5억원 이상",
                f"{_SRC_INST_AGENCY}:9.2",
            ),
        ),
    ),
    _institution_rule(
        "SERVC_INST_IIAFM_20250901_FACILITY",
        institution_name="인천공항시설관리",
        institution_code="Z043894",
        institution_aliases=("인천공항시설관리(주)",),
        service_type="FACILITY",
        table_name="인천공항시설관리 일반용역 적격심사 (시설분야용역)",
        description="인천공항시설관리 별표 2 시설분야용역 2구간",
        effective_date="2025-09-01",
        source=f"{_SRC_INST_AGENCY}:9",
        patterns=("시설분야용역", "시설분야"),
        bands=(
            _inst_band(
                "500000000",
                "70",
                "5",
                "91",
                "85",
                "87.995",
                "별표 2 시설분야용역 · 5억원 미만",
                f"{_SRC_INST_AGENCY}:9.2",
            ),
            _inst_band(
                None,
                "60",
                "5",
                "91",
                "85",
                "87.995",
                "별표 2 시설분야용역 · 5억원 이상",
                f"{_SRC_INST_AGENCY}:9.2",
            ),
        ),
    ),
    _institution_rule(
        "SERVC_INST_IIAFM_20250901_SW",
        institution_name="인천공항시설관리",
        institution_code="Z043894",
        institution_aliases=("인천공항시설관리(주)",),
        service_type="SW",
        table_name="인천공항시설관리 일반용역 적격심사 (소프트웨어용역 경쟁제품 비대상)",
        description="인천공항시설관리 별표 3 소프트웨어용역(경쟁제품 비대상) 2구간",
        effective_date="2025-09-01",
        source=f"{_SRC_INST_AGENCY}:9",
        patterns=("소프트웨어용역중소기업자간경쟁제품비대상", "소프트웨어용역경쟁제품비대상"),
        bands=(
            _inst_band(
                "500000000",
                "70",
                "4",
                "88",
                "85",
                "84.245",
                "별표 3 소프트웨어용역(경쟁제품 비대상) · 5억원 미만",
                f"{_SRC_INST_AGENCY}:9.2",
            ),
            _inst_band(
                None,
                "60",
                "2",
                "88",
                "85",
                "80.495",
                "별표 3 소프트웨어용역(경쟁제품 비대상) · 5억원 이상",
                f"{_SRC_INST_AGENCY}:9.2",
            ),
        ),
    ),
    _institution_rule(
        "SERVC_INST_IIAFM_20250901_SW_TARGET",
        institution_name="인천공항시설관리",
        institution_code="Z043894",
        institution_aliases=("인천공항시설관리(주)",),
        service_type="SW_SME",
        table_name="인천공항시설관리 일반용역 적격심사 (소프트웨어용역 경쟁제품 대상)",
        description="인천공항시설관리 별표 3의2 소프트웨어용역(경쟁제품 대상) 2구간",
        effective_date="2025-09-01",
        source=f"{_SRC_INST_AGENCY}:9",
        patterns=("소프트웨어용역중소기업자간경쟁제품대상", "소프트웨어용역경쟁제품대상"),
        bands=(
            _inst_band(
                "500000000",
                "70",
                "4",
                "91",
                "88",
                "87.995",
                "별표 3의2 소프트웨어용역(경쟁제품 대상) · 5억원 미만",
                f"{_SRC_INST_AGENCY}:9.2",
            ),
            _inst_band(
                None,
                "60",
                "4",
                "91",
                "88",
                "87.995",
                "별표 3의2 소프트웨어용역(경쟁제품 대상) · 5억원 이상",
                f"{_SRC_INST_AGENCY}:9.2",
            ),
        ),
    ),
    _institution_rule(
        "SERVC_INST_IIAFM_20250901_WASTE",
        institution_name="인천공항시설관리",
        institution_code="Z043894",
        institution_aliases=("인천공항시설관리(주)",),
        service_type="WASTE",
        table_name="인천공항시설관리 일반용역 적격심사 (폐기물처리용역)",
        description="인천공항시설관리 별표 4 폐기물처리용역 2구간",
        effective_date="2025-09-01",
        source=f"{_SRC_INST_AGENCY}:9",
        patterns=("폐기물처리용역", "폐기물처리"),
        bands=(
            _inst_band(
                "500000000",
                "70",
                "4",
                "88",
                "85",
                "84.245",
                "별표 4 폐기물처리용역 · 5억원 미만",
                f"{_SRC_INST_AGENCY}:9.2",
            ),
            _inst_band(
                None,
                "60",
                "2",
                "88",
                "85",
                "80.495",
                "별표 4 폐기물처리용역 · 5억원 이상",
                f"{_SRC_INST_AGENCY}:9.2",
            ),
        ),
    ),
    _institution_rule(
        "SERVC_INST_IIAFM_20250901_PASSENGER",
        institution_name="인천공항시설관리",
        institution_code="Z043894",
        institution_aliases=("인천공항시설관리(주)",),
        service_type="PASSENGER_TRANSPORT",
        table_name="인천공항시설관리 일반용역 적격심사 (여객 육상운송용역)",
        description="인천공항시설관리 별표 5 여객 육상운송용역 2구간",
        effective_date="2025-09-01",
        source=f"{_SRC_INST_AGENCY}:9",
        patterns=("여객육상운송용역", "여객육상운송"),
        bands=(
            _inst_band(
                "500000000",
                "70",
                "4",
                "91",
                "88",
                "87.995",
                "별표 5 여객 육상운송용역 · 5억원 미만",
                f"{_SRC_INST_AGENCY}:9.2",
            ),
            _inst_band(
                None,
                "60",
                "4",
                "91",
                "88",
                "87.995",
                "별표 5 여객 육상운송용역 · 5억원 이상",
                f"{_SRC_INST_AGENCY}:9.2",
            ),
        ),
    ),
    _institution_rule(
        "SERVC_INST_IIAFM_20250901_FREIGHT",
        institution_name="인천공항시설관리",
        institution_code="Z043894",
        institution_aliases=("인천공항시설관리(주)",),
        service_type="FREIGHT",
        table_name="인천공항시설관리 일반용역 적격심사 (화물 육상운송용역)",
        description="인천공항시설관리 별표 5의2 화물 육상운송용역 2구간",
        effective_date="2025-09-01",
        source=f"{_SRC_INST_AGENCY}:9",
        patterns=("화물육상운송용역", "화물육상운송"),
        bands=(
            _inst_band(
                "500000000",
                "70",
                "4",
                "88",
                "85",
                "84.245",
                "별표 5의2 화물 육상운송용역 · 5억원 미만",
                f"{_SRC_INST_AGENCY}:9.2",
            ),
            _inst_band(
                None,
                "60",
                "2",
                "88",
                "85",
                "80.495",
                "별표 5의2 화물 육상운송용역 · 5억원 이상",
                f"{_SRC_INST_AGENCY}:9.2",
            ),
        ),
    ),
    _institution_rule(
        "SERVC_INST_IIAFM_20250901_INSURANCE",
        institution_name="인천공항시설관리",
        institution_code="Z043894",
        institution_aliases=("인천공항시설관리(주)",),
        service_type="INSURANCE",
        table_name="인천공항시설관리 일반용역 적격심사 (보험용역)",
        description="인천공항시설관리 별표 6 보험용역 2구간",
        effective_date="2025-09-01",
        source=f"{_SRC_INST_AGENCY}:9",
        patterns=("보험용역", "보험"),
        bands=(
            _inst_band(
                "500000000",
                "70",
                "0.375",
                "88",
                "85",
                "47.995",
                "별표 6 보험용역 · 5억원 미만",
                f"{_SRC_INST_AGENCY}:9.2",
            ),
            _inst_band(
                None,
                "60",
                "0.375",
                "88",
                "85",
                "47.995",
                "별표 6 보험용역 · 5억원 이상",
                f"{_SRC_INST_AGENCY}:9.2",
            ),
        ),
    ),
    _institution_rule(
        "SERVC_INST_IIAFM_20250901_REPAIR",
        institution_name="인천공항시설관리",
        institution_code="Z043894",
        institution_aliases=("인천공항시설관리(주)",),
        service_type="REPAIR_INSPECTION",
        table_name="인천공항시설관리 일반용역 적격심사 (수리·점검용역)",
        description="인천공항시설관리 별표 7 수리·점검용역 2구간",
        effective_date="2025-09-01",
        source=f"{_SRC_INST_AGENCY}:9",
        patterns=("수리점검용역", "수리점검"),
        bands=(
            _inst_band(
                "500000000",
                "70",
                "4",
                "88",
                "85",
                "84.245",
                "별표 7 수리·점검용역 · 5억원 미만",
                f"{_SRC_INST_AGENCY}:9.2",
            ),
            _inst_band(
                None,
                "60",
                "2",
                "88",
                "85",
                "80.495",
                "별표 7 수리·점검용역 · 5억원 이상",
                f"{_SRC_INST_AGENCY}:9.2",
            ),
        ),
    ),
    # 별표 8 임대차용역은 인천국제공항공사와 같은 구조라 고시금액 경계로 k=2/k=4 두 구간을
    # 나눠 한 규칙으로 등록합니다.
    _institution_rule(
        "SERVC_INST_IIAFM_20250901_LEASE",
        institution_name="인천공항시설관리",
        institution_code="Z043894",
        institution_aliases=("인천공항시설관리(주)",),
        service_type="LEASE",
        table_name="인천공항시설관리 일반용역 적격심사 (임대차용역)",
        description="인천공항시설관리 별표 8 임대차용역 (고시금액 미만 k=4 / 이상 k=2)",
        effective_date="2025-09-01",
        source=f"{_SRC_INST_AGENCY}:9",
        patterns=("임대차용역", "임대차"),
        bands=(
            _inst_band(
                "고시금액",
                "70",
                "4",
                "88",
                "85",
                "84.245",
                "별표 8 임대차용역 · 고시금액 미만",
                f"{_SRC_INST_AGENCY}:9.2",
            ),
            _inst_band(
                None,
                "70",
                "2",
                "88",
                "85",
                "80.495",
                "별표 8 임대차용역 · 고시금액 이상",
                f"{_SRC_INST_AGENCY}:9.2",
            ),
        ),
    ),
    _institution_rule(
        "SERVC_INST_IIAFM_20250901_OTHER",
        institution_name="인천공항시설관리",
        institution_code="Z043894",
        institution_aliases=("인천공항시설관리(주)",),
        service_type="GENERAL",
        table_name="인천공항시설관리 일반용역 적격심사 (기타용역)",
        description="인천공항시설관리 별표 9 기타용역 2구간",
        effective_date="2025-09-01",
        source=f"{_SRC_INST_AGENCY}:9",
        patterns=("기타용역", "기타"),
        bands=(
            _inst_band(
                "500000000",
                "70",
                "4",
                "88",
                "85",
                "84.245",
                "별표 9 기타용역 · 5억원 미만",
                f"{_SRC_INST_AGENCY}:9.2",
            ),
            _inst_band(
                None,
                "60",
                "2",
                "88",
                "85",
                "80.495",
                "별표 9 기타용역 · 5억원 이상",
                f"{_SRC_INST_AGENCY}:9.2",
            ),
        ),
    ),
    # 해양환경공단 (해양폐기물정화용역 적격심사 세부기준, 제정 2023-06-19, 개정·시행
    # 2025-03-06). 제1조가 적용 대상을 해양폐기물정화용역(해양폐기물수거업)으로 한정하므로
    # 기관 전체 규칙으로 넓히지 않습니다. 표기 토큰은 공고명의 "해양폐기물 정화" 이며,
    # 매칭이 공백을 제거하므로 붙여쓴 "해양폐기물정화" 로 조회한 적격심사 공고명과 맞습니다.
    # 부속기관(지사·교육원·조사연구원)은 조사 문서 5.1 의 정확 일치 별칭으로만 처리하고
    # 접두 확장은 선언하지 않습니다. 배점표는 미확보라 quant_table=False 입니다.
    _institution_rule(
        "SERVC_INST_KOEM_20250306_MARINE_WASTE",
        institution_name="해양환경공단",
        institution_code="B553931",
        institution_aliases=(
            "해양환경공단 제주지사",
            "해양환경공단 군산지사",
            "해양환경공단 대산지사",
            "해양환경공단 동해지사",
            "해양환경공단 마산지사",
            "해양환경공단 목포지사",
            "해양환경공단 부산지사",
            "해양환경공단 여수지사",
            "해양환경공단 울산지사",
            "해양환경공단 인천지사",
            "해양환경공단 평택지사",
            "해양환경공단 포항지사",
            "해양환경공단 해양환경교육원",
            "해양환경공단 해양환경조사연구원",
        ),
        service_type="MARINE_WASTE",
        table_name="해양환경공단 해양폐기물정화용역 적격심사",
        description="해양폐기물정화용역 적격심사 세부기준 [별표 1] 4구간 (해양폐기물정화용역 한정)",
        effective_date="2025-03-06",
        source=_SRC_INST_KOEM,
        patterns=("해양폐기물정화",),
        bands=(
            _inst_band(
                "200000000",
                "90",
                "20",
                "88",
                "95",
                "87.745",
                "별표 1 · 해양폐기물정화용역 2억원 미만",
                f"{_SRC_INST_KOEM}:3.2",
            ),
            _inst_band(
                "500000000",
                "70",
                "4",
                "88",
                "95",
                "86.745",
                "별표 1 · 해양폐기물정화용역 5억원 미만 2억원 이상",
                f"{_SRC_INST_KOEM}:3.2",
            ),
            _inst_band(
                "1000000000",
                "50",
                "2",
                "88",
                "95",
                "85.495",
                "별표 1 · 해양폐기물정화용역 10억원 미만 5억원 이상",
                f"{_SRC_INST_KOEM}:3.2",
            ),
            _inst_band(
                None,
                "30",
                "1",
                "88",
                "90",
                "77.995",
                "별표 1 · 해양폐기물정화용역 10억원 이상",
                f"{_SRC_INST_KOEM}:3.2",
            ),
        ),
        quant_table=False,
    ),
    # 한국공항공사 (일반용역 적격심사세부기준, 최종 개정 2026-08-05 지침 제792호, 2026-08-14
    # 이후 입찰공고분 적용). 제10조가 종합평점 통과점수를 85점으로 정하고, 제5조 제1항이
    # 용역 유형별 [별표]를 지정합니다. 배점한도 B 는 별표의 "추정가격 5억원 이상/미만" 두 열,
    # 평점계수 k 와 기준비율은 같은 별표 "사업예산규모" 표의 "추정가격 고시금액 이상/미만" 두
    # 행으로 인쇄되어 구간이 셋(고시금액 미만, 고시금액 이상 5억원 미만, 5억원 이상)으로
    # 정해집니다. 별표 2·6 은 산식이 구간으로 나뉘지 않아 구간이 둘입니다. 표기 토큰과 하한율
    # 계산 근거는 docs/analysis/kac_register_20261017.md 에 있습니다.
    #
    # 별표 3의 2(소프트웨어용역 중소기업자간 경쟁제품 대상)는 제10조가 통과점수를 88점으로
    # 따로 두지만 공고 낙찰방법명이 대상 표기를 담아 인쇄되어 등록했습니다(2026-10-17,
    # SERVC_INST_KAC_20260814_SOFTWARE_SME).
    #
    # 넣지 않은 별표: 별표 3(소프트웨어용역 비대상)은 비대상 표기 공고가 조회되지 않아,
    # 별표 5·5의 2(육상운송용역)는 제5조 제1항이 "별표 5 또는 별표 5의 2" 로 대안을 지정해
    # 어느 표가 어느 속성에 붙는지 원문으로 확정되지 않아 등록하지 않았습니다. 별표 8
    # (임대차용역)은 공고 표기가 0건, 별표 9(지정형 용역)는 배점한도가 "60점 이상 70점 이하"
    # 범위로만 인쇄되어 등록하지 않았습니다.
    _institution_rule(
        "SERVC_INST_KAC_20260814_ACADEMIC",
        institution_name="한국공항공사",
        institution_code="B551178",
        institution_aliases=_KAC_INSTITUTION_ALIASES,
        service_type="ACADEMIC",
        table_name="한국공항공사 일반용역 적격심사 (학술연구용역)",
        description="한국공항공사 별표 1 학술연구용역 3구간",
        effective_date="2026-08-14",
        source=f"{_SRC_INST_KAC}:4.2",
        patterns=("학술연구용역",),
        bands=(
            _inst_band(
                "고시금액",
                "70",
                "4",
                "90",
                "85",
                "86.245",
                "별표 1 학술연구용역 · 고시금액 미만",
                f"{_SRC_INST_KAC}:4.2",
            ),
            _inst_band(
                "500000000",
                "70",
                "2",
                "90",
                "85",
                "82.495",
                "별표 1 학술연구용역 · 고시금액 이상 5억원 미만",
                f"{_SRC_INST_KAC}:4.2",
            ),
            _inst_band(
                None,
                "40",
                "2",
                "90",
                "85",
                "82.495",
                "별표 1 학술연구용역 · 5억원 이상",
                f"{_SRC_INST_KAC}:4.2",
            ),
        ),
        quant_table=False,
    ),
    _institution_rule(
        "SERVC_INST_KAC_20260814_FACILITY",
        institution_name="한국공항공사",
        institution_code="B551178",
        institution_aliases=_KAC_INSTITUTION_ALIASES,
        service_type="FACILITY",
        table_name="한국공항공사 일반용역 적격심사 (시설분야용역)",
        description="한국공항공사 별표 2 시설분야용역 2구간",
        effective_date="2026-08-14",
        source=f"{_SRC_INST_KAC}:4.2",
        patterns=("시설분야용역",),
        bands=(
            _inst_band(
                "500000000",
                "70",
                "5",
                "93",
                "85",
                "89.995",
                "별표 2 시설분야용역 · 5억원 미만",
                f"{_SRC_INST_KAC}:4.2",
            ),
            _inst_band(
                None,
                "60",
                "5",
                "93",
                "85",
                "89.995",
                "별표 2 시설분야용역 · 5억원 이상",
                f"{_SRC_INST_KAC}:4.2",
            ),
        ),
        quant_table=False,
    ),
    _institution_rule(
        "SERVC_INST_KAC_20260814_WASTE",
        institution_name="한국공항공사",
        institution_code="B551178",
        institution_aliases=_KAC_INSTITUTION_ALIASES,
        service_type="WASTE",
        table_name="한국공항공사 일반용역 적격심사 (폐기물처리용역)",
        description="한국공항공사 별표 4 폐기물처리용역 3구간",
        effective_date="2026-08-14",
        source=f"{_SRC_INST_KAC}:4.2",
        # 제5조 제1항 제4-1호가 건설폐기물처리용역을 환경부 고시로 돌리므로, 공고명의
        # "건설폐기물 처리용역"(조회 144건)이 걸리지 않도록 낙찰방법명 토큰으로 한정합니다.
        patterns=("폐기물처리용역적격심사",),
        bands=(
            _inst_band(
                "고시금액",
                "70",
                "4",
                "90",
                "85",
                "86.245",
                "별표 4 폐기물처리용역 · 고시금액 미만",
                f"{_SRC_INST_KAC}:4.2",
            ),
            _inst_band(
                "500000000",
                "70",
                "2",
                "90",
                "85",
                "82.495",
                "별표 4 폐기물처리용역 · 고시금액 이상 5억원 미만",
                f"{_SRC_INST_KAC}:4.2",
            ),
            _inst_band(
                None,
                "60",
                "2",
                "90",
                "85",
                "82.495",
                "별표 4 폐기물처리용역 · 5억원 이상",
                f"{_SRC_INST_KAC}:4.2",
            ),
        ),
        quant_table=False,
    ),
    _institution_rule(
        "SERVC_INST_KAC_20260814_INSURANCE",
        institution_name="한국공항공사",
        institution_code="B551178",
        institution_aliases=_KAC_INSTITUTION_ALIASES,
        service_type="INSURANCE",
        table_name="한국공항공사 일반용역 적격심사 (보험용역)",
        description="한국공항공사 별표 6 보험용역 2구간",
        effective_date="2026-08-14",
        source=f"{_SRC_INST_KAC}:4.2",
        patterns=("보험용역", "보험"),
        bands=(
            _inst_band(
                "500000000",
                "70",
                "0.375",
                "88",
                "85",
                "47.995",
                "별표 6 보험용역 · 5억원 미만",
                f"{_SRC_INST_KAC}:4.2",
            ),
            _inst_band(
                None,
                "60",
                "0.375",
                "88",
                "85",
                "47.995",
                "별표 6 보험용역 · 5억원 이상",
                f"{_SRC_INST_KAC}:4.2",
            ),
        ),
        quant_table=False,
    ),
    _institution_rule(
        "SERVC_INST_KAC_20260814_REPAIR",
        institution_name="한국공항공사",
        institution_code="B551178",
        institution_aliases=_KAC_INSTITUTION_ALIASES,
        service_type="REPAIR_INSPECTION",
        table_name="한국공항공사 일반용역 적격심사 (수리·점검용역)",
        description="한국공항공사 별표 7 수리·점검용역 3구간",
        effective_date="2026-08-14",
        source=f"{_SRC_INST_KAC}:4.2",
        patterns=("수리점검용역",),
        bands=(
            _inst_band(
                "고시금액",
                "70",
                "4",
                "90",
                "85",
                "86.245",
                "별표 7 수리·점검용역 · 고시금액 미만",
                f"{_SRC_INST_KAC}:4.2",
            ),
            _inst_band(
                "500000000",
                "70",
                "2",
                "90",
                "85",
                "82.495",
                "별표 7 수리·점검용역 · 고시금액 이상 5억원 미만",
                f"{_SRC_INST_KAC}:4.2",
            ),
            _inst_band(
                None,
                "60",
                "2",
                "90",
                "85",
                "82.495",
                "별표 7 수리·점검용역 · 5억원 이상",
                f"{_SRC_INST_KAC}:4.2",
            ),
        ),
        quant_table=False,
    ),
    # 한국공항공사 별표 3의 2 (소프트웨어용역 중소기업자간 경쟁제품 대상, 2026-10-17 등록).
    # 제10조가 이 대상의 통과점수를 88점으로 따로 두고, 별표 3의 2 는 사업예산규모 표가
    # 구간을 나누지 않아 k=4·기준비율 93 이 단일이며 배점한도 B 의 추정가격 5억원 경계만
    # 구간을 만듭니다(5억원 미만 70, 이상 60). 하한율은 93 - (100-88)/4 = 90 에서 소수 둘째
    # 자리까지 버린 뒤 0.005 를 뺀 89.995 이고 두 구간이 같습니다. 원문의 평탄 조건은 예정가격의
    # 96% 이상을 96%인 경우의 점수로 평가하는 것이며(기준비율 93 + (100-88)/4 = 96), 그
    # 조건에서의 점수는 인쇄되지 않아 구간에 적지 않습니다. 표기 토큰은 공고 낙찰방법명의
    # "소프트웨어용역(중소기업자간 경쟁제품 대상)" 이며, 대상 표기가 없는 "소프트웨어용역"
    # 공고는 별표 3(비대상)이라 이 규칙으로 보내지 않습니다. 근거는
    # docs/analysis/kac_annex_3_2_register_20261017.md 입니다.
    _institution_rule(
        "SERVC_INST_KAC_20260814_SOFTWARE_SME",
        institution_name="한국공항공사",
        institution_code="B551178",
        institution_aliases=_KAC_INSTITUTION_ALIASES,
        service_type="SOFTWARE",
        table_name="한국공항공사 일반용역 적격심사 (소프트웨어용역 중소기업자간 경쟁제품 대상)",
        description="한국공항공사 별표 3의 2 소프트웨어용역(중소기업자간 경쟁제품 대상) 2구간",
        effective_date="2026-08-14",
        source=f"{_SRC_INST_KAC_ANNEX32}:3",
        patterns=("소프트웨어용역중소기업자간경쟁제품대상",),
        bands=(
            _inst_band(
                "500000000",
                "70",
                "4",
                "93",
                "88",
                "89.995",
                "별표 3의 2 소프트웨어용역(중소기업자간 경쟁제품 대상) · 5억원 미만",
                f"{_SRC_INST_KAC_ANNEX32}:3",
            ),
            _inst_band(
                None,
                "60",
                "4",
                "93",
                "88",
                "89.995",
                "별표 3의 2 소프트웨어용역(중소기업자간 경쟁제품 대상) · 5억원 이상",
                f"{_SRC_INST_KAC_ANNEX32}:3",
            ),
        ),
        quant_table=False,
    ),
    # 한국공항공사 구판 (지침 제777호, 시행 2026-03-02 입찰공고부터, superseded 2026-08-14).
    # 신구대비표(.cache/incheon_inst/raw/kac_3553810_file2.bin) "현 행" 열 값.
    _institution_rule(
        "SERVC_INST_KAC_20260302_ACADEMIC",
        institution_name="한국공항공사",
        institution_code="B551178",
        institution_aliases=_KAC_INSTITUTION_ALIASES,
        service_type="ACADEMIC",
        table_name="한국공항공사 일반용역 적격심사 (학술연구용역, 제777호)",
        description="한국공항공사 별표 1 학술연구용역 3구간 (제777호)",
        effective_date="2026-03-02",
        superseded_date="2026-08-14",
        source=f"{_SRC_INST_KAC}:4.2 (신구대비표 현 행, 지침 제777호, 시행 2026-03-02; "
        "KAC 규정 게시판 BBS_SEQ 3553791, 신구대비표_260227.hwpx sha256 a50fb34744d9d51e2281bd15e652202398ff832bfb1b5465ecd586d7e0f50736)",
        patterns=("학술연구용역",),
        bands=(
            _inst_band(
                "고시금액",
                "70",
                "4",
                "88",
                "85",
                "84.245",
                "별표 1 학술연구용역 · 고시금액 미만 (제777호)",
                f"{_SRC_INST_KAC}:4.2",
            ),
            _inst_band(
                "500000000",
                "70",
                "2",
                "88",
                "85",
                "80.495",
                "별표 1 학술연구용역 · 고시금액 이상 5억원 미만 (제777호)",
                f"{_SRC_INST_KAC}:4.2",
            ),
            _inst_band(
                None,
                "40",
                "2",
                "88",
                "85",
                "80.495",
                "별표 1 학술연구용역 · 5억원 이상 (제777호)",
                f"{_SRC_INST_KAC}:4.2",
            ),
        ),
        quant_table=False,
    ),
    _institution_rule(
        "SERVC_INST_KAC_20260302_INSURANCE",
        institution_name="한국공항공사",
        institution_code="B551178",
        institution_aliases=_KAC_INSTITUTION_ALIASES,
        service_type="INSURANCE",
        table_name="한국공항공사 일반용역 적격심사 (보험용역, 제777호)",
        description="한국공항공사 별표 6 보험용역 2구간 (제777호)",
        effective_date="2026-03-02",
        superseded_date="2026-08-14",
        source=f"{_SRC_INST_KAC}:4.2 (신구대비표 변경 없음, 지침 제777호, 시행 2026-03-02; "
        "KAC 규정 게시판 BBS_SEQ 3553791)",
        patterns=("보험용역", "보험"),
        bands=(
            _inst_band(
                "500000000",
                "70",
                "0.375",
                "88",
                "85",
                "47.995",
                "별표 6 보험용역 · 5억원 미만 (제777호)",
                f"{_SRC_INST_KAC}:4.2",
            ),
            _inst_band(
                None,
                "60",
                "0.375",
                "88",
                "85",
                "47.995",
                "별표 6 보험용역 · 5억원 이상 (제777호)",
                f"{_SRC_INST_KAC}:4.2",
            ),
        ),
        quant_table=False,
    ),
    _institution_rule(
        "SERVC_INST_KAC_20260302_SOFTWARE_SME",
        institution_name="한국공항공사",
        institution_code="B551178",
        institution_aliases=_KAC_INSTITUTION_ALIASES,
        service_type="SOFTWARE",
        table_name="한국공항공사 일반용역 적격심사 (소프트웨어용역 중소기업자간 경쟁제품 대상, 제777호)",
        description="한국공항공사 별표 3의 2 소프트웨어용역(중소기업자간 경쟁제품 대상) 2구간 (제777호)",
        effective_date="2026-03-02",
        superseded_date="2026-08-14",
        source=f"{_SRC_INST_KAC_ANNEX32}:3 (신구대비표 현 행, 지침 제777호, 시행 2026-03-02; "
        "KAC 규정 게시판 BBS_SEQ 3553791)",
        patterns=("소프트웨어용역중소기업자간경쟁제품대상",),
        bands=(
            _inst_band(
                "500000000",
                "70",
                "4",
                "91",
                "88",
                "87.995",
                "별표 3의 2 소프트웨어용역(중소기업자간 경쟁제품 대상) · 5억원 미만 (제777호)",
                f"{_SRC_INST_KAC_ANNEX32}:3",
            ),
            _inst_band(
                None,
                "60",
                "4",
                "91",
                "88",
                "87.995",
                "별표 3의 2 소프트웨어용역(중소기업자간 경쟁제품 대상) · 5억원 이상 (제777호)",
                f"{_SRC_INST_KAC_ANNEX32}:3",
            ),
        ),
        quant_table=False,
    ),
    # 한국공항공사 구판 (10차판, 시행 2023-07-31 입찰공고분부터, 제777호 시행 2026-03-02
    # 에 폐지). 별표 인쇄값만 넣고, 원문에 인쇄되지 않은 낙찰하한율은 None 으로 둡니다.
    # 학술연구용역 별표 1 은 구간이 고시금액 미만/이상 둘뿐이라 5억원 중간 구간을 만들지
    # 않습니다.
    _institution_rule(
        "SERVC_INST_KAC_20230731_ACADEMIC",
        institution_name="한국공항공사",
        institution_code="B551178",
        institution_aliases=_KAC_INSTITUTION_ALIASES,
        service_type="ACADEMIC",
        table_name="한국공항공사 일반용역 적격심사 (학술연구용역, 10차판)",
        description="한국공항공사 별표 1 학술연구용역 2구간 (10차판)",
        effective_date="2023-07-31",
        superseded_date="2026-03-02",
        source=f"{_SRC_INST_REGIME_PREDECESSOR}:4.4 (10차판, BBS_SEQ 3553759, "
        "sha256 509524619cf73698ad9280f6e8600b6d84e5c4319acbb6c9ccd32a5cc5a2e240)",
        patterns=("학술연구용역",),
        bands=(
            _inst_band(
                "고시금액",
                "70",
                "4",
                "88",
                "85",
                None,
                "별표 1 학술연구용역 · 고시금액 미만 (10차판)",
                f"{_SRC_INST_REGIME_PREDECESSOR}:4.4",
            ),
            _inst_band(
                None,
                "40",
                "2",
                "88",
                "85",
                None,
                "별표 1 학술연구용역 · 고시금액 이상 (10차판)",
                f"{_SRC_INST_REGIME_PREDECESSOR}:4.4",
            ),
        ),
        quant_table=False,
    ),
    _institution_rule(
        "SERVC_INST_KAC_20230731_INSURANCE",
        institution_name="한국공항공사",
        institution_code="B551178",
        institution_aliases=_KAC_INSTITUTION_ALIASES,
        service_type="INSURANCE",
        table_name="한국공항공사 일반용역 적격심사 (보험용역, 10차판)",
        description="한국공항공사 별표 6 보험용역 2구간 (10차판)",
        effective_date="2023-07-31",
        superseded_date="2026-03-02",
        source=f"{_SRC_INST_REGIME_PREDECESSOR}:4.4 (10차판, BBS_SEQ 3553759, "
        "sha256 509524619cf73698ad9280f6e8600b6d84e5c4319acbb6c9ccd32a5cc5a2e240)",
        patterns=("보험용역", "보험"),
        bands=(
            _inst_band(
                "500000000",
                "70",
                "0.375",
                "88",
                "85",
                None,
                "별표 6 보험용역 · 5억원 미만 (10차판)",
                f"{_SRC_INST_REGIME_PREDECESSOR}:4.4",
            ),
            _inst_band(
                None,
                "60",
                "0.375",
                "88",
                "85",
                None,
                "별표 6 보험용역 · 5억원 이상 (10차판)",
                f"{_SRC_INST_REGIME_PREDECESSOR}:4.4",
            ),
        ),
        quant_table=False,
    ),
    _institution_rule(
        "SERVC_INST_KAC_20230731_SOFTWARE_SME",
        institution_name="한국공항공사",
        institution_code="B551178",
        institution_aliases=_KAC_INSTITUTION_ALIASES,
        service_type="SOFTWARE",
        table_name="한국공항공사 일반용역 적격심사 (소프트웨어용역 중소기업자간 경쟁제품 대상, 10차판)",
        description="한국공항공사 별표 3의 2 소프트웨어용역(중소기업자간 경쟁제품 대상) 2구간 (10차판)",
        effective_date="2023-07-31",
        superseded_date="2026-03-02",
        source=f"{_SRC_INST_REGIME_PREDECESSOR}:4.4 (10차판, BBS_SEQ 3553759, "
        "sha256 509524619cf73698ad9280f6e8600b6d84e5c4319acbb6c9ccd32a5cc5a2e240)",
        patterns=("소프트웨어용역중소기업자간경쟁제품대상",),
        bands=(
            _inst_band(
                "500000000",
                "70",
                "4",
                "91",
                "88",
                None,
                "별표 3의 2 소프트웨어용역(중소기업자간 경쟁제품 대상) · 5억원 미만 (10차판)",
                f"{_SRC_INST_REGIME_PREDECESSOR}:4.4",
            ),
            _inst_band(
                None,
                "60",
                "4",
                "91",
                "88",
                None,
                "별표 3의 2 소프트웨어용역(중소기업자간 경쟁제품 대상) · 5억원 이상 (10차판)",
                f"{_SRC_INST_REGIME_PREDECESSOR}:4.4",
            ),
        ),
        quant_table=False,
    ),
    # ---------------------------------------------------------------------
    # 4개 업종(파견·경비·위생관리·유료직업소개) 기관 자체 기준(E) 등록분입니다.
    # 근거 조사표: docs/analysis/core4_inst_b_job_20261212.md 3.1~3.3절과
    # core4_inst_b_job_20261212.tsv(원문 쪽·줄, sha256). 값은 모두 그 원문에 인쇄된
    # 배점한도·평점계수·기준비율·통과점수·낙찰하한율만 옮겼고, 원문에 없는 값은 만들지
    # 않았습니다. 매칭은 judge_notice_texts 의 기관 인용 문맥 규칙(기준명·별표 ±40자,
    # 발주 공고 자기지칭, 발주기관 표기, 판본 시행 구간, 후보 1개)을 그대로 씁니다.
    #
    # 등록하지 않은 E 대상과 사유:
    # - 주택관리공단(주) 4건: 세부기준이 "평가점수 합계의 평균으로 낙찰업체 선정"만 정하고
    #   적격통과점수 조항이 없어 통과점수를 추정하지 않았다.
    # - 서울주택도시개발공사·서울에이아이재단·서울시립문래청소년수련관 3건(서울시 기준),
    #   여수시도시관리공단 2건(행정안전부 예규 제373호), 재단법인부산문화회관 1건(부산광역시
    #   기준): 기관 자체 기준이 아니라 시·도 기준·예규 인용이라 지역·예규 규칙 경로의 일이다.
    # - 인천공항시설관리(주)·한국석유공사 2곳 4건: 이미 별표 6·9 규칙이 등록되어 있어 값이
    #   같으므로 새 ID 를 만들지 않았다.
    # - 한국부동산원 1건·재단법인 대구 애락원 1건·우면산인프라웨이(주) 1건: 처음에는 인용
    #   문맥이 성립하지 않거나(애락원·우면산) 첨부 세부기준 전문의 다른 별표까지 붙어(부동산원,
    #   대상 밖 7건) 등록을 보류했다. 매칭을 발주 문서 본문의 자기 인용이나 발주기관 = 기준
    #   제정 기관으로 좁힌 뒤 세 규칙을 아래에 등록했다(_NOTICE_BODY_CITATION_RULE_IDS).
    # ---------------------------------------------------------------------
    # 대구교통공사 일반용역 적격심사 세부기준(2024.10.25. 개정전문). 원문 파일
    # data/sources/qualification/files/daegu_transit/e21c14e7e04e_…hwpx.txt(sha256 e21c14e7e04e…).
    # 제5조 제1항 제1호 [별표 1] "추정가격 30억원미만 시설분야용역": 5억원 미만은
    # 수행능력 25(경영상태 25)+근로조건 5+입찰가격 70, 5억원 이상은 수행능력
    # 35(이행실적 7+경영상태 25+지역 3)+근로조건 5+입찰가격 60. 입찰가격 평점은
    # "배점한도 - 60 x |(88/100 - 입찰가격/예정가격)x100|", 88.25% 이상은 88.25% 점수
    # (55/45점), 최저 2점. 통과점수는 제11조 85점(정보통신용역 중소기업자간 경쟁대상
    # 88점은 이 등록 범위 밖). 85점에 필요한 가격점수 55/45점이 87.75%에서 나와 공고
    # 인쇄값 87.745% 와 같다.
    # [별표 1의 1] "추정가격 30억원이상 시설분야용역": 수행능력 65(이행실적 37+경영상태 25+
    # 지역 3)+근로조건 5+입찰가격 30. 평점은 "배점한도 - |(88/100 - 입찰가격/예정가격)x100|",
    # 87.995% 이상은 88% 점수(30점), 최저 2점. 85점에 필요한 가격점수 15점이 73%에서 나와
    # 공고 인쇄값 72.995% 와 같다. 투찰률은 소수 넷째 자리로 반올림해 계산하므로 87.995%
    # 이상은 0.8800 이상이다. 0.8800 은 산식이 30점이고, 평탄 비율은 기준비율보다 커야 해
    # 다음 눈금 0.8801 로 적는다.
    _institution_rule(
        "SERVC_INST_DTC_20241025_GENERAL",
        institution_name="대구교통공사",
        institution_code="B554805",
        service_type="GENERAL",
        table_name="대구교통공사 일반용역 적격심사 세부기준",
        description="대구교통공사 별표 1·1의 1 시설분야용역 3구간",
        effective_date="2024-10-25",
        source=f"{_SRC_INST_CORE4_E}:3.1, 3.3 (별표 1·1의 1, 제11조)",
        patterns=("시설분야용역", "시설분야"),
        bands=(
            _inst_band(
                "500000000",
                "70",
                "60",
                "88",
                "85",
                "87.745",
                "별표 1 시설분야용역 · 추정가격 5억원 미만",
                f"{_SRC_INST_CORE4_E}:3.1",
                "0.8825",
                "55",
            ),
            _inst_band(
                "3000000000",
                "60",
                "60",
                "88",
                "85",
                "87.745",
                "별표 1 시설분야용역 · 추정가격 5억원 이상 30억원 미만",
                f"{_SRC_INST_CORE4_E}:3.1",
                "0.8825",
                "45",
            ),
            _inst_band(
                None,
                "30",
                "1",
                "88",
                "85",
                "72.995",
                "별표 1의 1 시설분야용역 · 추정가격 30억원 이상",
                f"{_SRC_INST_CORE4_E}:3.1",
                "0.8801",
                "30",
            ),
        ),
        quant_table=False,
    ),
    # 안산도시개발(주) 일반용역 적격심사 세부기준(개정 2024.2.6, 제1조 공포일 시행). 원문
    # data/sources/qualification/files/ansan_urban/3709ed4762bc_…hwp.txt. [별표 1-1]
    # 추정가격 2억원 이상은 수행능력 50(수행실적 25+경영상태 25)+입찰가격 50, [별표 1-2]
    # 2억원 미만은 수행능력 20(10+10)+입찰가격 80. 입찰가격 평점은 50-2x|…|/80-5x|…|
    # (기준비율 88), 95.5% 이상 35점·91% 이상 65점. 통과점수는 제9조 85점. 인쇄된
    # 낙찰하한율은 80.495%/84.995% 이다.
    _institution_rule(
        "SERVC_INST_ANSAN_20240206_GENERAL",
        institution_name="안산도시개발(주)",
        institution_code="Z005467",
        institution_aliases=("안산도시개발주식회사",),
        service_type="GENERAL",
        table_name="안산도시개발(주) 일반용역 적격심사 세부기준",
        description="안산도시개발(주) 별표 1-1·1-2 일반용역 2구간",
        effective_date="2024-02-06",
        source=f"{_SRC_INST_CORE4_E}:3.1, 3.3 (별표 1-1, 1-2, 제9조)",
        patterns=("일반용역",),
        bands=(
            _inst_band(
                "200000000",
                "80",
                "5",
                "88",
                "85",
                "84.995",
                "별표 1-2 일반용역 · 추정가격 2억원 미만",
                f"{_SRC_INST_CORE4_E}:3.1",
                "0.91",
                "65",
            ),
            _inst_band(
                None,
                "50",
                "2",
                "88",
                "85",
                "80.495",
                "별표 1-1 일반용역 · 추정가격 2억원 이상",
                f"{_SRC_INST_CORE4_E}:3.1",
                "0.955",
                "35",
            ),
        ),
        quant_table=False,
    ),
    # 한국마사회 일반용역 적격심사 세부기준(2022년 8월 1일 이후 입찰공고분부터 적용). 원문
    # data/sources/qualification/files/kma/9235d7d1f309_…hwp.txt. 제4조 제1항 제2호
    # [별표 2] 시설분야용역: 5억원 미만은 경영상태 25+근로조건 5+입찰가격 70, 5억원 이상은
    # 수행능력 35(이행실적 10+경영상태 25)+근로조건 5+입찰가격 60. 입찰가격 평점은
    # "배점한도 - 5 x |(91/100 - 입찰가격/예정가격)x100|", 94% 이상은 94% 점수(55/45점).
    # 통과점수는 제10조 85점이고, 필요한 가격점수 55/45점이 88%에서 나와 인쇄된 낙찰하한율
    # 87.995% 와 같다.
    _institution_rule(
        "SERVC_INST_KRA_20220801_FACILITY",
        institution_name="한국마사회",
        institution_code="B551015",
        service_type="FACILITY",
        table_name="한국마사회 일반용역 적격심사 세부기준",
        description="한국마사회 별표 2 시설분야용역 2구간",
        effective_date="2022-08-01",
        source=f"{_SRC_INST_CORE4_E}:3.1, 3.3 (별표 2, 제10조)",
        patterns=("시설분야용역", "시설분야"),
        bands=(
            _inst_band(
                "500000000",
                "70",
                "5",
                "91",
                "85",
                "87.995",
                "별표 2 시설분야용역 · 추정가격 5억원 미만",
                f"{_SRC_INST_CORE4_E}:3.1",
                "0.94",
                "55",
            ),
            _inst_band(
                None,
                "60",
                "5",
                "91",
                "85",
                "87.995",
                "별표 2 시설분야용역 · 추정가격 5억원 이상",
                f"{_SRC_INST_CORE4_E}:3.1",
                "0.94",
                "45",
            ),
        ),
        quant_table=False,
    ),
    # 한국부동산원 적격심사 세부기준(타법개정 2026.8.13) [별표 3] 청소·경비 용역입니다. 원문
    # data/sources/qualification/files/reb/b756bff0331d_첨부서류.zip.txt(sha256 b756bff0331d…).
    # 별표 3 표는 추정가격 2억원 이상(이행실적 20+경영상태 15+신인도 +3~-2 = 수행능력 35,
    # 근로조건 5, 입찰가격 60)과 2억원 미만(15+10+신인도 +3~-2 = 25, 근로조건 5, 입찰가격
    # 70)을 인쇄합니다. 입찰가격 평점은 "배점한도 - 5 x |(91/100 - 입찰가격/예정가격)x100|",
    # 94% 이상은 94% 점수(55/45점), 최저 2점이며 통과점수는 제8조 85점입니다. 2억원 미만
    # 낙찰하한율 87.995% 는 이 공고문 R26BK01819294 쪽 3 인쇄값이고, 2억원 이상 구간은
    # 별표 3 이 하한율을 인쇄하지 않아 비웁니다.
    _institution_rule(
        "SERVC_INST_REB_20260813_CLEANING_SECURITY",
        institution_name="한국부동산원",
        institution_code="B554388",
        institution_aliases=("부동산원",),
        service_type="CLEANING_SECURITY",
        table_name="한국부동산원 적격심사 세부기준 (청소·경비 용역)",
        description="한국부동산원 별표 3 청소·경비 용역 2구간",
        effective_date="2026-08-13",
        source=f"{_SRC_INST_CORE4_E}:3.1, 3.2, 3.3 (별표 3, 제8조)",
        patterns=("청소·경비", "청소,경비"),
        bands=(
            _inst_band(
                "200000000",
                "70",
                "5",
                "91",
                "85",
                "87.995",
                "별표 3 청소·경비 · 추정가격 2억원 미만",
                f"{_SRC_INST_CORE4_E}:3.1, 3.3",
                "0.94",
                "55",
            ),
            _inst_band(
                None,
                "60",
                "5",
                "91",
                "85",
                None,
                "별표 3 청소·경비 · 추정가격 2억원 이상",
                f"{_SRC_INST_CORE4_E}:3.1",
                "0.94",
                "45",
            ),
        ),
        quant_table=False,
    ),
    # 재단법인 대구 애락원 단순노무용역 적격심사 세부기준입니다. 원문
    # data/sources/qualification/files/daegu_aerakwon/32e718251b9e_애락원 단순노무용역 적격심사
    # 세부기준.hwp.txt(sha256 32e718251b9e…). [별표 2]는 5억원 이상(이행실적 25+경영상태
    # 20+신인도 +5~-5 = 수행능력 45, 근로조건 5, 입찰가격 50)과 5억원 미만(15+10+신인도 =
    # 25, 근로조건 5, 입찰가격 70)을 인쇄합니다. 입찰가격 평점은 "배점한도 - 20 x
    # |(1 - 입찰가격/예정가격)x100|", 최저 2점이고 통과점수 85점은 공고문 R26BK01857655
    # 문단 27 인쇄값입니다. 이 기준에는 제정·개정·시행일이 인쇄되어 있지 않아, 다른 판본을
    # 만들지 않고 첨부 원문이 확인된 가장 이른 공고일(2026-11-26)을 그 공고에 첨부된 판본의
    # 효력 시작으로 두고 종료는 열어 둡니다. 낙찰하한율 100% 는 공고문 인쇄값이며 5억원 이상
    # 구간은 인쇄값이 없어 비웁니다.
    _institution_rule(
        "SERVC_INST_AERAKWON_20261126_SIMPLE_LABOR",
        institution_name="재단법인 대구 애락원",
        institution_code="Z005416",
        institution_aliases=("(재)애락원", "(재)대구애락원", "대구애락원"),
        service_type="SIMPLE_LABOR",
        table_name="재단법인 대구 애락원 단순노무용역 적격심사 세부기준",
        description="애락원 단순노무용역 별표 2 2구간",
        effective_date="2026-11-26",
        source=f"{_SRC_INST_CORE4_E}:3.1, 3.2, 3.3 (별표 2)",
        patterns=("단순노무용역",),
        bands=(
            _inst_band(
                "500000000",
                "70",
                "20",
                "100",
                "85",
                "100",
                "별표 2 단순노무용역 · 추정가격 5억원 미만",
                f"{_SRC_INST_CORE4_E}:3.1",
            ),
            _inst_band(
                None,
                "50",
                "20",
                "100",
                "85",
                None,
                "별표 2 단순노무용역 · 추정가격 5억원 이상",
                f"{_SRC_INST_CORE4_E}:3.1",
            ),
        ),
        quant_table=False,
    ),
    # 우면산인프라웨이(주) 적격심사 세부평가기준(시설분야 일반용역)입니다. 원문
    # data/sources/qualification/files/woomyeonsan/4f81440c1652_적격심사 세부평가기준_우면산
    # 인프라웨이(주).hwp.txt(sha256 4f81440c1652…). [별표 1]은 수행능력 40(도로터널·지하차도
    # 청소 이행실적 30+경영상태 10)+입찰가격 60이고, 입찰가격 평점은 "60 - 4 x
    # |(88/100 - 입찰가격/예정가격)x100|", 89.25% 이상은 55점, 최저 2점입니다. 통과점수
    # 90점은 같은 기준 Ⅳ.1 인쇄값이고 낙찰하한선 87.745% 는 이 공고 R26BK01270427 과업지시서
    # 문단 54 인쇄값입니다. 표지에 "2026. 01."만 있어 일자 시행일이 없으므로 다른 판본을
    # 만들지 않고 첨부 원문이 확인된 공고일(2026-01-13)을 그 공고에 첨부된 판본의 효력
    # 시작으로 두고 종료는 열어 둡니다.
    _institution_rule(
        "SERVC_INST_WOOMYEONSAN_20260113_FACILITY",
        institution_name="우면산인프라웨이(주)",
        institution_code="ZT03302",
        institution_aliases=("우면산인프라웨이주식회사", "우면산인프라웨이"),
        service_type="FACILITY",
        table_name="우면산인프라웨이(주) 적격심사 세부평가기준 (시설분야 일반용역)",
        description="우면산인프라웨이(주) 별표 1 시설분야 일반용역 1구간",
        effective_date="2026-01-13",
        source=f"{_SRC_INST_CORE4_E}:3.1, 3.2, 3.3 (별표 1, Ⅳ.1)",
        patterns=("시설분야일반용역", "시설분야"),
        bands=(
            _inst_band(
                None,
                "60",
                "4",
                "88",
                "90",
                "87.745",
                "별표 1 시설분야 일반용역",
                f"{_SRC_INST_CORE4_E}:3.1, 3.2",
                "0.8925",
                "55",
            ),
        ),
        quant_table=False,
    ),
)

# 한국지역난방공사 2023-07-19 시행판 별표 9 기타용역입니다. 현행판(2026-01-01 시행)과 값이
# 같지만, 2025-12 공고 3건은 시행일 경계 때문에 현행 규칙으로 계산할 수 없어 직전판을 따로
# 둡니다. 정량 배점표는 직전판 별도 등록 전까지 기관 원문 미반영으로 두어 직접 입력을
# 요구합니다. 표준 기관 규칙 벌(INSTITUTION_RULES)의 배점표 계약을 바꾸지 않도록 별도 벌로
# 두고, 기관 규칙 선택(_select_institution_rule)에서만 합칩니다.
# 근거: docs/analysis/rule_not_found_32_source_20261106.md 2.4, 4.1, 4.2
KDHC_OTHER_PREDECESSOR_RULE = _institution_rule(
    "SERVC_INST_KDHC_20230719_OTHER",
    institution_name="한국지역난방공사",
    institution_code="B550373",
    institution_aliases=("KDHC",),
    service_type="GENERAL",
    table_name="한국지역난방공사 일반용역 적격심사 (기타용역, 2023.07.19판)",
    description="한국지역난방공사 별표 9 기타용역 2구간 (2023.07.19판)",
    effective_date="2023-07-19",
    superseded_date="2026-01-01",
    source=_SRC_INST_KDHC_PREDECESSOR_OTHER,
    patterns=("기타용역", "기타"),
    bands=(
        _inst_band(
            "고시금액",
            "80",
            "5",
            "88",
            "85",
            "84.995",
            "별표 9 기타용역 고시금액 미만",
            _SRC_INST_KDHC_PREDECESSOR_OTHER,
        ),
        _inst_band(
            None,
            "50",
            "2",
            "88",
            "85",
            "80.495",
            "별표 9 기타용역 고시금액 이상",
            _SRC_INST_KDHC_PREDECESSOR_OTHER,
        ),
    ),
    quant_table=False,
)

# 한국지역난방공사 2023-07-19 시행판 별표 5 여객 육상운송용역입니다. 2026-01-01판 시행 전
# 공고(R25BK01166116, 2025-11-19)가 이 판본의 [별표 5]를 지목해 추가했습니다(D22).
# 원문이 B 를 인쇄하지 않아 B 는 None 으로 두고, k 4·기준비율 91·통과점수 88 만 확정합니다.
# 낙찰하한율은 원문 미인쇄이며 계산값 87.995 가 공고 인쇄값과 같습니다.
KDHC_PASSENGER_PREDECESSOR_RULE = _institution_rule(
    "SERVC_INST_KDHC_20230719_PASSENGER",
    institution_name="한국지역난방공사",
    institution_code="B550373",
    institution_aliases=("KDHC",),
    service_type="PASSENGER_TRANSPORT",
    table_name="한국지역난방공사 일반용역 적격심사 (여객 육상운송용역, 2023.07.19판)",
    description="한국지역난방공사 별표 5 여객 육상운송용역 1구간 (2023.07.19판)",
    effective_date="2023-07-19",
    superseded_date="2026-01-01",
    source=_SRC_INST_KDHC_PREDECESSOR_PASSENGER,
    patterns=("여객육상운송용역", "여객육상운송"),
    bands=(
        _inst_band(
            None,
            None,
            "4",
            "91",
            "88",
            "87.995",
            "별표 5 여객 육상운송용역 (2023.07.19판)",
            _SRC_INST_KDHC_PREDECESSOR_PASSENGER,
        ),
    ),
    quant_table=False,
)

PREDECESSOR_INSTITUTION_RULES: tuple[EvaluationRule, ...] = (
    KDHC_OTHER_PREDECESSOR_RULE,
    KDHC_PASSENGER_PREDECESSOR_RULE,
)

# 국토교통부훈령 제1953호(2026-06-05 시행) 건설엔지니어링 적격심사 부분입니다. 같은 기준의
# 제2장 적격심사(제4조~제9조)만 등록하며, 제3장 협상용 별표2 는 가격 산식이 아니라 제안서
# 평가항목·배점한도라 규칙으로 만들지 않습니다. 주택건설공사 감리자지정기준(세대수 축)과
# 안전점검 수행기관 지정 세부 평가기준(기준금액 축, 낙030033)은 구간 축이 달라 이번 범위가
# 아닙니다. 별표1 은 추정가격 4구간으로 B·k·T 를 인쇄하고, 각 구간에 "입찰가격이 예정가격의
# 90.25%/92.5%/95%/97.5% 이상이면 가격평점 65/25/10/5점" 평탄 조항을 함께 인쇄합니다.
# 낙찰하한율은 원문에 인쇄되지 않아 비우고 통과점수 T 로만 판정합니다.
# 근거: .cache/r5_ref/unregistered_quant_criteria_survey_20261203.md 3.1, 5
CE_QUAL_RULE_ID = "SERVC_INST_MOLIT_20260605_CE_QUAL"
CE_QUAL_NOTICE_BOUNDARY_LABEL = "별표1 ① 고시금액 미만"
CE_QUAL_NOTICE_AMOUNT_RULE_IDS: frozenset[str] = frozenset({CE_QUAL_RULE_ID})
_CE_QUAL_SOURCE = (
    "국토교통부훈령 제1953호(2026-06-05 시행) 제4조제2항·제5조제1항·별표1 "
    "'적격심사항목 및 배점한도'; "
    ".cache/r5_ref/unregistered_quant_criteria_survey_20261203.md 3.1, 5"
)

MOLIT_CE_QUAL_RULE = _institution_rule(
    CE_QUAL_RULE_ID,
    institution_name="국토교통부",
    institution_code="1613000",
    service_type="CONSTRUCTION_ENGINEERING",
    table_name="국토교통부 건설엔지니어링 적격심사",
    description="국토교통부훈령 제1953호 별표1 건설엔지니어링 4구간",
    effective_date="2026-06-05",
    source=_CE_QUAL_SOURCE,
    patterns=("건설엔지니어링",),
    bands=(
        _inst_band(
            "고시금액",
            "70",
            "20",
            "90",
            "95",
            None,
            CE_QUAL_NOTICE_BOUNDARY_LABEL,
            f"{_CE_QUAL_SOURCE} 별표1 ①",
            "0.9025",
            "65",
        ),
        _inst_band(
            "1000000000",
            "30",
            "2",
            "90",
            "95",
            None,
            "별표1 ② 고시금액 이상 10억원 미만",
            f"{_CE_QUAL_SOURCE} 별표1 ②",
            "0.925",
            "25",
        ),
        _inst_band(
            "3000000000",
            "20",
            "2",
            "90",
            "90",
            None,
            "별표1 ③ 10억원 이상 30억원 미만",
            f"{_CE_QUAL_SOURCE} 별표1 ③",
            "0.95",
            "10",
        ),
        _inst_band(
            None,
            "20",
            "2",
            "90",
            "85",
            None,
            "별표1 ④ 30억원 이상",
            f"{_CE_QUAL_SOURCE} 별표1 ④",
            "0.975",
            "5",
        ),
    ),
    quant_table=False,
)

# YAML 정본(institution_rules_20261013.yaml) 밖의 개별 기준 원문에서 등록한 기관 규칙입니다.
# INSTITUTION_RULES 는 YAML 값 대조 시험이 전량을 모집단으로 삼으므로 이 튜플을 따로 두고,
# 규칙 선택 단계에서만 같은 수요기관 축·표기 대조로 함께 봅니다.

# 국방부 기술용역 적격심사기준에 관한 훈령(국방부훈령 제3177호, 2026-06-22 시행) 별표 1.
# 원문: data/sources/qualification/files/mnd_tech/
#       4646c4587376_「기술용역 적격심사기준에 관한 훈령」 전문.pdf
# 별표 1 은 추정가격 구간별 평가기준표 네 개를 인쇄합니다.
#   1. 추정가격 10억원 이상(p.12): 배점한도 30, 평점계산식
#      "30 - (88/100 - 입찰가격/예정가격)*100" 이므로 기준비율 88, 평점계수 1, 최저 2점.
#   2. 추정가격 5억원 이상 10억원 미만(p.17): 배점한도 50, 평점계수 2, 기준비율 88,
#      90.5% 이상 45점, 최저 2점.
#   3. 추정가격 고시금액 이상 5억원 미만 및 고시금액 미만 사업수행능력평가 대상(p.18):
#      배점한도 70, 평점계수 4, 기준비율 88, 89.25% 이상 65점, 최저 2점.
#   4. 추정가격 고시금액 미만 사업수행능력평가 비대상(p.19): 배점한도 90, 평점계수 20,
#      기준비율 88, 88.25% 이상 85점, 최저 2점.
# 제9조(p.6)는 추정가격 10억원 이상 90점, 10억원 미만 95점을 통과점수로 인쇄합니다.
# 3번과 4번 평가기준표는 추정가격만으로 갈리지 않고(사업수행능력평가 대상 여부) 구간 상한이
# 같아 하나의 금액 축으로 함께 둘 수 없습니다. 대상 153건의 현행 차수는 모두 3번 산식을
# 인쇄했고(하한율 86.745), 4번 산식(87.745)은 2026-03-06 R26BK01369514 차수 000 뿐이며
# 같은 날 차수 001에서 86.745로 정정됐습니다. 그래서 4번은 금액 축으로 등록하지 않습니다.
# 제2987호(2024-12-03) 판 원문은 확보하지 못해 그 판의 산식 차이를 확인할 수 없으므로
# 직전판 규칙을 등록하지 않습니다. 이 규칙은 제3177호 시행일 이후 공고에만 적용됩니다.
# 근거: .orca/reports/institution_mnd_forest_rules_20261207.json 3절, 4절
MND_TECH_RULE_ID = "SERVC_INST_MND_20260622_TECH"
_MND_TECH_SOURCE = (
    "data/sources/qualification/files/mnd_tech/"
    "4646c4587376_「기술용역 적격심사기준에 관한 훈령」 전문.pdf "
    "(국방부훈령 제3177호, 2026-06-22 시행): "
    "별표 1 평가기준표 1(p.12) 30-(88/100-입찰가격/예정가격)*100·배점한도 30·최저 2점; "
    "평가기준표 2(p.17) 배점한도 50·평점계수 2·기준비율 88·90.5% 이상 45점; "
    "평가기준표 3(p.18) 배점한도 70·평점계수 4·기준비율 88·89.25% 이상 65점; "
    "제9조(p.6) 추정가격 10억원 이상 90점·10억원 미만 95점"
)
# 153건 대상 공고의 수요기관 코드입니다. 2026-12-07 읽기 전용 DB 조회로 확인한 명시
# 코드만 담고, 코드 대역이나 이름 접두로 다른 부대까지 넓히지 않습니다.
_MND_UNIT_CODES: frozenset[str] = frozenset(
    {
        "1290333",
        "1290453",
        "1290461",
        "7002962",
        "Z017064",
        "ZD00001",
        "ZD00009",
        "ZD00055",
        "ZD00069",
        "ZD00098",
        "ZD00101",
        "ZD00151",
        "ZD00155",
        "ZD00157",
        "ZD00161",
        "ZD00174",
        "ZD00185",
        "ZD00188",
        "ZD00189",
        "ZD00193",
        "ZD00194",
        "ZD00275",
        "ZD00279",
        "ZD00303",
        "ZD00394",
        "ZD00407",
        "ZD00522",
        "ZD00554",
        "ZD01066",
        "ZD01097",
        "ZZ00234",
    }
)

MND_TECH_QUALIFICATION_RULE = _institution_rule(
    MND_TECH_RULE_ID,
    institution_name="국방부",
    institution_code="1290000",
    service_type="TECH",
    table_name="국방부 기술용역 적격심사기준에 관한 훈령 (기술용역)",
    description="국방부훈령 제3177호 별표 1 기술용역 금액 3구간",
    effective_date="2026-06-22",
    source=_MND_TECH_SOURCE,
    patterns=("기술용역", "설계용역", "감리용역", "건설엔지니어링", "설계요역"),
    bands=(
        _inst_band(
            "500000000",
            "70",
            "4",
            "88",
            "95",
            "86.745",
            "별표 1 평가기준표 3 · 고시금액 이상 5억원 미만 및 고시금액 미만 사업수행능력평가 대상",
            f"{_MND_TECH_SOURCE} 별표 1 평가기준표 3",
            "0.8925",
            "65",
        ),
        _inst_band(
            "1000000000",
            "50",
            "2",
            "88",
            "95",
            "85.495",
            "별표 1 평가기준표 2 · 추정가격 5억원 이상 10억원 미만",
            f"{_MND_TECH_SOURCE} 별표 1 평가기준표 2",
            "0.905",
            "45",
        ),
        _inst_band(
            None,
            "30",
            "1",
            "88",
            "90",
            "77.995",
            "별표 1 평가기준표 1 · 추정가격 10억원 이상",
            f"{_MND_TECH_SOURCE} 별표 1 평가기준표 1",
        ),
    ),
    quant_table=False,
)

# 산림청 산림사업 적격심사 세부기준(산림청예규 제728호, 2025-12-01 시행).
# 원문: data/sources/qualification/files/forest/
#       a3501201b0c2_산림청_산림사업_적격심사_세부기준_예규제728호_본문.html (제3조·제5조)
#       및 별표 1~5 평가기준 PDF.
# 제3조가 추정가격 구간별로 별표를 정하고, 제5조가 모든 구간의 통과점수를 95점으로
# 인쇄합니다. 기준비율은 모든 별표가 88 이고 배점한도·평점계수·평탄 구간만 다릅니다.
#   별표 1(50억원 이상): 배점한도 50, 평점계수 2, 90.5% 이상 45점 (p.2)
#   별표 2(50억원 미만 10억원 이상): 배점한도 70, 평점계수 4, 89.25% 이상 65점 (p.2)
#   별표 3(10억원 미만 3억원 이상): 배점한도 80, 평점계수 20, 88.25% 이상 75점 (p.2)
#   별표 4(3억원 미만 1억원 이상): 배점한도 90, 평점계수 20, 88.25% 이상 85점 (p.2)
#   별표 5(1억원 미만): 배점한도 90, 평점계수 20, 88.25% 이상 85점 (p.2)
# 별표는 낙찰하한율을 인쇄하지 않아 기준비율과 통과점수, 평점계수로 계산한 값
# (별표 5·4·3 87.745, 별표 2 86.745, 별표 1 85.495)을 구간 하한율로 둡니다.
# 대상 132건의 공고 인쇄 하한율 87.745 와 대조했습니다.
# 수요기관은 본청과 지방산림청·국유림관리소이며 이름이 모두 "산림청 "으로 시작합니다.
# 근거: .orca/reports/institution_mnd_forest_rules_20261207.json 3절, 5절
FOREST_RULE_ID = "SERVC_INST_KFS_20251201_FOREST"


def is_recreation_forest_cleaning(
    rule_id: str, institution_name: str | None, bid_name: str | None
) -> bool:
    """산림사업 규칙이 잡힌 국립자연휴양림 청소용역인지 봅니다.

    산림청예규 제728호는 산림사업 전용 기준이므로, 소속 기관의 청소용역이 다른 기준을
    지목하면 판정 기록을 따릅니다. 산림사업 공고는 대상이 아닙니다.
    """
    return (
        rule_id == FOREST_RULE_ID
        and "국립자연휴양림" in (institution_name or "")
        and "청소" in (bid_name or "")
    )


_FOREST_SOURCE = (
    "data/sources/qualification/files/forest/"
    "a3501201b0c2_산림청_산림사업_적격심사_세부기준_예규제728호_본문.html "
    "(산림청예규 제728호, 2025-12-01 시행) 제3조·제5조; 별표 1~5 평가기준 PDF"
)

FOREST_QUALIFICATION_RULE = _institution_rule(
    FOREST_RULE_ID,
    institution_name="산림청",
    institution_aliases=("산림청 국립산림품종관리센터",),
    subunit_name_prefixes=("산림청 ",),
    service_type="GENERAL",
    table_name="산림청 산림사업 적격심사 세부기준",
    description="산림청예규 제728호 별표 1~5 산림사업 금액 5구간",
    effective_date="2025-12-01",
    source=_FOREST_SOURCE,
    patterns=("산림사업", "산림", "용역"),
    bands=(
        _inst_band(
            "100000000",
            "90",
            "20",
            "88",
            "95",
            "87.745",
            "별표 5 · 추정가격 1억원 미만",
            f"{_FOREST_SOURCE} 별표 5 p.2",
            "0.8825",
            "85",
        ),
        _inst_band(
            "300000000",
            "90",
            "20",
            "88",
            "95",
            "87.745",
            "별표 4 · 추정가격 3억원 미만 1억원 이상",
            f"{_FOREST_SOURCE} 별표 4 p.2",
            "0.8825",
            "85",
        ),
        _inst_band(
            "1000000000",
            "80",
            "20",
            "88",
            "95",
            "87.745",
            "별표 3 · 추정가격 10억원 미만 3억원 이상",
            f"{_FOREST_SOURCE} 별표 3 p.2",
            "0.8825",
            "75",
        ),
        _inst_band(
            "5000000000",
            "70",
            "4",
            "88",
            "95",
            "86.745",
            "별표 2 · 추정가격 50억원 미만 10억원 이상",
            f"{_FOREST_SOURCE} 별표 2 p.2",
            "0.8925",
            "65",
        ),
        _inst_band(
            None,
            "50",
            "2",
            "88",
            "95",
            "85.495",
            "별표 1 · 추정가격 50억원 이상",
            f"{_FOREST_SOURCE} 별표 1 p.2",
            "0.905",
            "45",
        ),
    ),
    quant_table=False,
)

# =============================================================================
# 4개 업종(파견·경비·위생관리·유료직업소개) 공고가 인용하는 자체 기준 가운데 원문으로
# 행이 확정된 2종
# =============================================================================
# 표준 기관 규칙 벌(INSTITUTION_RULES)에는 규칙별 정량 배점표 목록을 고정하는 시험이 있어
# (tests/test_evaluation_quant_institution.py 가 배점표 없는 규칙 ID 집합을 명시), 이번 쓰기
# 범위에서 그 시험을 고칠 수 없어 배점표를 싣지 않은 규칙을 별도 벌로 둡니다. 판정 경로의
# 기관 키 매칭(match_institution_registry_rule_key)과 기관 규칙 선택
# (_select_institution_rule)이 이 벌을 함께 봅니다.
# 같은 설계안의 서울특별시 폐기물처리용역 적격심사 세부기준은 별표1 이 업무명(폐기물처리
# 용역·생활폐기물 수집운반용역)으로 산식이 갈려 기준 수준 키로는 행을 확정할 수 없어
# 등록하지 않았습니다(docs/analysis/core4_instreg_20261213.md 3절).
# 등록 근거: .orca/evidence/core4_rowsel_20261213.md 3절 G7,
#            docs/analysis/core4_instreg_20261213.md
#
# 서울주택도시개발공사 사옥 보안용역 적격심사 세부기준(표지 '2026. 2.'). 제1조가 적용
# 대상을 "서울주택도시개발공사 사옥 보안용역" 하나로 한정하고, 제5조 <별표 1> 은
# "1. 추정가격 10억원미만 5억 원 이상인 용역" 한 구간만 인쇄합니다. 입찰가격 배점한도
# 50, 기준비율 88 이고 가격 평점산식은 두 가지입니다(마.).
#   단순노무 외: 50 - 2x|(88/100-입찰가격/예정가격)x100|, 90.5% 이상 45점
#   단순노무   : 50 - 20x|(88/100-입찰가격/예정가격)x100|, 88.25% 이상 45점
# 공고 R26BK01345978 공고문은 같은 별표 1 을 지목하면서 낙찰하한율 87.745%, 통과점수
# 95점을 인쇄합니다. 다른 심사분야 배점한도 합(100-50)을 빼면 필요한 가격평점이 45점이고,
# 단순노무 산식만 87.745%(=88-0.25/20x100)를 주며 일반 산식은 85.495%가 됩니다. 그래서
# 단순노무 산식으로 등록합니다. 표지에 일자 시행일이 없어 첨부 원문이 확인된 공고일
# (2026-02-20)을 그 판본의 효력 시작으로 두고 종료는 열어 둡니다.
SH_SECURITY_RULE_ID = "SERVC_INST_SH_20260220_SECURITY"
_SRC_INST_SH_SECURITY = (
    "나라장터 공고 R26BK01345978 첨부 '기타서류(SH전자공고 제2026-031호).Zip' 내 "
    "'서울주택도시개발공사 사옥 보안용역 적격심사 세부기준.hwp'(표지 2026. 2.) "
    "제5조 <별표 1> 1.(입찰가격 배점한도 50), 제7조 ①(종합평점 95점 이상), "
    "마.(단순노무 산식 50-20x|(88/100-입찰가격/예정가격)x100|, 88.25% 이상 45점); "
    "공고문 '〈별표1〉 1. 추정가격 10억 원 미만 5억 원 이상인 용역에 의해 심사하고 … "
    "낙찰하한율(87.745%) 이상 최저가격 입찰자부터 … 종합평점이 95점 이상'"
)

SH_SECURITY_RULE = _institution_rule(
    SH_SECURITY_RULE_ID,
    institution_name="서울주택도시개발공사",
    service_type="SECURITY",
    table_name="서울주택도시개발공사 사옥 보안용역 적격심사 세부기준",
    description="서울주택도시개발공사 사옥 보안용역 별표 1 1. 단순노무 행 1구간",
    effective_date="2026-02-20",
    source=_SRC_INST_SH_SECURITY,
    patterns=("사옥보안용역", "사옥 보안", "사옥보안"),
    bands=(
        _inst_band(
            "1000000000",
            "50",
            "20",
            "88",
            "95",
            "87.745",
            "별표 1 · 추정가격 10억원 미만 5억원 이상인 용역",
            f"{_SRC_INST_SH_SECURITY} 별표 1 1., 마.",
            "0.8825",
            "45",
        ),
    ),
    quant_table=False,
)

# 한국농어촌공사 일반용역 적격심사 세부기준(20251001판) 별표 2 시설분야용역. 부칙이
# "이 세부기준 개정부분은 2025년 10월 1일 이후에 입찰공고하는 적격심사 대상용역부터
# 적용한다"고 인쇄해 시행 구간이 2025-10-01 ~ 2026-06-23 입니다. 별표 2 는 배점한도를
# 추정가격 5억원 이상/미만 두 열로 인쇄하고(이행실적 20/10, 경영상태 10/20, 근로조건
# 이행계획 10/10, 입찰가격 60/70), 가격 계산식을
# "평점(점) = 배점한도-5x(91/100-입찰가격/예정가격)x100", 예외사항을 "입찰가격이
# 예정가격 이하로서 예정가격의 94%이상인 경우에는 입찰가격이 예정가격의 94%인 경우의
# 점수로 평가"로 인쇄합니다. 통과점수는 제10조 제1항의 85점입니다. 낙찰하한율은 원문에
# 인쇄되지 않아 비우고, 공고 R26BK01585377 인쇄값 87.995%는 공고문 값으로 둡니다.
# 현행판(2026-06-24 시행, SERVC_INST_KRC_20260624_FACILITY)은 기준비율 93으로 값이 달라
# 이 판본을 대신하지 못합니다.
KRC_20251001_FACILITY_RULE_ID = "SERVC_INST_KRC_20251001_FACILITY"
_SRC_INST_KRC_20251001_FACILITY = (
    ".cache/inst_regime_20261020/krc/KRC_일반용역_적격심사세부기준_20251001.hwp "
    "(sha256 2da8cfdcc90e39859349c8f6e577d202027364b36fb412dbcf716d18ddbea4b1, 244224 bytes); "
    "부칙 1. '이 세부기준 개정부분은 2025년 10월 1일 이후에 입찰공고하는 적격심사 대상용역부터 "
    "적용한다'; [별표 2] (제4조제1항제2호 관련) 시설분야용역 적격심사 항목 및 배점한도: "
    "입찰가격 배점한도 추정가격 5억원 이상 60/5억원 미만 70, "
    "'평점(점) = 배점한도-5x(91/100-입찰가격/예정가격)x100', "
    "'입찰가격이 예정가격 이하로서 예정가격의 94%이상인 경우에는 입찰가격이 예정가격의 "
    "94%인 경우의 점수로 평가'; 제10조 제1항 '종합평점이 85점 … 이상이면 낙찰자로 결정한다'; "
    "낙찰하한율 원문 미인쇄"
)

KRC_20251001_FACILITY_RULE = _institution_rule(
    KRC_20251001_FACILITY_RULE_ID,
    institution_name="한국농어촌공사",
    institution_code="B552149",
    institution_aliases=("KRC",),
    service_type="FACILITY",
    table_name="한국농어촌공사 일반용역 적격심사 (시설분야용역, 20251001판)",
    description="한국농어촌공사 별표 2 시설분야용역 2구간 (20251001판)",
    effective_date="2025-10-01",
    superseded_date="2026-06-24",
    source=_SRC_INST_KRC_20251001_FACILITY,
    # 인용 문단이 세부유형 이름 없이 "[별표 2]"와 조문(제4조제1항제2호)만 적는 경우가
    # 있어, 원문 별표 제목이 밝힌 조문 지목을 표기로 함께 둡니다.
    patterns=("시설분야용역", "시설분야", "제4조제1항제2호"),
    bands=(
        _inst_band(
            "500000000",
            "70",
            "5",
            "91",
            "85",
            None,
            "별표 2 시설분야용역 · 5억원 미만 (20251001판)",
            _SRC_INST_KRC_20251001_FACILITY,
            "0.94",
            "55",
        ),
        _inst_band(
            None,
            "60",
            "5",
            "91",
            "85",
            None,
            "별표 2 시설분야용역 · 5억원 이상 (20251001판)",
            _SRC_INST_KRC_20251001_FACILITY,
            "0.94",
            "45",
        ),
    ),
    quant_table=False,
)

# 계명대학교 일반용역 적격심사기준(시설분야, 추정가격 5억원 미만). 나라장터 공고
# R26BK01266300 첨부 HWP 원문이 제1조에서 적용 대상을 "계명대학교에서 집행하는 일반용역
# (시설분야용역, 추정가격 5억원 미만) 입찰"로 한정하고, 제2조 ①이 "심사기준은 별표 1과
# 같다"고 지목합니다. 별표 1 은 경영상태 20 + 근로조건 이행계획 10 + 입찰가격 70 = 100,
# 결격 △20 이고, "3. 입찰가격 평가(70점)"의 계산식이
#   평점(점) = 배점한도 - 5 x (91/100 - 입찰가격/예정가격) x 100
# 이며 "입찰가격이 예정가격이하로서 예정가격의 94%이상인 경우에는 입찰가격이 예정가격의
# 94%인 경우의 점수로 평가"(70-5x3=55점)입니다. 통과점수는 제3조 ①·제7조 ①과 공고문
# 6항이 85점으로 인쇄합니다. 낙찰하한율은 기준 원문에 없어 구간값을 비우고, 공고문 6항에
# 인쇄된 87.995%는 공고문 값으로 둡니다(농어촌공사 20251001판과 같은 처리). 기준 문서에
# 시행일 표기가 없어 첨부 원문이 확인된 공고일(2026-01-09)을 그 판본의 효력 시작으로 두고
# 종료는 열어 둡니다.
KEIMYUNG_FACILITY_RULE_ID = "SERVC_INST_KEIMYUNG_20260109_FACILITY"
_SRC_INST_KEIMYUNG_FACILITY = (
    "나라장터 공고 R26BK01266300 첨부 '2. 계명대학교 일반용역 적격심사기준(시설분야, "
    "추정가격 5억원 미만).hwp' 제1조(적용 대상: 일반용역(시설분야용역, 추정가격 5억원 미만)), "
    "제2조 ① '심사기준은 \"별표 1\"과 같다', 별표 1 심사기준(경영상태 20, 입찰가격 70, "
    "근로조건 이행계획의 적정성 10, 합계 100, 결격 △20), "
    "'3. 입찰가격 평가(70점)' '평점(점) = 배점한도 - 5 x (91/100 - 입찰가격/예정가격) x 100', "
    "'입찰가격이 예정가격이하로서 예정가격의 94%이상인 경우에는 입찰가격이 예정가격의 94%인 "
    "경우의 점수로 평가', 제3조 ①·제7조 ① '종합평점이 85점 이상인 자를 낙찰자로 결정한다'; "
    "공고문 '0. 입찰공고문.pdf#쪽 3' '6. 낙찰자 결정: … 종합평점이 85점 이상인 최저가 "
    "입찰자를 낙찰자로 결정 ※ 단, 낙찰하한율은 예정가격의 87.995%임'"
)

KEIMYUNG_FACILITY_RULE = _institution_rule(
    KEIMYUNG_FACILITY_RULE_ID,
    institution_name="계명대학교",
    institution_aliases=("계명대학교 산학협력단",),
    service_type="FACILITY",
    table_name="계명대학교 일반용역 적격심사기준 (시설분야, 추정가격 5억원 미만)",
    description="계명대학교 별표 1 시설분야 5억원 미만 1구간",
    effective_date="2026-01-09",
    source=_SRC_INST_KEIMYUNG_FACILITY,
    patterns=("시설분야", "5억원미만"),
    bands=(
        _inst_band(
            "500000000",
            "70",
            "5",
            "91",
            "85",
            None,
            "별표 1 시설분야용역 · 추정가격 5억원 미만",
            _SRC_INST_KEIMYUNG_FACILITY,
            "0.94",
            "55",
        ),
    ),
    quant_table=False,
)

# 주택관리공단(주) 적격심사 세부기준(용역·물품·잡수입) 2024.4. 공고 첨부 5건이 같은 문서를
# 실어 보냅니다. 제1조는 「주택관리업자 및 사업자 선정지침」(국토교통부고시 제2024-196호)
# [별표 6]에 따라 낙찰자를 정한다고 적고, 부칙은 "2024년 4월 11일 이후 입찰공고 하는 적격심사
# 대상 용역 등부터 적용한다"고 인쇄합니다. 【별표】 입찰가격(배점한도 30점)은 산식이 아니라
# 순위별 평점표로 "유효한 입찰자 중 1순위 입찰자 30.0, 2순위 27.0, 3순위 24.0, 4순위 21.0,
# 5순위 18.0, 6순위 15.0"을 적고, "최저(고)가격 입찰자가 1순위이며 차 순위부터는 투찰금액이
# 낮은(높은) 순서대로 순위를 매겨 6순위까지 점수를 부여한다"고 합니다. 문서 전체에
# 통과점수·낙찰하한율 문자열이 0건이라 값을 만들지 않고, 가격 배점한도·평점계수·기준비율·
# 가격 구간·통과점수·낙찰하한율을 비운 채 순위별 고정점수만 선언합니다.
# 근거: docs/analysis/core4_housing_rank_rule_20261214.md 3절,
#       docs/analysis/core4_inst_source_20261214.md 3.1·3.2절
KOHOM_RANK_RULE_ID = "SERVC_INST_KOHOM_20240411_RANK"
_SRC_INST_KOHOM_RANK = (
    "나라장터 공고 R26BK01294956·R26BK01295535·R26BK01812667·R26BK01812865·R26BK01888539 "
    "첨부 '적격심사 세부기준(용역ㆍ물품ㆍ잡수입) 2024. 4.' "
    "(표지 '적격심사 세부기준 (용역ㆍ물품ㆍ잡수입) 2024. 4.', 제1조 목적 [para 174], "
    "제2조 심사대상 [para 176], 부칙 [para 198] '이 세부기준은 2024년 4월 11일 이후 "
    "입찰공고 하는 적격심사 대상 용역 등부터 적용한다', 【별표】 4. 입찰가격(30점) "
    "[para 254~255] '1순위 입찰자 30.0 / 2순위 27.0 / 3순위 24.0 / 4순위 21.0 / "
    "5순위 18.0 / 6순위 15.0', 순위 규칙 [para 257] '최저(고)가격 입찰자가 1순위이며 "
    "차 순위부터는 투찰금액이 낮은(높은) 순서대로 순위를 매겨 6순위까지 점수를 부여 한다'; "
    "통과점수·낙찰하한율 문자열 0건; "
    "docs/analysis/core4_inst_source_20261214.md 3.1·3.2절"
)
KOHOM_RANK_RULE = EvaluationRule(
    rule_id=KOHOM_RANK_RULE_ID,
    service_type="GENERAL",
    table_name="주택관리공단 적격심사 세부기준(용역·물품·잡수입)",
    description="주택관리공단 별표 입찰가격 순위별 고정점수 · 최고점자 선정 · 통과점수 없음",
    effective_date="2024-04-11",
    source=_SRC_INST_KOHOM_RANK,
    patterns=("적격심사", "용역"),
    lwlt_rate=None,
    price_rank_scores=(
        PriceRankScore(rank=1, score=Decimal("30.0")),
        PriceRankScore(rank=2, score=Decimal("27.0")),
        PriceRankScore(rank=3, score=Decimal("24.0")),
        PriceRankScore(rank=4, score=Decimal("21.0")),
        PriceRankScore(rank=5, score=Decimal("18.0")),
        PriceRankScore(rank=6, score=Decimal("15.0")),
    ),
    quant_basis=QUANT_BASIS_AGENCY_DOCUMENT_NOT_LOADED,
    score_table_source=_SRC_INST_KOHOM_RANK,
    institution_scope=RULE_SCOPE_INSTITUTION,
    institution_code="Z001428",
    institution_name="주택관리공단",
    institution_aliases=("주택관리공단(주)",),
    # 부산울산지사 공고는 수요기관 코드가 본청(Z001428)과 다릅니다. 원문 적용 범위 조항이
    # 조직을 한정하지 않으므로 본청 코드와 확인된 지사 코드만 정확 목록으로 붙입니다.
    subunit_name_prefixes=("주택관리공단(주)",),
)


# 한국공항공사 일반용역 적격심사세부기준 구판(지침 제777호, 2026-02-27 개정, 부칙
# <26.2.27> "2026년 3월 2일 이후 입찰공고하는 적격심사 대상 용역부터 적용") 제5조 제1항
# 제2호 [별표 2] 시설분야용역 · 추정가격 5억원 미만 열입니다. 위 20260302 판 학술연구·
# 보험·소프트웨어 규칙과 같은 판본이지만, 시설분야는 2026-12-14 까지 레지스트리에 없어
# 이번에 등록합니다(키 자리는 docs/analysis/core4_last22_20261214.md 5.4절이 지목).
#
# 원문 값(docs/analysis/core4_inst_source_20261214.md 5.2·5.3절):
# - [별표 2] 5억원 미만 열: 경영상태 20, 신인도 +4.25~-5.0, 근로조건 이행계획 10,
#   입찰가격 70, 합계 100. 이행실적은 5억원 미만 열에 인쇄되어 있지 않습니다.
# - 가격 산식: 평점(점) = 배점한도 - 5 x (91/100 - 입찰가격/예정가격) x 100.
#   "입찰가격이 예정가격 이하로서 예정가격의 94% 이상인 경우에는 입찰가격이 예정가격의
#   94%인 경우의 점수로 평가"(70-5x3=55점), 최저평점 2점.
# - 제10조 ① 통과점수 85점(소프트웨어 중소기업자간 경쟁제품·여객 육상운송은 88점).
# - 낙찰하한율은 기준 원문에 인쇄되지 않습니다. 85점에 필요한 가격점수 55점이
#   91-(100-85)/5=88 에서 나와 87.995 이고, 공고문 인쇄값도 87.995% 입니다(계산 근거는
#   같은 문서 5.3절과 20260814 판 규칙 주석의 산식과 같습니다).
# - 5억원 이상 열은 이번 등록 범위가 아니라 구간을 만들지 않았고, 추정가격 5억원 이상
#   공고는 이 규칙에서 구간을 고르지 못해 계산이 차단됩니다(bounded_price_top).
#
# 대상 공고 R26BK01392260_000(한국공항공사 김해공항, 공고일 2026-03-13)의 첨부는 기관명·
# 판본·별표 번호를 인쇄하지 않은 발췌본이라 기준명 인용만으로 기관을 가릴 수 없습니다.
# 그래서 이 규칙은 bare_citation=True 로 두어, 발췌본이 인쇄한 배점한도·기준비율·평점계수·
# 평탄 구간·통과점수·낙찰하한율이 이 구간 값과 모두 같고 후보가 하나로 남을 때만
# method_reclass_rules 의 발췌본 인용 경로가 키를 내게 합니다.
# 정량평가 배점표(별표 10 경영상태·별표 11 신인도·별표 2-2 근로조건) 명세가 없어
# quant_table=False 로 두어 종전처럼 정량점수 직접 입력을 유지합니다.
KAC_777_FACILITY_RULE_ID = "SERVC_INST_KAC_20260302_FACILITY"
_SRC_INST_KAC_777_FACILITY = (
    "한국공항공사 일반용역 적격심사세부기준 지침 제777호(2026. 2. 27 개정) 제5조 제1항 "
    "제2호 [별표 2] 시설분야용역 추정가격 5억원 미만(경영상태 20, 신인도 +4.25~-5.0, "
    "근로조건 이행계획 10, 입찰가격 70, 합계 100), "
    "'평점(점) = 배점한도 - 5 x (91/100 - 입찰가격/예정가격) x 100', "
    "'입찰가격이 예정가격 이하로서 예정가격의 94% 이상인 경우에는 입찰가격이 예정가격의 "
    "94%인 경우의 점수로 평가', '최저평점은 2점', 제10조 ① '종합평점이 85점 이상이면 "
    "낙찰자로 결정한다', 부칙<26.2.27> '2026년 3월 2일 이후 입찰공고하는 적격심사 대상 "
    "용역부터 적용한다'; 원문 사본 manifest 등록분 "
    "data/sources/qualification/files/kac/763cf4912b0e_한국공항공사_일반용역적격심사세부기준_"
    "지침제777호_20260227.hwp; 신구대비표_260227.hwpx sha256 "
    "a50fb34744d9d51e2281bd15e652202398ff832bfb1b5465ecd586d7e0f50736; "
    "docs/analysis/core4_inst_source_20261214.md:5.2,5.3, "
    "docs/analysis/core4_last22_20261214.md:5.4; 낙찰하한율은 기준 원문 미인쇄, "
    "계산값 91-(100-85)/5=88 -> 87.995 이고 공고 R26BK01392260_000 인쇄값 87.995 와 같음"
)

KAC_777_FACILITY_RULE = _institution_rule(
    KAC_777_FACILITY_RULE_ID,
    institution_name="한국공항공사",
    institution_code="B551178",
    institution_aliases=_KAC_INSTITUTION_ALIASES,
    service_type="FACILITY",
    table_name="한국공항공사 적격심사 세부기준 (시설분야용역, 제777호)",
    description="한국공항공사 별표 2 시설분야용역 5억원 미만 1구간 (제777호)",
    effective_date="2026-03-02",
    superseded_date="2026-08-14",
    source=_SRC_INST_KAC_777_FACILITY,
    patterns=("시설분야용역",),
    bands=(
        _inst_band(
            "500000000",
            "70",
            "5",
            "91",
            "85",
            "87.995",
            "별표 2 시설분야용역 · 5억원 미만 (제777호)",
            _SRC_INST_KAC_777_FACILITY,
            "0.94",
            "55",
        ),
    ),
    quant_table=False,
    bare_citation=True,
)
# 2026-12-16 12-15 키 없음 24건을 원문으로 분류한 결과 신규 기관 규칙은 추가하지 않았습니다
# (docs/analysis/core4_remain22_20261216.md 4절). 인천관광공사 2건(R26BK01270852·
# R26BK01897546)은 인천광역시 일반용역 적격심사 세부기준(예규 제488호) 전문이 첨부되어
# 지역 규칙(SERVC_LOCAL_INCHEON_*) 대상이고, 판정이 "「지방자치단체 입찰시 낙찰자
# 결정기준」(행정안전부 예규) ... 준용한다" 문장 쪽으로 기준을 귀속시켜 행을 고르지 못한
# 경우입니다. 안경테표면처리센터(R26BK01811857)는 공고문이 "제한경쟁입찰(협상에 의한 계약),
# 적격심사낙찰제"를 함께 적어 원문 자체가 상충하고 대구광역시 예규 제223호는 지역 규칙
# 몫입니다. 금융보안원(R26BK01859078)은 협상에 의한 계약이라 적격심사 대상이 아닙니다.
# 한국해운조합 사옥 청소·경비 용역 적격심사 기준표(안). 기준표는 공고문 붙임 6 으로만
# 배포되고 조합 자체 규정 원문(data/sources)은 없습니다. 기준표는 심사항목을 이행실적 50,
# 경영상태 50, 신인도 적/부로 인쇄하고 합계 100, "부적격 사항 없이 종합평점 85점 이상인 자를
# 낙찰자로 결정"한다고 적습니다. 입찰가격 평점·산식·낙찰하한율·금액 구간은 기준표에 없고,
# 공고문 11. 낙찰자 결정 가.항이 "본 입찰은 총액입찰로서 예정가격 이하 최저가격 입찰자 순으로
# 적격심사를 실시하여, 신인도 부적격 사유가 없고 종합평점 85점 이상인 자를 낙찰자로
# 결정한다"고 인쇄합니다. 그래서 이 규칙은 가격 평점이 없는 최저가 적격형
# (price_score_absent=True)으로 선언하고, 가격 배점한도·평점계수·기준비율·금액 구간을
# 비워 둡니다(원문에 없는 값을 만들지 않음). 낙찰하한율은 기준표에 인쇄되지 않아 규칙
# 대표값을 비우고, 나라장터 공고 API 의 sucsfbidLwltRate 값만 근거로 씁니다(R26BK01890920
# 89.6, R26BK01891364 93). 제목이 "(안)"이고 시행일 표기가 없어 첨부 원문이 확인된 공고일
# (2026-12-09)을 그 판본의 효력 시작으로 두고 종료는 열어 둡니다.
KSS_MIN_PRICE_RULE_ID = "SERVC_INST_KSS_20261209_CLEANING_SECURITY"
_SRC_INST_KSS_MIN_PRICE = (
    "나라장터 공고 R26BK01890920_000(2027년도 등촌동 사옥 청소 용역) 첨부 "
    "'1. 입찰공고문_2027년도 등촌동 사옥 청소 용역.pdf#쪽 13' "
    "'2027년도 등촌동 사옥 청소 용역 적격심사 기준표(안)' "
    "(① 이행실적 50 '200% 이상 50 / 150% 이상 200%미만 45 / 100% 이상 150%미만 40 / "
    "100% 미만 35', ② 경영상태 50 'A- 이상 50 / BBB+ ~ BBB- 45 / BB+ ~ BB- 40 / "
    "B+ ~ B- 35 / CCC+ 이하 30', ③ 신인도 적/부 5항목, '합 계 100 부적격 사항 없이 "
    "종합평점 85점 이상인 자를 낙찰자로 결정'), 공고문 '11. 낙찰자 결정' 가.(문단 44) "
    "'본 입찰은 총액입찰로서 예정가격 이하 최저가격 입찰자 순으로 적격심사를 실시하여, "
    "신인도 부적격 사유가 없고 종합평점 85점 이상인 자를 낙찰자로 결정한다', "
    "붙임 목록 문단 74 '적격심사 기준표 1부'; "
    "나라장터 공고 R26BK01891364_000(2027년도 등촌동 사옥 경비 용역) 첨부 "
    "'1. 입찰공고문_2027년도 등촌동 사옥 경비 용역.pdf#쪽 13' 같은 기준표(안)과 "
    "쪽 4 낙찰자 결정(문단 48); 직접노무비·법정 보험료 감액 금지 문구는 공고문 쪽 2"
)
KSS_MIN_PRICE_RULE = EvaluationRule(
    rule_id=KSS_MIN_PRICE_RULE_ID,
    service_type="CLEANING_SECURITY",
    table_name="한국해운조합 적격심사 기준표",
    description="한국해운조합 적격심사 기준표(안) · 가격 평점 없음 · 비가격 100점 · 85점 통과",
    effective_date="2026-12-09",
    source=_SRC_INST_KSS_MIN_PRICE,
    patterns=("청소용역", "경비용역"),
    # 기준표에 입찰가격 항목이 없어 하한율도 인쇄되지 않았습니다. 공고 API 값이 있으면
    # 그 값이 우선하며(rate_source=ANNOUNCEMENT), 규칙은 대표값을 만들지 않습니다.
    lwlt_rate=None,
    pass_threshold=Decimal("85"),
    price_score_absent=True,
    non_price_items=(
        NonPriceItem(
            item="이행실적",
            max_score=Decimal("50"),
            basis="최근 3년간 동종 용역 수행 실적 합계액 ÷ 이번 입찰 용역의 예정가격",
            tiers=(
                NonPriceTier(label="200% 이상", score=Decimal("50"), lower_ratio=Decimal("2")),
                NonPriceTier(
                    label="150% 이상 200%미만",
                    score=Decimal("45"),
                    lower_ratio=Decimal("1.5"),
                    upper_ratio=Decimal("2"),
                ),
                NonPriceTier(
                    label="100% 이상 150%미만",
                    score=Decimal("40"),
                    lower_ratio=Decimal("1"),
                    upper_ratio=Decimal("1.5"),
                ),
                NonPriceTier(label="100% 미만", score=Decimal("35"), upper_ratio=Decimal("1")),
            ),
            source=f"{_SRC_INST_KSS_MIN_PRICE} ① 이행실적",
        ),
        NonPriceItem(
            item="경영상태",
            max_score=Decimal("50"),
            basis="신용평가등급(공고일 기준 유효한 기업신용평가등급)",
            tiers=(
                NonPriceTier(label="A- 이상", score=Decimal("50"), grade_floor="A-"),
                NonPriceTier(label="BBB+ ~ BBB-", score=Decimal("45"), grade_floor="BBB-"),
                NonPriceTier(label="BB+ ~ BB-", score=Decimal("40"), grade_floor="BB-"),
                NonPriceTier(label="B+ ~ B-", score=Decimal("35"), grade_floor="B-"),
                NonPriceTier(label="CCC+ 이하", score=Decimal("30"), grade_ceiling="CCC+"),
            ),
            source=f"{_SRC_INST_KSS_MIN_PRICE} ② 경영상태",
        ),
    ),
    disqualification_items=(
        "4대 사회보험료 완납",
        "국세·지방세 완납",
        "최근 3년간 부정당업자 제재·관련법 행정처분 없음",
        "최근 3년간 중대산업재해 발생 없음",
        "최근 3년간 동종 용역 계약 중도해지 없음",
    ),
    award_basis="예정가격 이하 최저가격 입찰자 순 적격심사",
    quant_basis=QUANT_BASIS_AGENCY_DOCUMENT_NOT_LOADED,
    score_table_source=_SRC_INST_KSS_MIN_PRICE,
    institution_scope=RULE_SCOPE_INSTITUTION,
    institution_name="한국해운조합",
    institution_aliases=("KSA·한국해운조합",),
)
# 재단법인 한국안광학산업진흥원(대구광역시 출연기관) 공고 R26BK01811857_000 은 지방계약법
# 적용 공고로서 공고문이 대구광역시 기준을 지목하고 별표·금액 구간·낙찰하한율을 인쇄합니다.
# 붙임 3 으로 예규 제223호 전문을 첨부하며, 첨부 별표 1(단순노무 일반용역)의 배점한도는
# 추정가격 2억원 미만 입찰가격 70 · 2억원 이상 60, 평점계수 60 · 기준비율 88,
# 적격통과점수 85, 최저 낙찰하한율 87.745 입니다. 재단은 기관명이 대구광역시가 아니므로
# 지방자치단체 규칙(evaluation_rules_local) 선택 대상이 아니고, 공고문에 인쇄된 기준명
# "대구광역시 일반용역 적격심사 세부기준"과 기관명·별표 1 로만 이 규칙을 고릅니다.
_SRC_INST_KAOIF_DAEGU223_SIMPLE_LABOR = (
    "나라장터 공고 R26BK01811857_000(2026-11-11, 재단법인 한국안광학산업진흥원 "
    "안경테표면처리센터 시설관리용역) 붙임 1 입찰공고문 쪽 3 '4. 낙찰자 결정방법과 "
    "적격심사기준' 나. '낙찰자 결정은 입찰자중 예정가격이하로서 낙찰하한율(87.745%)"
    "이상 최저가격으로 입찰한자 순으로 대구광역시 일반용역 적격심사 세부기준(예규 "
    "제223호) 별표1의 추정가격 2억원 미만에 따라 심사하여 낙찰자를 결정합니다', "
    "같은 쪽 참고 '자치법규정보시스템 -> 자치법규검색 -> 대구광역시 일반용역 적격심사 "
    "세부기준(2022. 09. 30.)'; 붙임 3 '대구광역시 일반용역 적격심사 세부기준(예규 "
    "제223호)' 쪽 3 제4조 ① 1. '단순노무 일반용역 적격심사 평가기준 : 별표 1', "
    "쪽 8 제8조 ① '종합평점이 85점(소프트웨어용역 및 육상운송용역의 중소기업자간 "
    "경쟁대상은 88점, 이하 적격통과점수라 한다) 이상인 자를 낙찰자로 결정한다'; "
    "별표 1 원문 사본 data/sources/qualification/files/daegu/a15ebda73ce5_byp1.txt:16 "
    "'최저 낙찰하한율은 87.745% 이상으로 적용', 같은 별표 표 "
    "data/sources/qualification/files/daegu/036ab03c59cf_tbl1_daegu.txt:50-58 "
    "'Ⅲ. 입찰가격 60 / 70', :70-87 '평점(점) = 배점한도 - 60 x (88 - 입찰가격/"
    "예정가격) x 100/100' 및 '입찰가격이 예정가격 이하로서 예정가격의 88.25% 이상인 "
    "경우에는 입찰가격이 예정가격의 88.25%인 경우의 점수로 평가'; 예규 제238호(시행 "
    "2026-05-11)가 제223호를 대체했지만 이 공고는 2026-11-11 공고에 제223호를 인쇄하고 "
    "붙임 3 으로 그 전문을 첨부합니다"
)
KAOIF_DAEGU223_RULE_ID = "SERVC_INST_KAOIF_20261111_DAEGU223_SIMPLE_LABOR"
KAOIF_DAEGU223_RULE = _institution_rule(
    KAOIF_DAEGU223_RULE_ID,
    institution_name="대구광역시",
    service_type="SIMPLE_LABOR",
    table_name="대구광역시 일반용역 적격심사 세부기준",
    description="대구광역시 예규 제223호 별표 1 단순노무 2구간",
    effective_date="2022-09-30",
    source=_SRC_INST_KAOIF_DAEGU223_SIMPLE_LABOR,
    patterns=("일반용역", "단순노무", "시설물관리용역", "청소용역", "경비용역"),
    bands=(
        _inst_band(
            "200000000",
            "70",
            "60",
            "88",
            "85",
            "87.745",
            "별표 1 단순노무 · 추정가격 2억원 미만",
            _SRC_INST_KAOIF_DAEGU223_SIMPLE_LABOR,
        ),
        _inst_band(
            None,
            "60",
            "60",
            "88",
            "85",
            "87.745",
            "별표 1 단순노무 · 추정가격 2억원 이상",
            _SRC_INST_KAOIF_DAEGU223_SIMPLE_LABOR,
        ),
    ),
    # 별표 1 이 참조하는 경영상태(별표 6)·신인도(별표 7) 표가 첨부에 실리지 않아 정량
    # 배점표를 선언하지 않습니다(원문에 없는 값을 만들지 않음).
    quant_table=False,
)
# 기준표 제목이 "적격심사 기준표(안)"라 별표 번호가 없습니다. 그래서 이 규칙의 인용 판정은
# 별표 번호 대신 "총액입찰 + 예정가격 이하 최저가격 + 종합평점 85점" 결정 문구와 발주기관
# 이름을 함께 봅니다(_ATTACHMENT_CITATION_RULE_IDS).
_ATTACHMENT_CITATION_RULE_IDS = frozenset({KSS_MIN_PRICE_RULE_ID})

CORE4_CITATION_INSTITUTION_RULES: tuple[EvaluationRule, ...] = (
    SH_SECURITY_RULE,
    KRC_20251001_FACILITY_RULE,
    KEIMYUNG_FACILITY_RULE,
    KOHOM_RANK_RULE,
    KAC_777_FACILITY_RULE,
    KSS_MIN_PRICE_RULE,
    KAOIF_DAEGU223_RULE,
)

QUALIFICATION_STANDARD_INSTITUTION_RULES: tuple[EvaluationRule, ...] = (
    MOLIT_CE_QUAL_RULE,
    MND_TECH_QUALIFICATION_RULE,
    FOREST_QUALIFICATION_RULE,
    *CORE4_CITATION_INSTITUTION_RULES,
)

# 한국환경공단 일반용역 적격심사 세부기준 [별표 2] 시설분야용역. 지침-406호(2023-05-01
# 시행)와 지침-554호(2026-01-01 시행)의 값이 같아 한 판으로 두며, 폐지지침 제596호에 따라
# 2027-01-01 이후 공고에는 적용하지 않습니다. 원문 대조는
# docs/analysis/keco_standard_20261226.md 에 있습니다.
KECO_FACILITY_RULE_ID = "SERVC_INST_KECO_20230501_ATTACH_02"
_SRC_INST_KECO_20230501 = (
    "한국환경공단 일반용역 적격심사 세부기준 지침-554호(2026-01-01 시행, 전문 게시물 98671) "
    "[별표 2] 시설분야용역, 지침-406호(2023-05-01 시행) 같은 별표; 입찰가격 배점한도 "
    "5억원 이상 60/5억원 미만 70, '평점 = 배점한도 - 5 x |(91/100 - 입찰가격/예정가격) x 100|', "
    "예정가격 94% 이상은 94% 점수, 통과점수 85점(제10조), 낙찰하한율 87.995%(공고문 인쇄값); "
    "폐지지침 제596호(2027-01-01)"
)

KECO_FACILITY_RULE = _institution_rule(
    KECO_FACILITY_RULE_ID,
    institution_name="한국환경공단",
    service_type="FACILITY",
    table_name="한국환경공단 일반용역 적격심사 (시설분야용역)",
    description="한국환경공단 별표 2 시설분야용역 2구간",
    effective_date="2023-05-01",
    superseded_date="2027-01-01",
    source=_SRC_INST_KECO_20230501,
    patterns=("시설분야용역", "시설분야"),
    bands=(
        _inst_band(
            "500000000",
            "70",
            "5",
            "91",
            "85",
            "87.995",
            "별표 2 시설분야용역 · 5억원 미만",
            _SRC_INST_KECO_20230501,
            "0.94",
            "55",
        ),
        _inst_band(
            None,
            "60",
            "5",
            "91",
            "85",
            "87.995",
            "별표 2 시설분야용역 · 5억원 이상",
            _SRC_INST_KECO_20230501,
            "0.94",
            "45",
        ),
    ),
)

# 같은 기관의 공고 대부분이 조달청 기준을 지목하므로, 이 벌은 공고문 지목 인용·지목 기준
# 계산·표시에만 씁니다. 수요기관 이름과 낙찰방법명만으로 고르는 벌(INSTITUTION_RULES,
# QUALIFICATION_STANDARD_INSTITUTION_RULES)에는 넣지 않습니다.
KECO_CITATION_INSTITUTION_RULES: tuple[EvaluationRule, ...] = (KECO_FACILITY_RULE,)


# 국토관리사무소 졸음쉼터 청소용역 적격심사 세부기준. 원문이 공고 첨부로 확인된 사무소와
# 연도만 둡니다. 두 세부기준 모두 낙찰하한율을 인쇄하지 않습니다. 순천은 대상 공고문 두 건이
# 87.995% 를 인쇄해 그 값을 두고, 전주는 공고문에도 없어 비우고 공고 등록값을 씁니다.
# 원문 대조는 docs/analysis/rest_area_standard_20261226.md 에 있습니다.
_SRC_INST_JEONJU_REST_AREA_2026 = (
    "전주국토관리사무소 '2026년 졸음쉼터 청소용역 적격심사 세부기준'(2026. 12.) [별표 1]; "
    "입찰가격 배점한도 5억원 이상 60/5억원 미만 70, "
    "'평점 = 배점한도 - 5 x |(91/100 - 입찰가격/예정가격) x 100|', "
    "예정가격 94% 이상은 94% 점수, 통과점수 85점(제10조), 낙찰하한율 원문 미인쇄"
)
_SRC_INST_SUNCHEON_REST_AREA_2025 = (
    "순천국토관리사무소 '시설분야(시설물청소용역) 적격심사 세부기준(안)'(2025. 1.) [별표 1]; "
    "입찰가격 배점한도 5억원 이상 60/5억원 미만 70, "
    "'평점 = 배점한도 - 5 x |(91/100 - 입찰가격/예정가격) x 100|', "
    "예정가격 94% 이상은 94% 점수, 통과점수 85점(제10조), 낙찰하한율 87.995%(공고문 "
    "제2025-55호·제2025-80호 인쇄값)"
)


def _rest_area_rule(
    rule_id: str,
    office: str,
    effective_date: str,
    superseded_date: str,
    source: str,
    lwlt_rate: str | None = None,
) -> EvaluationRule:
    return _institution_rule(
        rule_id,
        institution_name=office,
        service_type="FACILITY",
        table_name=f"{office} 졸음쉼터·시설물 청소용역 적격심사",
        description=f"{office} 청소용역 적격심사 세부기준 별표 1 2구간",
        effective_date=effective_date,
        superseded_date=superseded_date,
        source=source,
        patterns=("청소용역",),
        bands=tuple(
            _inst_band(
                upper,
                b,
                "5",
                "91",
                "85",
                lwlt_rate,
                f"별표 1 · {label}",
                source,
                "0.94",
                flat,
            )
            for upper, b, flat, label in (
                ("500000000", "70", "55", "5억원 미만"),
                (None, "60", "45", "5억원 이상"),
            )
        ),
    )


JEONJU_REST_AREA_RULE = _rest_area_rule(
    "SERVC_INST_JEONJU_REST_AREA_20261201_ATTACH_01",
    "전주국토관리사무소",
    "2026-12-01",
    "2027-01-01",
    _SRC_INST_JEONJU_REST_AREA_2026,
)
SUNCHEON_REST_AREA_RULE = _rest_area_rule(
    "SERVC_INST_SUNCHEON_REST_AREA_20250101_ATTACH_01",
    "순천국토관리사무소",
    "2025-01-01",
    "2026-01-01",
    _SRC_INST_SUNCHEON_REST_AREA_2025,
    "87.995",
)
# 사무소 기준을 지목한 공고에만 씁니다. 수요기관 이름과 낙찰방법명으로 고르는 벌에는
# 넣지 않습니다.
REST_AREA_CITATION_INSTITUTION_RULES: tuple[EvaluationRule, ...] = (
    JEONJU_REST_AREA_RULE,
    SUNCHEON_REST_AREA_RULE,
)

# 전주: 낙찰자 결정 문장의 기준명 + 게시 경로(전주국토). 순천: 첨부 세부기준 제1조.
_JEONJU_REST_AREA_CITATION = re.compile(
    r"2026년졸음쉼터청소용역적격심사세부기준[」｣』\"'”’]*"  # noqa: RUF001
    r"\([^)]{0,40}전주국토[^)]{0,30}\)에(?:따라|의하여)"
)
_SUNCHEON_REST_AREA_PURPOSE = re.compile(
    "순천국토관리사무소에서집행하는청소용역입찰의낙찰자결정에적용할적격심사세부기준"
)


def rest_area_rule_for_reclass_key(
    rule_key: str | None, announced: date | None
) -> EvaluationRule | None:
    """지목 판정 키가 가리키는 사무소 규칙을 공고일 유효 판일 때만 돌려줍니다."""
    if announced is None:
        return None
    key = (rule_key or "").strip()
    return next(
        (
            rule
            for rule in REST_AREA_CITATION_INSTITUTION_RULES
            if rule.rule_id == key and _institution_edition_applies(rule, announced)
        ),
        None,
    )


def _rest_area_cited_rule_ids(
    compacts: Sequence[str], notice_compacts: Sequence[str], notice_date: date
) -> list[str]:
    """공고문이 적용 기준으로 지목한 사무소 세부기준의 규칙 ID 를 모읍니다.

    조달청 별표·조항을 지목한 공고문은 첨부에 사무소 기준이 있어도 배정하지 않습니다.
    """
    if any(_KECO_PPS_CITATION.search(compact) for compact in notice_compacts):
        return []
    return [
        rule.rule_id
        for rule, pattern, texts in (
            (JEONJU_REST_AREA_RULE, _JEONJU_REST_AREA_CITATION, notice_compacts or compacts),
            (SUNCHEON_REST_AREA_RULE, _SUNCHEON_REST_AREA_PURPOSE, compacts),
        )
        if _institution_edition_applies(rule, notice_date)
        and any(pattern.search(compact) for compact in texts)
    ]


_KECO_STANDARD_TAIL = r"[」｣』\"'”’]*일반용역적격심사(?:세부)?(?:기준|지침)"  # noqa: RUF001
_KECO_FULL_CITATION = re.compile("한국환경공단" + _KECO_STANDARD_TAIL)
_KECO_SELF_CITATION = re.compile("우리공단" + _KECO_STANDARD_TAIL)
# 공고문 머리의 발주기관 표기('한국환경공단 입찰공고번호 : …', '한국환경공단 입찰공고 제…호')
_KECO_ISSUER_HEAD = re.compile(r"^\W*한국환경공단(?:입찰)?공고(?:번호|제)")
_KECO_PPS_CITATION = re.compile(
    r"조달청[^.。]{0,6}?일반용역적격심사(?:세부)?(?:기준|지침)"
    r"[^.。]{0,40}?(?:별표|제\d+조)"
)
_KECO_ANNEX_WINDOW = 60


def _keco_cites_own_annex(notice_compacts: Sequence[str]) -> bool:
    """공고문이 공단 자체 기준의 [별표 2]를 적용 기준으로 지목했는지 봅니다.

    "우리 공단" 지칭은 공고문 머리에 한국환경공단이 발주기관으로 적힌 때만 공단으로
    읽습니다. 조달청 일반용역 적격심사 세부기준을 지목한 문장이 있으면 조달청을 유지하고,
    기준명 뒤 첫 별표가 2 가 아니면(폐기물처리 별표 4 등) 배정하지 않습니다.
    """
    if any(_KECO_PPS_CITATION.search(compact) for compact in notice_compacts):
        return False
    patterns = [_KECO_FULL_CITATION]
    if any(_KECO_ISSUER_HEAD.search(compact) for compact in notice_compacts):
        patterns.append(_KECO_SELF_CITATION)
    for compact in notice_compacts:
        for pattern in patterns:
            for match in pattern.finditer(compact):
                window = compact[match.end() : match.end() + _KECO_ANNEX_WINDOW]
                annex = _INSTITUTION_ANNEX_REF.search(window)
                if annex is not None and annex.group(1).replace(" ", "") == "2":
                    return True
    return False


# 국방부 대상 공고의 수요기관 코드를 명시 목록으로 붙입니다. 이름 접두("국방부 ")는
# 본청·소속기관 이름에만 걸리고, 육군·해군·공군 부대 코드는 공통 접두가 없습니다.
INSTITUTION_RULE_EXACT_CODES = {
    **INSTITUTION_RULE_EXACT_CODES,
    MND_TECH_RULE_ID: _MND_UNIT_CODES,
    # 주택관리공단 부산울산지사(R26BK01812667·R26BK01812865)의 수요기관 코드입니다. 본청
    # 이외 조직에 같은 세부기준을 적용하는 근거는 공고문 지목 문장("당사의 적격심사
    # 세부기준")이고, 코드는 읽기 전용 DB 조회로 확인한 값만 담습니다.
    KOHOM_RANK_RULE_ID: frozenset({"D305054"}),
}

# 공고 판정 경로(judge_notice_texts)에서 기관 자체 기준을 인용한 공고를 레지스트리 규칙
# ID 로 연결합니다. 기관 키는 원문이 그 기관의 적격심사(세부)기준 명칭·별표를 적격심사
# 문맥에서 인용하거나, 그 기관이 발주한 공고가 자기 기준을 "우리 공사"처럼 지칭할 때만
# 줍니다. 기관명이 다른 맥락(예: 국토교통부령 자동차 규칙)에서 한 번 언급된 것만으로는
# 주지 않습니다. 공고일이 없는 공고는 판본을 가릴 수 없어 연결하지 않습니다.
_INSTITUTION_ANNEX_REF = re.compile(r"별표\s*(\d+(?:\s*의\s*\d+)?)")
_INSTITUTION_ANNEX_WINDOW = 40
# 기준명 바로 앞에 오는 자기 지칭입니다. 발주기관이 자기 기준을 가리킬 때만 인정하고,
# 다른 기관 기준명(예: "서울시 일반용역 적격심사")을 우리 기준으로 오인하지 않게
# 기준명과의 거리를 좁게 봅니다.
_INSTITUTION_SELF_REFERENCES = (
    "우리공사",
    "우리회사",
    "우리청",
    "우리원",
    "우리공단",
    "우리기관",
    "당사",
    "자사",
    "본공사",
    "본사업소",
)
_INSTITUTION_SELF_REFERENCE_WINDOW = 6
_INSTITUTION_CITATION_WINDOW = 40
# 첨부 세부기준 전문에 모든 별표를 실어 보내는 기관은, 문서 전체에서 별표 인용을 보면 그
# 기관이 다른 용역에 쓰는 별표까지 붙습니다(한국부동산원은 별표 2 일반용역 공고에 별표 3
# 청소·경비가 붙었다). 아래 규칙은 발주 문서(공고문 본문)가 기준명과 그 별표를 함께
# 인용했거나, 별표 없이 기준명만 인용하면서 발주기관이 기준 제정 기관일 때만 연결합니다.
# 공고문이 첨부되지 않은 공고는 발주기관 대표이사 서명이 남은 문서로만 인정합니다.
_NOTICE_BODY_CITATION_RULE_IDS = frozenset(
    {
        "SERVC_INST_REB_20260813_CLEANING_SECURITY",
        "SERVC_INST_AERAKWON_20261126_SIMPLE_LABOR",
        "SERVC_INST_WOOMYEONSAN_20260113_FACILITY",
        # 계명대학교 기준은 공고문 6항이 기준명·별표를 적지 않고 "종합평점 85점, 낙찰하한율
        # 87.995%"만 인쇄합니다. 대신 공고문 첫 면 첨부 목록이 기준 문서 이름
        # "계명대학교 일반용역 적격심사기준(시설분야, 추정가격 5억원 미만)"을 그대로 인쇄해,
        # 그 이름 옆에 기관명이 붙은 인용만 인정하는 발주 문서 본문 경로로 연결합니다.
        KEIMYUNG_FACILITY_RULE_ID,
    }
)
# 판본이 여럿이고 기준명·별표 표기가 같은 규칙은 공고문이 인쇄한 판본 표기를 함께 봅니다.
# 대구광역시 일반용역 적격심사 세부기준은 예규 제238호(시행 2026-05-11)가 제223호를
# 대체했으므로, 규칙 배점표가 제223호 별표 1 이면 공고문이 예규 제223호를 인쇄한 경우에만
# 키를 줍니다(제238호를 인쇄한 공고에 제223호 배점표를 붙이지 않음).
_EDITION_ANNOTATION_RULES: dict[str, tuple[str, ...]] = {
    KAOIF_DAEGU223_RULE_ID: ("예규제223호",),
}
# 발주기관이 자기 문서에 서명한 표기입니다. 공고문이 첨부되지 않은 공고에서 발주기관과
# 기준 제정 기관이 같은지를 가리는 데만 씁니다.
_INSTITUTION_ISSUER_SIGNATURE = "대표이사"


def _compact_institution_text(text: str) -> str:
    return re.sub(r"\s+", "", text)


def _institution_names(rule: EvaluationRule) -> tuple[str, ...]:
    """규칙의 기관명과 별칭을 공백 없는 형태로 돌려줍니다."""
    candidates = (rule.institution_name, *rule.institution_aliases)
    names = (_compact_institution_text(name) for name in candidates if name)
    return tuple(name for name in names if name)


def _institution_standard_name(rule: EvaluationRule) -> str | None:
    """규칙 표 이름에서 기관명과 세부유형 괄호를 덜어 기준명만 남깁니다."""
    name = rule.table_name
    if rule.institution_name and name.startswith(rule.institution_name):
        name = name[len(rule.institution_name) :]
    name = name.split("(", 1)[0]
    compact = _compact_institution_text(name)
    return compact or None


def _institution_rule_annex(rule: EvaluationRule) -> str | None:
    """규칙 구간 표기가 가리키는 별표 번호를 읽습니다(예: '별표 9 기타용역 · …')."""
    for band in rule.price_bands or ():
        match = _INSTITUTION_ANNEX_REF.search(band.label)
        if match is not None:
            return match.group(1).replace(" ", "")
    return None


def _institution_edition_applies(rule: EvaluationRule, notice_date: date) -> bool:
    if date.fromisoformat(rule.effective_date) > notice_date:
        return False
    if rule.superseded_date is None:
        return True
    return notice_date < date.fromisoformat(rule.superseded_date)


def _is_hangul(character: str) -> bool:
    return "\uac00" <= character <= "\ud7a3"


def _institution_standard_spans(
    compact: str,
    standard: str,
    names: tuple[str, ...],
) -> list[tuple[int, int]]:
    """기준명이 다른 낱말의 일부가 아닌 위치만 기준명 인용으로 봅니다.

    예를 들어 '용역적격심사'는 '일반용역적격심사' 안에서도 찾히지만, 앞 글자가
    한글이면 다른 기준명의 일부이므로 인용으로 세지 않습니다. 기관명이나 자기
    지칭이 바로 앞에 붙은 경우(예: '국토교통부용역적격심사')만 예외로 인정합니다.
    """
    spans: list[tuple[int, int]] = []
    for match in re.finditer(re.escape(standard), compact):
        prefix = compact[: match.start()]
        if (
            not prefix
            or not _is_hangul(prefix[-1])
            or prefix.endswith(names)
            or prefix.endswith(_INSTITUTION_SELF_REFERENCES)
        ):
            spans.append((match.start(), match.end()))
    return spans


def _institution_annex_with_service_type(
    rule: EvaluationRule,
    compact: str,
    annex: str,
) -> bool:
    """세부유형 표기와 별표 번호가 가까이 붙어 있는지 봅니다."""
    annexes = [
        (match.group(1).replace(" ", ""), match.start())
        for match in _INSTITUTION_ANNEX_REF.finditer(compact)
    ]
    if not annexes:
        return False
    for pattern in rule.patterns:
        if not pattern:
            continue
        for match in re.finditer(re.escape(pattern), compact):
            if any(
                published == annex and abs(start - match.start()) <= _INSTITUTION_ANNEX_WINDOW
                for published, start in annexes
            ):
                return True
    return False


def _institution_annotation_near_span(
    compact: str,
    span: tuple[int, int],
    annotations: tuple[str, ...],
    *,
    window: int = _INSTITUTION_CITATION_WINDOW,
) -> bool:
    """기준명·별표 인용 자리에 규칙이 선언한 판본 표기가 함께 인쇄됐는지 봅니다."""
    start = max(0, span[0] - window)
    end = span[1] + window
    return any(annotation in compact[start:end] for annotation in annotations)


def _institution_name_near_span(
    compact: str,
    span: tuple[int, int],
    names: tuple[str, ...],
    *,
    window: int = _INSTITUTION_CITATION_WINDOW,
) -> bool:
    start = max(0, span[0] - window)
    end = span[1] + window
    return any(name in compact[start:end] for name in names)


def _institution_issues_notice(
    rule: EvaluationRule,
    notice_compacts: Sequence[str],
) -> bool:
    """기관명이 공고문 머리나 서명 자리에 발주기관으로 적혀 있는지 봅니다."""
    names = _institution_names(rule)
    for compact in notice_compacts:
        for name in names:
            for match in re.finditer(re.escape(name), compact):
                prefix = compact[: match.start()]
                if prefix and prefix[-1] not in "○●※-–·,.[](){}「」<>‘’“”\"'/ ":  # noqa: RUF001 - 원문 구두점
                    continue
                tail = compact[match.end() : match.end() + 30]
                if re.search(r"공고|입찰", tail) is not None:
                    return True
                if re.match(r"제?\d{4}[-–]\d+호", tail) is not None:  # noqa: RUF001 - 원문 표기
                    return True
    return False


def _institution_self_reference(
    rule: EvaluationRule,
    spans: Sequence[tuple[str, tuple[int, int]]],
    notice_document: str,
) -> bool:
    if not notice_document:
        return False
    names = _institution_names(rule)
    if not any(name in notice_document for name in names):
        return False
    return any(
        _institution_name_near_span(
            compact,
            span,
            _INSTITUTION_SELF_REFERENCES,
            window=_INSTITUTION_SELF_REFERENCE_WINDOW,
        )
        for compact, span in spans
    )


def _institution_annexes_near_span(compact: str, span: tuple[int, int]) -> set[str]:
    """기준명 인용 좌우 창 안에 인쇄된 별표 번호를 모읍니다."""
    window = compact[
        max(0, span[0] - _INSTITUTION_CITATION_WINDOW) : span[1] + _INSTITUTION_CITATION_WINDOW
    ]
    return {match.group(1).replace(" ", "") for match in _INSTITUTION_ANNEX_REF.finditer(window)}


# 별표 번호 없이 입찰가격 순위별 평점표만 인쇄한 기관 기준(주택관리공단 적격심사
# 세부기준 2024.4)의 인용 판정입니다. 적용 근거가 되는 지침 [별표 6]은 별표 번호가 있지만
# 그것은 국토교통부 지침의 별표이고, 공단 세부기준 자체는 【별표】로만 표기되어 번호가
# 없습니다. 그래서 규칙이 선언한 순위와 점수를 문서가 모두 인쇄했는지, 발주기관 이름이
# 문서에 있는지를 함께 봅니다. 지목 문장 한 줄만 옮긴 발췌문에는 키를 주지 않습니다.
_RANK_PRICE_CITATION_RULE_IDS = frozenset({KOHOM_RANK_RULE_ID})


def _institution_rank_price_citation(
    rule: EvaluationRule,
    compacts: Sequence[str],
    notice_compacts: Sequence[str],
    spans: Sequence[tuple[str, tuple[int, int]]],
) -> bool:
    """순위별 평점표를 인쇄한 기관 기준의 인용을 확인합니다.

    (a) 적격심사 문단에서 기준명을 인쇄하고, (b) 문서가 규칙의 모든 순위와 점수를
    인쇄하며, (c) 발주기관 이름이 공고문 계열 문서에 적혀 있어야 합니다. 순위표와
    기관명을 함께 요구해, "당사의 적격심사 세부기준"만 인용한 문장이나 다른 기관이
    같은 문구만 옮긴 문서를 이 규칙으로 오인하지 않습니다.
    """
    if not spans or not rule.price_rank_scores:
        return False
    document = "".join(compacts)
    if not all(f"{item.rank}순위" in document for item in rule.price_rank_scores):
        return False
    if not all(str(item.score) in document for item in rule.price_rank_scores):
        return False
    issuer_document = "".join(notice_compacts or compacts)
    return any(name in issuer_document for name in _institution_names(rule))


# 별표 번호 없이 "적격심사 기준표" 첨부만 지목하는 기관 기준의 판정 문구입니다. 기준표가
# 총액입찰·최저가 순 심사·종합평점 85점을 함께 인쇄해야 그 기관의 같은 기준표로 봅니다.
_ATTACHMENT_DECISION_MARKERS = ("총액입찰", "예정가격이하최저가격", "종합평점85점")


def _institution_attachment_citation(
    rule: EvaluationRule,
    compacts: Sequence[str],
    notice_compacts: Sequence[str],
    spans: Sequence[tuple[str, tuple[int, int]]],
) -> bool:
    """별표 번호 없는 첨부 기준표("적격심사 기준표(안)") 인용을 확인합니다.

    (a) 적격심사 문단에서 기준명을 인쇄하고, (b) 문서가 총액입찰·예정가격 이하 최저가격·
    종합평점 85점 결정 문구를 모두 인쇄하며, (c) 발주기관 이름이 공고문 계열 문서에 적혀
    있어야 합니다. 기관 이름이 없는 발췌문에는 키를 주지 않아, 다른 기관이 같은 세 문구만
    옮겨 적은 문서를 이 기관 기준으로 오인하지 않습니다.
    """
    if not spans:
        return False
    document = "".join(compacts)
    if not all(marker in document for marker in _ATTACHMENT_DECISION_MARKERS):
        return False
    issuer_document = "".join(notice_compacts or compacts)
    return any(name in issuer_document for name in _institution_names(rule))


def _institution_signed_document(rule: EvaluationRule, compacts: Sequence[str]) -> bool:
    """발주기관 이름 바로 뒤에 대표이사 서명 표기가 붙은 문서가 있는지 봅니다."""
    names = _institution_names(rule)
    for compact in compacts:
        for name in names:
            for match in re.finditer(re.escape(name), compact):
                if compact[match.end() :].startswith(_INSTITUTION_ISSUER_SIGNATURE):
                    return True
    return False


def _institution_notice_body_citation(
    rule: EvaluationRule,
    notice_compacts: Sequence[str],
    compacts: Sequence[str],
    annex: str,
) -> bool:
    """발주 문서 본문이 이 기준과 그 별표를 인용했는지 봅니다.

    공고문 계열 문서가 있으면 그 문서 안에서만 기준명 인용을 찾습니다. 기준명 바로 앞뒤에
    기관명이나 자기 지칭("우리 원")이 붙은 인용만 이 기관의 기준으로 보고, 그 창에 다른
    별표가 인쇄되어 있으면 규칙의 별표와 같을 때만 인정합니다. 별표 없이 기준명만 인용했으면
    공고문에 기준 제정 기관 이름이 함께 적혀 있을 때만 인정합니다. 공고문이 첨부되지 않은
    공고는 발주기관 대표이사 서명이 남은 문서로만 인정합니다.
    """
    standard = _institution_standard_name(rule)
    if standard is None:
        return False
    if not notice_compacts:
        return _institution_signed_document(rule, compacts)
    names = _institution_names(rule)
    document = "".join(notice_compacts)
    spans = [
        (compact, span)
        for compact in notice_compacts
        for span in _institution_standard_spans(compact, standard, names)
    ]
    markers = (*names, *_INSTITUTION_SELF_REFERENCES)
    attributed = [
        (compact, span)
        for compact, span in spans
        if _institution_name_near_span(
            compact, span, markers, window=_INSTITUTION_SELF_REFERENCE_WINDOW
        )
    ]
    if not attributed:
        return False
    cited_other_annex = False
    for compact, span in attributed:
        annexes = _institution_annexes_near_span(compact, span)
        if annex in annexes:
            return True
        cited_other_annex = cited_other_annex or bool(annexes)
    if cited_other_annex:
        return False
    return any(name in document for name in names)


# 2026-12-20 R26BK01915299_000 분류: 울산광역시 일반용역 적격심사 세부기준
# (울산광역시 공고 제2022-1100호, 시행 2022-08-10) 별표 1 '4. 추정가격 2억원 미만인
# 일반용역'은 evaluation_rules_local 에 SERVC_LOCAL_ULSAN_20220810_ATTACH_01 로 이미
# 등록되어 있고, 같은 기준을 인용한 다른 공고도 그 지역 규칙 경로로 키를 받습니다.
# 다만 method_reclass_rules 의 지역 인용 문형(_LOCAL_GENERAL_AFTER_ANNEX)이 '별표 1'과
# '일반용역' 사이를 4자 이하로만 읽어, 공고문 쪽 4 나항처럼 구간 머리말
# '4. 추정가격 2억원 미만인'이 사이에 들어가면 로컬 경로가 키를 못 붙입니다.
# 판정 규칙 파일은 이번 작업에서 고치지 않으므로 기관 인용 경로에서 이 문형 하나만
# 좁게 받아 기존 지역 규칙 ID를 돌려줍니다. 새 규칙 값은 만들지 않습니다.
_ULSAN_LOCAL_GENERAL_RULE_ID = "SERVC_LOCAL_ULSAN_20220810_ATTACH_01"
_ULSAN_LOCAL_GENERAL_EFFECTIVE_DATE = date(2022, 8, 10)
_ULSAN_LOCAL_GENERAL_CITATION = re.compile(
    r"울산광역시일반용역적격심사세부기준"
    r"(?:울산광역시공고제2022-1100호)?"
    r".{0,40}별표1.{0,40}추정가격2억원미만인일반용역"
    r".{0,80}(?:종합평점|평점).{0,10}95점이상"
)


def _ulsan_local_general_citation_key(
    compacts: Sequence[str],
    notice_date: date,
) -> str | None:
    """울산광역시 별표 1 4구간 인용이 정확히 한 문서에 있으면 기존 지역 규칙 ID를 냅니다."""
    if notice_date < _ULSAN_LOCAL_GENERAL_EFFECTIVE_DATE:
        return None
    if any(_ULSAN_LOCAL_GENERAL_CITATION.search(compact) for compact in compacts):
        return _ULSAN_LOCAL_GENERAL_RULE_ID
    return None


def match_institution_registry_rule_key(
    texts: Sequence[str],
    *,
    notice_date: date | None,
    notice_texts: Sequence[str] | None = None,
) -> str | None:
    """공고 문단에서 등록된 기관 자체 적격심사 기준 규칙 ID 하나를 확정합니다.

    기관 키는 두 근거 가운데 하나가 있을 때만 줍니다. (a) 원문이 그 기관의 기준명을
    적격심사 문맥에서 인용하고 기관명·별칭이 기준명 가까이에 있습니다. (b) 공고문이
    그 기관이 발주한 문서이고, 적격심사 조항이 "우리 공사"처럼 자기 기준을 지칭합니다.
    기준명과 세부유형·별표가 같은 문단에 붙어 있어야 하고, 공고일이 시행일 이상·폐지일
    미만인 판본만 후보로 둡니다. _NOTICE_BODY_CITATION_RULE_IDS 규칙은 문서 전체 인용
    대신 발주 문서 본문의 인용만 보고, 기준명 옆에 다른 별표를 인쇄했으면 그 별표가
    다를 때 키를 주지 않습니다. 후보가 하나로 좁혀지지 않으면 추정하지 않고 None 을
    돌려줍니다.
    """
    if notice_date is None:
        return None
    compacts = [_compact_institution_text(text) for text in texts]
    document = "".join(compacts)
    if "적격심사" not in document:
        return None
    if notice_texts is None:
        notice_compacts = compacts
    else:
        notice_compacts = [_compact_institution_text(text) for text in notice_texts]
    issuer_compacts = notice_compacts or compacts
    notice_document = "".join(notice_compacts)
    matched: list[str] = []
    # 4개 업종 인용 기준 벌(CORE4_CITATION_INSTITUTION_RULES)은 위 자격기준 벌에 함께
    # 실려 기관 규칙 선택에는 들어가지만, 낙찰방법명 축이 아니라 인용 문맥으로도 고를 수
    # 있게 판정 경로에서 직접 봅니다. 자격기준 벌의 다른 규칙(국토교통부 건설엔지니어링·
    # 국방부 기술용역·산림청)은 종전처럼 판정 경로에서 키를 주지 않습니다.
    if _institution_edition_applies(KECO_FACILITY_RULE, notice_date) and _keco_cites_own_annex(
        notice_compacts or compacts
    ):
        matched.append(KECO_FACILITY_RULE_ID)
    matched.extend(_rest_area_cited_rule_ids(compacts, notice_compacts, notice_date))
    for rule in (*INSTITUTION_RULES, *CORE4_CITATION_INSTITUTION_RULES):
        if not rule.institution_name or not _institution_edition_applies(rule, notice_date):
            continue
        standard = _institution_standard_name(rule)
        if standard is None:
            continue
        annex = _institution_rule_annex(rule)
        rank_rule = rule.rule_id in _RANK_PRICE_CITATION_RULE_IDS
        attachment_rule = rule.rule_id in _ATTACHMENT_CITATION_RULE_IDS
        if annex is None and not rank_rule and not attachment_rule:
            continue
        names = _institution_names(rule)
        qualification_texts = [compact for compact in compacts if "적격심사" in compact]
        spans = [
            (compact, span)
            for compact in qualification_texts
            for span in _institution_standard_spans(compact, standard, names)
        ]
        if not spans:
            continue
        annotations = _EDITION_ANNOTATION_RULES.get(rule.rule_id)
        if annotations is not None:
            spans = [
                (compact, span)
                for compact, span in spans
                if _institution_annotation_near_span(compact, span, annotations)
            ]
            if not spans:
                continue
        if rank_rule and _institution_rank_price_citation(rule, compacts, notice_compacts, spans):
            matched.append(rule.rule_id)
            continue
        if attachment_rule and _institution_attachment_citation(
            rule, compacts, notice_compacts, spans
        ):
            matched.append(rule.rule_id)
            continue
        if annex is None:
            # 위에서 걸러지지만, 별표 번호가 없는 규칙을 아래 인용 판정에 넘기지 않습니다.
            continue
        if rule.rule_id in _NOTICE_BODY_CITATION_RULE_IDS:
            if not _institution_notice_body_citation(rule, notice_compacts, compacts, annex):
                continue
            matched.append(rule.rule_id)
            continue
        if not any(
            _institution_annex_with_service_type(rule, compact, annex) for compact, _span in spans
        ):
            continue
        cited = any(_institution_name_near_span(compact, span, names) for compact, span in spans)
        if (
            not cited
            and not _institution_self_reference(rule, spans, notice_document)
            and not _institution_issues_notice(rule, issuer_compacts)
        ):
            continue
        matched.append(rule.rule_id)
    ulsan_key = _ulsan_local_general_citation_key(compacts, notice_date)
    if ulsan_key is not None:
        matched.append(ulsan_key)
    return matched[0] if len(matched) == 1 else None


# 원문 기준표에 입찰가격 평점산식(B, k, 기준비율/산식 문구, 통과점수 T, 금액 구간)이
# 명시된 기관 규칙입니다. 근거는 docs/analysis/core4_inst_price_formula_20261221.md 의
# 기관별 원문 줄 인용 표이며, 원문에 산식이 없는 한국해운조합(KSS) 키는 넣지 않습니다.
VERIFIED_MANUAL_EVAL_PRICE_FORMULA_RULE_IDS = frozenset(
    {
        "SERVC_INST_ANSAN_20240206_GENERAL",
        "SERVC_INST_DTC_20241025_GENERAL",
        "SERVC_INST_IIAFM_20250901_FACILITY",
        "SERVC_INST_WOOMYEONSAN_20260113_FACILITY",
        "SERVC_INST_SH_20260220_SECURITY",
        "SERVC_INST_REB_20260813_CLEANING_SECURITY",
        "SERVC_INST_KRC_20260624_FACILITY",
        "SERVC_INST_KRA_20220801_FACILITY",
        "SERVC_INST_AERAKWON_20261126_SIMPLE_LABOR",
    }
)

# 공고문이 지목한 기준으로 계산할 때만 더 허용하는 기관 규칙입니다. 원문 가격 산식(배점·
# 평점계수·기준비율·평탄구간·통과점수)이 등록 값과 같음을 확인했습니다. 수기심사 경로의
# 허용 목록은 넓히지 않습니다.
STATED_BASIS_INSTITUTION_RULE_IDS = VERIFIED_MANUAL_EVAL_PRICE_FORMULA_RULE_IDS | {
    "SERVC_INST_KAOIF_20261111_DAEGU223_SIMPLE_LABOR",
    "SERVC_INST_KAC_20260302_FACILITY",
    "SERVC_INST_KRC_20251001_FACILITY",
    KECO_FACILITY_RULE_ID,
}

_INSTITUTION_RULES_BY_ID: dict[str, EvaluationRule] = {
    rule.rule_id: rule
    for rule in (
        *INSTITUTION_RULES,
        *QUALIFICATION_STANDARD_INSTITUTION_RULES,
        *KECO_CITATION_INSTITUTION_RULES,
    )
}


def institution_rule_for_stated_basis(
    rule_key: str | None, announced: date | None
) -> EvaluationRule | None:
    """지목 기준 계산에 허용한 기관 규칙을 공고일 유효 판일 때만 돌려줍니다."""
    key = (rule_key or "").strip()
    if key not in STATED_BASIS_INSTITUTION_RULE_IDS or announced is None:
        return None
    rule = _INSTITUTION_RULES_BY_ID.get(key)
    if rule is None or rule.price_score_absent or not rule.price_bands:
        return None
    if announced < date.fromisoformat(rule.effective_date):
        return None
    if rule.superseded_date and announced >= date.fromisoformat(rule.superseded_date):
        return None
    return rule


def institution_rule_for_verified_price_formula(rule_key: str | None) -> EvaluationRule | None:
    """수기심사 공고에 배정된 기관 규칙 키가 원문 검증된 가격 산식 규칙이면 돌려줍니다.

    규칙 키가 검증 목록에 없거나, 가격 평점이 없는 규칙이거나, 금액 구간·배점 산식이
    비어 있으면 None 입니다. 이름 패턴 매칭이 실패하는 수기심사 공고도 재분류가
    배정한 기관 규칙 키가 이 목록에 있으면 같은 규칙으로 계산합니다.
    """
    key = (rule_key or "").strip()
    if key not in VERIFIED_MANUAL_EVAL_PRICE_FORMULA_RULE_IDS:
        return None
    rule = _INSTITUTION_RULES_BY_ID.get(key)
    if rule is None or rule.price_score_absent or not rule.price_bands:
        return None
    return rule
