"""적격심사 규칙 레지스트리 모듈 분리 불변성 시험.

src/app/services/evaluation_rules.py 를 시·도(LOCAL) 규칙 모듈(evaluation_rules_local)과
기관(INSTITUTION) 규칙 모듈(evaluation_rules_institution), 공통 자료형 모듈
(evaluation_rules_core)으로 나눈 뒤에도 (가) 규칙 상수의 값과 순서가 그대로인지,
(나) 공개·비공개 이름이 evaluation_rules 모듈에 모두 남아 있는지, (다) LOCAL_RULES·
INSTITUTION_RULES 가 새 모듈의 같은 객체인지, (라) 새 모듈이 evaluation_rules 없이
단독으로 import 되는지를 고정합니다.

기준값은 분리 전 main(35e39086) 에서 계산한 값이며, 이름 목록은 시험 파일 안에 상수로
둡니다. 별도 파일이나 .orca 산출물에 의존하지 않습니다.
"""

from __future__ import annotations

import hashlib
import subprocess
import sys
from pathlib import Path

from src.app.services import (
    evaluation_rules,
    evaluation_rules_core,
    evaluation_rules_institution,
    evaluation_rules_local,
)

REPO_ROOT = Path(__file__).resolve().parents[1]

# main 에서 계산한 sha256(repr(상수))[:16] 지문값입니다. 2026-11-07 결정
# D07·D08·D22·D29 로 기관 규칙 벌이 의도적으로 바뀌어 INSTITUTION_RULES 지문만
# d7cabe0e33a1e8cf -> 8a8c340f61ca94b1 로 갱신했고, 반려 재작업으로 한국지역난방공사
# 폐기물 규칙 3개에 cdw_exclusion="named" 를 선언해 8a8c340f61ca94b1 ->
# 0b25ba9cff246172 로 다시 갱신했습니다(회귀 문서
# docs/analysis/inst_versions_regression_20261107.md 5절·9절). 이어서 D07 (A) 연장으로
# 한국지역난방공사 2026-08-18판 규칙 11개의 quant_table 을 False -> True 로 바꿔
# quant_basis 가 INSTITUTION 이 되면서 0b25ba9cff246172 -> 05814ed65e4b5fa1 로
# 갱신했습니다(같은 문서 9.6절).
# 통합 브랜치에서 한국지역난방공사 폐기물 규칙 표지를 notice_cited 로 바로잡고 위 정량표 변경과 합쳐
# INSTITUTION_RULES 를 f37501c91f5cf496 로 다시 계산했습니다.
# 예외: LOCAL_RULES 는 2026-11-07 건설폐기물 라우팅 결정(D01~D06)으로 A 계열 시·도 6개
# 규칙에 cdw_exclusion="notice_cited" 를 선언해 값이 바뀌었습니다. 변경 이유와 대상 규칙은
# docs/analysis/cdw_route_regression_20261107.md 4절에 적었습니다.
# 2026-11-15 사용자 결정으로 MOE_CDW_RULES 6종 base_rate 를 0.90 -> 0.88 로 정정해
# 8591a0e4ea7a888a -> 1b0da3fe5c5dce43 로 갱신했습니다.
EXPECTED_FINGERPRINTS: dict[str, str] = {
    "POST_20260526_RULES": "92dfb7c194d68e3f",
    "POST_20260727_RULES": "dfad0fcd3f7e9987",
    "MOE_CDW_RULES": "1b0da3fe5c5dce43",
    "PRE_20250901_RULES": "8462974964f16d17",
    "PRE_20230501_RULES": "77a16139ea892a07",
    "PRE_20260526_RULES": "a09f80a6e80bf80d",
    # 2026-11-07 D34(A) 시·도 세부유형 5건 추가로 갱신했습니다. 변경 이유와 영향은
    # docs/analysis/local_annex_30_regression_20261107.md 4절 표에 적었습니다. 통합 브랜치에서 건설폐기물
    # notice_cited 선언(D01~D06)과 합쳐 2fbac87191d73a54 로 다시 계산했습니다.
    # 2026-11-15 광주광역시 구판 별표 1-2 소프트웨어용역(자치구·본청) 2종 추가로 갱신했습니다.
    # 2026-11-29 서울 GENERAL 대표 하한율 삭제(lwlt_rate None)로 갱신
    # 2026-11-29 경기 보험 출처 표기 보강으로 갱신
    # 2026-12-07 경기도 별표 1-1 단순노무(기준 89·계수 5·통과 95) 추가로 갱신했습니다.
    # 2026-12-07 경상남도 청사관리용역 별표 1 단순노무(계수 20·통과 95) 추가로 갱신했습니다.
    # 2026-12-07 경상북도·인천광역시 구판 단순노무용역 2종 추가로 갱신했습니다.
    # 2026-12-08 경상북도 구판 정보통신용역(예규 제1568호 별표 3) 1종 추가로
    # 489f7fb767eb6ca8 -> a45f7710ae621eb7 으로 갱신했습니다. 다른 규칙 상수의 지문은
    # 그대로입니다(이번 변경은 LOCAL_RULES 배열에 규칙 하나를 더한 것뿐).
    # 2026-12-08 광주광역시 예규 제377호 별표 1-1(청소·시설물경비·시설물관리)과
    # 인천광역시 예규 제484호 별표 2 폐기물처리용역 2종 추가로
    # a45f7710ae621eb7 -> 9d5e476c3606d93e 으로 갱신했습니다. 두 규칙을 뺀 지문은
    # a45f7710ae621eb7 로 종전 값과 같습니다.
    # 2026-12-12 경상남도 생활폐기물 수집·운반대행 별표 1 과 충청남도 판 E 시설분야
    # 별표 1 을 추가하고 두 규칙을 LOCAL_RULES 튜플 끝에 두어
    # 9d5e476c3606d93e -> 23b497ce7d792239 로 갱신했습니다. 두 규칙을 뺀 지문은
    # 9d5e476c3606d93e 로 종전 값과 같습니다.
    # 2026-12-25 SERVC_LOCAL_JEONNAM_20230302_ATTACH_1_1_4 의 통과점수와 하한율을 예규
    # 제1075호 제7조 ① 단서(시설분야는 추정가격과 무관하게 95점)대로 고쳐
    # 23b497ce7d792239 -> 867a633cdba98508 로 갱신했습니다. 이 규칙을 뺀 85개의 지문은
    # main 과 브랜치가 03d5cd5083765583 으로 같습니다.
    # 2026-12-26 울산 생활폐기물(10억원 이상 90점, 5억·10억원 가격 구간,
    # c6a460417140_ulsan.txt:46)과 경북 1568호 일반용역·폐기물(전 구간 95점, 5억원 2구간,
    # 본문 제10조①)을 원문대로 고쳐 867a633cdba98508 -> d9d7cc84f1d57974 로 갱신했습니다.
    # 2026-12-26 경북 1568호 가격 규칙의 출처 문구(1568호 별표 원문 파일 명시)를 바로잡아
    # d9d7cc84f1d57974 -> 4d5ef503841368e9 로 갱신했습니다. main 과 다른 필드는 source,
    # 구간별 source, score_table_source 문자열뿐입니다.
    # 2026-12-26 세종 생활폐기물(별표 4의2)의 가격 구간 경계를 원문대로 5억원에서 40억원으로
    # 고쳐 4d5ef503841368e9 -> c345b45a6030ff86 로 갱신했습니다. main 과 다른 필드는 이 규칙의
    # price_bands 상한과 구간 설명뿐입니다(c56401ffa014 별표 4의2).
    # 2026-12-27 강원 생활폐기물 별표 3(SERVC_LOCAL_GANGWON_20230611_ATTACH_03) 1종을 더해
    # c345b45a6030ff86 -> af41108276bf27cc 로 갱신했습니다. 이 규칙을 뺀 지문은 종전 값입니다.
    "LOCAL_RULES": "af41108276bf27cc",
    "MOIS_ACADEMIC_BAND_RULES": "e7e2960460553ba0",
    # 2026-12-12 4개 업종 기관 자체 기준(E) 대구교통공사·안산도시개발(주)·한국마사회
    # 3종 추가로 f37501c91f5cf496 -> 2dd41dc8b4146cd7 로 갱신했습니다. LOCAL_RULES 와
    # 전체 규칙 목록 지문은 그대로입니다.
    # 2026-12-13 같은 취지로 한국부동산원·대구 애락원·우면산인프라웨이 3종을 더해
    # 2dd41dc8b4146cd7 -> e0c25ea83057b554 로 갱신했습니다.
    # 2026-12-26 대구교통공사 별표 1의 1(추정가격 30억원 이상) 가격 구간을 분리해
    # e0c25ea83057b554 -> b9e591bd2acd5917 로 갱신했습니다. 다른 규칙 상수의 지문은 그대로입니다.
    "INSTITUTION_RULES": "b9e591bd2acd5917",
}

# main 의 vars(evaluation_rules) 이름 목록. 비공개 이름(_ 로 시작)도 포함합니다.
EXPECTED_NAMES: tuple[str, ...] = (
    "Any",
    "BLOCK_CODE_LOCAL_RULE_NOT_FOUND",
    "BLOCK_CODE_LOCAL_SERVICE_TYPE_UNRESOLVED",
    "BLOCK_CODE_MANUAL_EVALUATION",
    "BLOCK_CODE_NEGOTIATION_CONTRACT",
    "BLOCK_CODE_NON_PRED_PRICE",
    "BLOCK_CODE_NOT_QUALIFICATION_METHOD",
    "BLOCK_CODE_NOT_SERVC",
    "BLOCK_CODE_RULE_NOT_FOUND",
    "BLOCK_CODE_RULE_REGIME_MISMATCH",
    "BLOCK_CODE_RULE_SCOPE_AMBIGUOUS",
    "BLOCK_CODE_TECH_SERVICE_MISSING_LWLT",
    "CREDIT_GRADE_SCORES",
    "CreditGradeScore",
    "DEMAND_AGENCY_CREDIT_DEDUCTIONS",
    "Decimal",
    "DemandAgencyCreditDeduction",
    "EDU_PPS_FALLBACK_WARNING",
    "EXCLUDE_INSTITUTION_RULES_FOR_PPS_PROXY",
    "EvaluationRule",
    "INSTITUTION_RULES",
    "LOCAL_RULES",
    "MERGED_REGION_CODE",
    "METHOD_FAMILY_BY_CODE",
    "METHOD_FAMILY_QUALIFICATION",
    "METHOD_NAME_PLACEHOLDER",
    "METHOD_SOURCE_ANNOUNCEMENT",
    "METHOD_SOURCE_CODE",
    "MOE_CDW_EFFECTIVE_DATE",
    "MOE_CDW_RULES",
    "MOE_CDW_WARNING",
    "MOIS_ACADEMIC_BAND_RULES",
    "MOIS_ACADEMIC_BAND_WARNING",
    "NEGOTIATION_VARIANT_CONSTRUCTION_ENGINEERING",
    "NEGOTIATION_VARIANT_ENGINEERING",
    "NEGOTIATION_VARIANT_STANDARD",
    "NEGOTIATION_VARIANT_SW",
    "POST_20260526_RULES",
    "POST_20260727_RULES",
    "PRE_20230501_RULES",
    "PRE_20250901_RULES",
    "PRE_20260526_RULES",
    "PriceBand",
    "QUANT_BAND_LABELS",
    "QUANT_BAND_OVER_500M",
    "QUANT_BAND_SINGLE",
    "QUANT_BAND_UNDER_500M",
    "QUANT_BASIS_AGENCY_DOCUMENT_NOT_LOADED",
    "QUANT_BASIS_INSTITUTION",
    "QUANT_BASIS_REGISTRY",
    "QUANT_ESTIMATED_PRICE_THRESHOLD",
    "QUANT_FIXED_TOTAL_LIMIT",
    "QUANT_ITEM_AFTER_SERVICE",
    "QUANT_ITEM_DISQUALIFICATION",
    "QUANT_ITEM_INSURANCE_ABILITY",
    "QUANT_ITEM_LABOR_PLAN",
    "QUANT_ITEM_MANAGEMENT",
    "QUANT_ITEM_OTHER_PERFORMANCE",
    "QUANT_ITEM_PERFORMANCE",
    "QUANT_ITEM_PRICE",
    "QUANT_ITEM_REPUTATION",
    "QUANT_ITEM_TECHNICAL",
    "QUANT_ITEM_TECHNICAL_CREDIT",
    "QUANT_ITEM_TECHNICAL_INPUT",
    "QUANT_LIMIT_KIND_ABSENT",
    "QUANT_LIMIT_KIND_CREDIT_GRADE",
    "QUANT_LIMIT_KIND_DISQUALIFICATION",
    "QUANT_LIMIT_KIND_PRICE",
    "QUANT_LIMIT_KIND_RANGE",
    "QUANT_LIMIT_KIND_REPUTATION",
    "QUANT_LIMIT_KIND_SCORE",
    "QUANT_LIMIT_KIND_TOTAL_EXCLUDED",
    "QUANT_SCORE_TABLES",
    "QUANT_SECTION_1",
    "QUANT_SECTION_2",
    "QUANT_SECTION_3",
    "QUANT_SECTION_4",
    "QuantScoreBand",
    "QuantScoreItem",
    "QuantScoreTable",
    "QuantTotalAuditRow",
    "REGION_CODE_EQUIVALENTS",
    "REPUTATION_INDUSTRIAL_ACCIDENT_MAX_BONUS",
    "REPUTATION_ITEMS",
    "REPUTATION_ITEMS_BY_CODE",
    "REPUTATION_ITEM_INDUSTRIAL_ACCIDENT",
    "REPUTATION_MAX_BONUS",
    "REPUTATION_MAX_PENALTY",
    "REPUTATION_OPTION_CHOICE",
    "REPUTATION_OPTION_RANGE",
    "RULE_REGIME_BOUNDARIES",
    "RULE_SCOPE_ALL",
    "RULE_SCOPE_INSTITUTION",
    "RULE_SCOPE_REGION",
    "RULE_SCOPE_VALUES",
    "ReputationItem",
    "RuleResolutionResult",
    "SERVC_TECH_QUAL_ANNOUNCEMENT_LWLT",
    "SERVC_TECH_QUAL_ANNOUNCEMENT_LWLT_PRE_20260526",
    "SERVC_TECH_QUAL_RULE_IDS",
    "ScoreParamResolution",
    "ScoreTableEntry",
    "Sequence",
    "ThresholdBand",
    "_FISHERY_CLEANUP_RECOMMEND_KEYWORDS",
    "_GWANGJU_DISTRICTS_FOR_LEGACY",
    "_GWANGJU_ELIS_RULE",
    "_INSTITUTION_NOTICE_AMOUNT",
    "_InstitutionBand",
    "_JEONNAM_CITIES_FOR_LEGACY",
    "_JEONNAM_ELIS_RULE",
    "_KAC_INSTITUTION_ALIASES",
    "_LOCAL_COLLECTION",
    "_LOCAL_LWLT_BY_SERVICE",
    "_LOCAL_NOT_FOUND_MESSAGE",
    "_MEASURED_LWLT_UNDER_1B",
    "_METHOD_SERVICE_MARKERS",
    "_MOE_CDW_FALLBACK_BLOCK_CODES",
    "_MOE_CDW_PPS_BAND_RULE_IDS",
    "_MOE_CDW_SOURCE",
    "_MOIS_ACADEMIC_BAND_EXCLUDED_MARKERS",
    "_MOIS_ACADEMIC_BAND_FALLBACK_BLOCK_CODES",
    "_NEGOTIATION_VARIANTS",
    "_PPS_PROXY_CODE_PREFIX",
    "_PPS_PROXY_NAME",
    "_PROCUREMENT_CLASS_KEYS",
    "_PROCUREMENT_SERVICE_MARKERS",
    "_QUANT_NOTE_ABSENT",
    "_QUANT_NOTE_RANGE",
    "_QUANT_NOTE_RANGE_TOTAL",
    "_QUANT_NOTE_REPUTATION",
    "_QUANT_NOTE_UNDER_ONLY",
    "_QUANT_SRC_ATTACH",
    "_QUANT_SRC_BKT",
    "_QUANT_SRC_CREDIT",
    "_QUANT_SRC_REPUTATION",
    "_SCORE_DOC_MEASURED",
    "_SCORE_DOC_POST",
    "_SCORE_DOC_POST_ATTACH_7_9",
    "_SCORE_DOC_PRE",
    "_SCORE_DOC_PRE_20230501",
    "_SCORE_NOTE_B_MANUAL",
    "_SCORE_NOTE_B_SPLIT",
    "_SCORE_NOTE_K_SPLIT",
    "_SCORE_REASON_UNKNOWN_RULE",
    "_SCORE_REASON_UNMAPPED_BAND",
    "_SCORE_SRC_POST",
    "_SCORE_SRC_POST_ATTACH_7_9",
    "_SCORE_SRC_PRE",
    "_SCORE_TABLE_DECLARATIONS",
    "_SCORE_THRESHOLD_88_ATTACHMENTS",
    "_SEOUL_TOP_LWLT_RATES",
    "_SIMPLE_LABOR_RECOMMEND_KEYWORDS",
    "_SME_NON_TARGET_MARKER",
    "_SME_SERVICE_TYPE_BY_BASE",
    "_SME_TARGET_MARKERS",
    "_SRC_BUSAN",
    "_SRC_CB",
    "_SRC_CHUNGNAM_20200201",
    "_SRC_CHUNGNAM_ATTACH_01",
    "_SRC_CHUNGNAM_ATTACH_02",
    "_SRC_CHUNGNAM_ATTACH_03",
    "_SRC_CHUNGNAM_ATTACH_04",
    "_SRC_CHUNGNAM_ATTACH_05",
    "_SRC_CHUNGNAM_ATTACH_2_1",
    "_SRC_CHUNGNAM_HWPX",
    "_SRC_CHUNGNAM_HWPX_REVIEW",
    "_SRC_DAEGU",
    "_SRC_DAEGU_20220930",
    "_SRC_DAEGU_ATTACH_04",
    "_SRC_DAEJEON",
    "_SRC_DAEJEON_20240120",
    "_SRC_GANGWON",
    "_SRC_GB",
    "_SRC_GB_20241212",
    "_SRC_GB_ATTACH_04",
    "_SRC_GG",
    "_SRC_GG_INSURANCE",
    "_SRC_GN",
    "_SRC_GWANGJU_ATTACH_1_3",
    "_SRC_GWANGJU_ATTACH_1_5",
    "_SRC_INCHEON",
    "_SRC_INCHEON_20241204",
    "_SRC_INST_AGENCY",
    "_SRC_INST_CENTRAL",
    "_SRC_INST_KAC",
    "_SRC_INST_KAC_ANNEX32",
    "_SRC_INST_KDHC_PREDECESSOR",
    "_SRC_INST_KOEM",
    "_SRC_INST_KOGAS",
    "_SRC_INST_RECOVER_A",
    "_SRC_JEJU",
    "_SRC_JEONBUK",
    "_SRC_JEONNAM_ATTACH_1_1_4",
    "_SRC_JEONNAM_ATTACH_4_1_4",
    "_SRC_JEONNAM_ATTACH_5_1_4",
    "_SRC_JNGJ",
    "_SRC_LWLT_MEASURED",
    "_SRC_MOIS_ACADEMIC_BAND",
    "_SRC_RECOVER",
    "_SRC_SEJONG",
    "_SRC_SEJONG_EXT",
    "_SRC_SEJONG_FACILITY",
    "_SRC_SEJONG_LT_NON_TARGET",
    "_SRC_SEJONG_LT_TARGET",
    "_SRC_SEJONG_SW_NON_TARGET",
    "_SRC_SEJONG_SW_TARGET",
    "_SRC_SEJONG_WASTE",
    "_SRC_SEJONG_WASTE_HOUSEHOLD",
    "_SRC_SEOUL",
    "_SRC_SEOUL_LWLT_FORMULA",
    "_SRC_ULSAN",
    "_SUBUNIT_TOKEN_MARKERS",
    "_SUBUNIT_TOKEN_SUFFIXES",
    "_allocate_rules_for_announcement",
    "_apply_rule_lwlt",
    "_attachment_1_table",
    "_attachment_2_table",
    "_attachment_3_2_table",
    "_attachment_3_table",
    "_attachment_4_table",
    "_attachment_5_2_table",
    "_attachment_5_table",
    "_attachment_6_table",
    "_attachment_7_table",
    "_attachment_8_table",
    "_attachment_9_table",
    "_axis_matches",
    "_band",
    "_band_lwlt_rate",
    "_chungnam_notice_band_price",
    "_classify_sme_competition",
    "_clean_axis_value",
    "_cleaned_institution_name",
    "_disqualification_item",
    "_five_band_price",
    "_four_band_price",
    "_has_conditional_axis",
    "_inst_band",
    "_institution_band_bound",
    "_institution_band_order",
    "_institution_match_score",
    "_institution_name_matches",
    "_institution_rule",
    "_institution_subunit_code_matches",
    "_institution_subunit_name_matches",
    "_is_gwangju_metro_institution",
    "_is_moe_cdw_fallback_target",
    "_is_pps_proxy_announcement",
    "_is_subunit_token",
    "_labor_item",
    "_legacy_merged_institution_code",
    "_local_price_band",
    "_local_rule",
    "_local_threshold_band",
    "_measured_lwlt_four_band_price",
    "_narrow_rule_scope",
    "_narrow_to_current_regime",
    "_normalize_grade",
    "_normalize_institution_text",
    "_normalized_price",
    "_parse_announcement_date",
    "_performance_section",
    "_price_item",
    "_qi",
    "_recommend_local_service_type",
    "_reputation_item",
    "_resolve_by_method_name",
    "_rule_applies_to_announcement",
    "_rules_for_announcement_date",
    "_score_source",
    "_select_institution_quant_band",
    "_select_institution_rule",
    "_select_local_rule",
    "_select_upper_bound_band",
    "_seoul_five_band_price",
    "_single_threshold",
    "_threshold_30_10",
    "_under_only",
    "_validate_bands",
    "_with_score_table",
    "annotations",
    "credit_score_for_grade",
    "dataclass",
    "date",
    "datetime",
    "demand_agency_credit_deduction",
    "extract_contract_regime",
    "field",
    "find_credit_grade",
    "find_reputation_item",
    "get_rule_by_id",
    "list_all_rules",
    "match_rule_by_mthd_nm",
    "method_name_500m_side",
    "normalize_pattern_string",
    "notice_amount_for_year",
    "quant_band_scored_limit_total",
    "quant_score_table_for_rule",
    "quant_score_tables_total_audit",
    "re",
    "replace",
    "resolve_evaluation_rule",
    "resolve_evaluation_rule_from_raw_data",
    "resolve_local_service_type",
    "resolve_method_name",
    "resolve_score_params",
    "select_moe_cdw_rule",
    "select_mois_academic_band_rule",
    "select_price_band",
    "select_quant_band",
    "select_threshold_band",
)

# list_all_rules() 결과의 지문값
EXPECTED_LIST_ALL_RULES_FINGERPRINT = "87abafd78e7af8f2"


def _fingerprint(value: object) -> str:
    return hashlib.sha256(repr(value).encode()).hexdigest()[:16]


def test_rule_constant_fingerprints_are_unchanged() -> None:
    """규칙 상수의 값과 순서가 분리 전과 같습니다."""
    for name, expected in EXPECTED_FINGERPRINTS.items():
        actual = _fingerprint(getattr(evaluation_rules, name))
        assert actual == expected, f"{name} 지문값이 바뀌었습니다: {actual} != {expected}"


def test_list_all_rules_fingerprint_is_unchanged() -> None:
    """전체 규칙 목록의 구성과 순서가 분리 전과 같습니다."""
    actual = _fingerprint(evaluation_rules.list_all_rules())
    assert actual == EXPECTED_LIST_ALL_RULES_FINGERPRINT


def test_expected_names_remain_module_attributes() -> None:
    """분리 전 evaluation_rules 의 이름이 모두 그대로 남아 있습니다."""
    missing = [name for name in EXPECTED_NAMES if not hasattr(evaluation_rules, name)]
    assert missing == [], f"evaluation_rules 에서 사라진 이름이 있습니다: {missing}"


def test_local_rules_is_same_object_in_new_module() -> None:
    """LOCAL_RULES 는 새 모듈의 같은 객체입니다."""
    assert evaluation_rules.LOCAL_RULES is evaluation_rules_local.LOCAL_RULES


def test_institution_rules_is_same_object_in_new_module() -> None:
    """INSTITUTION_RULES 는 새 모듈의 같은 객체입니다."""
    assert evaluation_rules.INSTITUTION_RULES is evaluation_rules_institution.INSTITUTION_RULES


def test_core4_citation_rules_membership_and_fingerprint() -> None:
    """4개 업종 인용 기준 벌의 구성과 값이 바뀌면 이 시험이 먼저 막습니다.

    2026-12-14 주택관리공단 적격심사 세부기준 순위별 가격점수 규칙
    (SERVC_INST_KOHOM_20240411_RANK)을 더했습니다. 이 규칙은 순위별 점수를
    price_rank_scores 에만 담고 repr 에서는 빼므로, 지문은 규칙의 표 이름·시행일·기관
    축·패턴을 고정합니다. 순위별 점수 값 자체는
    tests/test_core4_housing_rank_rule_20261214.py 가 확인합니다.

    2026-12-15 한국공항공사 지침 제777호 시설분야 5억원 미만 규칙
    (SERVC_INST_KAC_20260302_FACILITY)을 더했습니다. bare_citation 은 repr 에서 빠지므로
    그 값은 tests/test_core4_kac_777_20261214.py 가 확인합니다.

    2026-12-15 한국해운조합 적격심사 기준표(안) 규칙
    (SERVC_INST_KSS_20261209_CLEANING_SECURITY)을 더했습니다. 이 규칙의 판정용 필드
    (price_score_absent·non_price_items)는 repr 에서 빠지므로 그 값은
    tests/test_core4_kss_rule_20261214.py 의 dataclasses.fields 지문 시험이 확인합니다.

    2026-12-16 재단법인 한국안광학산업진흥원 R26BK01811857 공고가 인쇄한 대구광역시
    일반용역 적격심사 세부기준 예규 제223호 별표 1 규칙
    (SERVC_INST_KAOIF_20261111_DAEGU223_SIMPLE_LABOR)을 더했습니다. 이 규칙은 지방자치단체
    규칙 선택 대상이 아닌 재단법인 발주 공고를 위해 기관 벌에 넣었고, 판본 표기 게이트
    (_EDITION_ANNOTATION_RULES)는 repr 에서 빠지므로 그 값은
    tests/test_core4_source_hunt_20261216.py 가 확인합니다. 근거와 전체 판정 비교는
    docs/analysis/core4_source_hunt_20261216.md 에 있습니다.
    """
    rules = evaluation_rules_institution.CORE4_CITATION_INSTITUTION_RULES
    ids = [rule.rule_id for rule in rules]
    assert ids == [
        "SERVC_INST_SH_20260220_SECURITY",
        "SERVC_INST_KRC_20251001_FACILITY",
        "SERVC_INST_KEIMYUNG_20260109_FACILITY",
        "SERVC_INST_KOHOM_20240411_RANK",
        "SERVC_INST_KAC_20260302_FACILITY",
        "SERVC_INST_KSS_20261209_CLEANING_SECURITY",
        "SERVC_INST_KAOIF_20261111_DAEGU223_SIMPLE_LABOR",
    ]
    digest = hashlib.sha256(repr(rules).encode()).hexdigest()[:16]
    assert digest == "879ae4d61390ee37"


def test_new_modules_import_without_evaluation_rules() -> None:
    """새 모듈은 evaluation_rules 없이 단독으로 import 됩니다(순환 import 없음)."""
    code = (
        "import sys\n"
        "import src.app.services.evaluation_rules_local\n"
        "import src.app.services.evaluation_rules_institution\n"
        "assert 'src.app.services.evaluation_rules' not in sys.modules, sorted(sys.modules)\n"
    )
    result = subprocess.run(  # noqa: S603 - 고정된 인터프리터와 고정된 코드만 실행합니다
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
        cwd=REPO_ROOT,
    )
    assert result.returncode == 0, result.stderr


# 2026-12-14 등록한 한국공항공사 지침 제777호 시설분야 5억원 미만 판본입니다. 인용 기준
# 벌(CORE4_CITATION_INSTITUTION_RULES)에만 실려 자격기준 벌로도 선택되고, 정량 배점표 계약
# 대상인 INSTITUTION_RULES 에는 들어가지 않습니다.
KAC_777_FACILITY_RULE_ID = "SERVC_INST_KAC_20260302_FACILITY"


def test_kac_777_facility_rule_keeps_printed_band_after_module_split() -> None:
    """분리 뒤에도 새 판본 규칙이 한 벌에만 실리고 인쇄값 그대로 남아 있습니다."""
    rule = next(
        item
        for item in evaluation_rules_institution.QUALIFICATION_STANDARD_INSTITUTION_RULES
        if item.rule_id == KAC_777_FACILITY_RULE_ID
    )
    assert rule in evaluation_rules_institution.CORE4_CITATION_INSTITUTION_RULES
    assert KAC_777_FACILITY_RULE_ID not in {
        item.rule_id for item in evaluation_rules_institution.INSTITUTION_RULES
    }
    assert rule is evaluation_rules_institution.KAC_777_FACILITY_RULE
    assert rule.effective_date == "2026-03-02"
    assert rule.superseded_date == "2026-08-14"
    assert rule.bare_citation is True
    band = rule.price_bands[0]
    assert str(band.upper_bound) == "500000000"
    assert str(band.max_price_score) == "70"
    assert str(band.multiplier) == "5"
    assert str(band.base_rate) == "0.91"
    assert str(band.flat_ratio) == "0.94"
    assert str(band.flat_score) == "55"
    assert str(band.lwlt_rate) == "87.995"
    assert str(rule.threshold_bands[0].pass_threshold) == "85"


def test_core_module_holds_shared_rule_types() -> None:
    """공통 자료형은 core 모듈에 있고 두 규칙 모듈이 같은 객체를 씁니다."""
    assert evaluation_rules.EvaluationRule is evaluation_rules_core.EvaluationRule
    assert evaluation_rules.PriceBand is evaluation_rules_core.PriceBand
    assert evaluation_rules.ThresholdBand is evaluation_rules_core.ThresholdBand
    assert evaluation_rules_local.EvaluationRule is evaluation_rules_core.EvaluationRule
    assert evaluation_rules_institution.EvaluationRule is evaluation_rules_core.EvaluationRule


def test_central_government_and_selection_logic_stay_in_evaluation_rules() -> None:
    """조달청 상수와 선택·매칭 로직은 evaluation_rules 에 남습니다."""
    for name in ("POST_20260526_RULES", "POST_20260727_RULES", "MOE_CDW_RULES"):
        assert hasattr(evaluation_rules, name)
        assert not hasattr(evaluation_rules_local, name)
        assert not hasattr(evaluation_rules_institution, name)
    for name in (
        "_select_local_rule",
        "_select_institution_rule",
        "resolve_evaluation_rule",
        "select_mois_academic_band_rule",
        "select_moe_cdw_rule",
    ):
        assert hasattr(evaluation_rules, name)
        assert not hasattr(evaluation_rules_local, name)
        assert not hasattr(evaluation_rules_institution, name)
