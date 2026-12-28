"""
src/app/services/evaluation_rules.py

일반용역 적격심사 규칙 레지스트리 및 공고 판별 모듈.
공고 메타데이터(category, prearngPrceDcsnMthdNm, sucsfbidMthdNm, sucsfbidLwltRate)를
기반으로 적격심사 대상 여부와 적용 별표 규칙을 결정론적으로 판별합니다.
외부 DB, HTTP 요청, 파일 I/O, 시스템 시각에 의존하지 않는 순수 함수로 동작합니다.

규칙 레지스트리는 축별로 모듈을 나눴습니다.
 - evaluation_rules_core.py: 공통 자료형(EvaluationRule·PriceBand·ThresholdBand)과 공통 상수
 - evaluation_rules_local.py: 지방계약(LOCAL) 시·도 자체 별표 규칙
 - evaluation_rules_institution.py: 기관(중앙부처·공기업·공단) 자체 세부기준 규칙
이 모듈에는 조달청 규칙과 선택·매칭 로직이 남으며, 옮겨진 이름은 여기에서 다시
수출하므로 `from src.app.services.evaluation_rules import X` 사용처는 바뀌지 않습니다.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from src.app.services.evaluation_rules_core import (
    QUANT_BASIS_AGENCY_DOCUMENT_NOT_LOADED,
    QUANT_BASIS_REGISTRY,
    RULE_SCOPE_ALL,
    RULE_SCOPE_INSTITUTION,
    RULE_SCOPE_REGION,
    RULE_SCOPE_VALUES,  # noqa: F401
    EvaluationRule,
    PriceBand,
    PriceRankScore,  # noqa: F401
    ThresholdBand,
    _validate_bands,  # noqa: F401
)
from src.app.services.evaluation_rules_institution import (
    _INSTITUTION_NOTICE_AMOUNT,  # noqa: F401
    _KAC_INSTITUTION_ALIASES,  # noqa: F401
    _SRC_INST_AGENCY,  # noqa: F401
    _SRC_INST_CENTRAL,  # noqa: F401
    _SRC_INST_KAC,  # noqa: F401
    _SRC_INST_KAC_ANNEX32,  # noqa: F401
    _SRC_INST_KDHC_PREDECESSOR,  # noqa: F401
    _SRC_INST_KOEM,  # noqa: F401
    _SRC_INST_KOGAS,  # noqa: F401
    _SRC_INST_RECOVER_A,  # noqa: F401
    CE_QUAL_NOTICE_AMOUNT_RULE_IDS,
    CE_QUAL_NOTICE_BOUNDARY_LABEL,
    INSTITUTION_RULE_EXACT_CODES,
    INSTITUTION_RULES,
    KECO_CITATION_INSTITUTION_RULES,
    PREDECESSOR_INSTITUTION_RULES,
    QUALIFICATION_STANDARD_INSTITUTION_RULES,
    QUANT_BASIS_INSTITUTION,
    REST_AREA_CITATION_INSTITUTION_RULES,
    _inst_band,  # noqa: F401
    _institution_band_bound,  # noqa: F401
    _institution_band_order,  # noqa: F401
    _institution_rule,  # noqa: F401
    _InstitutionBand,  # noqa: F401
    institution_rule_for_stated_basis,
    institution_rule_for_verified_price_formula,
    is_recreation_forest_cleaning,
    rest_area_rule_for_reclass_key,
)
from src.app.services.evaluation_rules_local import (
    _GWANGJU_ELIS_RULE,  # noqa: F401
    _JEONNAM_ELIS_RULE,  # noqa: F401
    _LOCAL_COLLECTION,  # noqa: F401
    _LOCAL_LWLT_BY_SERVICE,  # noqa: F401
    _LOCAL_NOT_FOUND_MESSAGE,
    _MEASURED_LWLT_UNDER_1B,  # noqa: F401
    _SEOUL_TOP_LWLT_RATES,  # noqa: F401
    _SRC_BUSAN,  # noqa: F401
    _SRC_CB,  # noqa: F401
    _SRC_CHUNGNAM_20200201,  # noqa: F401
    _SRC_CHUNGNAM_ATTACH_01,  # noqa: F401
    _SRC_CHUNGNAM_ATTACH_02,  # noqa: F401
    _SRC_CHUNGNAM_ATTACH_03,  # noqa: F401
    _SRC_CHUNGNAM_ATTACH_04,  # noqa: F401
    _SRC_CHUNGNAM_ATTACH_05,  # noqa: F401
    _SRC_CHUNGNAM_ATTACH_2_1,  # noqa: F401
    _SRC_CHUNGNAM_HWPX,  # noqa: F401
    _SRC_CHUNGNAM_HWPX_REVIEW,  # noqa: F401
    _SRC_DAEGU,  # noqa: F401
    _SRC_DAEGU_20220930,  # noqa: F401
    _SRC_DAEGU_ATTACH_04,  # noqa: F401
    _SRC_DAEJEON,  # noqa: F401
    _SRC_DAEJEON_20240120,  # noqa: F401
    _SRC_GANGWON,  # noqa: F401
    _SRC_GB,  # noqa: F401
    _SRC_GB_20241212,  # noqa: F401
    _SRC_GB_ATTACH_04,  # noqa: F401
    _SRC_GG,  # noqa: F401
    _SRC_GG_INSURANCE,  # noqa: F401
    _SRC_GN,  # noqa: F401
    _SRC_GWANGJU_ATTACH_1_3,  # noqa: F401
    _SRC_GWANGJU_ATTACH_1_5,  # noqa: F401
    _SRC_INCHEON,  # noqa: F401
    _SRC_INCHEON_20241204,  # noqa: F401
    _SRC_JEJU,  # noqa: F401
    _SRC_JEONBUK,  # noqa: F401
    _SRC_JEONNAM_ATTACH_1_1_4,  # noqa: F401
    _SRC_JEONNAM_ATTACH_4_1_4,  # noqa: F401
    _SRC_JEONNAM_ATTACH_5_1_4,  # noqa: F401
    _SRC_JNGJ,  # noqa: F401
    _SRC_LWLT_MEASURED,  # noqa: F401
    _SRC_RECOVER,  # noqa: F401
    _SRC_SEJONG,  # noqa: F401
    _SRC_SEJONG_EXT,  # noqa: F401
    _SRC_SEJONG_FACILITY,  # noqa: F401
    _SRC_SEJONG_LT_NON_TARGET,  # noqa: F401
    _SRC_SEJONG_LT_TARGET,  # noqa: F401
    _SRC_SEJONG_SW_NON_TARGET,  # noqa: F401
    _SRC_SEJONG_SW_TARGET,  # noqa: F401
    _SRC_SEJONG_WASTE,  # noqa: F401
    _SRC_SEJONG_WASTE_HOUSEHOLD,  # noqa: F401
    _SRC_SEOUL,  # noqa: F401
    _SRC_SEOUL_LWLT_FORMULA,  # noqa: F401
    _SRC_ULSAN,  # noqa: F401
    GN_HOUSEHOLD_SIMPLE_RULES,
    LOCAL_RULES,
    _chungnam_notice_band_price,  # noqa: F401
    _five_band_price,  # noqa: F401
    _four_band_price,  # noqa: F401
    _local_price_band,  # noqa: F401
    _local_rule,  # noqa: F401
    _local_threshold_band,  # noqa: F401
    _measured_lwlt_four_band_price,  # noqa: F401
    _seoul_five_band_price,  # noqa: F401
    _single_threshold,  # noqa: F401
    _threshold_30_10,  # noqa: F401
    gg_household_waste_threshold_rule,
    gn_household_simple_labor_rule,
    same_edition_local_rules,
)
from src.app.services.evaluation_unit_price import (
    UNIT_PRICE_CEILING,
    UNIT_PRICE_UNRESOLVED_MESSAGE,
    UnitPriceBand,
    settle_unit_price,
    stated_price_range,
    stated_range_contains,
    unit_price_band,
    unit_price_of,
    unit_price_out_of_band_message,
)
from src.app.services.method_reclass_store import (
    MethodReclassification,
    reclass_verdict_and_rule_key,
)
from src.ml.notice_amount import notice_amount_for_year

# 배점표(B·k·T) 판정표는 원문 별표 문서에서 확정된 값만 담습니다.
# 근거 문서:
# - docs/analysis/servc_pre_rules_2025_2026_tables_20260929.md (개정 전 제2025-257호·제2026-15호)
# - docs/analysis/servc_post_rules_audit_20260929.md (개정 후 제2026-260호)
# - docs/analysis/20260930_score_params_acquisition.md (별표9 실측·통과점수)
# 고시금액(용역 2.3억) 출처: src/ml/notice_amount.py NOTICE_AMOUNT_BY_YEAR
_SCORE_DOC_PRE = "docs/analysis/servc_pre_rules_2025_2026_tables_20260929.md:152-179"
_SCORE_DOC_POST = "docs/analysis/servc_post_rules_audit_20260929.md:96-131"
_SCORE_DOC_MEASURED = "docs/analysis/20260930_score_params_acquisition.md:135-148"
_SCORE_SRC_PRE = (
    f"{_SCORE_DOC_PRE} (제2025-257호·제2026-15호 별표별 입찰가격 계산식·배점한도·통과점수)"
)
_SCORE_SRC_POST = f"{_SCORE_DOC_POST} (제2026-260호 별표별 입찰가격 계산식) 및 {_SCORE_DOC_MEASURED} (통과점수·별표9 실측)"
_SCORE_DOC_PRE_20230501 = "docs/analysis/servc_2023_53_original_attachments_20261003.md"
_SCORE_REASON_UNMAPPED_BAND = (
    "미확인: 일반 띠는 별표 1~9 에 같은 이름이 없어 별표 귀속이 미확인입니다 "
    "(docs/analysis/servc_pre_rules_2025_2026_tables_20260929.md:299-312)"
)
_SCORE_REASON_UNKNOWN_RULE = "미확인: 배점표 판정표에 없는 규칙이라 값을 만들지 않습니다."
_SCORE_NOTE_B_SPLIT = "조건부: B는 추정가격 5억원 미만 70/이상 60으로 선택"
_SCORE_NOTE_B_MANUAL = "수요기관 지정: B는 60~70 범위에서 공고문 값 입력"
_SCORE_NOTE_K_SPLIT = "조건부: k는 고시금액 미만 4/이상 2로 선택"
_SCORE_THRESHOLD_88_ATTACHMENTS = {"ATTACH_03", "ATTACH_04"}
# 개정 후 별표 7(수리ㆍ점검)·8(임대차)·9(수요기관 지정형)는 조달청 원문에서 직접 확인했습니다.
# 제2026-260호와 제2026-390호 두 판의 배점한도·기준값·계수·통과점수·낙찰하한율이 모두 같아
# 개정 후 두 벌이 같은 규칙 객체를 재사용합니다.
# - 제2026-260호 개정 전문(국가법령정보센터 flSeq=164496633) 별표 7 p.38, 별표 8 p.41,
#   별표 9 p.43, 제10조 p.13-14
# - 제2026-390호 개정 전문·분야별 낙찰하한율 안내(조달청 고시, 2026-07-24)
_SCORE_DOC_POST_ATTACH_7_9 = "docs/analysis/post_rev_old_annex_apply_20261017.md 3장 원문 근거표"
_SCORE_SRC_POST_ATTACH_7_9 = (
    "조달청 일반용역 적격심사 세부기준 제2026-260호(시행 2026-05-26)·제2026-390호"
    f"(시행 2026-07-27) 별표 7~9 원문 및 {_SCORE_DOC_POST_ATTACH_7_9}"
)
# 제2022-42호(발령 2022-02-10, 시행 2022-02-11~2023-04-30) 원문 근거입니다.
# 별표 1·2 는 국가법령정보센터 행정규칙 첨부(HWP 5.x, flSeq 112916177·112916183)를
# .orca/evidence/extract_2022_42.py 로 추출해 .orca/evidence/core4_edition_2022_42_annexes.txt
# 에 남겼고, 수식 개체는 data/reference/pps_servc_qual_history_2015_2022.yaml 3527-3611 행의
# 정본 명세 값과 대조했습니다.
_SRC_PPS_2022_42 = (
    ".orca/evidence/core4_edition_2022_42_annexes.txt:103-153 "
    "(byl_2022-42_02_112916183.bin 추출: 별표 2 배점한도 입찰가격 60/70, "
    "예외 94% 문장), :1-60 (byl_2022-42_01_112916177.bin 추출: 별표 1 배점한도 "
    "입찰가격 고시금액 이상 40·미만 70, 예외 95.5%/91.75% 문장); "
    "data/reference/pps_servc_qual_history_2015_2022.yaml:3527-3611 "
    "(flSeq 112916177·112916183 수식·B·k·기준비율·통과점수·하한율)"
)
# 제2026-15호(발령 2026-01-08, 부칙 시행 2026-03-01) 원문 근거입니다.
# 별표별 입찰가격 계산식은 수식 객체를 따로 추출한 eqn 파일에서, 배점한도·평탄 문장은
# 별표별 텍스트에서, 통과점수는 본문 제10조에서 확인했습니다.
_SRC_PPS_2026_15 = (
    "data/sources/qualification/files/pps/6e156347346f_pps_2026_15_jeonmun.txt:9,171-173 "
    "(조달청공고 제2026-15호, 부칙 시행 2026-03-01); "
    "c3bea3338030_pps_2026_15_jeonmun.rec.txt:124 (제10조① 통과점수 85/88); "
    "cffbc198c085_pps_2026_15_eqn.txt:2-22 (별표 1~9 계산식); "
    "c2ea18cdfea3_pps_2026_15_byl2.txt:35-38,52 (별표 2 배점한도 60/70·평탄 94%)"
)


def _score_source(regime: str, table_row: int, *, pre_rows: str = "") -> str:
    if regime == "PRE":
        return (
            f"docs/analysis/servc_pre_rules_2025_2026_tables_20260929.md:"
            f"{table_row},174,176 {pre_rows}"
        ).strip()
    return (
        f"docs/analysis/servc_post_rules_audit_20260929.md:{table_row},131 "
        "및 docs/analysis/servc_pre_rules_2025_2026_tables_20260929.md:174"
    )


ScoreTableEntry = tuple[Decimal | None, Decimal | None, Decimal | None, str]

_SCORE_TABLE_DECLARATIONS: dict[str, ScoreTableEntry] = {
    # 2025-09-01 시행 판 (제2025-257호·제2026-15호)
    "SERVC_QUAL_PRE_20250901_ATTACH_01": (
        None,
        Decimal("5"),
        Decimal("85"),
        f"{_score_source('PRE', 163)} (별표2 시설: k=5·T=85; {_SCORE_NOTE_B_SPLIT})",
    ),
    "SERVC_QUAL_PRE_20250901_ATTACH_02": (
        None,
        Decimal("0.375"),
        Decimal("85"),
        f"{_SCORE_SRC_PRE} (별표6 보험: k=0.375 단일·T=85; {_SCORE_NOTE_B_SPLIT})",
    ),
    "SERVC_QUAL_PRE_20250901_ATTACH_03": (
        None,
        Decimal("4"),
        Decimal("88"),
        f"{_score_source('PRE', 167)} (별표5 여객: k=4·T=88; {_SCORE_NOTE_B_SPLIT})",
    ),
    "SERVC_QUAL_PRE_20250901_ATTACH_04": (
        None,
        Decimal("4"),
        Decimal("88"),
        f"{_score_source('PRE', 165)} (별표3의2 SW 대상: k=4·T=88; {_SCORE_NOTE_B_SPLIT})",
    ),
    "SERVC_QUAL_PRE_20250901_ATTACH_05": (
        None,
        None,
        Decimal("85"),
        f"{_score_source('PRE', 164)} (별표3 SW 비대상: T=85; "
        f"{_SCORE_NOTE_B_SPLIT}, {_SCORE_NOTE_K_SPLIT})",
    ),
    "SERVC_QUAL_PRE_20250901_ATTACH_06": (
        Decimal("70"),
        Decimal("4"),
        Decimal("85"),
        f"{_SCORE_SRC_PRE} (별표1 학술연구 고시금액 미만: B=70·k=4·T=85; 고시금액 2.3억<5억)",
    ),
    "SERVC_QUAL_PRE_20250901_ATTACH_07": (
        None,
        Decimal("2"),
        Decimal("85"),
        f"{_SCORE_SRC_PRE} (별표1 학술연구 고시금액 이상: k=2·T=85; {_SCORE_NOTE_B_SPLIT})",
    ),
    "SERVC_QUAL_PRE_20250901_ATTACH_08": (
        Decimal("70"),
        Decimal("4"),
        Decimal("85"),
        f"{_SCORE_SRC_PRE} (별표4 폐기물 고시금액 미만: B=70·k=4·T=85; 고시금액 2.3억<5억)",
    ),
    "SERVC_QUAL_PRE_20250901_ATTACH_09": (
        None,
        Decimal("2"),
        Decimal("85"),
        f"{_SCORE_SRC_PRE} (별표4 폐기물 고시금액 이상: k=2·T=85; {_SCORE_NOTE_B_SPLIT})",
    ),
    "SERVC_QUAL_PRE_20250901_ATTACH_10": (
        Decimal("70"),
        Decimal("4"),
        Decimal("85"),
        f"{_SCORE_SRC_PRE} (별표5의2 화물 고시금액 미만: B=70·k=4·T=85; 고시금액 2.3억<5억)",
    ),
    "SERVC_QUAL_PRE_20250901_ATTACH_11": (
        None,
        Decimal("2"),
        Decimal("85"),
        f"{_SCORE_SRC_PRE} (별표5의2 화물 고시금액 이상: k=2·T=85; {_SCORE_NOTE_B_SPLIT})",
    ),
    "SERVC_QUAL_PRE_20250901_ATTACH_15": (
        None,
        None,
        Decimal("85"),
        f"{_SCORE_SRC_PRE} (별표7 수리·점검: T=85; {_SCORE_NOTE_B_SPLIT}, {_SCORE_NOTE_K_SPLIT})",
    ),
    "SERVC_QUAL_PRE_20250901_ATTACH_16": (
        Decimal("70"),
        None,
        Decimal("85"),
        f"{_SCORE_SRC_PRE} (별표8 임대차: B=70 단일·T=85; {_SCORE_NOTE_K_SPLIT})",
    ),
    "SERVC_QUAL_PRE_20250901_ATTACH_17": (
        None,
        None,
        Decimal("85"),
        f"{_SCORE_SRC_PRE} (별표9 수요기관 지정형: T=85; {_SCORE_NOTE_B_MANUAL}, {_SCORE_NOTE_K_SPLIT})",
    ),
    # 2023-05-01 시행 판 (제2023-53호). 국가법령정보센터 원문 별표에서 직접 확인한 값입니다.
    **{
        f"SERVC_QUAL_PRE_20230501_ATTACH_{index:02d}": (
            max_price_score,
            multiplier,
            pass_threshold,
            f"{_SCORE_DOC_PRE_20230501}:17,{attachment_row},{rule_row} "
            f"(제2023-53호 원문 {label}){note}",
        )
        for (
            index,
            max_price_score,
            multiplier,
            pass_threshold,
            attachment_row,
            rule_row,
            label,
            note,
        ) in (
            (
                1,
                None,
                Decimal("5"),
                Decimal("85"),
                26,
                46,
                "별표2 시설: k=5·T=85",
                f"; {_SCORE_NOTE_B_SPLIT}",
            ),
            (
                2,
                None,
                Decimal("0.375"),
                Decimal("85"),
                32,
                47,
                "별표6 보험: k=0.375·T=85",
                f"; {_SCORE_NOTE_B_SPLIT}",
            ),
            (
                3,
                None,
                Decimal("4"),
                Decimal("88"),
                30,
                48,
                "별표5 여객: k=4·T=88",
                f"; {_SCORE_NOTE_B_SPLIT}",
            ),
            (
                4,
                None,
                Decimal("4"),
                Decimal("88"),
                28,
                49,
                "별표3의2 SW 대상: k=4·T=88",
                f"; {_SCORE_NOTE_B_SPLIT}",
            ),
            (
                5,
                None,
                None,
                Decimal("85"),
                27,
                50,
                "별표3 SW 비대상: T=85",
                f"; {_SCORE_NOTE_B_SPLIT}, {_SCORE_NOTE_K_SPLIT}",
            ),
            (
                6,
                Decimal("70"),
                Decimal("4"),
                Decimal("85"),
                25,
                51,
                "별표1 학술연구 고시금액 미만: B=70·k=4·T=85; 고시금액 2.3억<5억",
                "",
            ),
            (
                7,
                None,
                Decimal("2"),
                Decimal("85"),
                25,
                52,
                "별표1 학술연구 고시금액 이상: k=2·T=85",
                f"; {_SCORE_NOTE_B_SPLIT}",
            ),
            (
                8,
                Decimal("70"),
                Decimal("4"),
                Decimal("85"),
                29,
                53,
                "별표4 폐기물 고시금액 미만: B=70·k=4·T=85; 고시금액 2.3억<5억",
                "",
            ),
            (
                9,
                None,
                Decimal("2"),
                Decimal("85"),
                29,
                54,
                "별표4 폐기물 고시금액 이상: k=2·T=85",
                f"; {_SCORE_NOTE_B_SPLIT}",
            ),
            (
                10,
                Decimal("70"),
                Decimal("4"),
                Decimal("85"),
                31,
                55,
                "별표5의2 화물 고시금액 미만: B=70·k=4·T=85; 고시금액 2.3억<5억",
                "",
            ),
            (
                11,
                None,
                Decimal("2"),
                Decimal("85"),
                31,
                56,
                "별표5의2 화물 고시금액 이상: k=2·T=85",
                f"; {_SCORE_NOTE_B_SPLIT}",
            ),
            (
                15,
                None,
                None,
                Decimal("85"),
                33,
                57,
                "별표7 수리·점검: T=85",
                f"; {_SCORE_NOTE_B_SPLIT}, {_SCORE_NOTE_K_SPLIT}",
            ),
            (
                16,
                Decimal("70"),
                None,
                Decimal("85"),
                34,
                58,
                "별표8 임대차: B=70·T=85",
                f"; {_SCORE_NOTE_K_SPLIT}",
            ),
            (
                17,
                None,
                None,
                Decimal("85"),
                35,
                59,
                "별표9 수요기관 지정형: T=85",
                f"; {_SCORE_NOTE_B_MANUAL}, {_SCORE_NOTE_K_SPLIT}",
            ),
        )
    },
    # 제2022-42호(시행 2022-02-11) 별표 1 고시금액 이상.
    # 제2022-42호 별표 1 은 배점한도 열을 추정가격 5억원이 아니라 고시금액으로 나눕니다
    # (원문 표 머리글 '추정가격 고시금액 이상/미만', B 40/70). 제2023-53호부터는 배점한도
    # 열이 5억원 기준(B 60/70)으로 바뀌어, 고시금액 이상~5억원 미만 구간의 B 가 40 과 60 으로
    # 갈립니다. 그래서 이 구간만 기존 키를 연결하지 않고 새 규칙으로 등록합니다.
    "SERVC_QUAL_PRE_20220211_ATTACH_07": (
        Decimal("40"),
        Decimal("2"),
        Decimal("85"),
        f"{_SRC_PPS_2022_42} (별표1 학술연구 고시금액 이상: B=40·k=2·T=85; "
        "별표1 고시금액 미만 B=70·k=4 는 기존 PRE_20230501_ATTACH_06 과 값이 같아 연결)",
    ),
    # 2026-05-26 시행 판 (제2026-260호)
    "SERVC_QUAL_POST_20260526_ATTACH_01": (
        None,
        Decimal("5"),
        Decimal("85"),
        f"{_score_source('POST', 103)} (별표2 시설: k=5·T=85; {_SCORE_NOTE_B_SPLIT})",
    ),
    "SERVC_QUAL_POST_20260526_ATTACH_02": (
        None,
        Decimal("0.375"),
        Decimal("85"),
        f"{_SCORE_SRC_POST} (별표6 보험: k=0.375 단일·T=85; {_SCORE_NOTE_B_SPLIT})",
    ),
    "SERVC_QUAL_POST_20260526_ATTACH_03": (
        None,
        Decimal("4"),
        Decimal("88"),
        f"{_score_source('POST', 107)} (별표5 여객: k=4·T=88; {_SCORE_NOTE_B_SPLIT})",
    ),
    "SERVC_QUAL_POST_20260526_ATTACH_04": (
        None,
        Decimal("4"),
        Decimal("88"),
        f"{_score_source('POST', 105)} (별표3의2 SW 대상: k=4·T=88; {_SCORE_NOTE_B_SPLIT})",
    ),
    "SERVC_QUAL_POST_20260526_ATTACH_05": (
        None,
        None,
        Decimal("85"),
        f"{_score_source('POST', 104)} (별표3 SW 비대상: T=85; "
        f"{_SCORE_NOTE_B_SPLIT}, {_SCORE_NOTE_K_SPLIT})",
    ),
    "SERVC_QUAL_POST_20260526_ATTACH_06": (
        Decimal("70"),
        Decimal("4"),
        Decimal("85"),
        f"{_SCORE_SRC_POST} (별표1 학술연구 고시금액 미만: B=70·k=4·T=85; 고시금액 2.3억<5억)",
    ),
    "SERVC_QUAL_POST_20260526_ATTACH_07": (
        None,
        Decimal("2"),
        Decimal("85"),
        f"{_SCORE_SRC_POST} (별표1 학술연구 고시금액 이상: k=2·T=85; {_SCORE_NOTE_B_SPLIT})",
    ),
    "SERVC_QUAL_POST_20260526_ATTACH_08": (
        Decimal("70"),
        Decimal("4"),
        Decimal("85"),
        f"{_SCORE_SRC_POST} (별표4 폐기물 고시금액 미만: B=70·k=4·T=85; 고시금액 2.3억<5억)",
    ),
    "SERVC_QUAL_POST_20260526_ATTACH_09": (
        None,
        Decimal("2"),
        Decimal("85"),
        f"{_SCORE_SRC_POST} (별표4 폐기물 고시금액 이상: k=2·T=85; {_SCORE_NOTE_B_SPLIT})",
    ),
    "SERVC_QUAL_POST_20260526_ATTACH_10": (
        Decimal("70"),
        Decimal("4"),
        Decimal("85"),
        f"{_SCORE_SRC_POST} (별표5의2 화물 고시금액 미만: B=70·k=4·T=85; 고시금액 2.3억<5억)",
    ),
    "SERVC_QUAL_POST_20260526_ATTACH_11": (
        None,
        Decimal("2"),
        Decimal("85"),
        f"{_SCORE_SRC_POST} (별표5의2 화물 고시금액 이상: k=2·T=85; {_SCORE_NOTE_B_SPLIT})",
    ),
    "SERVC_QUAL_POST_20260526_ATTACH_12": (None, None, None, _SCORE_REASON_UNMAPPED_BAND),
    "SERVC_QUAL_POST_20260526_ATTACH_13": (None, None, None, _SCORE_REASON_UNMAPPED_BAND),
    "SERVC_QUAL_POST_20260526_ATTACH_14": (None, None, None, _SCORE_REASON_UNMAPPED_BAND),
    # 개정 후 별표 7~9. 개정 전과 달리 원문이 고시금액 미만·이상 두 행으로 나뉘어 있어
    # 한 별표를 두 규칙으로 담고, 통과점수는 제10조의 기타 분야 85점입니다.
    "SERVC_QUAL_POST_20260526_ATTACH_15": (
        None,
        None,
        Decimal("85"),
        f"{_SCORE_SRC_POST_ATTACH_7_9} (별표7 수리ㆍ점검 고시금액 미만: T=85; "
        f"{_SCORE_NOTE_B_SPLIT}, {_SCORE_NOTE_K_SPLIT})",
    ),
    "SERVC_QUAL_POST_20260526_ATTACH_16": (
        None,
        None,
        Decimal("85"),
        f"{_SCORE_SRC_POST_ATTACH_7_9} (별표7 수리ㆍ점검 고시금액 이상: T=85; "
        f"{_SCORE_NOTE_B_SPLIT}, {_SCORE_NOTE_K_SPLIT})",
    ),
    "SERVC_QUAL_POST_20260526_ATTACH_17": (
        Decimal("70"),
        None,
        Decimal("85"),
        f"{_SCORE_SRC_POST_ATTACH_7_9} (별표8 임대차 고시금액 미만: B=70 단일·T=85; "
        f"{_SCORE_NOTE_K_SPLIT})",
    ),
    "SERVC_QUAL_POST_20260526_ATTACH_18": (
        Decimal("70"),
        None,
        Decimal("85"),
        f"{_SCORE_SRC_POST_ATTACH_7_9} (별표8 임대차 고시금액 이상: B=70 단일·T=85; "
        f"{_SCORE_NOTE_K_SPLIT})",
    ),
    "SERVC_QUAL_POST_20260526_ATTACH_19": (
        None,
        None,
        Decimal("85"),
        f"{_SCORE_SRC_POST_ATTACH_7_9} (별표9 수요기관 지정형 고시금액 미만: T=85; "
        f"{_SCORE_NOTE_B_MANUAL}, {_SCORE_NOTE_K_SPLIT})",
    ),
    "SERVC_QUAL_POST_20260526_ATTACH_20": (
        None,
        None,
        Decimal("85"),
        f"{_SCORE_SRC_POST_ATTACH_7_9} (별표9 수요기관 지정형 고시금액 이상: T=85; "
        f"{_SCORE_NOTE_B_MANUAL}, {_SCORE_NOTE_K_SPLIT})",
    ),
}


def _with_score_table(rules: tuple[EvaluationRule, ...]) -> tuple[EvaluationRule, ...]:
    """선언된 배점표 판정표를 규칙 객체에 반영합니다.

    표에 값이 있으면 그대로 대입하고, 없으면 값을 만들지 않고 미확인 사유만 남깁니다.
    """
    enriched: list[EvaluationRule] = []
    for rule in rules:
        max_price_score, multiplier, pass_threshold, source = _SCORE_TABLE_DECLARATIONS.get(
            rule.rule_id,
            (None, None, None, _SCORE_REASON_UNKNOWN_RULE),
        )
        if pass_threshold is not None:
            attachment = "_".join(rule.rule_id.rsplit("_", 2)[-2:])
            expected_threshold = (
                Decimal("88") if attachment in _SCORE_THRESHOLD_88_ATTACHMENTS else Decimal("85")
            )
            if pass_threshold != expected_threshold:
                raise ValueError(f"배점표 통과점수가 별표 예외 규칙과 다릅니다: {rule.rule_id}")
        enriched.append(
            replace(
                rule,
                max_price_score=max_price_score,
                multiplier=multiplier,
                pass_threshold=pass_threshold,
                max_price_score_by_500m=(
                    (Decimal("70"), Decimal("60"))
                    if max_price_score is None and _has_conditional_axis(rule.rule_id, "B")
                    else None
                ),
                multiplier_by_notice=(
                    (Decimal("4"), Decimal("2"))
                    if multiplier is None and _has_conditional_axis(rule.rule_id, "k")
                    else None
                ),
                score_table_source=source,
            )
        )
    return tuple(enriched)


def _has_conditional_axis(rule_id: str, axis: str) -> bool:
    match = re.search(r"(PRE|POST)_\d{8}_ATTACH_(\d{2})$", rule_id)
    if not match:
        return False
    generation, attachment = match.groups()
    attachment_number = int(attachment)
    if generation == "PRE":
        conditional = {
            "B": {1, 2, 3, 4, 5, 7, 9, 11, 15},
            "k": {5, 15, 16, 17},
        }
    else:
        # 개정 후 별표 7은 원문이 입찰가격 배점한도를 추정가격 5억원 기준으로 나누므로
        # 15·16 이 B 조건부이고, 별표 7~9 는 모두 계수가 고시금액 기준 조건부입니다.
        conditional = {
            "B": {1, 2, 3, 4, 5, 7, 9, 11, 15, 16},
            "k": {5, 15, 16, 17, 18, 19, 20},
        }
    return attachment_number in conditional[axis]


@dataclass(frozen=True)
class ScoreParamResolution:
    max_price_score: Decimal | None
    multiplier: Decimal | None
    pass_threshold: Decimal | None
    max_price_score_basis: str | None
    multiplier_basis: str | None
    pass_threshold_basis: str | None
    estimated_price: Decimal | None
    max_price_score_boundary: Decimal | None
    multiplier_boundary: Decimal | None
    warnings: tuple[str, ...] = ()
    base_rate: Decimal | None = None
    price_band_index: int | None = None
    price_band_label: str | None = None
    threshold_band_label: str | None = None
    # 선택된 가격 구간의 원문 평탄 조항입니다. 평탄이 없는 규칙·구간은 None 이며, 이때
    # 호출부의 점수·구간 계산은 종전과 같습니다.
    flat_ratio: Decimal | None = None
    flat_score: Decimal | None = None


def method_name_500m_side(method_name: str | None) -> bool | None:
    """낙찰방법명에 적힌 추정가격 5억원 이상 여부를 반환합니다."""
    match = re.search(r"5\s*억\s*원?\s*(미만|이상)", method_name or "")
    return None if match is None else match.group(1) == "이상"


def _select_upper_bound_band(
    bands: Sequence[Any],
    price: Decimal | None,
) -> tuple[Any | None, int | None, str | None]:
    """추정가격으로 구간 목록에서 하나를 고릅니다.

    상한(upper_bound) 없는 마지막 구간은 나머지 전부를 담당하고, 경계값은 상위 구간
    (이상 쪽)에 속합니다(예: 정확히 5억원이면 "10억원 미만 5억원 이상" 구간).
    """
    if not bands:
        return None, None, "규모 구간이 없습니다."
    if price is None:
        return None, None, "추정가격이 없어 규모 구간을 정할 수 없습니다."
    open_upper_index: int | None = None
    for index, band in enumerate(bands):
        if band.upper_bound is None:
            open_upper_index = index
            continue
        if price < band.upper_bound:
            return band, index, None
    if open_upper_index is not None:
        return bands[open_upper_index], open_upper_index, None
    return None, None, "추정가격이 어느 규모 구간에도 들지 않습니다."


def select_price_band(
    bands: Sequence[PriceBand], estimated_price: Decimal | None
) -> tuple[PriceBand | None, int | None, str | None]:
    """추정가격으로 B·k 구간을 고릅니다. 추정가격이 없으면 임의 선택하지 않습니다."""
    return _select_upper_bound_band(bands, estimated_price)


def select_threshold_band(
    bands: Sequence[ThresholdBand], estimated_price: Decimal | None
) -> tuple[ThresholdBand | None, int | None, str | None]:
    """추정가격으로 T 구간을 고릅니다. B·k 경계와 다른 경계를 씁니다."""
    return _select_upper_bound_band(bands, estimated_price)


def resolve_score_params(
    rule: EvaluationRule,
    estimated_price: Decimal | int | float | str | None,
    announced_date: date | datetime | str | None,
    method_name: str | None,
) -> ScoreParamResolution:
    """규칙의 고정값과 공고 구간 표기·추정가격으로 B·k·T를 결정합니다."""
    try:
        price = Decimal(str(estimated_price)) if estimated_price not in (None, "") else None
        if price is not None and price <= 0:
            price = None
    except Exception:
        price = None
    year = None
    try:
        if isinstance(announced_date, (date, datetime)):
            year = announced_date.year
        elif announced_date:
            year = date.fromisoformat(str(announced_date)[:10]).year
    except ValueError:
        pass
    if rule.price_bands is not None:
        price_bands = _price_bands_for_announcement(rule, year)
        price_band, price_index, price_reason = select_price_band(price_bands, price)
        threshold_band, _, threshold_reason = select_threshold_band(
            _threshold_bands_for_announcement(rule, year), price
        )
        if price_band is None or threshold_band is None:
            return ScoreParamResolution(
                max_price_score=None,
                multiplier=None,
                pass_threshold=None,
                max_price_score_basis=None,
                multiplier_basis=None,
                pass_threshold_basis=None,
                estimated_price=price,
                max_price_score_boundary=None,
                multiplier_boundary=None,
                warnings=tuple(reason for reason in (price_reason or threshold_reason,) if reason),
            )
        return ScoreParamResolution(
            max_price_score=price_band.max_price_score,
            multiplier=price_band.multiplier,
            pass_threshold=threshold_band.pass_threshold,
            max_price_score_basis=f"규모 구간: {price_band.label}",
            multiplier_basis=f"규모 구간: {price_band.label}",
            pass_threshold_basis=f"규모 구간: {threshold_band.label}",
            estimated_price=price,
            max_price_score_boundary=None,
            multiplier_boundary=None,
            base_rate=price_band.base_rate,
            price_band_index=price_index,
            price_band_label=price_band.label,
            threshold_band_label=threshold_band.label,
            flat_ratio=price_band.flat_ratio,
            flat_score=price_band.flat_score,
            warnings=(),
        )
    name = method_name or ""
    method_notice = re.search(r"고시금액\s*(미만|이상)", name)
    method_b = method_name_500m_side(name)
    method_k = (method_notice.group(1) == "이상") if method_notice else None
    boundary_b = Decimal("500000000")
    boundary_k = Decimal(notice_amount_for_year(year)) if year is not None else None
    warnings: list[str] = []

    def choose(fixed, conditional, method_side, boundary, axis):
        if conditional is None:
            return fixed, ("FIXED" if fixed is not None else None)
        price_side = None if price is None or boundary is None else price >= boundary
        if method_side is not None:
            if price_side is not None and method_side != price_side:
                warnings.append(
                    f"낙찰방법명 구간과 추정가격의 {axis} 판정이 달라 낙찰방법명을 적용했습니다."
                )
            return conditional[1 if method_side else 0], "METHOD_NAME"
        if price_side is not None:
            return conditional[1 if price_side else 0], "ESTIMATED_PRICE"
        return None, None

    b_value, b_basis = choose(
        rule.max_price_score, rule.max_price_score_by_500m, method_b, boundary_b, "B"
    )
    k_value, k_basis = choose(rule.multiplier, rule.multiplier_by_notice, method_k, boundary_k, "k")
    return ScoreParamResolution(
        max_price_score=b_value,
        multiplier=k_value,
        pass_threshold=rule.pass_threshold,
        max_price_score_basis=b_basis,
        multiplier_basis=k_basis,
        pass_threshold_basis="FIXED" if rule.pass_threshold is not None else None,
        estimated_price=price,
        max_price_score_boundary=boundary_b if rule.max_price_score_by_500m else None,
        multiplier_boundary=boundary_k if rule.multiplier_by_notice else None,
        warnings=tuple(warnings),
    )


# 2026-05-26 개정 후 일반용역 적격심사 실측 정본 별표 1~9 (규칙 20종).
# 제2026-260호 원문이 고시금액 미만·이상 두 행으로 나눈 별표 1·3·4·5의2·7·8·9 는
# 행마다 한 규칙이고, 단일 행인 별표 2·3의2·5·6 과 일반 띠 3종은 한 규칙입니다.
POST_20260526_RULES: tuple[EvaluationRule, ...] = (
    EvaluationRule(
        rule_id="SERVC_QUAL_POST_20260526_ATTACH_01",
        service_type="FACILITY",
        table_name="시설분야용역 적격심사",
        description="시설분야용역 적격심사 추정가격 5억원 미만 / 5억원 이상",
        effective_date="2026-05-26",
        source="조달청 공고 제2026-260호 (2026-05-26 시행)",
        patterns=(
            "시설분야용역 적격심사 추정가격 5억원 미만",
            "시설분야용역 적격심사 추정가격 5억원 이상",
            "시설분야용역 적격심사 추정가격 5억원미만",
            "시설분야용역 적격심사 추정가격 5억원이상",
        ),
        lwlt_rate=Decimal("89.995"),
        base_rate=Decimal("0.93"),
        sample_count=213,
    ),
    EvaluationRule(
        rule_id="SERVC_QUAL_POST_20260526_ATTACH_02",
        service_type="INSURANCE",
        table_name="보험용역 적격심사",
        description="보험용역 적격심사 추정가격 5억원미만 / 5억원이상 (실측 정본 47.995)",
        effective_date="2026-05-26",
        source="조달청 공고 제2026-260호 (2026-05-26 시행)",
        patterns=(
            "보험용역 적격심사 추정가격 5억원미만",
            "보험용역 적격심사 추정가격 5억원이상",
            "보험용역 적격심사 추정가격 5억원 미만",
            "보험용역 적격심사 추정가격 5억원 이상",
        ),
        lwlt_rate=Decimal("47.995"),
        base_rate=Decimal("0.88"),
        sample_count=195,
    ),
    EvaluationRule(
        rule_id="SERVC_QUAL_POST_20260526_ATTACH_03",
        service_type="PASSENGER_TRANSPORT",
        table_name="여객 육상운송용역 적격심사",
        description="여객 육상운송용역 적격심사 추정가격 5억원미만",
        effective_date="2026-05-26",
        source="조달청 공고 제2026-260호 (2026-05-26 시행)",
        patterns=(
            "여객 육상운송용역 적격심사 추정가격 5억원미만",
            "여객 육상운송용역 적격심사 추정가격 5억원 미만",
        ),
        lwlt_rate=Decimal("87.995"),
        base_rate=Decimal("0.91"),
        sample_count=55,
    ),
    EvaluationRule(
        rule_id="SERVC_QUAL_POST_20260526_ATTACH_04",
        service_type="SW_SME",
        table_name="소프트웨어용역(중소기업자간 경쟁제품 대상) 적격심사",
        description="소프트웨어용역(중소기업자간 경쟁제품 대상) 적격심사 추정가격 5억원 미만 / 5억원 이상",
        effective_date="2026-05-26",
        source="조달청 공고 제2026-260호 (2026-05-26 시행)",
        patterns=(
            "소프트웨어용역(중소기업자간 경쟁제품 대상) 적격심사 추정가격 5억원 미만",
            "소프트웨어용역(중소기업자간 경쟁제품 대상) 적격심사 추정가격 5억원 이상",
            "소프트웨어용역(중소기업자간 경쟁제품 대상) 적격심사 추정가격 5억원미만",
            "소프트웨어용역(중소기업자간 경쟁제품 대상) 적격심사 추정가격 5억원이상",
        ),
        lwlt_rate=Decimal("87.995"),
        base_rate=Decimal("0.91"),
        sample_count=33,
    ),
    EvaluationRule(
        rule_id="SERVC_QUAL_POST_20260526_ATTACH_05",
        service_type="SW_NON_SME",
        table_name="소프트웨어용역(중소기업자간 경쟁제품 비대상) 적격심사",
        description="소프트웨어용역(중소기업자간 경쟁제품 비대상) 추정가격 고시금액미만",
        effective_date="2026-05-26",
        source="조달청 일반용역 적격심사 세부기준 (2026-05-26 개정)",
        patterns=(
            "소프트웨어용역(중소기업자간 경쟁제품 비대상) 추정가격 고시금액미만",
            "소프트웨어용역(중소기업자간 경쟁제품 비대상) 추정가격 고시금액 미만",
            "소프트웨어용역(중소기업자간 경쟁제품 비대상) 적격심사 추정가격 고시금액미만",
            "소프트웨어용역(중소기업자간 경쟁제품 비대상) 적격심사 추정가격 고시금액 미만",
        ),
        lwlt_rate=Decimal("86.245"),
        base_rate=Decimal("0.90"),
        sample_count=13,
    ),
    EvaluationRule(
        rule_id="SERVC_QUAL_POST_20260526_ATTACH_06",
        service_type="ACADEMIC",
        table_name="학술연구용역 적격심사 (고시금액 미만)",
        description="학술연구용역 적격심사 추정가격 고시금액 미만",
        effective_date="2026-05-26",
        source="조달청 일반용역 적격심사 세부기준 (2026-05-26 개정)",
        patterns=(
            "학술연구용역 적격심사 추정가격 고시금액 미만",
            "학술연구용역 적격심사 추정가격 고시금액미만",
        ),
        lwlt_rate=Decimal("86.245"),
        base_rate=Decimal("0.90"),
        sample_count=77,
    ),
    EvaluationRule(
        rule_id="SERVC_QUAL_POST_20260526_ATTACH_07",
        service_type="ACADEMIC",
        table_name="학술연구용역 적격심사 (고시금액 이상)",
        description="학술연구용역 적격심사 추정가격 5억원 미만 고시금액 이상 / 5억원 이상",
        effective_date="2026-05-26",
        source="조달청 일반용역 적격심사 세부기준 (2026-05-26 개정)",
        patterns=(
            "학술연구용역 적격심사 추정가격 5억원 미만 고시금액 이상",
            "학술연구용역 적격심사 추정가격 5억원미만 고시금액이상",
            "학술연구용역 적격심사 추정가격 5억원미만-추정가격 고시금액이상",
            "학술연구용역 적격심사 추정가격 5억원 미만-추정가격 고시금액 이상",
            "학술연구용역 적격심사 추정가격 5억원 이상",
            "학술연구용역 적격심사 추정가격 5억원이상",
        ),
        lwlt_rate=Decimal("82.495"),
        base_rate=Decimal("0.90"),
        sample_count=17,
    ),
    EvaluationRule(
        rule_id="SERVC_QUAL_POST_20260526_ATTACH_08",
        service_type="WASTE",
        table_name="폐기물처리용역 적격심사 (고시금액 미만)",
        description="폐기물처리용역 적격심사 추정가격 고시금액미만",
        effective_date="2026-05-26",
        source="조달청 일반용역 적격심사 세부기준 (2026-05-26 개정)",
        patterns=(
            "폐기물처리용역 적격심사 추정가격 고시금액미만",
            "폐기물처리용역 적격심사 추정가격 고시금액 미만",
        ),
        lwlt_rate=Decimal("86.245"),
        base_rate=Decimal("0.90"),
        sample_count=92,
    ),
    EvaluationRule(
        rule_id="SERVC_QUAL_POST_20260526_ATTACH_09",
        service_type="WASTE",
        table_name="폐기물처리용역 적격심사 (고시금액 이상)",
        description="폐기물처리용역 적격심사 추정가격 5억원미만-추정가격 고시금액이상 / 5억원이상",
        effective_date="2026-05-26",
        source="조달청 일반용역 적격심사 세부기준 (2026-05-26 개정)",
        patterns=(
            "폐기물처리용역 적격심사 추정가격 5억원미만-추정가격 고시금액이상",
            "폐기물처리용역 적격심사 추정가격 5억원 미만-추정가격 고시금액 이상",
            "폐기물처리용역 적격심사 추정가격 5억원미만 고시금액이상",
            "폐기물처리용역 적격심사 추정가격 5억원 미만 고시금액 이상",
            "폐기물처리용역 적격심사 추정가격 5억원이상",
            "폐기물처리용역 적격심사 추정가격 5억원 이상",
        ),
        lwlt_rate=Decimal("82.495"),
        base_rate=Decimal("0.90"),
        sample_count=11,
    ),
    EvaluationRule(
        rule_id="SERVC_QUAL_POST_20260526_ATTACH_10",
        service_type="FREIGHT",
        table_name="화물 육상운송용역 적격심사 (고시금액 미만)",
        description="화물 육상운송용역 적격심사 추정가격 고시금액미만",
        effective_date="2026-05-26",
        source="조달청 일반용역 적격심사 세부기준 (2026-05-26 개정)",
        patterns=(
            "화물 육상운송용역 적격심사 추정가격 고시금액미만",
            "화물 육상운송용역 적격심사 추정가격 고시금액 미만",
        ),
        lwlt_rate=Decimal("86.245"),
        base_rate=Decimal("0.90"),
        sample_count=29,
    ),
    EvaluationRule(
        rule_id="SERVC_QUAL_POST_20260526_ATTACH_11",
        service_type="FREIGHT",
        table_name="화물 육상운송용역 적격심사 (고시금액 이상)",
        description="화물 육상운송용역 적격심사 추정가격 5억원미만-추정가격 고시금액이상 / 5억원이상",
        effective_date="2026-05-26",
        source="조달청 일반용역 적격심사 세부기준 (2026-05-26 개정)",
        patterns=(
            "화물 육상운송용역 적격심사 추정가격 5억원미만-추정가격 고시금액이상",
            "화물 육상운송용역 적격심사 추정가격 5억원 미만-추정가격 고시금액 이상",
            "화물 육상운송용역 적격심사 추정가격 5억원미만 고시금액이상",
            "화물 육상운송용역 적격심사 추정가격 5억원 미만 고시금액 이상",
            "화물 육상운송용역 적격심사 추정가격 5억원이상",
            "화물 육상운송용역 적격심사 추정가격 5억원 이상",
        ),
        lwlt_rate=Decimal("82.495"),
        base_rate=Decimal("0.90"),
        sample_count=31,
    ),
    EvaluationRule(
        rule_id="SERVC_QUAL_POST_20260526_ATTACH_12",
        service_type="GENERAL",
        table_name="추정가격 2억원 미만인 용역",
        description="추정가격 2억원 미만인 용역",
        effective_date="2026-05-26",
        source="조달청 일반용역 적격심사 세부기준 (2026-05-26 개정)",
        patterns=(
            "추정가격 2억원 미만인 용역",
            "추정가격 2억원미만인 용역",
            "추정가격 2억원 미만인용역",
            "추정가격 2억원미만인용역",
        ),
        lwlt_rate=Decimal("87.745"),
        base_rate=Decimal("0.90"),
        sample_count=480,
    ),
    EvaluationRule(
        rule_id="SERVC_QUAL_POST_20260526_ATTACH_13",
        service_type="GENERAL",
        table_name="추정가격 5억원 미만 2억원 이상인 용역",
        description="추정가격 5억원 미만 2억원 이상인 용역",
        effective_date="2026-05-26",
        source="조달청 일반용역 적격심사 세부기준 (2026-05-26 개정)",
        patterns=(
            "추정가격 5억원 미만 2억원 이상인 용역",
            "추정가격 5억원미만 2억원이상인 용역",
            "추정가격 5억원미만 2억원 이상인 용역",
            "추정가격 5억원 미만 2억원이상인 용역",
        ),
        lwlt_rate=Decimal("86.745"),
        base_rate=Decimal("0.90"),
        sample_count=249,
    ),
    EvaluationRule(
        rule_id="SERVC_QUAL_POST_20260526_ATTACH_14",
        service_type="GENERAL",
        table_name="추정가격 30억원 미만 15억원 이상인 용역",
        description="추정가격 30억원 미만 15억원 이상인 용역",
        effective_date="2026-05-26",
        source="조달청 일반용역 적격심사 세부기준 (2026-05-26 개정)",
        patterns=(
            "추정가격 30억원 미만 15억원 이상인 용역",
            "추정가격 30억원미만 15억원이상인 용역",
            "추정가격 30억원미만 15억원 이상인 용역",
            "추정가격 30억원 미만 15억원이상인 용역",
        ),
        lwlt_rate=Decimal("82.995"),
        base_rate=Decimal("0.90"),
        sample_count=18,
    ),
    # 개정 후 별표 7(수리ㆍ점검용역)·8(임대차)·9(수요기관 지정형). 제2026-260호 원문이
    # 고시금액 미만·이상 두 행으로 배점한도와 낙찰하한율을 나누므로 별표마다 두 규칙입니다.
    EvaluationRule(
        rule_id="SERVC_QUAL_POST_20260526_ATTACH_15",
        service_type="REPAIR_INSPECTION",
        table_name="수리ㆍ점검용역 적격심사 (고시금액 미만)",
        description="수리ㆍ점검용역 적격심사 추정가격 고시금액 미만",
        effective_date="2026-05-26",
        source="조달청 일반용역 적격심사 세부기준 제2026-260호(시행 2026-05-26) 별표 7",
        patterns=(
            "수리ㆍ점검용역 적격심사 고시금액 미만",
            "수리ㆍ점검용역 적격심사 추정가격 고시금액 미만",
        ),
        lwlt_rate=Decimal("86.245"),
        base_rate=Decimal("0.90"),
        sample_count=38,
    ),
    EvaluationRule(
        rule_id="SERVC_QUAL_POST_20260526_ATTACH_16",
        service_type="REPAIR_INSPECTION",
        table_name="수리ㆍ점검용역 적격심사 (고시금액 이상)",
        description="수리ㆍ점검용역 적격심사 추정가격 5억원 미만 고시금액 이상 / 5억원 이상",
        effective_date="2026-05-26",
        source="조달청 일반용역 적격심사 세부기준 제2026-260호(시행 2026-05-26) 별표 7",
        patterns=(
            "수리ㆍ점검용역 적격심사 5억원 미만 고시금액 이상",
            "수리ㆍ점검용역 적격심사 5억원 이상",
        ),
        lwlt_rate=Decimal("82.495"),
        base_rate=Decimal("0.90"),
        sample_count=22,
    ),
    EvaluationRule(
        rule_id="SERVC_QUAL_POST_20260526_ATTACH_17",
        service_type="LEASE",
        table_name="임대차 적격심사 (고시금액 미만)",
        description="임대차 적격심사 추정가격 고시금액 미만",
        effective_date="2026-05-26",
        source="조달청 일반용역 적격심사 세부기준 제2026-260호(시행 2026-05-26) 별표 8",
        patterns=("임대차 적격심사 추정가격 고시금액 미만",),
        lwlt_rate=Decimal("86.245"),
        base_rate=Decimal("0.90"),
        sample_count=76,
    ),
    EvaluationRule(
        rule_id="SERVC_QUAL_POST_20260526_ATTACH_18",
        service_type="LEASE",
        table_name="임대차 적격심사 (고시금액 이상)",
        description="임대차 적격심사 추정가격 고시금액 이상",
        effective_date="2026-05-26",
        source="조달청 일반용역 적격심사 세부기준 제2026-260호(시행 2026-05-26) 별표 8",
        patterns=("임대차 적격심사 추정가격 고시금액 이상",),
        lwlt_rate=Decimal("82.495"),
        base_rate=Decimal("0.90"),
        sample_count=22,
    ),
    EvaluationRule(
        rule_id="SERVC_QUAL_POST_20260526_ATTACH_19",
        service_type="DEMAND_AGENCY",
        table_name="수요기관 지정형 적격심사 (고시금액 미만)",
        description="수요기관 지정형 적격심사 추정가격 고시금액 미만",
        effective_date="2026-05-26",
        source="조달청 일반용역 적격심사 세부기준 제2026-260호(시행 2026-05-26) 별표 9",
        # 원문 낙찰방법명이 "수요기관 지정형 적격심사"와 "추정가격" 사이에 공백을 두 칸 둡니다.
        patterns=(
            "수요기관 지정형 적격심사  추정가격 고시금액 미만",
            "수요기관 지정형 적격심사 추정가격 고시금액 미만",
        ),
        lwlt_rate=Decimal("86.245"),
        base_rate=Decimal("0.90"),
        sample_count=38,
    ),
    EvaluationRule(
        rule_id="SERVC_QUAL_POST_20260526_ATTACH_20",
        service_type="DEMAND_AGENCY",
        table_name="수요기관 지정형 적격심사 (고시금액 이상)",
        description="수요기관 지정형 적격심사 추정가격 고시금액 이상",
        effective_date="2026-05-26",
        source="조달청 일반용역 적격심사 세부기준 제2026-260호(시행 2026-05-26) 별표 9",
        patterns=(
            "수요기관 지정형 적격심사  추정가격 고시금액 이상",
            "수요기관 지정형 적격심사 추정가격 고시금액 이상",
        ),
        lwlt_rate=Decimal("82.495"),
        base_rate=Decimal("0.90"),
        sample_count=11,
    ),
)

POST_20260526_RULES = _with_score_table(POST_20260526_RULES)

# 조달청 별표 3 SW 비대상의 '고시금액 이상' 열입니다. 배점한도 B 는 추정가격 5억원 경계
# (미만 70/이상 60), 계수 k 는 고시금액 이상 공통 2 라서, 고시금액 미만 열인 기존
# ATTACH_05(B 70·k 4·하한 86.245)와 값을 섞지 않도록 별도 보조 규칙으로 둡니다.
# 제2026-260호와 제2026-390호의 별표 3 값이 같아 한 규칙이 두 벌에 함께 쓰입니다.
# 표준 별표 20종의 선언 순서와 메타 목록 계약을 바꾸지 않도록 POST 벌에는 넣지 않고,
# 규칙 배분(_allocate_rules_for_announcement)에서만 합칩니다.
# 근거: docs/analysis/rule_not_found_32_source_20261106.md 2.2, 4.1
SW_NON_SME_NOTICE_ABOVE_RULES: tuple[EvaluationRule, ...] = (
    EvaluationRule(
        rule_id="SERVC_QUAL_POST_20260526_ATTACH_21",
        service_type="SW_NON_SME",
        table_name="소프트웨어용역(중소기업자간 경쟁제품 비대상) 적격심사 (고시금액 이상)",
        description=(
            "소프트웨어용역(중소기업자간 경쟁제품 비대상) 적격심사 "
            "추정가격 5억원 미만-추정가격 고시금액이상 / 5억원 이상"
        ),
        effective_date="2026-05-26",
        source="조달청 일반용역 적격심사 세부기준 (제2026-260호·제2026-390호 별표 3)",
        patterns=(
            "소프트웨어용역(중소기업자간 경쟁제품 비대상) 적격심사 추정가격 5억원 미만-추정가격 고시금액이상",
            "소프트웨어용역(중소기업자간 경쟁제품 비대상) 적격심사 추정가격 5억원 미만-추정가격 고시금액 이상",
            "소프트웨어용역(중소기업자간 경쟁제품 비대상) 적격심사 추정가격 5억원미만-추정가격 고시금액이상",
            "소프트웨어용역(중소기업자간 경쟁제품 비대상) 적격심사 추정가격 5억원미만-추정가격 고시금액 이상",
            "소프트웨어용역(중소기업자간 경쟁제품 비대상) 적격심사 추정가격 5억원 이상",
            "소프트웨어용역(중소기업자간 경쟁제품 비대상) 적격심사 추정가격 5억원이상",
        ),
        lwlt_rate=Decimal("82.495"),
        base_rate=Decimal("0.90"),
        sample_count=11,
        max_price_score_by_500m=(Decimal("70"), Decimal("60")),
        multiplier=Decimal("2"),
        pass_threshold=Decimal("85"),
        score_table_source=(
            "docs/analysis/rule_not_found_32_source_20261106.md:2.2,4.1 "
            f"(별표3 SW 비대상 고시금액 이상: k=2 고정·T=85; {_SCORE_NOTE_B_SPLIT})"
        ),
    ),
)

# 2026-07-27 개정 후 일반용역 적격심사 별표 1~9 (조달청 공고 제2026-390호).
# 여객 육상운송용역(ATTACH_03)과 소프트웨어용역 중소기업자간 경쟁제품 대상(ATTACH_04)만
# 기준비율과 낙찰하한율이 오르고, 나머지 18종은 제2026-260호 벌의 같은 객체를 재사용합니다.
# 별표 7~9 는 원문 두 판의 값이 같아 260호 객체를 그대로 씁니다.
POST_20260727_RULES: tuple[EvaluationRule, ...] = (
    POST_20260526_RULES[0],
    POST_20260526_RULES[1],
    replace(
        POST_20260526_RULES[2],
        rule_id="SERVC_QUAL_POST_20260727_ATTACH_03",
        effective_date="2026-07-27",
        source="조달청 공고 제2026-390호 (2026-07-27 시행)",
        lwlt_rate=Decimal("89.995"),
        base_rate=Decimal("0.93"),
    ),
    replace(
        POST_20260526_RULES[3],
        rule_id="SERVC_QUAL_POST_20260727_ATTACH_04",
        effective_date="2026-07-27",
        source="조달청 공고 제2026-390호 (2026-07-27 시행)",
        lwlt_rate=Decimal("89.995"),
        base_rate=Decimal("0.93"),
    ),
    *POST_20260526_RULES[4:],
)

# 제2026-390호 별표 5 에는 제2026-260호에 없던 '추정가격 5억원이상' 열이 있습니다(배점한도
# 60, 계수 4, 기준비율 93:100, 통과점수 88, 낙찰하한율 89.995%). 260호 규칙에는 이 표기를
# 넣지 않아야 하므로 390판 전용 보조 규칙으로 두고, 390판 규칙 배분에서만 합칩니다.
# 표준 별표 20종의 선언 순서와 메타 목록 계약을 바꾸지 않기 위한 분리입니다.
# 근거: docs/analysis/rule_not_found_32_source_20261106.md 2.3, 4.1, 4.2
PASSENGER_NOTICE_ABOVE_RULES: tuple[EvaluationRule, ...] = (
    EvaluationRule(
        rule_id="SERVC_QUAL_POST_20260727_ATTACH_03_HIGH",
        service_type="PASSENGER_TRANSPORT",
        table_name="여객 육상운송용역 적격심사 (추정가격 5억원 이상)",
        description="여객 육상운송용역 적격심사 추정가격 5억원이상",
        effective_date="2026-07-27",
        source="조달청 공고 제2026-390호 (2026-07-27 시행) 별표 5",
        patterns=(
            "여객 육상운송용역 적격심사 추정가격 5억원이상",
            "여객 육상운송용역 적격심사 추정가격 5억원 이상",
        ),
        lwlt_rate=Decimal("89.995"),
        base_rate=Decimal("0.93"),
        sample_count=4,
        max_price_score=Decimal("60"),
        multiplier=Decimal("4"),
        pass_threshold=Decimal("88"),
        score_table_source=(
            "docs/analysis/rule_not_found_32_source_20261106.md:2.3,4.1,4.2 "
            "(제2026-390호 별표5 여객 5억원이상: B=60·k=4·T=88·기준비율 93:100)"
        ),
    ),
)

# 기술용역은 식별 문자열별 고정 규칙으로 환원하지 않고 공고 하한율을 쓰며,
# 가격배점표는 조달청 기술용역 적격심사 세부기준 별표1 의 추정가격 구간별 값을 선언합니다.
# 값의 정본: data/reference/pps_tech_lwlt_pre_20260526.yaml
#  - 개정 전: revisions[notice_key=2025-6352,2026-654].attachments[별표 1].bands
#    (조달청지침 제6352호 시행 2025-09-01, 제654호 시행 2026-01-26)
#  - 현행: boundary_reference (조달청지침 제5283호 시행 2026-05-26)
# 고시금액 경계는 연도별 국가계약 고시금액이라 선언값은 2026년 값으로 두고,
# resolve_score_params 가 공고일 연도 값으로 바꿔 씁니다.
_SERVC_TECH_SCORE_YAML = "data/reference/pps_tech_lwlt_pre_20260526.yaml"
_SERVC_TECH_NOTICE_BOUNDARY_LABEL = "추정가격이 고시금액 미만인 용역"
# 기술용역 적격심사는 사업수행능력평가 등 비가격 점수를 공고마다 평가합니다. 일반용역
# 정량 배점표(REGISTRY)나 기관 원문 미반영(AGENCY_DOCUMENT_NOT_LOADED)과 달리, 이 근거는
# 공고별 사용자 입력만 비가격 점수로 씁니다.
QUANT_BASIS_TECH_USER_INPUT = "TECH_USER_INPUT"
_SERVC_TECH_FLAT_NOTE = "평탄 비율은 평탄 구간 데이터 미등록으로 계산에 넣지 않습니다."
_SERVC_TECH_PRE_SCORE_SOURCE = (
    f"{_SERVC_TECH_SCORE_YAML} revisions[notice_key=2025-6352,2026-654]"
    ".attachments[별표 1].bands (조달청지침 제6352호 시행 2025-09-01·"
    "제654호 시행 2026-01-26; 직전 판 제8983호 시행 2022-11-01 값과 같음. "
    "기준비율 88, 평탄 비율 96/90.5/89.25/88.25. "
    f"{_SERVC_TECH_FLAT_NOTE})"
)
_SERVC_TECH_POST_SCORE_SOURCE = (
    f"{_SERVC_TECH_SCORE_YAML} boundary_reference (조달청지침 제5283호 시행 2026-05-26; "
    "기준비율 90, 평탄 비율 98/92.5/91.25/90.25, B·k·T 는 개정 전과 같음. "
    f"{_SERVC_TECH_FLAT_NOTE})"
)


def _servc_tech_band_source(base_source: str, band_no: int, label: str, b: str, k: str) -> str:
    """기술용역 별표1 한 구간의 출처 문자열을 만듭니다."""
    return f"{base_source} bands[{band_no}] '{label}': B={b}, k={k}"


def _servc_tech_price_bands(base_rate: str, base_source: str) -> tuple[PriceBand, ...]:
    """기술용역 별표1 의 추정가격 4구간 B·k 를 선언합니다.

    구간은 추정가격 오름차순입니다. 첫 구간의 상한은 고시금액이며 선언값은 2026년
    고시금액입니다. resolve_score_params 가 공고일 연도 값으로 바꿔 씁니다.
    """
    band_rows = (
        (
            4,
            Decimal(str(notice_amount_for_year(2026))),
            "90",
            "20",
            _SERVC_TECH_NOTICE_BOUNDARY_LABEL,
        ),
        (3, Decimal("500000000"), "70", "4", "추정가격이 5억원 미만 고시금액 이상인 용역"),
        (2, Decimal("1000000000"), "50", "2", "추정가격이 10억원 미만 5억원 이상인 용역"),
        (1, None, "30", "1", "추정가격이 10억원 이상인 용역"),
    )
    return tuple(
        PriceBand(
            upper_bound=upper_bound,
            max_price_score=Decimal(b),
            multiplier=Decimal(k),
            base_rate=Decimal(base_rate),
            label=label,
            source=_servc_tech_band_source(base_source, band_no, label, b, k),
        )
        for band_no, upper_bound, b, k, label in band_rows
    )


def _servc_tech_threshold_bands(base_source: str) -> tuple[ThresholdBand, ...]:
    """기술용역 별표1 의 적격통과점수 T 2구간을 선언합니다."""
    source = (
        f"{base_source} bands[].score_tiers[].pass_score "
        "(제4조 제1항: 추정가격 10억원 이상 92점, 10억원 미만 95점)"
    )
    return (
        ThresholdBand(
            upper_bound=Decimal("1000000000"),
            pass_threshold=Decimal("95"),
            label="추정가격이 10억원 미만인 용역",
            source=source,
        ),
        ThresholdBand(
            upper_bound=None,
            pass_threshold=Decimal("92"),
            label="추정가격이 10억원 이상인 용역",
            source=source,
        ),
    )


_STATIC_NOTICE_AMOUNT = Decimal("230000000")
_LEGACY_NOTICE_BOUNDARY_MARKER = "고시금액"
_LEGACY_NOTICE_BOUNDARY_START_YEAR = 2027


def _announcement_year(value: date | datetime | str | None) -> int | None:
    try:
        if isinstance(value, (date, datetime)):
            return value.year
        if value:
            return date.fromisoformat(str(value)[:10]).year
    except ValueError:
        pass
    return None


def _uses_static_notice_boundary(band: PriceBand | ThresholdBand) -> bool:
    return band.upper_bound == _STATIC_NOTICE_AMOUNT and _LEGACY_NOTICE_BOUNDARY_MARKER in (
        band.label or ""
    )


def _legacy_price_bands_for_year(
    bands: tuple[PriceBand, ...], year: int | None
) -> tuple[PriceBand, ...]:
    if year is None or year < _LEGACY_NOTICE_BOUNDARY_START_YEAR:
        return bands
    notice_amount = Decimal(str(notice_amount_for_year(year)))
    return tuple(
        replace(band, upper_bound=notice_amount) if _uses_static_notice_boundary(band) else band
        for band in bands
    )


def _legacy_threshold_bands_for_year(
    bands: tuple[ThresholdBand, ...], year: int | None
) -> tuple[ThresholdBand, ...]:
    if year is None or year < _LEGACY_NOTICE_BOUNDARY_START_YEAR:
        return bands
    notice_amount = Decimal(str(notice_amount_for_year(year)))
    return tuple(
        replace(band, upper_bound=notice_amount) if _uses_static_notice_boundary(band) else band
        for band in bands
    )


def _boundary_label_for_announcement(rule: EvaluationRule) -> str | None:
    """고시금액 경계를 공고일 연도 값으로 바꿀 규칙이면 그 구간 라벨을 돌려줍니다.

    기술용역 별표1 은 고시금액 경계 라벨이 따로 있고, 건설엔지니어링 규칙은 첫 구간
    라벨(별표1 ① 고시금액 미만)이 그 경계입니다. 그 밖의 규칙은 None 이라 종전 동작을
    그대로 유지합니다.
    """
    if rule.rule_id in SERVC_TECH_QUAL_RULE_IDS:
        return _SERVC_TECH_NOTICE_BOUNDARY_LABEL
    if rule.rule_id in CE_QUAL_NOTICE_AMOUNT_RULE_IDS:
        return CE_QUAL_NOTICE_BOUNDARY_LABEL
    return None


def _price_bands_for_announcement(rule: EvaluationRule, year: int | None) -> tuple[PriceBand, ...]:
    """고시금액 경계가 있는 규칙의 그 구간 상한을 공고일 연도 값으로 바꿉니다."""
    bands = rule.price_bands or ()
    label = _boundary_label_for_announcement(rule)
    if year is None:
        return bands
    if label is None:
        return _legacy_price_bands_for_year(bands, year)
    notice_amount = Decimal(str(notice_amount_for_year(year)))
    return tuple(
        replace(band, upper_bound=notice_amount) if band.label == label else band for band in bands
    )


def _threshold_bands_for_announcement(
    rule: EvaluationRule, year: int | None
) -> tuple[ThresholdBand, ...]:
    """통과점수 구간도 고시금액 경계를 공고일 연도 값으로 맞춥니다."""
    bands = rule.threshold_bands or ()
    label = _boundary_label_for_announcement(rule)
    if year is None:
        return bands
    if label is None:
        return _legacy_threshold_bands_for_year(bands, year)
    notice_amount = Decimal(str(notice_amount_for_year(year)))
    return tuple(
        replace(band, upper_bound=notice_amount) if band.label == label else band for band in bands
    )


SERVC_TECH_QUAL_ANNOUNCEMENT_LWLT = EvaluationRule(
    rule_id="SERVC_TECH_QUAL_ANNOUNCEMENT_LWLT",
    service_type="TECH",
    table_name="기술용역 적격심사",
    description="기술용역 적격심사 공고 하한율",
    effective_date="2026-05-26",
    source="공고별 sucsfbidLwltRate",
    patterns=(),
    lwlt_rate=None,
    base_rate=Decimal("0.90"),
    price_bands=_servc_tech_price_bands("0.90", _SERVC_TECH_POST_SCORE_SOURCE),
    threshold_bands=_servc_tech_threshold_bands(_SERVC_TECH_POST_SCORE_SOURCE),
    quant_basis=QUANT_BASIS_TECH_USER_INPUT,
    score_table_source=_SERVC_TECH_POST_SCORE_SOURCE,
)

# 2026-05-26 시행 전(2022-11-01 ~ 2026-05-25) 공고에 쓰는 기술용역 별표1 입니다.
# 제8983호(시행 2022-11-01)·제6352호(시행 2025-09-01)·제654호(시행 2026-01-26)의
# 별표1 기준비율이 88/100 으로 같아 한 객체로 묶었고, 공고 하한율만 쓰는 성격은 현행과 같습니다.
SERVC_TECH_QUAL_ANNOUNCEMENT_LWLT_PRE_20260526 = replace(
    SERVC_TECH_QUAL_ANNOUNCEMENT_LWLT,
    rule_id="SERVC_TECH_QUAL_ANNOUNCEMENT_LWLT_PRE_20260526",
    table_name="기술용역 적격심사 (개정 전)",
    effective_date="2022-11-01",
    source=(
        "조달청 기술용역 적격심사 세부기준 제8983호(시행 2022-11-01)·"
        "제6352호(시행 2025-09-01)·제654호(시행 2026-01-26), 공고별 sucsfbidLwltRate"
    ),
    base_rate=Decimal("0.88"),
    price_bands=_servc_tech_price_bands("0.88", _SERVC_TECH_PRE_SCORE_SOURCE),
    threshold_bands=_servc_tech_threshold_bands(_SERVC_TECH_PRE_SCORE_SOURCE),
    score_table_source=_SERVC_TECH_PRE_SCORE_SOURCE,
)

# 행안부 예규 「지방자치단체 입찰시 낙찰자 결정기준」 제2장의2 기술·학술연구 용역
# 적격심사 세부기준 [별표 1]~[별표 3] 의 가격 배점표입니다. 공고의
# sucsfbidMthdAppStd 가 이 예규를 지목한 기술용역 공고는 조달청 별표1(기준비율 90,
# 고시금액 경계 4구간)이 아니라 예규 별표(기준비율 88, 고시금액 경계 없음)로 계산합니다.
# 예규 별표는 조달청 별표의 복사본이 아니어서 구간 경계·배점한도·평점계수가 다릅니다.
# 원문: data/sources/qualification/files/mois/fbe9a0b783c6_mois373_body.txt
# (행정안전부 예규 제373호, 시행 2026-07-01). 제325호(시행 2025-07-01)·제393호
# (시행 2026-11-02)도 같은 값을 인쇄해 한 벌로 둡니다.
_MOIS_TECH_SOURCE_PATH = "data/sources/qualification/files/mois/fbe9a0b783c6_mois373_body.txt"
_MOIS_TECH_PASS_THRESHOLD = (
    f"{_MOIS_TECH_SOURCE_PATH}:7273 (제5절 낙찰자 결정 1: 기술용역은 추정가격 10억원 "
    "이상 92점, 10억원 미만 95점 이상)"
)


def _mois_tech_source(annex: str, rows: str) -> str:
    """예규 별표 하나의 출처 문자열을 만듭니다."""
    return (
        "행정안전부 예규 「지방자치단체 입찰시 낙찰자 결정기준」 [시행 2026. 7. 1.]"
        f"[행정안전부 예규 제373호] 제2장의2 {annex} {rows}; {_MOIS_TECH_PASS_THRESHOLD}"
    )


_MOIS_TECH_ANNEX_01_SOURCE = _mois_tech_source(
    "[별표 1] 기술 관련법령에 따라 사업수행능력평가(P.Q)를 하는 기술용역 평가기준",
    f"({_MOIS_TECH_SOURCE_PATH}:7281-7282) 입찰가격 "
    "10억원 이상 7481-7494(평점 = 30 - |88 - 입찰가격/예정가격x100|, 96% 이상 22점), "
    "10억원 미만 5억원 이상 7505,7556,7569(평점 = 50 - 2x|…|, 90.5% 이상 45점), "
    "5억원 미만 7591,7634,7647(평점 = 60 - 4x|…|, 89.25% 이상 55점)",
)
_MOIS_TECH_ANNEX_02_SOURCE = _mois_tech_source(
    "[별표 2] 사업수행능력 평가(P.Q)를 하지 않는 기술용역 평가기준",
    f"({_MOIS_TECH_SOURCE_PATH}:7674-7675) 입찰가격 "
    "10억원 이상 7677,7895-7908(평점 = 30 - |…|, 96% 이상 22점), "
    "10억원 미만 5억원 이상 7915,8100-8113(평점 = 50 - 2x|…|, 90.5% 이상 45점), "
    "5억원 미만 2억원 이상 8123,8308-8321(평점 = 50 - 4x|…|, 89.25% 이상 45점), "
    "2억원 미만 1억원 이상 8327,8500-8513(평점 = 80 - 20x|…|, 88.25% 이상 75점), "
    "1억원 미만 8521,8660-8673(평점 = 90 - 20x|…|, 88.25% 이상 85점)",
)
_MOIS_TECH_ANNEX_03_SOURCE = _mois_tech_source(
    "[별표 3] 사업수행능력평가(P.Q) 대상이 아닌 재난복구 기술용역 평가기준",
    f"({_MOIS_TECH_SOURCE_PATH}:8681-8682) 입찰가격 "
    "1억원 이상 8684,8826-8839(평점 = 90 - 20x|…|, 88.25% 이상 85점), "
    "1억원 미만 8861,9021-9034(평점 = 90 - 20x|…|, 88.25% 이상 85점)",
)


def _mois_tech_price_bands(
    rows: tuple[tuple[str | None, str, str, str, str], ...],
    source: str,
) -> tuple[PriceBand, ...]:
    """예규 기술용역 별표의 추정가격 구간 B·k 를 선언합니다.

    rows 는 (추정가격 상한, B, k, 구간 이름, 원문 줄) 이고 추정가격 오름차순입니다.
    예규 별표는 고시금액 경계를 쓰지 않으므로 상한은 금액으로만 적고, 상한이 없는
    마지막 구간은 None 입니다.
    """
    return tuple(
        PriceBand(
            upper_bound=Decimal(upper_bound) if upper_bound is not None else None,
            max_price_score=Decimal(max_price_score),
            multiplier=Decimal(multiplier),
            base_rate=Decimal("0.88"),
            label=label,
            source=f"{source} {row_source}",
        )
        for upper_bound, max_price_score, multiplier, label, row_source in rows
    )


MOIS_TECH_LOCAL_ANNEX_01 = EvaluationRule(
    rule_id="SERVC_TECH_QUAL_MOIS_LOCAL_ATTACH_01",
    service_type="TECH",
    table_name="행안부 예규 제2장의2 [별표 1] P.Q 대상 기술용역",
    description="P.Q 대상 기술용역 평가기준 (행안부 예규 제2장의2 [별표 1])",
    effective_date="2025-07-01",
    source=(
        "행정안전부 예규 제325호(시행 2025-07-01)·제373호(시행 2026-07-01) "
        "제2장의2 [별표 1] P.Q 대상 기술용역 평가기준"
    ),
    patterns=(),
    lwlt_rate=None,
    base_rate=Decimal("0.88"),
    price_bands=_mois_tech_price_bands(
        (
            ("500000000", "60", "4", "추정가격이 5억원 미만인 용역", "7591,7634,7647"),
            (
                "1000000000",
                "50",
                "2",
                "추정가격이 10억원 미만 5억원 이상인 용역",
                "7505,7556,7569",
            ),
            (None, "30", "1", "추정가격이 10억원 이상인 용역", "7284,7481-7494"),
        ),
        _MOIS_TECH_ANNEX_01_SOURCE,
    ),
    threshold_bands=(
        ThresholdBand(
            upper_bound=Decimal("1000000000"),
            pass_threshold=Decimal("95"),
            label="추정가격이 10억원 미만인 용역",
            source=_MOIS_TECH_PASS_THRESHOLD,
        ),
        ThresholdBand(
            upper_bound=None,
            pass_threshold=Decimal("92"),
            label="추정가격이 10억원 이상인 용역",
            source=_MOIS_TECH_PASS_THRESHOLD,
        ),
    ),
    quant_basis=QUANT_BASIS_TECH_USER_INPUT,
    score_table_source=_MOIS_TECH_ANNEX_01_SOURCE,
)

MOIS_TECH_LOCAL_ANNEX_02 = EvaluationRule(
    rule_id="SERVC_TECH_QUAL_MOIS_LOCAL_ATTACH_02",
    service_type="TECH",
    table_name="행안부 예규 제2장의2 [별표 2] P.Q 비대상 기술용역",
    description="P.Q 비대상 기술용역 평가기준 (행안부 예규 제2장의2 [별표 2])",
    effective_date="2025-07-01",
    source=(
        "행정안전부 예규 제325호(시행 2025-07-01)·제373호(시행 2026-07-01) "
        "제2장의2 [별표 2] P.Q 비대상 기술용역 평가기준"
    ),
    patterns=(),
    lwlt_rate=None,
    base_rate=Decimal("0.88"),
    price_bands=_mois_tech_price_bands(
        (
            ("100000000", "90", "20", "추정가격이 1억원 미만인 용역", "8521,8660-8673"),
            (
                "200000000",
                "80",
                "20",
                "추정가격이 2억원 미만 1억원 이상인 용역",
                "8327,8500-8513",
            ),
            (
                "500000000",
                "50",
                "4",
                "추정가격이 5억원 미만 2억원 이상인 용역",
                "8123,8308-8321",
            ),
            (
                "1000000000",
                "50",
                "2",
                "추정가격이 10억원 미만 5억원 이상인 용역",
                "7915,8100-8113",
            ),
            (None, "30", "1", "추정가격이 10억원 이상인 용역", "7677,7895-7908"),
        ),
        _MOIS_TECH_ANNEX_02_SOURCE,
    ),
    threshold_bands=(
        ThresholdBand(
            upper_bound=Decimal("1000000000"),
            pass_threshold=Decimal("95"),
            label="추정가격이 10억원 미만인 용역",
            source=_MOIS_TECH_PASS_THRESHOLD,
        ),
        ThresholdBand(
            upper_bound=None,
            pass_threshold=Decimal("92"),
            label="추정가격이 10억원 이상인 용역",
            source=_MOIS_TECH_PASS_THRESHOLD,
        ),
    ),
    quant_basis=QUANT_BASIS_TECH_USER_INPUT,
    score_table_source=_MOIS_TECH_ANNEX_02_SOURCE,
)

MOIS_TECH_LOCAL_ANNEX_03 = EvaluationRule(
    rule_id="SERVC_TECH_QUAL_MOIS_LOCAL_ATTACH_03",
    service_type="TECH",
    table_name="행안부 예규 제2장의2 [별표 3] 재난복구 기술용역",
    description="재난복구 기술용역 평가기준 (행안부 예규 제2장의2 [별표 3])",
    effective_date="2025-07-01",
    source=(
        "행정안전부 예규 제325호(시행 2025-07-01)·제373호(시행 2026-07-01) "
        "제2장의2 [별표 3] 재난복구 기술용역 평가기준"
    ),
    patterns=(),
    lwlt_rate=None,
    base_rate=Decimal("0.88"),
    price_bands=_mois_tech_price_bands(
        (
            (
                None,
                "90",
                "20",
                "추정가격이 1억원 미만·1억원 이상인 용역",
                "8684,8826-8839,9021-9034",
            ),
        ),
        _MOIS_TECH_ANNEX_03_SOURCE,
    ),
    threshold_bands=(
        ThresholdBand(
            upper_bound=Decimal("1000000000"),
            pass_threshold=Decimal("95"),
            label="추정가격이 10억원 미만인 용역",
            source=_MOIS_TECH_PASS_THRESHOLD,
        ),
        ThresholdBand(
            upper_bound=None,
            pass_threshold=Decimal("92"),
            label="추정가격이 10억원 이상인 용역",
            source=_MOIS_TECH_PASS_THRESHOLD,
        ),
    ),
    quant_basis=QUANT_BASIS_TECH_USER_INPUT,
    score_table_source=_MOIS_TECH_ANNEX_03_SOURCE,
)

MOIS_TECH_LOCAL_ANNEX_RULES = (
    MOIS_TECH_LOCAL_ANNEX_01,
    MOIS_TECH_LOCAL_ANNEX_02,
    MOIS_TECH_LOCAL_ANNEX_03,
)

# 낙찰방법명에 적힌 P.Q 수행 여부로 고르는 예규 별표입니다. 예규는 별표1(사업수행능력
# 평가(P.Q)를 하는 기술용역), 별표2(P.Q 를 하지 않는 기술용역), 별표3(재난복구)으로
# 유형을 먼저 가르고 그 안에서 추정가격 구간을 나눕니다. 조달청 별표1처럼 한 별표의
# 추정가격 4구간으로 유형을 가르지 않습니다.
# 별표 제목 원문: 별표1 7281-7282, 별표2 7674-7675, 별표3 8681-8682.
_MOIS_TECH_ANNEX_NON_PQ_MARKER = "P.Q비대상"
_MOIS_TECH_ANNEX_NON_PQ_SPACED_MARKER = "P.Q 비대상"
_MOIS_TECH_ANNEX_DISASTER_MARKER = "재난복구"


def select_mois_tech_annex_rule(
    method_name: str | None, raw_data: dict[str, Any] | None = None
) -> EvaluationRule | None:
    """낙찰방법명의 유형 표기로 예규 별표1~3 중 하나를 고릅니다.

    'P.Q 비대상' 표기는 별표2, '재난복구' 표기는 별표3, 그 밖에 'P.Q' 표기가 있으면
    별표1 입니다. 유형 표기가 없는 낙찰방법명(건설사업관리·설계 등)은 나라장터의
    사업수행능력평가 여부(pqEvalYn)로 가릅니다. 별표1 제목이 '기술 관련법령에 따라
    사업수행능력평가(P.Q)를 하는 기술용역 평가기준'(:7281-7282)이고 별표2 제목이
    '사업수행능력 평가(P.Q)를 하지 않는 기술용역 평가기준'(:7674-7675)이라, pqEvalYn=Y
    는 별표1, N 은 별표2 로 확정합니다. 두 표기 모두 없으면 None 을 돌려주며, 호출부는
    조달청 현행 규칙을 그대로 둡니다.
    """
    name = method_name or ""
    if _MOIS_TECH_ANNEX_DISASTER_MARKER in name:
        return MOIS_TECH_LOCAL_ANNEX_03
    if _MOIS_TECH_ANNEX_NON_PQ_MARKER in name or _MOIS_TECH_ANNEX_NON_PQ_SPACED_MARKER in name:
        return MOIS_TECH_LOCAL_ANNEX_02
    if "P.Q" in name:
        return MOIS_TECH_LOCAL_ANNEX_01
    pq_eval = str((raw_data or {}).get("pqEvalYn") or "").strip().upper()
    if pq_eval == "Y":
        return MOIS_TECH_LOCAL_ANNEX_01
    if pq_eval == "N":
        return MOIS_TECH_LOCAL_ANNEX_02
    return None


# 현행·구판 두 기술용역 규칙 ID 를 함께 담는 비교용 집합입니다. 예규 전용 규칙도 같은
# 기술용역 규칙이라 시·도·기관 규칙 후보를 만들지 않도록 함께 담습니다.
SERVC_TECH_QUAL_RULE_IDS = frozenset(
    {
        SERVC_TECH_QUAL_ANNOUNCEMENT_LWLT.rule_id,
        SERVC_TECH_QUAL_ANNOUNCEMENT_LWLT_PRE_20260526.rule_id,
        *(rule.rule_id for rule in MOIS_TECH_LOCAL_ANNEX_RULES),
    }
)

# 공고의 낙찰방법 적용 기준(sucsfbidMthdAppStd)이 행안부 예규 「지방자치단체 입찰시
# 낙찰자 결정기준」을 지목하면, 조달청 현행 판본의 기준비율(90/100) 대신 예규의 88/100 을
# 씁니다. 근거: data/sources/qualification/files/mois/fbe9a0b783c6_mois373_body.txt
# 7484~7493, 8501~8513, 7636행.
MOIS_BIDDER_DECISION_STANDARD_MARKER = "지방자치단체입찰시낙찰자결정기준"
MOIS_TECH_BASE_RATE_WARNING = (
    "공고가 지방자치단체 입찰시 낙찰자 결정기준을 명시해 행안부 예규의 "
    "기준비율 88/100을 적용했습니다."
)
MOIS_TECH_ANNEX_UNRESOLVED_WARNING = (
    "낙찰방법명과 공고의 사업수행능력평가 여부(pqEvalYn) 어디에도 P.Q 수행 표기가 없어 "
    "행안부 예규 별표 1~3 중 어느 별표인지 확정하지 못했습니다. 기준비율만 예규 값 "
    "88/100 을 적용하고 배점한도·평점계수·구간 경계는 조달청 별표1 값을 그대로 씁니다."
)

# 수요기관 자체 기술용역 적격심사 세부기준을 명시한 공고는 해당 판본의 기준비율을 씁니다.
# 한국지역난방공사 2026-01-01 판 기준비율 88/100:
# data/sources/qualification/files/kdhc/5511b7e2c6e6_기술용역적격심사세부기준(개정전문)(2026.01.01).lines.txt:75
# 2026-08-18 판은 90/100(:78)이라 현행 규칙 값과 같아 바꾸지 않습니다.
# 인천국제공항공사 재무처-8933호 기준비율 88/100:
# data/sources/qualification/files/iiac/9ae88bc02e11_기술용역적격심사세부기준(재무처-8933).lines.txt:64
KDHC_TECH_APP_STD_MARKER = "한국지역난방공사기술용역적격심사세부기준"
IIAC_TECH_APP_STD_MARKER = "인천국제공항공사기술용역적격심사세부기준"
KDHC_TECH_20260101_EFFECTIVE_DATE = date(2026, 1, 1)
KDHC_TECH_20260818_EFFECTIVE_DATE = date(2026, 8, 18)
IIAC_TECH_20230724_EFFECTIVE_DATE = date(2023, 7, 24)
INST_TECH_BASE_RATE_WARNING = (
    "공고가 수요기관 자체 기술용역 적격심사 세부기준을 명시해 해당 판본의 "
    "기준비율 88/100을 적용했습니다."
)

# 환경부고시 「건설폐기물처리용역 적격업체 평가기준」 [별표] 제1~4호.
# 낙찰방법명에 추정가격 띠만 적힌 폐기물처리용역 적격심사 공고가 이 기준으로 계산되게 합니다.
# 값은 환경부고시 제2024-287호(시행 2025-01-02)·제2025-165호(시행 2025-10-07) 원문에서
# 확정했습니다. 두 판의 배점한도·계수·기준비율·통과점수·낙찰하한율이 같아 한 벌로 둡니다.
# 기준비율 88/100: data/sources/qualification/files/me/ad08e6bf33bf_me_byl1_text.txt:55-58
_MOE_CDW_SOURCE = (
    "환경부고시 「건설폐기물처리용역 적격업체 평가기준」 제2024-287호(시행 2025-01-02)·"
    "제2025-165호(시행 2025-10-07) [별표] 평가항목 및 배점기준 제1~4호"
)
MOE_CDW_RULES: tuple[EvaluationRule, ...] = (
    EvaluationRule(
        rule_id="SERVC_QUAL_MOE_CDW_ATTACH_04",
        service_type="WASTE_MOE",
        table_name="건설폐기물처리용역 적격업체 평가기준 제4호 (2억원 미만)",
        description="추정가격 2억원 미만인 용역",
        effective_date="2025-01-02",
        source=_MOE_CDW_SOURCE,
        patterns=(
            "추정가격 2억원 미만인 용역",
            "추정가격 2억원미만인 용역",
            "추정가격 2억 미만인 용역",
            "추정가격 2억미만인 용역",
        ),
        lwlt_rate=Decimal("87.745"),
        base_rate=Decimal("0.88"),
        max_price_score=Decimal("70"),
        multiplier=Decimal("20"),
        pass_threshold=Decimal("95"),
        score_table_source=_MOE_CDW_SOURCE + " (제4호: B=70, k=20, T=95, 기준비율 88%)",
    ),
    EvaluationRule(
        rule_id="SERVC_QUAL_MOE_CDW_ATTACH_03",
        service_type="WASTE_MOE",
        table_name="건설폐기물처리용역 적격업체 평가기준 제3호 (5억 미만 2억 이상)",
        description="추정가격 5억원 미만 2억원 이상인 용역",
        effective_date="2025-01-02",
        source=_MOE_CDW_SOURCE,
        patterns=(
            "추정가격 5억원 미만 2억원 이상인 용역",
            "추정가격 5억원미만 2억원이상인 용역",
            "추정가격 5억원미만 2억원 이상인 용역",
            "추정가격 5억원 미만 2억원이상인 용역",
        ),
        lwlt_rate=Decimal("86.745"),
        base_rate=Decimal("0.88"),
        max_price_score=Decimal("60"),
        multiplier=Decimal("4"),
        pass_threshold=Decimal("95"),
        score_table_source=_MOE_CDW_SOURCE + " (제3호: B=60, k=4, T=95, 기준비율 88%)",
    ),
    EvaluationRule(
        rule_id="SERVC_QUAL_MOE_CDW_ATTACH_02",
        service_type="WASTE_MOE",
        table_name="건설폐기물처리용역 적격업체 평가기준 제2호 (15억 미만 5억 이상)",
        description="추정가격 15억원 미만 5억원 이상인 용역",
        effective_date="2025-01-02",
        source=_MOE_CDW_SOURCE,
        patterns=(
            "추정가격 15억원 미만 5억원 이상인 용역",
            "추정가격 15억원미만 5억원이상인 용역",
            "추정가격 15억원미만 5억원 이상인 용역",
            "추정가격 15억원 미만 5억원이상인 용역",
        ),
        lwlt_rate=Decimal("85.495"),
        base_rate=Decimal("0.88"),
        max_price_score=Decimal("50"),
        multiplier=Decimal("2"),
        pass_threshold=Decimal("95"),
        score_table_source=_MOE_CDW_SOURCE + " (제2호: B=50, k=2, T=95, 기준비율 88%)",
    ),
    EvaluationRule(
        rule_id="SERVC_QUAL_MOE_CDW_ATTACH_04A",
        service_type="WASTE_MOE",
        table_name="건설폐기물처리용역 적격업체 평가기준 제1호 (30억 미만 15억 이상)",
        description="추정가격 30억원 미만 15억원 이상인 용역",
        effective_date="2025-01-02",
        source=_MOE_CDW_SOURCE,
        patterns=(
            "추정가격 30억원 미만 15억원 이상인 용역",
            "추정가격 30억원미만 15억원이상인 용역",
            "추정가격 30억원미만 15억원 이상인 용역",
            "추정가격 30억원 미만 15억원이상인 용역",
        ),
        lwlt_rate=Decimal("82.995"),
        base_rate=Decimal("0.88"),
        max_price_score=Decimal("30"),
        multiplier=Decimal("1"),
        pass_threshold=Decimal("95"),
        score_table_source=_MOE_CDW_SOURCE + " (제1호: B=30, k=1, T=95, 기준비율 88%)",
    ),
    EvaluationRule(
        rule_id="SERVC_QUAL_MOE_CDW_ATTACH_04B",
        service_type="WASTE_MOE",
        table_name="건설폐기물처리용역 적격업체 평가기준 제1호 (100억 미만 30억 이상)",
        description="추정가격 100억원 미만 30억원 이상인 용역",
        effective_date="2025-01-02",
        source=_MOE_CDW_SOURCE,
        patterns=(
            "추정가격 100억원 미만 30억원 이상인 용역",
            "추정가격 100억원미만 30억원이상인 용역",
            "추정가격 100억원미만 30억원 이상인 용역",
            "추정가격 100억원 미만 30억원이상인 용역",
        ),
        lwlt_rate=Decimal("77.995"),
        base_rate=Decimal("0.88"),
        max_price_score=Decimal("30"),
        multiplier=Decimal("1"),
        pass_threshold=Decimal("90"),
        score_table_source=_MOE_CDW_SOURCE + " (제1호: B=30, k=1, T=90, 기준비율 88%)",
    ),
    EvaluationRule(
        rule_id="SERVC_QUAL_MOE_CDW_ATTACH_04C",
        service_type="WASTE_MOE",
        table_name="건설폐기물처리용역 적격업체 평가기준 제1호 (100억 이상)",
        description="추정가격 100억원 이상인 용역",
        effective_date="2025-01-02",
        source=_MOE_CDW_SOURCE,
        patterns=(
            "추정가격 100억원 이상인 용역",
            "추정가격 100억원이상인 용역",
            "추정가격 100억 이상인 용역",
            "추정가격 100억이상인 용역",
        ),
        lwlt_rate=Decimal("72.995"),
        base_rate=Decimal("0.88"),
        max_price_score=Decimal("30"),
        multiplier=Decimal("1"),
        pass_threshold=Decimal("85"),
        score_table_source=_MOE_CDW_SOURCE + " (제1호: B=30, k=1, T=85, 기준비율 88%)",
    ),
)

MOE_CDW_WARNING = (
    "낙찰방법명이 추정가격 띠만 적은 폐기물처리용역 공고라 환경부고시 "
    "「건설폐기물처리용역 적격업체 평가기준」 [별표] 제1~4호를 적용했습니다."
)

# 공고의 낙찰방법 적용 기준(sucsfbidMthdAppStd)이 환경부고시 「건설폐기물처리용역
# 적격업체 평가기준」을 명시했는지 판정하는 표지입니다. 지역 규칙으로 확정된 공고도
# 공고 명시를 근거로 고시 별표로 계산할 때 씁니다(사용자 결정 2026-11-15).
MOE_CDW_STATED_MARKER = "건설폐기물처리용역적격업체평가기준"
MOE_CDW_STATED_WARNING = (
    "공고가 적용 기준을 환경부고시 「건설폐기물처리용역 적격업체 평가기준」으로 명시해 "
    "환경부고시 [별표] 제1~4호로 계산했습니다."
)


MOE_CDW_EFFECTIVE_DATE = "2025-01-02"

# 띠 표기 공고가 조달청 별표 매칭에서 받는 값 미상 띠 규칙입니다(배점표 선언은 UNMAPPED_BAND).
_MOE_CDW_PPS_BAND_RULE_IDS = frozenset(
    {
        "SERVC_QUAL_POST_20260526_ATTACH_12",
        "SERVC_QUAL_POST_20260526_ATTACH_13",
        "SERVC_QUAL_POST_20260526_ATTACH_14",
    }
)
_MOE_CDW_FALLBACK_BLOCK_CODES = frozenset({"RULE_NOT_FOUND", "LOCAL_RULE_NOT_FOUND"})


def _is_moe_cdw_fallback_target(
    result: RuleResolutionResult,
    *,
    stated_app_std: str = "",
    method_name: str | None = None,
) -> bool:
    """환경부고시 대체 적용 대상인지 판정합니다.

    조달청 띠 규칙(ATTACH_12~14)으로 잡혔거나(시행일 불일치 차단 포함), 규칙 미발견으로
    막힌 결과가 대상입니다. 공고가 적용 기준을 환경부고시로 명시하고 낙찰방법명이 고시
    띠 표기 6종과 맞으면 세부유형 선택 대기(LOCAL_SERVICE_TYPE_UNRESOLVED)도 대상에
    더합니다. 시·도·기관 규칙으로 확정된 결과는 제외합니다.
    """
    rule_id = result.rule.rule_id if result.rule is not None else None
    if rule_id in _MOE_CDW_PPS_BAND_RULE_IDS:
        return result.block_reason_code in (None, "RULE_REGIME_MISMATCH")
    if result.is_blocked and result.block_reason_code == BLOCK_CODE_LOCAL_SERVICE_TYPE_UNRESOLVED:
        return (
            MOE_CDW_STATED_MARKER in stated_app_std and select_moe_cdw_rule(method_name) is not None
        )
    return result.is_blocked and result.block_reason_code in _MOE_CDW_FALLBACK_BLOCK_CODES


def select_moe_cdw_rule(method_name: str | None) -> EvaluationRule | None:
    """낙찰방법명이 폐기물 띠 표기 6종 중 하나일 때 MoE [별표] 해당 호 규칙을 돌려줍니다.

    띠 표기 6종과 정확히 맞는 경우에만 고르며, 그 밖의 표기는 None 을 돌려
    기존 판정을 그대로 둡니다.
    """
    name = method_name or ""
    if not name.strip():
        return None
    for rule in MOE_CDW_RULES:
        if match_rule_by_mthd_nm(name, rules=(rule,)) is not None:
            return rule
    return None


def _is_cdw_excluded(rule: EvaluationRule, bid_name: str, is_cdw_notice: bool) -> bool:
    """cdw_exclusion 선언과 건설폐기물 신호로 건설폐기물 배제 여부를 판정합니다.

    'band': 낙찰방법명이 환경부고시 건설폐기물 띠 표기에 맞으면 제외합니다.
    'named': 원문 제외 문구 근거. 건설폐기물 신호(공고명 '건설폐기물' 또는 조달분류
    '건설폐기물처리서비스')가 있을 때만 제외합니다.
    'notice_cited': 공고문의 환경부고시 인용 근거. 'named' 와 같은 조건으로 제외합니다.
    'named_except_haul': 위 신호에 더해 공고명에 '처리' 가 있을 때만 제외합니다.
    """
    mode = rule.cdw_exclusion
    if not mode:
        return False
    if mode == "band":
        return True
    if not is_cdw_notice:
        return False
    if mode in ("named", "notice_cited"):
        return True
    if mode == "named_except_haul":
        return "처리" in bid_name
    return False


# 2025-09-01 시행 개정 전 규칙 14종 (제2025-257호·제2026-15호).
# 하한율은 2025-09-01 이상 2026-05-26 미만 구간 공고의 실측 최빈값입니다.
PRE_20250901_RULES: tuple[EvaluationRule, ...] = (
    EvaluationRule(
        rule_id="SERVC_QUAL_PRE_20250901_ATTACH_01",
        service_type="FACILITY",
        table_name="시설분야용역 적격심사 (개정 전)",
        description="시설분야용역 적격심사 추정가격 5억원 미만 / 5억원 이상",
        effective_date="2025-09-01",
        source="조달청 일반용역 적격심사 세부기준 제2025-257호(시행 2025-09-01)·제2026-15호(시행 2026-03-01), 하한율 실측 최빈",
        patterns=(
            "시설분야용역 적격심사 추정가격 5억원 미만",
            "시설분야용역 적격심사 추정가격 5억원 이상",
        ),
        lwlt_rate=Decimal("87.995"),
        base_rate=Decimal("0.91"),
        sample_count=1748,
    ),
    EvaluationRule(
        rule_id="SERVC_QUAL_PRE_20250901_ATTACH_02",
        service_type="INSURANCE",
        table_name="보험용역 적격심사 (개정 전)",
        description="보험용역 적격심사 추정가격 5억원미만 / 5억원이상",
        effective_date="2025-09-01",
        source="조달청 일반용역 적격심사 세부기준 제2025-257호(시행 2025-09-01)·제2026-15호(시행 2026-03-01), 하한율 실측 최빈",
        patterns=(
            "보험용역 적격심사 추정가격 5억원미만",
            "보험용역 적격심사 추정가격 5억원이상",
        ),
        lwlt_rate=Decimal("47.995"),
        base_rate=Decimal("0.88"),
        sample_count=845,
    ),
    EvaluationRule(
        rule_id="SERVC_QUAL_PRE_20250901_ATTACH_03",
        service_type="PASSENGER_TRANSPORT",
        table_name="여객 육상운송용역 적격심사 (개정 전)",
        description="여객 육상운송용역 적격심사 추정가격 5억원미만 / 5억원이상",
        effective_date="2025-09-01",
        source="조달청 일반용역 적격심사 세부기준 제2025-257호(시행 2025-09-01)·제2026-15호(시행 2026-03-01), 하한율 실측 최빈",
        patterns=(
            "여객 육상운송용역 적격심사 추정가격 5억원미만",
            "여객 육상운송용역 적격심사 추정가격 5억원이상",
        ),
        lwlt_rate=Decimal("87.995"),
        base_rate=Decimal("0.91"),
        sample_count=1492,
    ),
    EvaluationRule(
        rule_id="SERVC_QUAL_PRE_20250901_ATTACH_04",
        service_type="SW_SME",
        table_name="소프트웨어용역(중소기업자간 경쟁제품 대상) 적격심사 (개정 전)",
        description="소프트웨어용역(중소기업자간 경쟁제품 대상) 적격심사 추정가격 5억원 미만 / 5억원 이상",
        effective_date="2025-09-01",
        source="조달청 일반용역 적격심사 세부기준 제2025-257호(시행 2025-09-01)·제2026-15호(시행 2026-03-01), 하한율 실측 최빈",
        patterns=(
            "소프트웨어용역(중소기업자간 경쟁제품 대상) 적격심사 추정가격 5억원 미만",
            "소프트웨어용역(중소기업자간 경쟁제품 대상) 적격심사 추정가격 5억원 이상",
        ),
        lwlt_rate=Decimal("87.995"),
        base_rate=Decimal("0.91"),
        sample_count=188,
    ),
    EvaluationRule(
        rule_id="SERVC_QUAL_PRE_20250901_ATTACH_05",
        service_type="SW_NON_SME",
        table_name="소프트웨어용역(중소기업자간 경쟁제품 비대상) 적격심사 (개정 전)",
        description="소프트웨어용역(중소기업자간 경쟁제품 비대상) 고시금액미만 / 5억원 미만 고시금액이상 / 5억원 이상",
        effective_date="2025-09-01",
        source="조달청 일반용역 적격심사 세부기준 제2025-257호(시행 2025-09-01)·제2026-15호(시행 2026-03-01), 하한율 실측 최빈",
        patterns=(
            "소프트웨어용역(중소기업자간 경쟁제품 비대상) 추정가격 고시금액미만",
            "소프트웨어용역(중소기업자간 경쟁제품 비대상) 적격심사 추정가격 고시금액 미만",
            "소프트웨어용역(중소기업자간 경쟁제품 비대상) 적격심사 추정가격 5억원 미만-추정가격 고시금액이상",
            "소프트웨어용역(중소기업자간 경쟁제품 비대상) 적격심사 추정가격 5억원 이상",
        ),
        lwlt_rate=Decimal("84.245"),
        base_rate=Decimal("0.88"),
        sample_count=138,
    ),
    EvaluationRule(
        rule_id="SERVC_QUAL_PRE_20250901_ATTACH_06",
        service_type="ACADEMIC",
        table_name="학술연구용역 적격심사 (고시금액 미만, 개정 전)",
        description="학술연구용역 적격심사 추정가격 고시금액 미만",
        effective_date="2025-09-01",
        source="조달청 일반용역 적격심사 세부기준 제2025-257호(시행 2025-09-01)·제2026-15호(시행 2026-03-01), 하한율 실측 최빈",
        patterns=(
            "학술연구용역 적격심사 추정가격 고시금액 미만",
            "학술연구용역 적격심사 추정가격 고시금액미만",
        ),
        lwlt_rate=Decimal("84.245"),
        base_rate=Decimal("0.88"),
        sample_count=407,
    ),
    EvaluationRule(
        rule_id="SERVC_QUAL_PRE_20250901_ATTACH_07",
        service_type="ACADEMIC",
        table_name="학술연구용역 적격심사 (고시금액 이상, 개정 전)",
        description="학술연구용역 적격심사 추정가격 5억원 미만 고시금액 이상 / 5억원 이상",
        effective_date="2025-09-01",
        source="조달청 일반용역 적격심사 세부기준 제2025-257호(시행 2025-09-01)·제2026-15호(시행 2026-03-01), 하한율 실측 최빈",
        patterns=(
            "학술연구용역 적격심사 추정가격 5억원 미만 고시금액 이상",
            "학술연구용역 적격심사 추정가격 5억원미만 고시금액이상",
            "학술연구용역 적격심사 추정가격 5억원 이상",
        ),
        lwlt_rate=Decimal("80.495"),
        base_rate=Decimal("0.88"),
        sample_count=93,
    ),
    EvaluationRule(
        rule_id="SERVC_QUAL_PRE_20250901_ATTACH_08",
        service_type="WASTE",
        table_name="폐기물처리용역 적격심사 (고시금액 미만, 개정 전)",
        description="폐기물처리용역 적격심사 추정가격 고시금액미만",
        effective_date="2025-09-01",
        source="조달청 일반용역 적격심사 세부기준 제2025-257호(시행 2025-09-01)·제2026-15호(시행 2026-03-01), 하한율 실측 최빈",
        patterns=(
            "폐기물처리용역 적격심사 추정가격 고시금액미만",
            "폐기물처리용역 적격심사 추정가격 고시금액 미만",
            "폐기물처리용역 추정가격 고시금액 미만",
        ),
        lwlt_rate=Decimal("84.245"),
        base_rate=Decimal("0.88"),
        sample_count=491,
    ),
    EvaluationRule(
        rule_id="SERVC_QUAL_PRE_20250901_ATTACH_09",
        service_type="WASTE",
        table_name="폐기물처리용역 적격심사 (고시금액 이상, 개정 전)",
        description="폐기물처리용역 적격심사 추정가격 5억원미만-추정가격 고시금액이상 / 5억원이상",
        effective_date="2025-09-01",
        source="조달청 일반용역 적격심사 세부기준 제2025-257호(시행 2025-09-01)·제2026-15호(시행 2026-03-01), 하한율 실측 최빈",
        patterns=(
            "폐기물처리용역 적격심사 추정가격 5억원미만-추정가격 고시금액이상",
            "폐기물처리용역 적격심사 추정가격 5억원 미만-추정가격 고시금액 이상",
            "폐기물처리용역 적격심사 추정가격 5억원미만 고시금액이상",
            "폐기물처리용역 적격심사 추정가격 5억원 미만 고시금액 이상",
            "폐기물처리용역 적격심사 추정가격 5억원이상",
            "폐기물처리용역 적격심사 추정가격 5억원 이상",
        ),
        lwlt_rate=Decimal("80.495"),
        base_rate=Decimal("0.88"),
        sample_count=116,
    ),
    EvaluationRule(
        rule_id="SERVC_QUAL_PRE_20250901_ATTACH_10",
        service_type="FREIGHT",
        table_name="화물 육상운송용역 적격심사 (고시금액 미만, 개정 전)",
        description="화물 육상운송용역 적격심사 추정가격 고시금액미만",
        effective_date="2025-09-01",
        source="조달청 일반용역 적격심사 세부기준 제2025-257호(시행 2025-09-01)·제2026-15호(시행 2026-03-01), 하한율 실측 최빈",
        patterns=(
            "화물 육상운송용역 적격심사 추정가격 고시금액미만",
            "화물 육상운송용역 적격심사 추정가격 고시금액 미만",
        ),
        lwlt_rate=Decimal("84.245"),
        base_rate=Decimal("0.88"),
        sample_count=111,
    ),
    EvaluationRule(
        rule_id="SERVC_QUAL_PRE_20250901_ATTACH_11",
        service_type="FREIGHT",
        table_name="화물 육상운송용역 적격심사 (고시금액 이상, 개정 전)",
        description="화물 육상운송용역 적격심사 추정가격 5억원미만-추정가격 고시금액이상 / 5억원이상",
        effective_date="2025-09-01",
        source="조달청 일반용역 적격심사 세부기준 제2025-257호(시행 2025-09-01)·제2026-15호(시행 2026-03-01), 하한율 실측 최빈",
        patterns=(
            "화물 육상운송용역 적격심사 추정가격 5억원미만-추정가격 고시금액이상",
            "화물 육상운송용역 적격심사 추정가격 5억원 미만-추정가격 고시금액 이상",
            "화물 육상운송용역 적격심사 추정가격 5억원이상",
            "화물 육상운송용역 적격심사 추정가격 5억원 이상",
        ),
        lwlt_rate=Decimal("80.495"),
        base_rate=Decimal("0.88"),
        sample_count=50,
    ),
    EvaluationRule(
        rule_id="SERVC_QUAL_PRE_20250901_ATTACH_15",
        service_type="REPAIR_INSPECTION",
        table_name="수리ㆍ점검용역 적격심사 (개정 전 전용)",
        description="수리ㆍ점검용역 적격심사 고시금액 미만 / 5억원 미만 고시금액 이상 / 5억원 이상",
        effective_date="2025-09-01",
        source="조달청 일반용역 적격심사 세부기준 제2025-257호(시행 2025-09-01)·제2026-15호(시행 2026-03-01), 하한율 실측 최빈",
        patterns=(
            "수리ㆍ점검용역 적격심사 고시금액 미만",
            "수리ㆍ점검용역 적격심사 5억원 미만 고시금액 이상",
            "수리ㆍ점검용역 적격심사 5억원 이상",
            "수리ㆍ점검용역 적격심사 추정가격 고시금액 미만",
        ),
        lwlt_rate=Decimal("84.245"),
        base_rate=Decimal("0.88"),
        sample_count=431,
    ),
    EvaluationRule(
        rule_id="SERVC_QUAL_PRE_20250901_ATTACH_16",
        service_type="LEASE",
        table_name="임대차 적격심사 (개정 전 전용)",
        description="임대차 적격심사 추정가격 고시금액 미만 / 고시금액 이상",
        effective_date="2025-09-01",
        source="조달청 일반용역 적격심사 세부기준 제2025-257호(시행 2025-09-01)·제2026-15호(시행 2026-03-01), 하한율 실측 최빈",
        patterns=(
            "임대차 적격심사 추정가격 고시금액 미만",
            "임대차 적격심사 추정가격 고시금액 이상",
        ),
        lwlt_rate=Decimal("84.245"),
        base_rate=Decimal("0.88"),
        sample_count=299,
    ),
    EvaluationRule(
        rule_id="SERVC_QUAL_PRE_20250901_ATTACH_17",
        service_type="DEMAND_AGENCY",
        table_name="수요기관 지정형 적격심사 (개정 전 전용)",
        description="수요기관 지정형 적격심사 추정가격 고시금액 미만 / 고시금액 이상",
        effective_date="2025-09-01",
        source="조달청 일반용역 적격심사 세부기준 제2025-257호(시행 2025-09-01)·제2026-15호(시행 2026-03-01), 하한율 실측 최빈",
        patterns=(
            "수요기관 지정형 적격심사 추정가격 고시금액 미만",
            "수요기관 지정형 적격심사 추정가격 고시금액 이상",
        ),
        lwlt_rate=Decimal("84.245"),
        base_rate=Decimal("0.88"),
        sample_count=195,
    ),
)

PRE_20250901_RULES = _with_score_table(PRE_20250901_RULES)

# 2023-05-01 시행 개정 전 규칙 14종 (제2023-53호).
# 별표 1·11 배점표는 제2025-257호와 다르지만, 규칙 레지스트리가 담는 식별 문자열·하한율·기준비율은
# 같아 같은 별표 범위를 한 벌로 표현합니다. 하한율은 2025-01-01 이상 2025-09-01 미만 구간 실측 최빈값입니다.
PRE_20230501_RULES: tuple[EvaluationRule, ...] = (
    EvaluationRule(
        rule_id="SERVC_QUAL_PRE_20230501_ATTACH_01",
        service_type="FACILITY",
        table_name="시설분야용역 적격심사 (개정 전)",
        description="시설분야용역 적격심사 추정가격 5억원 미만 / 5억원 이상",
        effective_date="2023-05-01",
        source="조달청 일반용역 적격심사 세부기준 제2023-53호(시행 2023-05-01), 하한율 실측 최빈",
        patterns=(
            "시설분야용역 적격심사 추정가격 5억원 미만",
            "시설분야용역 적격심사 추정가격 5억원 이상",
        ),
        lwlt_rate=Decimal("87.995"),
        base_rate=Decimal("0.91"),
        sample_count=986,
    ),
    EvaluationRule(
        rule_id="SERVC_QUAL_PRE_20230501_ATTACH_02",
        service_type="INSURANCE",
        table_name="보험용역 적격심사 (개정 전)",
        description="보험용역 적격심사 추정가격 5억원미만 / 5억원이상",
        effective_date="2023-05-01",
        source="조달청 일반용역 적격심사 세부기준 제2023-53호(시행 2023-05-01), 하한율 실측 최빈",
        patterns=(
            "보험용역 적격심사 추정가격 5억원미만",
            "보험용역 적격심사 추정가격 5억원이상",
        ),
        lwlt_rate=Decimal("47.995"),
        base_rate=Decimal("0.88"),
        sample_count=625,
    ),
    EvaluationRule(
        rule_id="SERVC_QUAL_PRE_20230501_ATTACH_03",
        service_type="PASSENGER_TRANSPORT",
        table_name="여객 육상운송용역 적격심사 (개정 전)",
        description="여객 육상운송용역 적격심사 추정가격 5억원미만 / 5억원이상",
        effective_date="2023-05-01",
        source="조달청 일반용역 적격심사 세부기준 제2023-53호(시행 2023-05-01), 하한율 실측 최빈",
        patterns=(
            "여객 육상운송용역 적격심사 추정가격 5억원미만",
            "여객 육상운송용역 적격심사 추정가격 5억원이상",
        ),
        lwlt_rate=Decimal("87.995"),
        base_rate=Decimal("0.91"),
        sample_count=1258,
    ),
    EvaluationRule(
        rule_id="SERVC_QUAL_PRE_20230501_ATTACH_04",
        service_type="SW_SME",
        table_name="소프트웨어용역(중소기업자간 경쟁제품 대상) 적격심사 (개정 전)",
        description="소프트웨어용역(중소기업자간 경쟁제품 대상) 적격심사 추정가격 5억원 미만 / 5억원 이상",
        effective_date="2023-05-01",
        source="조달청 일반용역 적격심사 세부기준 제2023-53호(시행 2023-05-01), 하한율 실측 최빈",
        patterns=(
            "소프트웨어용역(중소기업자간 경쟁제품 대상) 적격심사 추정가격 5억원 미만",
            "소프트웨어용역(중소기업자간 경쟁제품 대상) 적격심사 추정가격 5억원 이상",
        ),
        lwlt_rate=Decimal("87.995"),
        base_rate=Decimal("0.91"),
        sample_count=132,
    ),
    EvaluationRule(
        rule_id="SERVC_QUAL_PRE_20230501_ATTACH_05",
        service_type="SW_NON_SME",
        table_name="소프트웨어용역(중소기업자간 경쟁제품 비대상) 적격심사 (개정 전)",
        description="소프트웨어용역(중소기업자간 경쟁제품 비대상) 고시금액미만 / 5억원 미만 고시금액이상 / 5억원 이상",
        effective_date="2023-05-01",
        source="조달청 일반용역 적격심사 세부기준 제2023-53호(시행 2023-05-01), 하한율 실측 최빈",
        patterns=(
            "소프트웨어용역(중소기업자간 경쟁제품 비대상) 추정가격 고시금액미만",
            "소프트웨어용역(중소기업자간 경쟁제품 비대상) 적격심사 추정가격 고시금액 미만",
            "소프트웨어용역(중소기업자간 경쟁제품 비대상) 적격심사 추정가격 5억원 미만-추정가격 고시금액이상",
            "소프트웨어용역(중소기업자간 경쟁제품 비대상) 적격심사 추정가격 5억원 이상",
        ),
        lwlt_rate=Decimal("84.245"),
        base_rate=Decimal("0.88"),
        sample_count=69,
    ),
    EvaluationRule(
        rule_id="SERVC_QUAL_PRE_20230501_ATTACH_06",
        service_type="ACADEMIC",
        table_name="학술연구용역 적격심사 (고시금액 미만, 개정 전)",
        description="학술연구용역 적격심사 추정가격 고시금액 미만",
        effective_date="2023-05-01",
        source="조달청 일반용역 적격심사 세부기준 제2023-53호(시행 2023-05-01), 하한율 실측 최빈",
        patterns=(
            "학술연구용역 적격심사 추정가격 고시금액 미만",
            "학술연구용역 적격심사 추정가격 고시금액미만",
        ),
        lwlt_rate=Decimal("84.245"),
        base_rate=Decimal("0.88"),
        sample_count=389,
    ),
    EvaluationRule(
        rule_id="SERVC_QUAL_PRE_20230501_ATTACH_07",
        service_type="ACADEMIC",
        table_name="학술연구용역 적격심사 (고시금액 이상, 개정 전)",
        description="학술연구용역 적격심사 추정가격 5억원 미만 고시금액 이상 / 5억원 이상",
        effective_date="2023-05-01",
        source="조달청 일반용역 적격심사 세부기준 제2023-53호(시행 2023-05-01), 하한율 실측 최빈",
        patterns=(
            "학술연구용역 적격심사 추정가격 5억원 미만 고시금액 이상",
            "학술연구용역 적격심사 추정가격 5억원미만 고시금액이상",
            "학술연구용역 적격심사 추정가격 5억원 이상",
        ),
        lwlt_rate=Decimal("80.495"),
        base_rate=Decimal("0.88"),
        sample_count=66,
    ),
    EvaluationRule(
        rule_id="SERVC_QUAL_PRE_20230501_ATTACH_08",
        service_type="WASTE",
        table_name="폐기물처리용역 적격심사 (고시금액 미만, 개정 전)",
        description="폐기물처리용역 적격심사 추정가격 고시금액미만",
        effective_date="2023-05-01",
        source="조달청 일반용역 적격심사 세부기준 제2023-53호(시행 2023-05-01), 하한율 실측 최빈",
        patterns=(
            "폐기물처리용역 적격심사 추정가격 고시금액미만",
            "폐기물처리용역 적격심사 추정가격 고시금액 미만",
            "폐기물처리용역 추정가격 고시금액 미만",
        ),
        lwlt_rate=Decimal("84.245"),
        base_rate=Decimal("0.88"),
        sample_count=429,
    ),
    EvaluationRule(
        rule_id="SERVC_QUAL_PRE_20230501_ATTACH_09",
        service_type="WASTE",
        table_name="폐기물처리용역 적격심사 (고시금액 이상, 개정 전)",
        description="폐기물처리용역 적격심사 추정가격 5억원미만-추정가격 고시금액이상 / 5억원이상",
        effective_date="2023-05-01",
        source="조달청 일반용역 적격심사 세부기준 제2023-53호(시행 2023-05-01), 하한율 실측 최빈",
        patterns=(
            "폐기물처리용역 적격심사 추정가격 5억원미만-추정가격 고시금액이상",
            "폐기물처리용역 적격심사 추정가격 5억원 미만-추정가격 고시금액 이상",
            "폐기물처리용역 적격심사 추정가격 5억원미만 고시금액이상",
            "폐기물처리용역 적격심사 추정가격 5억원 미만 고시금액 이상",
            "폐기물처리용역 적격심사 추정가격 5억원이상",
            "폐기물처리용역 적격심사 추정가격 5억원 이상",
        ),
        lwlt_rate=Decimal("80.495"),
        base_rate=Decimal("0.88"),
        sample_count=75,
    ),
    EvaluationRule(
        rule_id="SERVC_QUAL_PRE_20230501_ATTACH_10",
        service_type="FREIGHT",
        table_name="화물 육상운송용역 적격심사 (고시금액 미만, 개정 전)",
        description="화물 육상운송용역 적격심사 추정가격 고시금액미만",
        effective_date="2023-05-01",
        source="조달청 일반용역 적격심사 세부기준 제2023-53호(시행 2023-05-01), 하한율 실측 최빈",
        patterns=(
            "화물 육상운송용역 적격심사 추정가격 고시금액미만",
            "화물 육상운송용역 적격심사 추정가격 고시금액 미만",
        ),
        lwlt_rate=Decimal("84.245"),
        base_rate=Decimal("0.88"),
        sample_count=69,
    ),
    EvaluationRule(
        rule_id="SERVC_QUAL_PRE_20230501_ATTACH_11",
        service_type="FREIGHT",
        table_name="화물 육상운송용역 적격심사 (고시금액 이상, 개정 전)",
        description="화물 육상운송용역 적격심사 추정가격 5억원미만-추정가격 고시금액이상 / 5억원이상",
        effective_date="2023-05-01",
        source="조달청 일반용역 적격심사 세부기준 제2023-53호(시행 2023-05-01), 하한율 실측 최빈",
        patterns=(
            "화물 육상운송용역 적격심사 추정가격 5억원미만-추정가격 고시금액이상",
            "화물 육상운송용역 적격심사 추정가격 5억원 미만-추정가격 고시금액 이상",
            "화물 육상운송용역 적격심사 추정가격 5억원이상",
            "화물 육상운송용역 적격심사 추정가격 5억원 이상",
        ),
        lwlt_rate=Decimal("80.495"),
        base_rate=Decimal("0.88"),
        sample_count=57,
    ),
    EvaluationRule(
        rule_id="SERVC_QUAL_PRE_20230501_ATTACH_15",
        service_type="REPAIR_INSPECTION",
        table_name="수리ㆍ점검용역 적격심사 (개정 전 전용)",
        description="수리ㆍ점검용역 적격심사 고시금액 미만 / 5억원 미만 고시금액 이상 / 5억원 이상",
        effective_date="2023-05-01",
        source="조달청 일반용역 적격심사 세부기준 제2023-53호(시행 2023-05-01), 하한율 실측 최빈",
        patterns=(
            "수리ㆍ점검용역 적격심사 고시금액 미만",
            "수리ㆍ점검용역 적격심사 5억원 미만 고시금액 이상",
            "수리ㆍ점검용역 적격심사 5억원 이상",
            "수리ㆍ점검용역 적격심사 추정가격 고시금액 미만",
        ),
        lwlt_rate=Decimal("84.245"),
        base_rate=Decimal("0.88"),
        sample_count=265,
    ),
    EvaluationRule(
        rule_id="SERVC_QUAL_PRE_20230501_ATTACH_16",
        service_type="LEASE",
        table_name="임대차 적격심사 (개정 전 전용)",
        description="임대차 적격심사 추정가격 고시금액 미만 / 고시금액 이상",
        effective_date="2023-05-01",
        source="조달청 일반용역 적격심사 세부기준 제2023-53호(시행 2023-05-01), 하한율 실측 최빈",
        patterns=(
            "임대차 적격심사 추정가격 고시금액 미만",
            "임대차 적격심사 추정가격 고시금액 이상",
        ),
        lwlt_rate=Decimal("84.245"),
        base_rate=Decimal("0.88"),
        sample_count=249,
    ),
    EvaluationRule(
        rule_id="SERVC_QUAL_PRE_20230501_ATTACH_17",
        service_type="DEMAND_AGENCY",
        table_name="수요기관 지정형 적격심사 (개정 전 전용)",
        description="수요기관 지정형 적격심사 추정가격 고시금액 미만 / 고시금액 이상",
        effective_date="2023-05-01",
        source="조달청 일반용역 적격심사 세부기준 제2023-53호(시행 2023-05-01), 하한율 실측 최빈",
        patterns=(
            "수요기관 지정형 적격심사 추정가격 고시금액 미만",
            "수요기관 지정형 적격심사 추정가격 고시금액 이상",
        ),
        lwlt_rate=Decimal("84.245"),
        base_rate=Decimal("0.88"),
        sample_count=159,
    ),
)

PRE_20230501_RULES = _with_score_table(PRE_20230501_RULES)


# =============================================================================
# 조달청 일반용역 적격심사 세부기준 판본 레지스트리 (2026-12-13 등록)
# =============================================================================
# CITE 조사(.orca/evidence/core4_cite_20261213.md:216)가 미등록으로 지목한 두 판본
# (조달청공고 제2026-15호, 제2022-42호)을 원문으로 확인한 결과를 기록합니다.
# 별표 값(입찰가격 배점한도 B·평점계수 k·기준비율·통과점수 T·낙찰하한율·금액 띠·평탄 비율)이
# 기존 규칙과 같으면 그 규칙 키를 연결하고, 다르면 새 규칙을 PPS_SERVC_EDITION_RULES 에 둡니다.
#
# 이 표는 날짜 구간 선택(RULE_REGIME_BOUNDARIES)에 넣지 않습니다. 판본 번호를 인용한 공고의
# 판 선택은 판정기 문구 계층이 맡고, 이 표는 그 판본이 어느 규칙 값과 같은지를 남기는 대조
# 원장입니다. 기존 규칙 벌의 길이와 지문을 바꾸지 않아 서빙 판정 결과는 그대로입니다.
@dataclass(frozen=True)
class PpsServcEditionAnnex:
    """판본 하나가 인쇄한 별표 하나와, 값이 같은 기존 규칙 키의 연결."""

    annex: str
    rule_ids: tuple[str, ...]
    values_identical: bool
    comparison: str


@dataclass(frozen=True)
class PpsServcEdition:
    """조달청 일반용역 적격심사 세부기준 판본 하나의 등록 기록."""

    notice_key: str
    notice_no: str
    promulgated: date
    effective_from: date
    effective_to: date | None
    annexes: tuple[PpsServcEditionAnnex, ...]
    source: str
    notes: tuple[str, ...] = ()


# 제2022-42호 별표 1 고시금액 이상만 기존 키와 값이 다릅니다(B 40 vs 60). 이 별표는 다른
# 판본에 같은 값의 규칙이 없어 새 규칙으로 등록합니다. 이 벌은 위 판본 표에서만 참조하며
# 날짜 구간 선택에 넣지 않습니다.
PPS_SERVC_EDITION_RULES: tuple[EvaluationRule, ...] = _with_score_table(
    (
        EvaluationRule(
            rule_id="SERVC_QUAL_PRE_20220211_ATTACH_07",
            service_type="ACADEMIC",
            table_name="학술연구용역 적격심사 (제2022-42호 고시금액 이상)",
            description="학술연구용역 적격심사 추정가격 고시금액 이상 (제2022-42호)",
            effective_date="2022-02-11",
            source=(
                "조달청 일반용역 적격심사 세부기준 제2022-42호(발령 2022-02-10, "
                f"시행 2022-02-11) 별표 1; {_SRC_PPS_2022_42}"
            ),
            patterns=("학술연구용역 적격심사 추정가격 고시금액 이상",),
            lwlt_rate=Decimal("80.495"),
            base_rate=Decimal("0.88"),
        ),
    )
)


# 판본별 별표 값 대조 결과입니다. comparison 은 「원문 값 → 연결 규칙 값」 요약이며, 원문
# 줄 인용은 docs/analysis/core4_edition_20261213.md 3절에 있습니다.
_PPS_2026_15_ANNEXES: tuple[PpsServcEditionAnnex, ...] = (
    PpsServcEditionAnnex(
        "별표 1 (고시금액 미만)",
        ("SERVC_QUAL_PRE_20250901_ATTACH_06",),
        True,
        "B70·k4(기준88)·T85·평탄91.75%·하한84.245 일치",
    ),
    PpsServcEditionAnnex(
        "별표 1 (고시금액 이상)",
        ("SERVC_QUAL_PRE_20250901_ATTACH_07",),
        True,
        "B60/70(5억 축)·k2(기준88)·T85·평탄95.5%·하한80.495 일치",
    ),
    PpsServcEditionAnnex(
        "별표 2 (시설분야)",
        ("SERVC_QUAL_PRE_20250901_ATTACH_01",),
        True,
        "B60/70·k5(기준91)·T85·평탄94%·하한87.995 일치",
    ),
    PpsServcEditionAnnex(
        "별표 3 (SW 비대상)",
        ("SERVC_QUAL_PRE_20250901_ATTACH_05",),
        True,
        "B60/70·k2/4(기준88)·T85·평탄95.5/91.75%·하한80.495/84.245 일치",
    ),
    PpsServcEditionAnnex(
        "별표 3의2 (SW 대상)",
        ("SERVC_QUAL_PRE_20250901_ATTACH_04",),
        True,
        "B60/70·k4(기준91)·T88·평탄94%·하한87.995 일치",
    ),
    PpsServcEditionAnnex(
        "별표 4 (폐기물·고시금액 미만)",
        ("SERVC_QUAL_PRE_20250901_ATTACH_08",),
        True,
        "B70·k4(기준88)·T85·평탄91.75%·하한84.245 일치",
    ),
    PpsServcEditionAnnex(
        "별표 4 (폐기물·고시금액 이상)",
        ("SERVC_QUAL_PRE_20250901_ATTACH_09",),
        True,
        "B60/70(5억 축)·k2(기준88)·T85·평탄95.5%·하한80.495 일치",
    ),
    PpsServcEditionAnnex(
        "별표 5 (여객 육상운송)",
        ("SERVC_QUAL_PRE_20250901_ATTACH_03",),
        True,
        "B60/70·k4(기준91)·T88·평탄94%·하한87.995 일치",
    ),
    PpsServcEditionAnnex(
        "별표 5의2 (화물·고시금액 미만)",
        ("SERVC_QUAL_PRE_20250901_ATTACH_10",),
        True,
        "B70·k4(기준88)·T85·평탄91.75%·하한84.245 일치",
    ),
    PpsServcEditionAnnex(
        "별표 5의2 (화물·고시금액 이상)",
        ("SERVC_QUAL_PRE_20250901_ATTACH_11",),
        True,
        "B60/70(5억 축)·k2(기준88)·T85·평탄95.5%·하한80.495 일치",
    ),
    PpsServcEditionAnnex(
        "별표 6 (보험)",
        ("SERVC_QUAL_PRE_20250901_ATTACH_02",),
        True,
        "B60/70·k0.375(기준88)·T85·평탄 없음·하한47.995 일치",
    ),
    PpsServcEditionAnnex(
        "별표 7 (수리·점검)",
        ("SERVC_QUAL_PRE_20250901_ATTACH_15",),
        True,
        "B60/70·k2/4(기준88)·T85·평탄95.5/91.75% 일치",
    ),
    PpsServcEditionAnnex(
        "별표 8 (임대차)",
        ("SERVC_QUAL_PRE_20250901_ATTACH_16",),
        True,
        "B70 단일·k2/4(기준88)·T85·평탄95.5/91.75% 일치",
    ),
    PpsServcEditionAnnex(
        "별표 9 (수요기관 지정형)",
        ("SERVC_QUAL_PRE_20250901_ATTACH_17",),
        True,
        "B60~70 공고 선택·k2/4(기준88)·T85·평탄95.5/91.75% 일치",
    ),
)


_PPS_2022_42_ANNEXES: tuple[PpsServcEditionAnnex, ...] = (
    PpsServcEditionAnnex(
        "별표 1 (고시금액 미만)",
        ("SERVC_QUAL_PRE_20230501_ATTACH_06",),
        True,
        "B70·k4(기준88)·T85·평탄91.75%·하한84.245 일치",
    ),
    PpsServcEditionAnnex(
        "별표 1 (고시금액 이상)",
        ("SERVC_QUAL_PRE_20220211_ATTACH_07",),
        False,
        "B40·k2(기준88)·T85·평탄95.5%·하한80.495. 기존 PRE_20230501_ATTACH_07 은 "
        "B60/70(5억 축)이라 값이 달라 새 규칙으로 등록",
    ),
    PpsServcEditionAnnex(
        "별표 2 (시설분야)",
        ("SERVC_QUAL_PRE_20230501_ATTACH_01",),
        True,
        "B60/70·k5(기준91)·T85·평탄94%·하한87.995 일치",
    ),
    PpsServcEditionAnnex(
        "별표 3 (SW 비대상)",
        ("SERVC_QUAL_PRE_20230501_ATTACH_05",),
        True,
        "B60/70·k2/4(기준88)·T85·평탄95.5/91.75%·하한80.495/84.245 일치",
    ),
    PpsServcEditionAnnex(
        "별표 3의2 (SW 대상)",
        ("SERVC_QUAL_PRE_20230501_ATTACH_04",),
        True,
        "B60/70·k4(기준91)·T88·평탄94%·하한87.995 일치",
    ),
    PpsServcEditionAnnex(
        "별표 4 (폐기물·고시금액 미만)",
        ("SERVC_QUAL_PRE_20230501_ATTACH_08",),
        True,
        "B70·k4(기준88)·T85·평탄91.75%·하한84.245 일치",
    ),
    PpsServcEditionAnnex(
        "별표 4 (폐기물·고시금액 이상)",
        ("SERVC_QUAL_PRE_20230501_ATTACH_09",),
        True,
        "B60/70(5억 축)·k2(기준88)·T85·평탄95.5%·하한80.495 일치",
    ),
    PpsServcEditionAnnex(
        "별표 5 (여객 육상운송)",
        ("SERVC_QUAL_PRE_20230501_ATTACH_03",),
        True,
        "B60/70·k4(기준91)·T88·평탄94%·하한87.995 일치",
    ),
    PpsServcEditionAnnex(
        "별표 5의2 (화물·고시금액 미만)",
        ("SERVC_QUAL_PRE_20230501_ATTACH_10",),
        True,
        "B70·k4(기준88)·T85·평탄91.75%·하한84.245 일치",
    ),
    PpsServcEditionAnnex(
        "별표 5의2 (화물·고시금액 이상)",
        ("SERVC_QUAL_PRE_20230501_ATTACH_11",),
        True,
        "B60/70(5억 축)·k2(기준88)·T85·평탄95.5%·하한80.495 일치",
    ),
    PpsServcEditionAnnex(
        "별표 6 (보험)",
        ("SERVC_QUAL_PRE_20230501_ATTACH_02",),
        True,
        "B60/70·k0.375(기준88)·T85·평탄 없음·하한47.995 일치",
    ),
)


PPS_SERVC_EDITIONS: tuple[PpsServcEdition, ...] = (
    PpsServcEdition(
        notice_key="2026-15",
        notice_no="조달청공고 제2026-15호",
        promulgated=date(2026, 1, 8),
        effective_from=date(2026, 3, 1),
        effective_to=date(2026, 5, 25),
        annexes=_PPS_2026_15_ANNEXES,
        source=f"docs/analysis/core4_edition_20261213.md 3.2절; {_SRC_PPS_2026_15}",
        notes=(
            "발령 2026-01-08, 부칙 시행 2026-03-01. 공고 R26BK01338106(공고일 2026-02-13)은 "
            "시행일 전에 이 판본을 인용했으나 값이 제2025-257호와 같아 판정 키에 영향이 없습니다.",
            "별표 6 보험금 지급능력 등급 기준(150%→130%)·별표 1~9 ④ 단서·별표 11 신인도 "
            "항목은 바뀌었으나 입찰가격 배점·계수·통과점수·하한율·금액 띠는 제2025-257호와 같습니다.",
        ),
    ),
    PpsServcEdition(
        notice_key="2022-42",
        notice_no="조달청공고 제2022-42호",
        promulgated=date(2022, 2, 10),
        effective_from=date(2022, 2, 11),
        effective_to=date(2023, 4, 30),
        annexes=_PPS_2022_42_ANNEXES,
        source=f"docs/analysis/core4_edition_20261213.md 3.3절; {_SRC_PPS_2022_42}",
        notes=(
            "별표 7(수리·점검)·8(임대차)·9(수요기관 지정형)는 이 판본에 없어 연결하지 않습니다.",
            "입찰가격 외 배점한도는 제2023-53호와 다릅니다(별표 1 이행실적 30/10·기술능력 없음, "
            "별표 2 이행실적 10/-·경영상태 25/25·근로조건 5/5). 이 원장은 입찰가격 값만 "
            "연결하므로 그 차이는 규칙 값에 반영하지 않습니다.",
            "원문 HWP 는 작업 트리에 없어 주 저장소 .cache/pps_history 의 같은 파일을 읽기 "
            "전용으로 추출했습니다(복사·링크 없음).",
        ),
    ),
)


_PPS_EDITION_NOTICE_PATTERN = re.compile(r"(\d{4})\s*-\s*(\d{1,4})")


def pps_servc_edition(notice: str | None) -> PpsServcEdition | None:
    """고시 번호 표기('제2026-15호', '2022-42' 등)로 등록 판본을 찾습니다."""
    if not notice:
        return None
    match = _PPS_EDITION_NOTICE_PATTERN.search(notice)
    key = f"{match.group(1)}-{int(match.group(2))}" if match else notice.strip()
    for edition in PPS_SERVC_EDITIONS:
        if edition.notice_key == key:
            return edition
    return None


def pps_servc_edition_rule_ids(notice: str | None) -> tuple[str, ...]:
    """등록 판본의 별표들에 연결한 규칙 키를 별표 순서대로 돌려줍니다."""
    edition = pps_servc_edition(notice)
    if edition is None:
        return ()
    return tuple(rule_id for annex in edition.annexes for rule_id in annex.rule_ids)


# 2026-05-26 개정 전 규칙 호환 별칭 (제2023-53호 + 제2025-257호·제2026-15호)
PRE_20260526_RULES: tuple[EvaluationRule, ...] = PRE_20230501_RULES + PRE_20250901_RULES


# =============================================================================
# 행정안전부 예규 학술연구용역 띠 표기 규칙
# =============================================================================
#
# 낙찰방법명이 추정가격 띠만 적은 지방계약 공고('적격심사제-추정가격 1억미만',
# '적격심사제-추정가격 2억이상')의 입찰가격 배점한도(B)·평점계수(k)·기준비율·적격통과점수는
# 행정안전부 예규 「지방자치단체 입찰시 낙찰자 결정기준」 제2장의2 기술·학술연구 용역
# 적격심사 세부기준 [별표 4] 학술연구용역 평가기준의 해당 열 값입니다.
#
# 시·도 자체 별표가 이 표기를 세부유형으로 풀어 규칙을 확정한 공고는 그 판정을 그대로 두고,
# 시·도 규칙이 규칙을 내지 못한 공고에만 이 두 규칙을 씁니다. '추정가격 2억미만 1억이상'
# 표기는 공고마다 기준 문서가 갈려(조달청 일반용역·행안부 제2장의2·행안부 제4장) 매칭하지
# 않습니다.
_SRC_MOIS_ACADEMIC_BAND = (
    "행정안전부 예규 「지방자치단체 입찰시 낙찰자 결정기준」 [시행 2026. 7. 1.]"
    "[행정안전부 예규 제373호] 제2장의2 기술·학술연구 용역 적격심사 세부기준 [별표 4] "
    "학술연구용역 평가기준 (2. 입찰가격 배점한도: 추정가격 2억이상 30·2억미만 1억이상 60·"
    "1억미만 65, 평점 = 배점한도 - 2x|88 - 입찰가격/예정가격x100|, 제5절 낙찰자 결정 1. "
    "학술연구용역 적격통과점수 85점); docs/analysis/local_academic_band_apply_20261017.md"
)
# 행안부 예규 제283호(시행 2024-07-01, 폐지 2025-07-01) [별표 4] 출처입니다.
# 배점한도·계수·기준비율·통과점수는 현행(제325호·제373호)과 완전히 같습니다.
# 근거: docs/analysis/mois_academic_old_versions_apply_20261118.md,
#       .orca/mois_academic_band_old_versions_20261118.md 1.2절·2절 원문 인용
_SRC_MOIS_ACADEMIC_BAND_283 = (
    "행정안전부 예규 「지방자치단체 입찰시 낙찰자 결정기준」 [시행 2024. 7. 1.]"
    "[행정안전부 예규 제283호] 제2장의2 기술·학술연구 용역 적격심사 세부기준 [별표 4] "
    "학술연구용역 평가기준 (2. 입찰가격 배점한도: 추정가격 2억이상 30·2억미만 1억이상 60·"
    "1억미만 65, 평점 = 배점한도 - 2x|88 - 입찰가격/예정가격x100|, 제5절 낙찰자 결정 1. "
    "학술연구용역 적격통과점수 85점); .orca/mois_academic_band_old_versions_20261118.md"
)
# 행안부 예규 제2장의2 [별표 2] 4. P.Q 비대상 기술용역의 2억미만 1억이상 열입니다.
# 제325호(시행 2025-07-01)·제344호(시행 2025-12-01)·제373호(시행 2026-07-01) 세 판이
# 같은 값을 인쇄합니다. 87.745%는 예규 산식 제목에 인쇄된 값이라 공고 인용이 아닙니다.
_SRC_MOIS_TECH_BAND = (
    "행정안전부 예규 「지방자치단체 입찰시 낙찰자 결정기준」 [시행 2025. 7. 1.]"
    "[행정안전부 예규 제325호]·[시행 2026. 7. 1.][제373호] 제2장의2 기술·학술연구 용역 "
    "적격심사 세부기준 [별표 2] 4. 추정가격 2억미만 1억이상 평가기준 "
    "(입찰가격 배점한도 80, 평점 = 80 - 20x|88 - 입찰가격/예정가격x100|, "
    "낙찰하한율 87.745%, 제5절 낙찰자 결정 1. 추정가격 10억원 미만 용역 적격통과점수 95점); "
    "docs/analysis/mois_other_band_rule_source_20261106.md"
)
# 같은 띠라도 기준 문서가 갈리는 표기입니다. 이 표기가 있으면 학술연구 열로 확정하지 않습니다.
_MOIS_ACADEMIC_BAND_EXCLUDED_MARKERS = ("2억미만", "1억이상")

_MOIS_ACADEMIC_BAND_RULES_WITH_283: tuple[EvaluationRule, ...] = (
    # 행안부 예규 제283호(시행 2024-07-01, 폐지 2025-07-01) 구판 규칙 2종.
    # 값(배점한도·계수·기준비율·통과점수)은 현행(20250701)과 완전히 같고
    # superseded_date="2025-07-01" 로 시행 구간이 겹치지 않습니다.
    # D25 격리 조건(1억이상·2억미만 동시 존재 → 첨부 판별 전용)은
    # 현행과 같이 patterns 에서 해당 표기를 제외합니다.
    # 근거: .orca/mois_academic_band_old_versions_20261118.md 1.2절·4.1절
    EvaluationRule(
        rule_id="SERVC_LOCAL_MOIS_ACADEMIC_20240701_UNDER_1E",
        service_type="ACADEMIC",
        table_name="행안부 예규 제2장의2 [별표 4] 학술연구용역 (추정가격 1억미만, 구판)",
        description="추정가격 1억미만 학술연구용역 평가기준 (행안부 예규 제283호 [별표 4])",
        effective_date="2024-07-01",
        superseded_date="2025-07-01",
        source=(
            "행정안전부 예규 제283호(시행 2024-07-01) "
            "제2장의2 [별표 4] 학술연구용역 평가기준 1억미만 열"
        ),
        patterns=("추정가격 1억미만", "추정가격 1억 미만"),
        lwlt_rate=Decimal("80.495"),
        base_rate=Decimal("0.88"),
        max_price_score=Decimal("65"),
        multiplier=Decimal("2"),
        pass_threshold=Decimal("85"),
        quant_basis=QUANT_BASIS_AGENCY_DOCUMENT_NOT_LOADED,
        score_table_source=_SRC_MOIS_ACADEMIC_BAND_283,
    ),
    EvaluationRule(
        rule_id="SERVC_LOCAL_MOIS_ACADEMIC_20240701_OVER_2E",
        service_type="ACADEMIC",
        table_name="행안부 예규 제2장의2 [별표 4] 학술연구용역 (추정가격 2억이상, 구판)",
        description="추정가격 2억이상 학술연구용역 평가기준 (행안부 예규 제283호 [별표 4])",
        effective_date="2024-07-01",
        superseded_date="2025-07-01",
        source=(
            "행정안전부 예규 제283호(시행 2024-07-01) "
            "제2장의2 [별표 4] 학술연구용역 평가기준 2억이상 열"
        ),
        patterns=("추정가격 2억이상", "추정가격 2억 이상"),
        lwlt_rate=Decimal("80.495"),
        base_rate=Decimal("0.88"),
        max_price_score=Decimal("30"),
        multiplier=Decimal("2"),
        pass_threshold=Decimal("85"),
        quant_basis=QUANT_BASIS_AGENCY_DOCUMENT_NOT_LOADED,
        score_table_source=_SRC_MOIS_ACADEMIC_BAND_283,
    ),
    EvaluationRule(
        rule_id="SERVC_LOCAL_MOIS_ACADEMIC_20240701_1E_2E",
        service_type="ACADEMIC",
        table_name="행안부 예규 제2장의2 [별표 4] 학술연구용역 (추정가격 2억미만 1억이상, 구판)",
        description="추정가격 2억미만 1억이상 학술연구용역 평가기준 (행안부 예규 제283호 [별표 4])",
        effective_date="2024-07-01",
        superseded_date="2025-07-01",
        source=(
            "행정안전부 예규 제283호(시행 2024-07-01) "
            "제2장의2 [별표 4] 학술연구용역 평가기준 2억미만 1억이상 열"
        ),
        patterns=("추정가격 2억미만 1억이상", "추정가격 2억 미만 1억 이상"),
        lwlt_rate=Decimal("80.495"),
        base_rate=Decimal("0.88"),
        max_price_score=Decimal("60"),
        multiplier=Decimal("2"),
        pass_threshold=Decimal("85"),
        quant_basis=QUANT_BASIS_AGENCY_DOCUMENT_NOT_LOADED,
        score_table_source=_SRC_MOIS_ACADEMIC_BAND_283,
    ),
    EvaluationRule(
        rule_id="SERVC_LOCAL_MOIS_ACADEMIC_20250701_UNDER_1E",
        service_type="ACADEMIC",
        table_name="행안부 예규 제2장의2 [별표 4] 학술연구용역 (추정가격 1억미만)",
        description="추정가격 1억미만 학술연구용역 평가기준 (행안부 예규 제2장의2 [별표 4])",
        # 제325호(시행 2025-07-01)와 제373호(시행 2026-07-01)를 인용한 공고문의 낙찰하한율
        # 80.495%·통과점수 85점이 같아 창 안(2025-10 이후) 공고를 모두 덮는 앞 시행일로 둡니다.
        effective_date="2025-07-01",
        source=(
            "행정안전부 예규 제325호(시행 2025-07-01)·제373호(시행 2026-07-01) "
            "제2장의2 [별표 4] 학술연구용역 평가기준 1억미만 열"
        ),
        patterns=("추정가격 1억미만", "추정가격 1억 미만"),
        lwlt_rate=Decimal("80.495"),
        base_rate=Decimal("0.88"),
        max_price_score=Decimal("65"),
        multiplier=Decimal("2"),
        pass_threshold=Decimal("85"),
        quant_basis=QUANT_BASIS_AGENCY_DOCUMENT_NOT_LOADED,
        score_table_source=_SRC_MOIS_ACADEMIC_BAND,
    ),
    EvaluationRule(
        rule_id="SERVC_LOCAL_MOIS_ACADEMIC_20250701_OVER_2E",
        service_type="ACADEMIC",
        table_name="행안부 예규 제2장의2 [별표 4] 학술연구용역 (추정가격 2억이상)",
        description="추정가격 2억이상 학술연구용역 평가기준 (행안부 예규 제2장의2 [별표 4])",
        effective_date="2025-07-01",
        source=(
            "행정안전부 예규 제325호(시행 2025-07-01)·제373호(시행 2026-07-01) "
            "제2장의2 [별표 4] 학술연구용역 평가기준 2억이상 열"
        ),
        patterns=("추정가격 2억이상", "추정가격 2억 이상"),
        lwlt_rate=Decimal("80.495"),
        base_rate=Decimal("0.88"),
        max_price_score=Decimal("30"),
        multiplier=Decimal("2"),
        pass_threshold=Decimal("85"),
        quant_basis=QUANT_BASIS_AGENCY_DOCUMENT_NOT_LOADED,
        score_table_source=_SRC_MOIS_ACADEMIC_BAND,
    ),
)

MOIS_ACADEMIC_BAND_RULES_283: tuple[EvaluationRule, ...] = tuple(
    rule for rule in _MOIS_ACADEMIC_BAND_RULES_WITH_283 if rule.effective_date == "2024-07-01"
)
MOIS_ACADEMIC_BAND_RULES: tuple[EvaluationRule, ...] = tuple(
    rule for rule in _MOIS_ACADEMIC_BAND_RULES_WITH_283 if rule.effective_date != "2024-07-01"
)

# 첨부 판별로 학술연구가 확인된 공고에만 쓴다. 낙찰방법명 매칭에 쓰지 않는다.
# '추정가격 2억미만 1억이상' 표기는 공고마다 기준 문서가 갈려 낙찰방법명만으로는 확정하지
# 않으므로, 첨부 문서로 학술연구용역이 확인된 공고의 조회에만 이 규칙을 씁니다.
# 구판(제283호, 시행 2024-07-01)과 현행(제325호, 시행 2025-07-01)을 모두 담으며,
# _narrow_to_current_regime 이 공고일로 판본을 고릅니다.
# D25 격리 조건(1억이상·2억미만 동시 존재 → 첨부 판별 전용)은 현행과 같습니다.
# 근거: .orca/mois_academic_band_old_versions_20261118.md 1.2절·4.1절
_MOIS_ACADEMIC_BAND_ATTACHMENT_ONLY_RULES_WITH_283: tuple[EvaluationRule, ...] = (
    EvaluationRule(
        rule_id="SERVC_LOCAL_MOIS_ACADEMIC_20240701_1E_2E",
        service_type="ACADEMIC",
        table_name="행안부 예규 제2장의2 [별표 4] 학술연구용역 (추정가격 2억미만 1억이상, 구판)",
        description="추정가격 2억미만 1억이상 학술연구용역 평가기준 (행안부 예규 제283호 [별표 4])",
        effective_date="2024-07-01",
        superseded_date="2025-07-01",
        source=(
            "행정안전부 예규 제283호(시행 2024-07-01) "
            "제2장의2 [별표 4] 학술연구용역 평가기준 2억미만 1억이상 열"
        ),
        patterns=("추정가격 2억미만 1억이상", "추정가격 2억 미만 1억 이상"),
        lwlt_rate=Decimal("80.495"),
        base_rate=Decimal("0.88"),
        max_price_score=Decimal("60"),
        multiplier=Decimal("2"),
        pass_threshold=Decimal("85"),
        quant_basis=QUANT_BASIS_AGENCY_DOCUMENT_NOT_LOADED,
        score_table_source=_SRC_MOIS_ACADEMIC_BAND_283,
    ),
    EvaluationRule(
        rule_id="SERVC_LOCAL_MOIS_ACADEMIC_20250701_1E_2E",
        service_type="ACADEMIC",
        table_name="행안부 예규 제2장의2 [별표 4] 학술연구용역 (추정가격 2억미만 1억이상)",
        description="추정가격 2억미만 1억이상 학술연구용역 평가기준 (행안부 예규 제2장의2 [별표 4])",
        effective_date="2025-07-01",
        source=(
            "행정안전부 예규 제325호(시행 2025-07-01)·제373호(시행 2026-07-01) "
            "제2장의2 [별표 4] 학술연구용역 평가기준 2억미만 1억이상 열"
        ),
        patterns=("추정가격 2억미만 1억이상", "추정가격 2억 미만 1억 이상"),
        lwlt_rate=Decimal("80.495"),
        base_rate=Decimal("0.88"),
        max_price_score=Decimal("60"),
        multiplier=Decimal("2"),
        pass_threshold=Decimal("85"),
        quant_basis=QUANT_BASIS_AGENCY_DOCUMENT_NOT_LOADED,
        score_table_source=_SRC_MOIS_ACADEMIC_BAND,
    ),
)
MOIS_ACADEMIC_BAND_ATTACHMENT_ONLY_RULES: tuple[EvaluationRule, ...] = tuple(
    rule
    for rule in _MOIS_ACADEMIC_BAND_ATTACHMENT_ONLY_RULES_WITH_283
    if rule.effective_date != "2024-07-01"
)

MOIS_ACADEMIC_BAND_WARNING = (
    "낙찰방법명이 추정가격 띠만 적은 지방계약 공고라 행정안전부 예규 제2장의2 [별표 4] "
    "학술연구용역 평가기준의 해당 열을 적용했습니다."
)

MOIS_ACADEMIC_ATTACHMENT_WARNING = (
    "첨부 공고문이 행정안전부 예규 제2장의2 [별표 4] 학술연구용역 평가기준을 지정해 "
    "그 2억미만 1억이상 열을 적용했습니다."
)

# 첨부 판별이 조달청 기준(PPS)으로 확정된 '2억미만 1억이상' 띠 공고의 구제 분기입니다.
# 조달청 일반용역 적격심사 세부기준 원문에는 1억~2억 띠가 없고, 첨부가 [별표 1]
# 학술연구용역을 지목하면 공고일 판본의 학술연구용역 고시금액 미만 규칙이 그 띠를
# 담당합니다. 근거: docs/analysis/pps_band_1e2e_check_20261106.md 2.2, 4.3
_PPS_ATTACHMENT_BAND_MARKERS = ("2억미만", "1억이상")
PPS_ACADEMIC_BAND_ATTACHMENT_WARNING = (
    "첨부 공고문이 조달청 [별표 1] 학술연구용역을 지정해, 추정가격 2억미만 1억이상 "
    "표기를 조달청 학술연구용역 고시금액 미만 규칙으로 계산했습니다."
)

# 첨부 판별로 기술용역이 확인된 공고에만 쓴다. 낙찰방법명 매칭에 쓰지 않는다.
# '추정가격 2억미만 1억이상' 표기는 공고마다 기준 문서가 갈려 낙찰방법명만으로는 확정하지
# 않으므로, 첨부 문서로 [별표 2] 4. 기술용역이 확인된 공고의 조회에만 이 규칙을 씁니다.
MOIS_TECH_BAND_RULES: tuple[EvaluationRule, ...] = (
    EvaluationRule(
        rule_id="SERVC_LOCAL_MOIS_TECH_20250701_1E_2E",
        service_type="TECH",
        table_name="행안부 예규 제2장의2 [별표 2] 4. 기술용역 (추정가격 2억미만 1억이상)",
        description="추정가격 2억미만 1억이상 P.Q 비대상 기술용역 평가기준 (행안부 예규 제2장의2 [별표 2])",
        effective_date="2025-07-01",
        source=(
            "행정안전부 예규 제325호(시행 2025-07-01)·제373호(시행 2026-07-01) "
            "제2장의2 [별표 2] 4. P.Q 비대상 기술용역 2억미만 1억이상 열"
        ),
        patterns=("추정가격 2억미만 1억이상", "추정가격 2억 미만 1억 이상"),
        lwlt_rate=Decimal("87.745"),
        base_rate=Decimal("0.88"),
        max_price_score=Decimal("80"),
        multiplier=Decimal("20"),
        pass_threshold=Decimal("95"),
        quant_basis=QUANT_BASIS_AGENCY_DOCUMENT_NOT_LOADED,
        score_table_source=_SRC_MOIS_TECH_BAND,
    ),
)

MOIS_TECH_ATTACHMENT_WARNING = (
    "첨부 공고문이 행정안전부 예규 제2장의2 [별표 2] 4. P.Q 비대상 기술용역 평가기준을 "
    "지정해 그 2억미만 1억이상 열을 적용했습니다."
)


def select_mois_academic_band_rule(
    method_name: str | None,
    raw_data: dict[str, Any] | None = None,
    announced: date | None = None,
) -> EvaluationRule | None:
    """낙찰방법명이 학술연구 띠 표기일 때 행안부 [별표 4] 해당 열 규칙을 돌려줍니다.

    '추정가격 1억미만'·'2억이상' 은 낙찰방법명만으로 확정합니다. '추정가격 2억미만
    1억이상' 은 공고마다 기준 문서가 갈려 낙찰방법명만으로는 확정하지 않고, 조달분류가
    학술연구서비스 계열일 때만 그 띠의 학술연구 열로 확정합니다(D25).
    """
    name = method_name or ""
    if not name:
        return None
    if any(marker in name for marker in _MOIS_ACADEMIC_BAND_EXCLUDED_MARKERS):
        if not all(marker in name for marker in _MOIS_ACADEMIC_BAND_EXCLUDED_MARKERS):
            return None
        if not _is_academic_band_classification(raw_data):
            return None
        is_283 = announced is not None and date(2024, 7, 1) <= announced < date(2025, 7, 1)
        attachment_rules = (
            MOIS_ACADEMIC_BAND_RULES_283 if is_283 else MOIS_ACADEMIC_BAND_ATTACHMENT_ONLY_RULES
        )
        attachment_rules = tuple(
            rule for rule in attachment_rules if rule.rule_id.endswith("_1E_2E")
        )
        narrowed = _narrow_to_current_regime(attachment_rules, announced)
        return narrowed[0] if narrowed else None
    rule_pool = (
        MOIS_ACADEMIC_BAND_RULES_283
        if announced is not None and date(2024, 7, 1) <= announced < date(2025, 7, 1)
        else MOIS_ACADEMIC_BAND_RULES
    )
    for rule in _narrow_to_current_regime(rule_pool, announced):
        if match_rule_by_mthd_nm(name, rules=(rule,)) is not None:
            return rule
    return None


def get_mois_academic_attachment_rule(
    band: str, announced: date | None = None
) -> EvaluationRule | None:
    """첨부 판별로 학술연구가 확인된 공고의 띠 열 규칙을 돌려줍니다.

    band 가 '1E_2E' 일 때만 행안부 [별표 4] 2억미만 1억이상 열 규칙을 돌려줍니다.
    공고일(announced)로 구판(2024-07-01)과 현행(2025-07-01)을 가립니다.
    """
    if band != "1E_2E":
        return None
    narrowed = _narrow_to_current_regime(MOIS_ACADEMIC_BAND_ATTACHMENT_ONLY_RULES, announced)
    return narrowed[0] if narrowed else None


def get_mois_tech_attachment_rule(band: str) -> EvaluationRule | None:
    """첨부 판별로 기술용역이 확인된 공고의 띠 열 규칙을 돌려줍니다.

    band 가 '1E_2E' 일 때만 행안부 [별표 2] 4. 2억미만 1억이상 열 규칙을 돌려줍니다.
    """
    if band == "1E_2E":
        return MOIS_TECH_BAND_RULES[0]
    return None


# 낙찰방법명·조달분류에서 시·도 별표의 용역 세부유형을 정하는 신호. 자동 확정이 아니라
# 후보를 좁히는 데만 쓰고, 단순노무는 낙찰방법명 표기 또는 사용자 선택으로만 확정합니다(D5).
_METHOD_SERVICE_MARKERS: tuple[tuple[str, str], ...] = (
    ("생활폐기물", "WASTE_HOUSEHOLD"),
    ("폐기물", "WASTE"),
    ("시설분야", "FACILITY"),
    ("보험", "INSURANCE"),
    ("육상운송", "LAND_TRANSPORT"),
    ("여객", "LAND_TRANSPORT"),
    ("화물", "LAND_TRANSPORT"),
    ("소프트웨어", "SW"),
    ("수리ㆍ점검", "REPAIR_INSPECTION"),
    ("수리", "REPAIR_INSPECTION"),
    ("임대차", "LEASE"),
    ("수요기관 지정형", "DEMAND_AGENCY"),
    ("학술연구", "ACADEMIC"),
    ("어장", "FISHERY_CLEANUP"),
    # 청사관리용역은 위 표기와 겹치지 않을 때만 세부유형으로 읽습니다. 다른 표기보다
    # 뒤에 두어 '폐기물'·'시설분야' 등 기존 표기가 있는 낙찰방법명의 세부유형을 바꾸지
    # 않습니다. BUILDING_MANAGEMENT 별표가 없는 시·도는 아래에서 GENERAL·미판정으로
    # 되돌려 종전 판정을 그대로 유지합니다.
    ("청사관리", "BUILDING_MANAGEMENT"),
)
_PROCUREMENT_SERVICE_MARKERS: tuple[tuple[str, str], ...] = (
    ("폐기물", "WASTE"),
    ("소프트웨어", "SW"),
    ("학술연구", "ACADEMIC"),
    ("임대", "LEASE"),
)
_PROCUREMENT_CLASS_KEYS = (
    "pubPrcrmntLrgClsfcNm",
    "pubPrcrmntMidClsfcNm",
    "pubPrcrmntClsfcNm",
    "pubPrcrmntDtlClsfcNm",
)
# 건설폐기물 판정 보조 신호. 공고명 표기(가연성폐기물·폐아스콘·건설오니 등)가 흔들려도
# 조달분류는 '건설폐기물처리서비스' 로 일정하므로 공고명 '건설폐기물' 과 병행(OR)합니다.
_CDW_PROCUREMENT_CLASS_MARKER = "건설폐기물처리서비스"
_SIMPLE_LABOR_RECOMMEND_KEYWORDS = ("청소", "경비", "시설관리", "주차", "미화")
_FISHERY_CLEANUP_RECOMMEND_KEYWORDS = ("어장정화", "어장정비", "해양쓰레기", "어장")

# 조달분류가 학술연구 계열임을 가리키는 표기입니다. 조달청 분류체계는 중분류를
# '학술연구서비스'로 두고 소분류를 '기타연구조사서비스'·'교통연구조사서비스' 등으로
# 나누므로 네 필드를 모두 확인합니다(2026-11-07 실측: R26BK01310604 중분류
# '학술연구서비스', R26BK01422491 소분류 '교통연구조사서비스').
_ACADEMIC_CLASS_MARKER = "학술연구"


def _is_academic_band_classification(raw_data: dict[str, Any] | None) -> bool:
    """조달분류 네 필드 중 하나라도 학술연구 표기를 담고 있는지 봅니다.

    낙찰방법 적용 기준(sucsfbidMthdAppStd)의 학술연구 표기는 확정 근거로 쓰지 않습니다.
    이 값만 있는 공고는 학술 띠로 확정하지 않고 종전 차단을 유지합니다(D25).
    """
    data = raw_data if isinstance(raw_data, dict) else {}
    return any(
        _ACADEMIC_CLASS_MARKER in str(data.get(key) or "") for key in _PROCUREMENT_CLASS_KEYS
    )


# 낙찰방법명의 여객·화물 표기가 서로 어긋날 때 조달분류로 교정하는 신호입니다.
# 화물 표기를 여객으로 되돌리는 한 방향만 두고(D19), 조달청 경로에서만 씁니다(D21).
# 조달분류 소분류 표기는 '도로여객운송서비스'이고 낙찰방법명 여객 표기는 '여객'입니다.
_FREIGHT_MARKER = "화물"
_PASSENGER_MARKER = "여객"


def correct_passenger_method_name(
    method_name: str | None, raw_data: dict[str, Any] | None
) -> tuple[str | None, bool]:
    """낙찰방법명이 화물인데 조달분류가 여객이면 여객 표기로 교정합니다.

    반환: (교정된 낙찰방법명, 교정 여부). 교정하지 않으면 받은 값을 그대로 돌려줍니다.
    여객->화물 역방향은 교정하지 않고, 조달분류가 여객 표기를 담지 않아도 교정하지
    않습니다. 낙찰방법명에 화물과 여객이 함께 있으면 어느 쪽이 정본인지 알 수 없어
    교정하지 않습니다.
    """
    name = method_name or ""
    if not name or _FREIGHT_MARKER not in name or _PASSENGER_MARKER in name:
        return method_name, False
    data = raw_data if isinstance(raw_data, dict) else {}
    class_text = " ".join(str(data.get(key) or "") for key in _PROCUREMENT_CLASS_KEYS)
    if _PASSENGER_MARKER not in class_text:
        return method_name, False
    return name.replace(_FREIGHT_MARKER, _PASSENGER_MARKER), True


PASSENGER_METHOD_CORRECTION_WARNING = (
    "낙찰방법명은 화물 육상운송용역인데 조달분류가 여객 운송서비스라, 조달분류에 맞춰 "
    "여객 육상운송용역 규칙으로 교정했습니다(D16·D19·D21)."
)


def resolve_local_service_type(
    raw_data: dict[str, Any] | None, method_name: str | None
) -> tuple[str, str, str | None]:
    """시·도 별표의 용역 세부유형을 (service_type, 근거, 미판정 사유)로 돌려줍니다.

    판정 순서: 낙찰방법명의 단순노무·별표 식별 문자열 -> 조달분류 -> 미판정(GENERAL).
    단순노무 여부는 낙찰방법명에 '단순노무' 가 있을 때만 확정합니다(D5).
    """
    name = method_name or ""
    if "단순노무" in name:
        return "SIMPLE_LABOR", "METHOD_NAME", None
    for marker, service_type in _METHOD_SERVICE_MARKERS:
        if marker in name:
            return service_type, "METHOD_NAME", None
    data = raw_data if isinstance(raw_data, dict) else {}
    class_text = " ".join(str(data.get(key) or "") for key in _PROCUREMENT_CLASS_KEYS)
    for marker, service_type in _PROCUREMENT_SERVICE_MARKERS:
        if marker in class_text:
            return service_type, "PROCUREMENT_CLASS", None
    return "GENERAL", "UNRESOLVED", "낙찰방법명과 조달분류에서 용역 세부유형을 확정하지 못했습니다."


def _recommend_local_service_type(
    raw_data: dict[str, Any] | None, method_name: str | None
) -> str | None:
    """공고명·조달분류 키워드로 어장정화·단순노무 별표를 추천합니다. 확정하지 않습니다."""
    data = raw_data if isinstance(raw_data, dict) else {}
    text = " ".join(
        [
            method_name or "",
            str(data.get("bidNtceNm") or ""),
            *(str(data.get(key) or "") for key in _PROCUREMENT_CLASS_KEYS),
        ]
    )
    for keyword in _FISHERY_CLEANUP_RECOMMEND_KEYWORDS:
        if keyword in text:
            return f"FISHERY_CLEANUP 추천 (공고명·조달분류 키워드 '{keyword}')"
    for keyword in _SIMPLE_LABOR_RECOMMEND_KEYWORDS:
        if keyword in text:
            return f"SIMPLE_LABOR 추천 (공고명·조달분류 키워드 '{keyword}')"
    return None


# 중소기업자간(또는 중소기업간) 경쟁제품 대상/비대상 표기. 세종 SW·육상운송은 같은 별표
# 안에서 대상 여부로 k·낙찰하한율·통과점수가 갈리므로 비대상 규칙과 대상(_SME) 규칙을
# 나눠 두고 이 표기로 하나를 고릅니다. 근거 표기가 없으면 자동 확정하지 않습니다.
_SME_NON_TARGET_MARKER = "비대상"
_SME_TARGET_MARKERS = ("중소기업자간", "중소기업간")
_SME_SERVICE_TYPE_BY_BASE: dict[str, str] = {
    "SW": "SW_SME",
    "LAND_TRANSPORT": "LAND_TRANSPORT_SME",
}


def _classify_sme_competition(text: str) -> str | None:
    """중소기업자간 경쟁제품 대상 여부를 'TARGET'/'NON_TARGET'/None 으로 돌려줍니다.

    '비대상' 이 있으면 대상 표기가 함께 있어도 비대상으로 봅니다. '중소기업자간 경쟁제품
    비대상' 을 대상으로 오인하면 통과점수가 3점 높아져 낙찰 판정이 뒤집힙니다.
    """
    if _SME_NON_TARGET_MARKER in text:
        return "NON_TARGET"
    if any(marker in text for marker in _SME_TARGET_MARKERS):
        return "TARGET"
    return None


def _rule_applies_to_announcement(rule: EvaluationRule, announced: date | None) -> bool:
    """규칙의 효력 구간(시행일 이상, superseded_date 미만)에 공고일이 드는지 봅니다."""
    if announced is None:
        return False
    if date.fromisoformat(rule.effective_date) > announced:
        return False
    if rule.superseded_date is None:
        return True
    return announced < date.fromisoformat(rule.superseded_date)


def _narrow_to_current_regime(
    rules: Sequence[EvaluationRule], announced: date | None
) -> list[EvaluationRule]:
    """같은 세부유형에 구판·현행이 함께 있으면 공고일이 효력 구간에 드는 규칙만 남깁니다.

    구판(예: 전라남도 예규 제1075호)과 현행(통합 지침)이 같은 시·도·세부유형으로 함께
    걸리면, 공고일이 구간에 드는 하나만 남겨 구판과 현행을 가립니다. 기관 규칙도 판본마다
    규칙 ID 를 두므로(D09 A, 예: 한국지역난방공사 2023-07-19·2026-01-01·2026-08-18판)
    같은 원리로 공고일이 드는 판본 하나를 고릅니다. 구간에 드는 규칙이
    없으면(모두 시행 전) 시행일이 가장 늦은 현행 규칙을 남겨, 종전처럼 시행일 대조에서
    RULE_REGIME_MISMATCH 로 막습니다. 공고일이 없으면 폐지되지 않은 현행 규칙을 남겨
    종전 판정을 유지합니다.
    """
    by_service_type: dict[str, list[EvaluationRule]] = {}
    for rule in rules:
        by_service_type.setdefault(rule.service_type, []).append(rule)
    narrowed: list[EvaluationRule] = []
    for group in by_service_type.values():
        if len(group) == 1:
            narrowed.extend(group)
            continue
        if announced is None:
            narrowed.extend([rule for rule in group if rule.superseded_date is None] or group)
            continue
        in_window = [rule for rule in group if _rule_applies_to_announcement(rule, announced)]
        if len(in_window) == 1:
            narrowed.extend(in_window)
        elif not in_window:
            narrowed.append(max(group, key=lambda rule: rule.effective_date))
        else:
            narrowed.extend(group)
    return narrowed


_JEONNAM_CITIES_FOR_LEGACY = (
    "목포",
    "여수",
    "순천",
    "나주",
    "광양",
    "담양",
    "곡성",
    "구례",
    "고흥",
    "보성",
    "화순",
    "장흥",
    "강진",
    "해남",
    "영암",
    "무안",
    "함평",
    "영광",
    "장성",
    "완도",
    "진도",
    "신안",
)
_GWANGJU_DISTRICTS_FOR_LEGACY = ("동구", "서구", "남구", "북구", "광산구")


def _legacy_merged_institution_code(name: str | None) -> tuple[str, str] | None:
    """통합 명칭으로 등록된 수요기관명에서 옛 계열 시·도 코드를 판별합니다."""
    if not name:
        return None
    text = re.sub(r"\s+", "", str(name))
    prefixes = ("전남광주통합특별시교육청", "전남광주통합특별시")
    changed = True
    while changed:
        changed = False
        for prefix in prefixes:
            if text.startswith(prefix):
                text = text[len(prefix) :]
                changed = True
                break
    if not text:
        return None
    token = text
    if token.startswith("광주"):
        return ("29", "광주광역시")
    if token in _GWANGJU_DISTRICTS_FOR_LEGACY:
        return ("29", "광주광역시")
    if token.startswith("무안청사") or token.startswith("전라남도"):
        return ("46", "전라남도")
    if any(token.startswith(city) for city in _JEONNAM_CITIES_FOR_LEGACY):
        return ("46", "전라남도")
    return None


def _is_gwangju_metro_institution(name: str | None) -> bool:
    """광주광역시(광역) 본청·소속기관 공고인지 판정합니다.

    수요기관명이 광주광역시 또는 전남광주통합특별시 로 시작하고, 그 뒤가 동구·서구·
    남구·북구·광산구 가 아니며, '교육청' 이라는 낱말을 포함하지 않고, 지방공기업
    (공사·공단·재단) 이 아닌 공고를 본청·소속기관으로 봅니다.
    """
    if not name:
        return False
    text = re.sub(r"\s+", "", str(name))
    prefixes = ("광주광역시", "전남광주통합특별시")
    for prefix in prefixes:
        if text.startswith(prefix):
            rest = text[len(prefix) :]
            districts = ("동구", "서구", "남구", "북구", "광산구")
            if any(rest.startswith(district) for district in districts):
                return False
            if "교육청" in text:
                return False
            return not ("공사" in text or "공단" in text or "재단" in text)
    return False


def _select_local_rule(
    method_name: str | None,
    raw_data: dict[str, Any] | None,
    *,
    sido_code: str | None,
    sido_name: str | None,
    configured_service_type: str | None = None,
    announced: date | None = None,
    institution_name: str | None = None,
    announcement_institution_name: str | None = None,
) -> tuple[EvaluationRule | None, str | None, str, list[str]]:
    """LOCAL 규칙 후보를 수요기관 시·도와 용역 세부유형으로 골라 돌려줍니다.

    반환: (규칙, 차단 코드, 사유, 경고). 규칙을 못 고르면 차단 코드와 사유를 채웁니다.
    같은 시·도·세부유형에 구판과 현행이 함께 있으면 공고일로 하나를 가립니다.
    """
    warnings: list[str] = []

    def _applied(rule: EvaluationRule) -> tuple[EvaluationRule, str | None, str, list[str]]:
        return rule, None, "", list(warnings)

    # 통합특별시 출범(2026-07-16) 이전 공고에서 수요기관이 통합 명칭으로 등록돼 지역 코드가
    # 12 로 잡힌 경우, 수요기관명으로 옛 계열(전라남도 46·광주광역시 29)을 판별해 그 코드로
    # 지역 규칙 후보를 고릅니다. 판별 불가면 지금 동작(차단)을 유지합니다.
    effective_sido_code = sido_code
    effective_sido_name = sido_name
    legacy_determined = False
    merged_regime_change = date.fromisoformat("2026-07-16")
    if (
        announced is not None
        and announced < merged_regime_change
        and (sido_code == MERGED_REGION_CODE or sido_name == "전남광주통합특별시")
    ):
        legacy_name = institution_name
        if legacy_name is None and isinstance(raw_data, dict):
            legacy_name = raw_data.get("dminsttNm") or raw_data.get("demandInsttNm")
        if legacy_name is None:
            legacy_name = announcement_institution_name
        legacy = _legacy_merged_institution_code(legacy_name)
        if legacy is not None:
            effective_sido_code, effective_sido_name = legacy
            legacy_determined = True

    # 광주광역시(광역) 본청·소속기관 공고는 국제입찰 고시 금액(3.3억/3.5억) 경계 규칙을
    # 쓰고, 자치구 등 그 밖의 공고는 기존 5억원 경계 규칙을 씁니다. 수요기관명으로 가릅니다.
    metro_name = institution_name
    if metro_name is None and isinstance(raw_data, dict):
        metro_name = raw_data.get("dminsttNm") or raw_data.get("demandInsttNm")
    if metro_name is None:
        metro_name = announcement_institution_name
    is_gwangju_metro = _is_gwangju_metro_institution(metro_name)

    base_candidates = [
        rule
        for rule in LOCAL_RULES
        if _axis_matches(
            rule,
            institution_code=None,
            institution_name=None,
            region_code=effective_sido_code,
            region_name=effective_sido_name,
            contract_regime="LOCAL",
        )
    ]
    # 옛 계열로 바꾼 경우 통합 규칙(12)이 등가 판정으로 후보에 섞이지 않게 한다.
    if legacy_determined:
        base_candidates = [
            rule for rule in base_candidates if rule.region_code != MERGED_REGION_CODE
        ]
    if effective_sido_code == "29" or effective_sido_name == "광주광역시":

        def _is_gwangju_legacy(rule: EvaluationRule) -> bool:
            return "GWANGJU_20221115" in rule.rule_id

        if is_gwangju_metro:
            base_candidates = [
                r
                for r in base_candidates
                if not (_is_gwangju_legacy(r) and "_METRO_" not in r.rule_id)
            ]
        else:
            base_candidates = [
                r for r in base_candidates if not (_is_gwangju_legacy(r) and "_METRO_" in r.rule_id)
            ]

    # 세부기준 원문 정의 조항: 건설폐기물 처리용역 제외.
    # cdw_exclusion 이 선언된 규칙은 낙찰방법명이 환경부고시 건설폐기물 띠 표기에 맞는
    # 공고에는 적용하지 않고 기존 MoE 경로(SERVC_QUAL_MOE_CDW_*)를 쓴다.
    # 'band': 낙찰방법명 일치만으로 제외(대구).
    # 'named'·'notice_cited': 위 조건에 더해 건설폐기물 신호가 있을 때만 제외. 신호는 공고명
    # (bidNtceNm)의 '건설폐기물' 과 조달분류의 '건설폐기물처리서비스' 를 병행(OR)한다.
    # 'named_except_haul': 위 신호에 더해 공고명에 '처리' 가 있을 때만 제외(울산).
    cdw_excluded_any = False
    if select_moe_cdw_rule(method_name) is not None:
        data = raw_data if isinstance(raw_data, dict) else {}
        bid_name = str(data.get("bidNtceNm") or "")
        class_text = " ".join(str(data.get(key) or "") for key in _PROCUREMENT_CLASS_KEYS)
        is_cdw_notice = "건설폐기물" in bid_name or _CDW_PROCUREMENT_CLASS_MARKER in class_text

        removed = [
            rule for rule in base_candidates if _is_cdw_excluded(rule, bid_name, is_cdw_notice)
        ]
        cdw_excluded_any = len(removed) > 0
        base_candidates = [
            rule for rule in base_candidates if not _is_cdw_excluded(rule, bid_name, is_cdw_notice)
        ]

    region_rules = _narrow_to_current_regime(base_candidates, announced)
    if cdw_excluded_any:
        return None, BLOCK_CODE_LOCAL_RULE_NOT_FOUND, _LOCAL_NOT_FOUND_MESSAGE, warnings
    if not region_rules:
        return None, BLOCK_CODE_LOCAL_RULE_NOT_FOUND, _LOCAL_NOT_FOUND_MESSAGE, warnings

    if configured_service_type and configured_service_type.strip():
        service_type = configured_service_type.strip().upper()
        basis = "USER_SELECTION"
    else:
        service_type, basis, _ = resolve_local_service_type(raw_data, method_name)
        mois_academic_band = (
            service_type == "ACADEMIC"
            and basis == "PROCUREMENT_CLASS"
            and not _is_band_only_method(method_name)
            and select_mois_academic_band_rule(method_name, raw_data, announced) is not None
        )
        academic_scope_excluded = (
            mois_academic_band and effective_sido_code in LOCAL_ACADEMIC_SCOPE_EXCLUDED_SIDO_CODES
        )
        if mois_academic_band and not academic_scope_excluded:
            # 행안부 예규 학술연구 띠 규칙이 이미 적용되는 낙찰방법명 표기는 종전 판정을
            # 유지합니다. 조달분류 학술연구 표지만으로 세부유형을 앞당겨 확정하면 이
            # 공고들의 적용 규칙이 행안부 띠에서 시·도 일반 별표로 바뀝니다.
            service_type, basis = "GENERAL", "UNRESOLVED"
        if basis == "PROCUREMENT_CLASS" and service_type in {"ACADEMIC", "LEASE"}:
            has_own_rule = any(rule.service_type == service_type for rule in region_rules)
            has_general_rule = any(rule.service_type == "GENERAL" for rule in region_rules)
            if not has_own_rule and not has_general_rule:
                if academic_scope_excluded:
                    # 시·도 예규가 일반용역 정의에서 학술용역을 제외한 지역입니다. ACADEMIC 을
                    # GENERAL/UNRESOLVED 로 되돌리면 단순노무 단독 후보만 남아 D18 차단으로
                    # 끝나므로, LOCAL_RULE_NOT_FOUND 로 넘겨 아래 행안부 예규 제2장의2
                    # [별표 4] 학술연구용역 띠 구제가 계산하게 합니다.
                    return (
                        None,
                        BLOCK_CODE_LOCAL_RULE_NOT_FOUND,
                        LOCAL_ACADEMIC_SCOPE_EXCLUDED_REASON,
                        warnings,
                    )
                # 새 표지로 계산할 별표가 없는 지역은 종전 UNRESOLVED 판정을 유지해
                # 차단 코드(LOCAL_SERVICE_TYPE_UNRESOLVED 등)를 바꾸지 않습니다.
                service_type, basis = "GENERAL", "UNRESOLVED"

    # 청사관리용역 표기는 그 세부유형 별표가 등록된 시·도에서만 세부유형을 바꿉니다.
    # 등록되지 않은 시·도는 표기가 없던 종전과 똑같이 GENERAL·미판정 판정을 유지해,
    # 일반/단순노무 후보가 갈리는 지역의 차단 결과를 바꾸지 않습니다.
    if (
        basis == "METHOD_NAME"
        and service_type == "BUILDING_MANAGEMENT"
        and not any(rule.service_type == "BUILDING_MANAGEMENT" for rule in region_rules)
    ):
        service_type, basis = "GENERAL", "UNRESOLVED"

    if basis == "UNRESOLVED":
        general = [rule for rule in region_rules if rule.service_type == "GENERAL"]
        simple = [rule for rule in region_rules if rule.service_type == "SIMPLE_LABOR"]
        if general and simple:
            candidates = general + simple
            warnings.append(
                "후보 별표: "
                + ", ".join(f"{rule.rule_id} ({rule.table_name})" for rule in candidates)
            )
            recommendation = _recommend_local_service_type(raw_data, method_name)
            if recommendation:
                warnings.append(f"추천: {recommendation}")
            return (
                None,
                BLOCK_CODE_LOCAL_SERVICE_TYPE_UNRESOLVED,
                "단순노무 여부에 따라 적용 별표가 갈리는데 낙찰방법명에 '단순노무' 표기가 없습니다. "
                "용역 세부유형(local_service_type, 예: GENERAL 또는 SIMPLE_LABOR)을 선택해 주십시오.",
                warnings,
            )
        if general:
            return _applied(general[0])
        if simple:
            # GENERAL 후보가 없어 남은 SIMPLE_LABOR 단독 후보로 확정하던 경로입니다(D18).
            # 단순노무 표기가 없는 공고를 단순노무 별표로 확정하면 규칙값이 실제 기준과
            # 어긋나므로, 후보를 안내하고 사용자 선택을 받을 때까지 차단합니다.
            # 공고일이 후보 규칙의 효력 구간 밖이면 이 분기에서 확정하지 않고, 뒤의 시행일
            # 대조가 종전처럼 RULE_REGIME_MISMATCH 로 막게 둡니다.
            in_window = [
                rule
                for rule in simple
                if announced is None or _rule_applies_to_announcement(rule, announced)
            ]
            if not in_window:
                return _applied(simple[0])
            warnings.append(
                "후보 별표: "
                + ", ".join(f"{rule.rule_id} ({rule.table_name})" for rule in in_window)
            )
            recommendation = _recommend_local_service_type(raw_data, method_name)
            if recommendation:
                warnings.append(f"추천: {recommendation}")
            return (
                None,
                BLOCK_CODE_LOCAL_SERVICE_TYPE_UNRESOLVED,
                LOCAL_SIMPLE_LABOR_ONLY_REASON,
                warnings,
            )
        recommendation = _recommend_local_service_type(raw_data, method_name)
        if recommendation:
            warnings.append(f"추천: {recommendation}")
        return None, BLOCK_CODE_LOCAL_RULE_NOT_FOUND, _LOCAL_NOT_FOUND_MESSAGE, warnings

    candidates = [rule for rule in region_rules if rule.service_type == service_type]
    sme_type = _SME_SERVICE_TYPE_BY_BASE.get(service_type)
    if basis != "USER_SELECTION" and sme_type:
        sme_candidates = [rule for rule in region_rules if rule.service_type == sme_type]
        if sme_candidates:
            data = raw_data if isinstance(raw_data, dict) else {}
            status = _classify_sme_competition(f"{method_name or ''} {data.get('bidNtceNm') or ''}")
            if status == "TARGET":
                candidates = sme_candidates
            elif status != "NON_TARGET":
                pool = [*candidates, *sme_candidates]
                warnings.append(
                    "후보 별표: "
                    + ", ".join(f"{rule.rule_id} ({rule.table_name})" for rule in pool)
                )
                options = "/".join(sorted({rule.service_type for rule in pool}))
                return (
                    None,
                    BLOCK_CODE_LOCAL_SERVICE_TYPE_UNRESOLVED,
                    "중소기업자간 경쟁제품 대상/비대상 표기가 없어 적용 별표를 자동 확정하지 "
                    f"못했습니다. 용역 세부유형(local_service_type, 예: {options})을 선택해 주십시오.",
                    warnings,
                )
    if not candidates and service_type != "GENERAL":
        fallback = [rule for rule in region_rules if rule.service_type == "GENERAL"]
        if fallback:
            academic_band_fallback = (
                service_type == "ACADEMIC"
                and basis == "PROCUREMENT_CLASS"
                and _is_academic_band_classification(raw_data)
                and select_mois_academic_band_rule(method_name, raw_data, announced) is not None
            )
            if (
                academic_band_fallback
                and effective_sido_code in LOCAL_ACADEMIC_GENERAL_FALLBACK_BLOCK_CODES
            ):
                return (
                    None,
                    BLOCK_CODE_LOCAL_RULE_NOT_FOUND,
                    LOCAL_ACADEMIC_SCOPE_EXCLUDED_REASON,
                    warnings,
                )
            warnings.append(f"별표 유형 {service_type} 이(가) 없어 일반 별표를 적용했습니다.")
            candidates = fallback
    if not candidates:
        return None, BLOCK_CODE_LOCAL_RULE_NOT_FOUND, _LOCAL_NOT_FOUND_MESSAGE, warnings
    if len(candidates) > 1:
        warnings.append(
            "후보 별표: " + ", ".join(f"{rule.rule_id} ({rule.table_name})" for rule in candidates)
        )
        return (
            None,
            BLOCK_CODE_LOCAL_SERVICE_TYPE_UNRESOLVED,
            "같은 조건에 맞는 시·도 별표가 여러 개라 하나를 확정하지 못했습니다.",
            warnings,
        )
    return _applied(candidates[0])


# 조달청·지방조달청이 공고기관인 대행 공고는 수요기관 자체 기관 규칙을 배제하고 종전
# 조달청 규칙을 씁니다(2026-10-13 실측: 대행 공고는 조달청·개별 발주 기준을 인용). 이
# 배제를 확정하는 조문은 확인되지 않아 잠정 기본안이며, 끄려면 False 로 둡니다.
EXCLUDE_INSTITUTION_RULES_FOR_PPS_PROXY = True
_PPS_PROXY_NAME = "조달청"
_PPS_PROXY_CODE_PREFIX = "1230"


def _is_pps_proxy_announcement(institution_code: str | None, institution_name: str | None) -> bool:
    """공고기관이 조달청·지방조달청 계열인지 판정합니다.

    실측한 조달청 기관 코드는 1230XXX 대역이고 이름에 조달청이 들어갑니다.
    """
    if _PPS_PROXY_NAME in re.sub(r"\s+", "", institution_name or ""):
        return True
    return bool(institution_code and institution_code.strip().startswith(_PPS_PROXY_CODE_PREFIX))


def _normalize_institution_text(value: str | None) -> str:
    """기관 규칙 서비스 표기 대조용 정규화. 공백과 구분자를 지웁니다."""
    return re.sub(r"[\s·ㆍ・.,()\[\]{}\-_/]+", "", str(value or "")).lower()


def _institution_match_score(rule: EvaluationRule, text: str) -> int:
    """규칙의 서비스 표기 중 공고 텍스트에 들어 있는 가장 긴 것의 길이를 돌려줍니다.

    가장 긴 표기가 이기는 방식이라, 예를 들어 한국가스공사 공고에서 "시설분야용역"은
    "용역"보다 길어 시설분야 규칙이 선택됩니다.
    """
    normalized = _normalize_institution_text(text)
    best = 0
    for pattern in rule.patterns:
        token = _normalize_institution_text(pattern)
        if token and token in normalized:
            best = max(best, len(token))
    return best


def _rank_price_block_message(rule: EvaluationRule) -> str:
    """순위별 가격점수형 규칙의 계산 차단 사유 문장을 만듭니다.

    원문이 통과점수·낙찰하한율을 인쇄하지 않은 구조를 그대로 설명하고, 가격 산식으로
    투찰가를 역산하지 않는다는 사실을 남깁니다.
    """
    scores = rule.price_rank_scores
    first, last = scores[0], scores[-1]
    return (
        f"{rule.table_name}은 최고점자 선정 방식이며 입찰가격을 "
        f"{first.rank}~{last.rank}순위별 {first.score}~{last.score}점 고정 배점합니다. "
        "통과점수와 낙찰하한율이 없어 가격 산식으로 투찰가를 역산하지 않습니다."
    )


def _select_institution_rule(
    method_name: str | None,
    raw_data: dict[str, Any] | None,
    *,
    institution_code: str | None,
    institution_name: str | None,
    announcement_institution_code: str | None,
    announcement_institution_name: str | None,
) -> tuple[EvaluationRule | None, str | None, str, list[str]]:
    """수요기관 기관 규칙 후보를 수요기관 축과 낙찰방법명으로 골라 돌려줍니다.

    반환: (규칙, 차단 코드, 사유, 경고). 후보가 없으면 (None, None, "", []) 라 호출부가
    종전 조달청 경로를 그대로 씁니다. 공고기관이 조달청 대행이고 배제 플래그가 켜져 있으면
    기관 규칙을 고르지 않고 그 사실을 경고로 남깁니다. 같은 길이의 표기로 둘 이상이
    매칭되면 하나를 추측하지 않고 RULE_SCOPE_AMBIGUOUS 로 차단합니다.
    """
    warnings: list[str] = []
    candidates = [
        rule
        for rule in (
            *INSTITUTION_RULES,
            *PREDECESSOR_INSTITUTION_RULES,
            *QUALIFICATION_STANDARD_INSTITUTION_RULES,
        )
        if _axis_matches(
            rule,
            institution_code=institution_code,
            institution_name=institution_name,
            region_code=None,
            region_name=None,
            contract_regime=None,
        )
    ]
    # 같은 기관·세부유형에 구판·현행이 함께 있으면 공고일 효력 구간으로 가립니다.
    # (지방계약 _narrow_to_current_regime 와 같은 원리)
    data_for_date = raw_data if isinstance(raw_data, dict) else {}
    announced = _parse_announcement_date(data_for_date.get("bidNtceDt"))
    if announced is not None:
        # 지사·사업소 정확 코드 목록으로만 걸린 후보 가운데 아직 시행되지 않은 판본은
        # 후보에서 뺍니다. 본청 코드·이름으로 직접 맞은 기관은 종전처럼 남겨
        # RULE_REGIME_MISMATCH 로 차단합니다(시행일 불일치 차단 유지). 이렇게 해야
        # 2026-01-01판 이전 지사 공고가 새 판본과 코드만 맞아 차단으로 뒤집히지 않습니다.
        candidates = [
            rule
            for rule in candidates
            if not (
                institution_code
                and rule.institution_code != institution_code
                and rule.rule_id in INSTITUTION_RULE_EXACT_CODES
                and date.fromisoformat(rule.effective_date) > announced
            )
        ]
    candidates = _narrow_to_current_regime(candidates, announced)
    if not candidates:
        return None, None, "", warnings
    if EXCLUDE_INSTITUTION_RULES_FOR_PPS_PROXY and _is_pps_proxy_announcement(
        announcement_institution_code, announcement_institution_name
    ):
        return (
            None,
            None,
            "",
            ["공고기관이 조달청 대행이라 수요기관 기관 규칙을 배제하고 조달청 기준을 적용합니다."],
        )
    data = raw_data if isinstance(raw_data, dict) else {}
    # 공사 세부기준 원문에는 건설폐기물 제외 문구가 없습니다. 대신 건설폐기물처리용역
    # 공고문이 환경부고시 「건설폐기물처리용역 적격업체 평가기준」을 인용하므로
    # (evaluation_rules_institution._KDHC_CDW_CITATION), 그 공고에는 기관 폐기물 규칙을
    # 적용하지 않고 아래 환경부고시 경로로 넘깁니다.
    if select_moe_cdw_rule(method_name) is not None:
        bid_name = str(data.get("bidNtceNm") or "")
        class_text = " ".join(str(data.get(key) or "") for key in _PROCUREMENT_CLASS_KEYS)
        is_cdw_notice = "건설폐기물" in bid_name or _CDW_PROCUREMENT_CLASS_MARKER in class_text
        if any(_is_cdw_excluded(rule, bid_name, is_cdw_notice) for rule in candidates):
            candidates = [
                rule for rule in candidates if not _is_cdw_excluded(rule, bid_name, is_cdw_notice)
            ]
            warnings.append(
                "공고문이 환경부고시 「건설폐기물처리용역 적격업체 평가기준」을 인용해 "
                "기관 폐기물 규칙을 적용하지 않았습니다."
            )
            if not candidates:
                return None, None, "", warnings
    text = f"{method_name or ''} {data.get('bidNtceNm') or ''}"
    scored = [(rule, _institution_match_score(rule, text)) for rule in candidates]
    best = max(score for _, score in scored)
    if best <= 0:
        return None, None, "", warnings
    winners = [rule for rule, score in scored if score == best]
    if len(winners) > 1:
        joined = ", ".join(rule.rule_id for rule in winners)
        return (
            None,
            BLOCK_CODE_RULE_SCOPE_AMBIGUOUS,
            f"수요기관 기관 규칙이 여러 개 일치해 하나를 확정하지 못했습니다: {joined}",
            warnings,
        )
    return winners[0], None, "", warnings


def _normalized_price(value: Decimal | str | float | int | None) -> Decimal | None:
    """추정가격 입력을 구간 판정용 Decimal 로 정규화합니다. 0 이하는 미상으로 봅니다."""
    try:
        price = Decimal(str(value)) if value not in (None, "") else None
    except (ArithmeticError, TypeError, ValueError):
        return None
    return price if price is not None and price > 0 else None


def _band_lwlt_rate(
    rule: EvaluationRule,
    estimated_price: Decimal | None,
    *,
    bands: tuple[PriceBand, ...] | None = None,
) -> tuple[Decimal | None, str | None, str | None]:
    """공고 하한율이 없을 때 쓸 구간 하한율을 고릅니다.

    반환: (하한율, 구간 라벨, 미확정 사유). 셋째 값이 있으면 구간별 하한율이 서로 다른데
    추정가격을 몰라 구간을 고르지 못한 경우이며, 호출부는 규칙 대표값으로 추측하지 않고
    하한율을 미확정으로 남깁니다. 구간 하한율이 없는 규칙은 사유 없이 (None, None, None)
    이라 기존 규칙 대표값 경로가 그대로 유지됩니다.
    """
    if bands is None:
        bands = rule.price_bands or ()
    band_rates = {band.lwlt_rate for band in bands if band.lwlt_rate is not None}
    if not band_rates:
        return None, None, None
    if estimated_price is None:
        if len(band_rates) == 1:
            return next(iter(band_rates)), None, None
        return (
            None,
            None,
            "추정가격이 없어 구간별로 다른 낙찰하한율을 확정하지 못했습니다. "
            "추정가격을 입력해야 계산할 수 있습니다.",
        )
    band, _, reason = select_price_band(bands, estimated_price)
    if band is None:
        return None, None, reason
    if band.lwlt_rate is None:
        return None, None, None
    return band.lwlt_rate, band.label, None


# 별표와 구간 어디에도 낙찰하한율이 인쇄되지 않은 규칙에 남기는 경고입니다.
_BAND_LWLT_MISSING_WARNING = "별표에 낙찰하한율이 없어 최저 투찰금액을 비웁니다."

# 앞 단계(조달청) 결과가 남긴 하한율 경고를 거를 때 쓰는 접두 문자열입니다.
_STALE_LWLT_WARNING_PREFIXES = (
    "공고에 낙찰하한율이 명시되지 않아 별표 기본값(",
    "공고에 낙찰하한율이 명시되지 않아 별표 구간 하한율(",
    "공고 하한율(",
)


def _drop_stale_lwlt_warnings(warnings: Sequence[str]) -> list[str]:
    return [warning for warning in warnings if not warning.startswith(_STALE_LWLT_WARNING_PREFIXES)]


_CANDIDATE_ANNEX_WARNING_PREFIXES = ("후보 별표:", "추천:")


def _drop_candidate_annex_warnings(warnings: Sequence[str]) -> list[str]:
    """별표가 고정된 결과에서 후보 선택 안내를 뺍니다.

    고정 규칙으로 계산이 확정된 공고에는 후보 별표·추천 안내가 더 이상 선택
    대상이 아니므로 화면에 남기지 않습니다. 고정이 안 된 판정은 호출부가 이
    함수를 거치지 않아 종전 경고가 그대로 남습니다.
    """
    return [
        warning for warning in warnings if not warning.startswith(_CANDIDATE_ANNEX_WARNING_PREFIXES)
    ]


def _pinned_rule_lwlt_conflict(
    rule: EvaluationRule, sucsfbid_lwlt_rate: Any, estimated_price: Decimal | None
) -> bool:
    """공고 하한율이 고정 별표의 하한율(구간값 또는 대표값)과 다른지 봅니다.

    공고 하한율이 없거나 별표에 하한율이 인쇄되지 않았으면 비교할 근거가 없어 False 입니다.
    구간 하한율이 있으면 추정가격이 고른 구간값과, 구간을 못 고르면 구간값 집합과 견줍니다.
    """
    try:
        text = str(sucsfbid_lwlt_rate).strip() if sucsfbid_lwlt_rate is not None else ""
        parsed = Decimal(text) if text else None
    except (ArithmeticError, TypeError, ValueError):
        parsed = None
    if parsed is None or parsed <= 0:
        return False
    band_rates = {band.lwlt_rate for band in (rule.price_bands or ()) if band.lwlt_rate is not None}
    if band_rates:
        band_rate, _, _ = _band_lwlt_rate(rule, estimated_price)
        return parsed != band_rate if band_rate is not None else parsed not in band_rates
    return rule.lwlt_rate is not None and parsed != rule.lwlt_rate


# 4개 업종 잔여 수기심사 공고 가운데 공고문·첨부 원문으로 하한율 불일치 근거를 확인한
# 공고입니다. 공고번호별로 고정 규칙 키·인쇄 하한율을 대조하고, 화면 표시 하한율은 공고문
# 인쇄값을 쓰며 적용 별표 산식·통과점수는 고정한 규칙을 그대로 씁니다.
# 근거 인용은 docs/analysis/core4_residual_round2_20261221.md 에 있습니다.
_AUDITED_RECLASS_LWLT_EVIDENCE: dict[tuple[str, str], tuple[str, str]] = {
    ("R26BK01908279", "000"): ("SERVC_LOCAL_DAEGU_20260511_ATTACH_01", "89.995"),
    ("R26BK01916637", "000"): ("SERVC_LOCAL_GB_20260108_ATTACH_01", "86.745"),
    ("R26BK01851765", "000"): ("SERVC_LOCAL_INCHEON_20251224_SIMPLE_LABOR", "89.995"),
    ("R26BK01851771", "000"): ("SERVC_LOCAL_INCHEON_20251224_SIMPLE_LABOR", "89.995"),
    ("R26BK01780875", "000"): ("SERVC_LOCAL_GG_20250808_ATTACH_1_1", "89.995"),
    ("R26BK01525592", "000"): ("SERVC_LOCAL_GG_20250808_ATTACH_1_1", "87.745"),
    ("R26BK01282333", "000"): ("SERVC_LOCAL_SEOUL_20240812_SIMPLE_LABOR", "86.745"),
    ("R26BK01341524", "000"): ("SERVC_QUAL_POST_20260526_ATTACH_19", "87.995"),
    ("R26BK01367637", "000"): ("SERVC_QUAL_POST_20260526_ATTACH_19", "87.995"),
}


def _reclass_lwlt_conflict_original_evidence(
    rule_key: str | None,
    sucsfbid_lwlt_rate: Any,
    raw_data: dict[str, Any] | None,
) -> bool:
    """하한율 충돌을 원문 근거로 해소한 공고인지 공고번호와 인쇄 하한율로 봅니다.

    원문에 인쇄된 하한율과 적용 별표 산식·통과점수로 계산 가능함을 확인한 공고만
    목록에 둡니다. 별표9 수요기관 지정형은 원문에 하한율을 인쇄하지 않아 공고 API
    하한율을 씁니다.
    """
    data = raw_data if isinstance(raw_data, dict) else {}
    notice_no = str(data.get("bidNtceNo") or "").strip()
    notice_ord = str(data.get("bidNtceOrd") or "").strip()
    audited = _AUDITED_RECLASS_LWLT_EVIDENCE.get((notice_no, notice_ord))
    if audited is None:
        return False
    expected_key, expected_lwlt = audited
    if str(rule_key or "").strip() != expected_key:
        return False
    try:
        text = str(sucsfbid_lwlt_rate).strip() if sucsfbid_lwlt_rate is not None else ""
        parsed = Decimal(text) if text else None
    except (ArithmeticError, TypeError, ValueError):
        parsed = None
    if parsed is None or parsed <= 0:
        return False
    return f"{parsed.quantize(Decimal('0.001')):.3f}" == expected_lwlt


def _audited_pre_edition_rule(
    rule: EvaluationRule,
    rule_key: str | None,
    sucsfbid_lwlt_rate: Any,
    raw_data: dict[str, Any] | None,
    announced: date | None,
) -> EvaluationRule:
    """원문 근거로 확인한 공고가 현행 판 별표로 고정되면 공고일 판 같은 유형으로 되돌립니다.

    별표 9(수요기관 지정형)는 2026-260호에서 별표 17번이 19번으로 옮겨졌습니다. 공고일이
    2026-05-26 이전이면 공고일 판의 같은 유형(수요기관 지정형) 별표를 씁니다.
    """
    if announced is None or not rule.effective_date:
        return rule
    announced_date = _parse_announcement_date(announced)
    effective_date = _parse_announcement_date(rule.effective_date)
    if announced_date is None or effective_date is None or effective_date <= announced_date:
        return rule
    if not _reclass_lwlt_conflict_original_evidence(rule_key, sucsfbid_lwlt_rate, raw_data):
        return rule
    for candidate in _rules_for_announcement_date(announced_date):
        if candidate.service_type == rule.service_type and candidate.rule_id.startswith(
            PPS_RECLASS_RULE_KEY_PREFIXES
        ):
            return candidate
    return rule


def _apply_rule_lwlt(
    result: RuleResolutionResult,
    rule: EvaluationRule,
    sucsfbid_lwlt_rate: Decimal | str | float | None,
    estimated_price: Decimal | str | float | int | None = None,
    *,
    announced: date | datetime | str | None = None,
) -> RuleResolutionResult:
    """선택한 규칙으로 하한율을 다시 적용합니다. 공고 하한율이 별표 기본값보다 우선합니다.

    공고 하한율이 없으면 추정가격으로 고른 구간의 하한율을 쓰고, 그 구간에 하한율이 없으면
    규칙 대표값을 씁니다. 다만 구간별 하한율이 서로 다른데 추정가격을 몰라 구간을 고르지
    못하면 대표값으로 추측하지 않고 하한율을 미확정으로 남깁니다. 별표와 구간 어디에도
    하한율이 인쇄되지 않은 규칙은 대표값도 None 이라 하한율을 비우고 차단하지 않습니다.
    """
    year = _announcement_year(announced)
    adjusted_bands = (
        _price_bands_for_announcement(rule, year)
        if year is not None and year >= _LEGACY_NOTICE_BOUNDARY_START_YEAR
        else (rule.price_bands or ())
    )
    parsed: Decimal | None = None
    if sucsfbid_lwlt_rate is not None:
        try:
            text = str(sucsfbid_lwlt_rate).strip()
            if text:
                parsed = Decimal(text)
        except (ArithmeticError, TypeError, ValueError):
            parsed = None
    if parsed is None or parsed <= 0:
        band_rate, band_label, band_reason = _band_lwlt_rate(
            rule, _normalized_price(estimated_price), bands=adjusted_bands
        )
        if band_reason is not None:
            return replace(
                result,
                rule=rule,
                effective_lwlt_rate=None,
                rate_source=None,
                warnings=[*result.warnings, band_reason],
            )
        if band_rate is not None:
            label = f", {band_label}" if band_label else ""
            return replace(
                result,
                rule=rule,
                effective_lwlt_rate=band_rate,
                rate_source="RULE_DEFAULT",
                warnings=[
                    *result.warnings,
                    "공고에 낙찰하한율이 명시되지 않아 "
                    f"별표 구간 하한율({band_rate}%{label})을 적용합니다.",
                ],
            )
        if rule.lwlt_rate is None:
            return replace(
                result,
                rule=rule,
                effective_lwlt_rate=None,
                rate_source=None,
                is_blocked=False,
                warnings=[*result.warnings, _BAND_LWLT_MISSING_WARNING],
            )
        return replace(
            result,
            rule=rule,
            effective_lwlt_rate=rule.lwlt_rate,
            rate_source="RULE_DEFAULT",
            warnings=[
                *result.warnings,
                f"공고에 낙찰하한율이 명시되지 않아 별표 기본값({rule.lwlt_rate}%)을 적용합니다.",
            ],
        )
    warnings = list(result.warnings)
    # 구간 하한율이 있는 규칙은 대표값 대신 구간값과 견줍니다. 공고값이 어느 구간값과도
    # 같지 않을 때만 알리고, 비교값은 추정가격이 고른 구간값(모르면 구간값 집합)입니다.
    band_rates = [band.lwlt_rate for band in adjusted_bands if band.lwlt_rate is not None]
    if band_rates:
        if parsed not in band_rates:
            band_rate, _, _ = _band_lwlt_rate(
                rule, _normalized_price(estimated_price), bands=adjusted_bands
            )
            comparison = (
                f"{band_rate}%"
                if band_rate is not None
                else ", ".join(f"{rate}%" for rate in dict.fromkeys(band_rates))
            )
            warnings.append(
                f"공고 하한율({parsed}%)이 별표 구간값({comparison})과 일치하지 않아 "
                "공고 하한율을 우선 적용합니다."
            )
    elif rule.lwlt_rate is not None and parsed != rule.lwlt_rate:
        warnings.append(
            f"공고 하한율({parsed}%)이 별표 기본값({rule.lwlt_rate}%)과 일치하지 않아 "
            "공고 하한율을 우선 적용합니다."
        )
    return replace(
        result,
        rule=rule,
        effective_lwlt_rate=parsed,
        rate_source="ANNOUNCEMENT",
        warnings=warnings,
    )


# 공고일 시행일 구간 경계 (내림차순). 공고일이 속한 구간의 벌로 계산합니다.
RULE_REGIME_BOUNDARIES: tuple[tuple[date, tuple[EvaluationRule, ...]], ...] = (
    (date(2026, 7, 27), POST_20260727_RULES),
    (date(2026, 5, 26), POST_20260526_RULES),
    (date(2025, 9, 1), PRE_20250901_RULES),
    (date(2023, 5, 1), PRE_20230501_RULES),
)


# 차단 사유 코드 상수
BLOCK_CODE_NOT_SERVC = "NOT_SERVC"
BLOCK_CODE_NON_PRED_PRICE = "NON_PRED_PRICE"
BLOCK_CODE_MANUAL_EVALUATION = "MANUAL_EVALUATION"
# 입찰가격 배점을 순위별 고정점수로만 인쇄한 기관 기준(예: 주택관리공단 적격심사 세부기준
# 2024.4)은 가격 산식도 통과점수·낙찰하한율도 없어 투찰률을 역산하지 않습니다. 화면에는
# 순위별 가격점수 표와 목표 총점 기준 최소 순위·가격점수 계산을 제공하고, 서버 가격 산식
# 역산과 단일 금액 추천은 차단합니다.
BLOCK_CODE_RANK_PRICE_SCORES = "RANK_PRICE_SCORES"
# 입찰가격 평점이 없는 최저가 적격형 기관 기준(예: 한국해운조합 적격심사 기준표(안))은
# 가격 산식이 없어 투찰률을 역산하지 않습니다. 사용자가 B·k·T 를 입력해도 계산하지 않고
# 원문 판정 방식만 안내합니다.
BLOCK_CODE_MIN_PRICE_QUALIFICATION = "MIN_PRICE_QUALIFICATION_NO_PRICE_SCORE"
BLOCK_CODE_RULE_NOT_FOUND = "RULE_NOT_FOUND"
BLOCK_CODE_NEGOTIATION_CONTRACT = "NEGOTIATION_CONTRACT"
BLOCK_CODE_TECH_SERVICE_MISSING_LWLT = "TECH_SERVICE_MISSING_LWLT"
BLOCK_CODE_NOT_QUALIFICATION_METHOD = "NOT_QUALIFICATION_METHOD"
BLOCK_CODE_RULE_REGIME_MISMATCH = "RULE_REGIME_MISMATCH"
BLOCK_CODE_RULE_SCOPE_AMBIGUOUS = "RULE_SCOPE_AMBIGUOUS"
BLOCK_CODE_ESTIMATED_PRICE_OUT_OF_STATED_BAND = "ESTIMATED_PRICE_OUT_OF_STATED_BAND"
# 지방계약(LOCAL) 전용 차단 코드
BLOCK_CODE_LOCAL_RULE_NOT_FOUND = "LOCAL_RULE_NOT_FOUND"
BLOCK_CODE_LOCAL_SERVICE_TYPE_UNRESOLVED = "LOCAL_SERVICE_TYPE_UNRESOLVED"

# GENERAL 후보가 없어 SIMPLE_LABOR 단독 후보만 남은 공고를 자동 확정하지 않고 차단할 때
# 쓰는 사유 문구입니다(D18). 이 사유로 차단된 공고는 사용자 선택 전까지 행안부 학술 띠
# 구제 대상에서도 제외합니다.
LOCAL_SIMPLE_LABOR_ONLY_REASON = (
    "낙찰방법명과 조달분류에서 용역 세부유형을 확정하지 못했고 일반 별표 후보도 없어, "
    "단순노무 별표로 자동 확정하지 않습니다. 용역 세부유형"
    "(local_service_type, 예: 일반 별표 또는 단순노무 별표)을 선택해 주십시오."
)

# 시·도 예규가 "일반용역" 정의에서 학술용역을 명시적으로 제외한 지역입니다. 이 지역의
# 일반용역 별표는 학술연구 공고의 적용 대상이 아니므로, 조달분류가 학술연구를 확정하고
# 지역에 학술연구·일반 별표가 없으면 ACADEMIC 을 GENERAL/UNRESOLVED 로 되돌리지 않고
# LOCAL_RULE_NOT_FOUND 로 끝내 행안부 예규 제2장의2 [별표 4] 학술연구용역 띠 구제가
# 계산하게 합니다.
# 근거: 대구광역시 일반용역 적격심사 세부기준 제2조 제1호(예규 제238호, 시행 2026-05-11)
# data/sources/qualification/files/daegu/d876df81b09d_elis_daegu_008.txt:156 및 같은
# 조문의 예규 제223호(시행 2022-09-30) 판
# data/sources/qualification/files/daegu/856673076d70_elis_daegu_main.txt:158:
# "일반용역"이란 ... "기술용역과 학술용역 이외의 용역"을 말한다.
LOCAL_ACADEMIC_SCOPE_EXCLUDED_SIDO_CODES = frozenset({"27"})

# 일반용역 정의가 학술용역을 제외하고 GENERAL 별표로 폴백되는 오계산이 확인된 지역입니다.
# 서울·인천·대전 예규 원문: docs/analysis/academic_scope_survey_a_20261118.md:48-53,
# :90-110, :125-137. 폴백 실측: docs/analysis/academic_general_table_audit_20261118.md:61-67.
LOCAL_ACADEMIC_GENERAL_FALLBACK_BLOCK_CODES = frozenset({"11", "28", "30"})

LOCAL_ACADEMIC_SCOPE_EXCLUDED_REASON = (
    "시·도 예규가 일반용역 정의에서 학술용역을 제외해 시·도 일반용역 별표 적용 대상이 "
    "아닙니다. 행안부 예규 제2장의2 [별표 4] 학술연구용역 평가기준으로 계산합니다."
)

# 시·도 자체 규칙이 학술연구 띠 표기를 규칙으로 풀지 못한 차단 코드입니다. 시·도 규칙으로
# 계산되던 공고는 규칙이 확정돼 차단되지 않으므로 이 집합에 들지 않습니다.
_MOIS_ACADEMIC_BAND_FALLBACK_BLOCK_CODES = frozenset(
    {
        BLOCK_CODE_RULE_NOT_FOUND,
        BLOCK_CODE_LOCAL_RULE_NOT_FOUND,
        BLOCK_CODE_LOCAL_SERVICE_TYPE_UNRESOLVED,
    }
)

# 지방계약법 시행령 제42조 제4항의 시·도 예규 적용 대상에 교육청이 없고, 조달청 일반용역
# 적격심사 세부기준 제3조가 시행령 제42조 제1항 일반용역을 심사대상으로 명시합니다.
# 시·도를 산출하지 못한 교육 계열 공고를 조달청 기준으로 풀었을 때 붙이는 경고입니다.
EDU_PPS_FALLBACK_WARNING = (
    "교육청 공고: 시·도 규칙 대신 조달청 일반용역 적격심사 세부기준을 적용했습니다"
    "(지방계약법 시행령 제42조 제1항, 조달청 세부기준 제3조)."
)

# 전라남도 세부기준(예규 제1075호) 제11조 ① 은 이 세부기준에 정하지 아니한 사항을
# 조달청 일반용역 적격심사 세부기준 등에서 정한 바에 따르도록 준용합니다. 전남 자체
# 별표가 없는 유형만 조달청 매칭 결과로 계산하고, 다른 시·도와 다른 차단 코드는
# 그대로 둡니다. 준용 조항은 예규 제1075호가 효력을 갖는 기간에만 인용합니다.
JEONNAM_PPS_FALLBACK_WARNING = (
    "전라남도 일반용역 적격심사 세부기준(예규 제1075호) 제11조 ① 에 따라 "
    "해당 별표가 없는 유형은 조달청 일반용역 적격심사 세부기준을 준용했습니다."
)

# 전남광주통합특별시 일반용역 적격심사 세부지침(예규 제3호, 2026-07-16 시행) 제4조 제1항
# 단서는 지침 별표 1~6 에 없는 용역의 평가기준을 공고에 별도로 명시해 달리 정할 수 있게
# 합니다. 지침 자체에는 조달청 준용 조항이 없으므로, 공고가 적용 기준을 조달청 일반용역
# 적격심사 세부기준으로 명시한 경우에만 그 공고 명시를 근거로 조달청 별표로 계산합니다.
JNGJ_STATED_PPS_WARNING = (
    "공고가 적용 기준을 조달청 일반용역 적격심사 세부기준으로 명시해 조달청 별표로 계산했습니다."
)

# 지방공사·지방공단은 지방공기업법상 법인이고 대한적십자사는 대한적십자사조직법상
# 법인이라 지방계약법 제2조의 적용 주체인 "지방자치단체"가 아닙니다. 시·도 매핑이 없어
# 시·도 규칙을 고르지 못한 공고를 공고문이 인용한 조달청 기본 규칙으로 풀 때 붙입니다.
SIDO_RULE_EXCLUDED_PPS_WARNING = (
    "지방공사·지방공단·특수법인 공고: 지방계약법 제2조의 지방자치단체가 아니어서 "
    "시·도 세부기준 대신 조달청 일반용역 적격심사 세부기준을 적용했습니다."
)


# 공고문이 조달청 일반용역 적격심사 세부기준을 인용한 지방공기업입니다. 시·도 매핑이
# 있어도 시·도 세부기준 후보를 만들지 않고 조달청 기본 규칙으로 해석할 때 붙입니다.
# 대상 기관은 demand_institutions.PPS_CITED_LOCAL_INSTITUTION_CODES 에 수요기관 코드로
# 명시돼 있습니다(사용자 결정 3, 2026-11-06).
PPS_CITED_LOCAL_INSTITUTION_WARNING = (
    "공고문이 조달청 일반용역 적격심사 세부기준을 인용한 지방공기업이라 "
    "시·도 세부기준 대신 조달청 일반용역 적격심사 세부기준을 적용했습니다."
)


def _is_pps_cited_local_institution(institution_code: str | None) -> bool:
    """수요기관 코드가 조달청 기준 인용 지방공기업 명시 목록에 드는지 판정합니다.

    demand_institutions 가 이 모듈의 extract_contract_regime 을 가져다 쓰므로 순환
    임포트를 피해 함수 안에서 가져옵니다.
    """
    from src.app.services.demand_institutions import is_pps_cited_local_institution

    return is_pps_cited_local_institution(institution_code)


def _is_sido_rule_excluded_institution(
    raw_data: dict[str, Any] | None,
    institution_name: str | None,
) -> bool:
    """수요기관 유형 기준으로 시·도 규칙 적용 대상이 아닌지 판정합니다.

    판별 정본은 demand_institutions.is_sido_rule_excluded 입니다. 이 경로에는 수요기관
    테이블 행이 없으므로 raw_data 에 기관 유형 필드가 실려 있으면 그것을 우선하고, 없으면
    수요기관명 표기로 보조 판정합니다. demand_institutions 가 이 모듈의
    extract_contract_regime 을 가져다 쓰므로 순환 임포트를 피해 함수 안에서 가져옵니다.
    """
    from src.app.services.demand_institutions import is_sido_rule_excluded

    data = raw_data if isinstance(raw_data, dict) else {}
    hint: dict[str, Any] = {}
    jurisdiction = data.get("jrsdctnDivNm") or data.get("jrsdctn_div_nm")
    if jurisdiction:
        hint["jrsdctn_div_nm"] = jurisdiction
    name = data.get("dminsttNm") or institution_name
    if name:
        hint["dminstt_nm"] = name
    return is_sido_rule_excluded(hint) if hint else False


# 전남 규칙의 지역 축과 효력 구간은 규칙 선언에서 유도합니다. 별표가 추가·개정되면
# 준용 조건도 함께 따라가야 하므로 값을 따로 적지 않습니다.
_JEONNAM_LOCAL_RULE_PREFIX = "SERVC_LOCAL_JEONNAM_"
_JEONNAM_LOCAL_RULES = tuple(
    rule for rule in LOCAL_RULES if rule.rule_id.startswith(_JEONNAM_LOCAL_RULE_PREFIX)
)
_JEONNAM_REGION_CODES = frozenset(
    code for rule in _JEONNAM_LOCAL_RULES if (code := rule.region_code) is not None
)
_JEONNAM_REGION_NAMES = frozenset(
    re.sub(r"\s+", "", name)
    for rule in _JEONNAM_LOCAL_RULES
    if (name := rule.region_name) is not None
)
JEONNAM_LOCAL_RULE_EFFECTIVE_DATE = min(
    date.fromisoformat(rule.effective_date) for rule in _JEONNAM_LOCAL_RULES
)
JEONNAM_LOCAL_RULE_SUPERSEDED_DATE = min(
    (
        date.fromisoformat(rule.superseded_date)
        for rule in _JEONNAM_LOCAL_RULES
        if rule.superseded_date is not None
    ),
    default=None,
)


def _is_jeonnam_local_announcement(
    region_code: str | None, region_name: str | None, announced: date | None
) -> bool:
    """전남 세부기준(예규 제1075호)이 적용되는 공고인지 판정합니다.

    지역 축은 _select_local_rule 에 넘기는 region_code/region_name 그대로 보고,
    공고일이 예규 시행일 이상이며 후속 지침으로 대체되기 전일 때만 참입니다.
    """
    if announced is None or announced < JEONNAM_LOCAL_RULE_EFFECTIVE_DATE:
        return False
    if (
        JEONNAM_LOCAL_RULE_SUPERSEDED_DATE is not None
        and announced >= JEONNAM_LOCAL_RULE_SUPERSEDED_DATE
    ):
        return False
    code = (region_code or "").strip()
    name = re.sub(r"\s+", "", region_name or "")
    return code in _JEONNAM_REGION_CODES or name in _JEONNAM_REGION_NAMES


def _is_legacy_jeonnam_announcement(
    region_code: str | None,
    region_name: str | None,
    announced: date | None,
    institution_name: str | None,
) -> bool:
    """통합특별시 출범 전 코드 12 공고를 수요기관명으로 전남(46)으로 판정합니다."""
    if announced is None:
        return False
    if announced < JEONNAM_LOCAL_RULE_EFFECTIVE_DATE:
        return False
    if (
        JEONNAM_LOCAL_RULE_SUPERSEDED_DATE is not None
        and announced >= JEONNAM_LOCAL_RULE_SUPERSEDED_DATE
    ):
        return False
    code = (region_code or "").strip()
    name = re.sub(r"\s+", "", region_name or "")
    if code != MERGED_REGION_CODE and name != "전남광주통합특별시":
        return False
    legacy = _legacy_merged_institution_code(institution_name)
    return legacy is not None and legacy[0] in _JEONNAM_REGION_CODES


def _is_jeonnam_pps_fallback_announcement(
    region_code: str | None,
    region_name: str | None,
    announced: date | None,
    institution_name: str | None,
    raw_data: dict[str, Any] | None,
    method_name: str | None,
    configured_service_type: str | None,
) -> bool:
    """전남 예규 제1075호 제11조 ① 준용 대상 공고인지 판정합니다.

    통합특별시 출범 전 공고는 지역 코드가 12(통합)로만 잡혀 지역명만으로는 전남을
    판별하지 못하므로 수요기관명으로 옛 계열(전라남도 46)을 확인합니다. 학술연구용역은
    원문 제2조 제1항이 일반용역에서 제외하고 준용 조항의 적용 범위도 확정되지 않아
    종전처럼 차단합니다.
    """
    if _is_jeonnam_local_announcement(region_code, region_name, announced):
        return True
    if not _is_legacy_jeonnam_announcement(region_code, region_name, announced, institution_name):
        return False
    if configured_service_type and configured_service_type.strip():
        service_type = configured_service_type.strip().upper()
    else:
        service_type, _, _ = resolve_local_service_type(raw_data, method_name)
    return service_type != "ACADEMIC"


# 통합특별시 지침의 효력 구간은 규칙 선언에서 유도합니다. 지침 별표가 추가·개정되면
# 준용 조건의 시행일도 함께 따라가야 하므로 값을 따로 적지 않습니다.
_JNGJ_LOCAL_RULE_PREFIX = "SERVC_LOCAL_JNGJ_"
_JNGJ_LOCAL_RULES = tuple(
    rule for rule in LOCAL_RULES if rule.rule_id.startswith(_JNGJ_LOCAL_RULE_PREFIX)
)
JNGJ_LOCAL_RULE_EFFECTIVE_DATE = min(
    date.fromisoformat(rule.effective_date) for rule in _JNGJ_LOCAL_RULES
)
_JNGJ_REGION_NAME = "전남광주통합특별시"

# 공고의 낙찰방법 적용 기준(sucsfbidMthdAppStd)이 조달청 일반용역 적격심사 세부기준을
# 명시했는지 판정하는 표지입니다. 통합특별시·대구·충남 분기와 지역 규칙 명시 우선
# 분기가 같은 표지를 씁니다.
_PPS_STATED_MARKER = "조달청일반용역적격심사세부기준"


def _is_jngj_pps_stated_announcement(
    region_code: str | None,
    region_name: str | None,
    announced: date | None,
    institution_name: str | None,
    raw_data: dict[str, Any] | None,
) -> bool:
    """통합특별시 지침 적용 공고가 적용 기준을 조달청 기준으로 명시했는지 판정합니다.

    수요기관이 통합특별시 계열이면 지역 축이 옛 계열 코드(46·29)로 남아 있어도 수요기관명이
    통합 명칭으로 시작하는지로 함께 확인합니다. 공고의 낙찰방법 적용 기준
    (sucsfbidMthdAppStd)에 조달청 일반용역 적격심사 세부기준이 적힌 경우만 참이며,
    지침 자체 별표가 있는 유형은 호출부의 LOCAL_RULE_NOT_FOUND 조건이 가릅니다.
    """
    if announced is None or announced < JNGJ_LOCAL_RULE_EFFECTIVE_DATE:
        return False
    code = (region_code or "").strip()
    name = re.sub(r"\s+", "", region_name or "")
    if code != MERGED_REGION_CODE and name != _JNGJ_REGION_NAME:
        institution = re.sub(r"\s+", "", institution_name or "")
        if not institution.startswith(_JNGJ_REGION_NAME):
            return False
    data = raw_data if isinstance(raw_data, dict) else {}
    stated = re.sub(r"\s+", "", str(data.get("sucsfbidMthdAppStd") or ""))
    return _PPS_STATED_MARKER in stated


# 대구광역시 예규 제223호·제238호(2026-05-11 시행)와 충청남도 공고 제2019-2047호·
# 제2026-1235호(2026-07-13 시행) 판에는 보험·수요기관 지정형 별표가 없고, 개정 후 판본의
# 별표 선택 조항도 조달청을 지목하지 않습니다. 두 판본의 시행일은 해당 시·도 규칙 선언의
# effective_date 에 있으므로 가장 이른 시행일만 유도해 그 이후 공고를 모두 봅니다. 경고는
# 통합특별시 분기와 같은 JNGJ_STATED_PPS_WARNING 문구를 공유합니다.
_DGCN_PPS_STATED_LOCAL_RULE_PREFIXES: dict[str, str] = {
    "27": "SERVC_LOCAL_DAEGU_",
    "44": "SERVC_LOCAL_CHUNGNAM_",
}


def _local_rule_effective_since(prefix: str) -> date | None:
    """시·도 규칙 선언에서 가장 이른 시행일을 뽑습니다."""
    effective_dates = [
        date.fromisoformat(rule.effective_date)
        for rule in LOCAL_RULES
        if rule.rule_id.startswith(prefix)
    ]
    return min(effective_dates) if effective_dates else None


_DGCN_PPS_STATED_SINCE: dict[str, date] = {
    code: since
    for code, prefix in _DGCN_PPS_STATED_LOCAL_RULE_PREFIXES.items()
    if (since := _local_rule_effective_since(prefix)) is not None
}


def _is_dgcn_pps_stated_announcement(
    region_code: str | None,
    announced: date | None,
    raw_data: dict[str, Any] | None,
) -> bool:
    """대구·충남 적용 공고가 적용 기준을 조달청 기준으로 명시했는지 판정합니다.

    구판과 개정 후 판본 모두 보험·수요기관 지정형 별표가 없고 별표 선택 조항도 조달청을
    지목하지 않으므로, 공고의 낙찰방법 적용 기준(sucsfbidMthdAppStd)에 조달청 일반용역
    적격심사 세부기준이 적힌 경우만 참입니다. 해당 유형 자체 별표가 있는 공고는 호출부의
    LOCAL_RULE_NOT_FOUND 조건이 가릅니다.
    """
    if announced is None:
        return False
    since = _DGCN_PPS_STATED_SINCE.get((region_code or "").strip())
    if since is None or announced < since:
        return False
    data = raw_data if isinstance(raw_data, dict) else {}
    stated = re.sub(r"\s+", "", str(data.get("sucsfbidMthdAppStd") or ""))
    return _PPS_STATED_MARKER in stated


# 조달청 일반용역 '추정가격 2억원 미만' 띠의 표 이름입니다. 전남 일반용역 2억미만
# 공고는 전남 자체 GENERAL 별표가 없어 이 띠를 조달청 기준으로 준용합니다(D24).
_PPS_UNDER_2E_TABLE_NAME = "추정가격 2억원 미만인 용역"


def _is_jeonnam_general_band_announcement(
    region_code: str | None,
    region_name: str | None,
    announced: date | None,
    institution_name: str | None,
    method_name: str | None,
    raw_data: dict[str, Any] | None,
) -> bool:
    """전남 지역의 일반용역 2억미만 띠 표기 공고인지 판정합니다(D24).

    통합특별시 출범 전 공고는 지역 코드가 12(통합)로만 잡혀 _is_jeonnam_local_announcement
    가 거짓이므로, 수요기관명으로 옛 계열(전라남도 46)을 확인합니다. 조달분류가
    학술연구 계열이면 D25 학술 띠 확정이 먼저 적용되므로 여기서는 제외합니다.
    """
    if announced is None or not _is_band_only_method(method_name):
        return False
    if _is_academic_band_classification(raw_data):
        return False
    if _is_jeonnam_local_announcement(region_code, region_name, announced):
        return True
    return _is_legacy_jeonnam_announcement(region_code, region_name, announced, institution_name)


def _is_band_only_method(method_name: str | None) -> bool:
    """낙찰방법명이 '추정가격 2억미만 1억이상' 띠 표기인지 봅니다."""
    name = method_name or ""
    return all(marker in name for marker in _PPS_ATTACHMENT_BAND_MARKERS)


def _select_pps_general_under_2e_rule(announced: date | None) -> EvaluationRule | None:
    """공고일 판본의 조달청 일반용역 '추정가격 2억원 미만인 용역' 규칙을 고릅니다."""
    if announced is None:
        return None
    for rule in _rules_for_announcement_date(announced):
        if rule.service_type != "GENERAL" or rule.table_name != _PPS_UNDER_2E_TABLE_NAME:
            continue
        if announced < date.fromisoformat(rule.effective_date):
            continue
        return rule
    return None


METHOD_NAME_PLACEHOLDER = "공고서참조"
METHOD_SOURCE_ANNOUNCEMENT = "ANNOUNCEMENT"
METHOD_SOURCE_CODE = "CODE"
METHOD_SOURCE_RECLASS = "RECLASS_ATTACHMENT"
METHOD_FAMILY_QUALIFICATION = "적격심사제"
# 첨부 문구 재분류 판정값. 이 값일 때만 코드 계열 판정을 적격심사제로 바꿉니다.
METHOD_RECLASS_QUALIFICATION = "qualification"
# 원문 낙찰방법명이 스스로를 적격심사제로 적으면서 자체 기준을 쓰는 표기입니다. 이 표기는
# 원래 무조건 계산 차단이지만, 첨부 판정이 등록된 규칙 키를 찾으면 그 규칙으로 계산합니다.
MANUAL_EVAL_METHOD_MARKER = "관리규정외 수기심사"


def _manual_eval_reclass_pin_enabled() -> bool:
    """수기심사 재분류 고정 기능 플래그를 조회 시점에 읽습니다.

    시험이 설정 객체를 바꿔 켜고 끌 수 있도록 모듈 적재 시점이 아니라 호출 시점에 읽습니다.
    꺼져 있으면 기존 판정·차단 결과가 그대로여야 합니다.
    """
    from src.app.core.config import settings

    return bool(settings.MANUAL_EVAL_RECLASS_PIN_ENABLED)


# 재분류 공고가 인용한 규칙 키 가운데 조달청 일반용역 적격심사 별표 ID 접두입니다.
# 행안부(SERVC_LOCAL_*)와 환경부(SERVC_QUAL_MOE_CDW_*) 키는 조달청 별표가 아니므로
# 고정 대상에서 제외합니다. 근거: docs/analysis 일반용역 적격심사 규칙 레지스트리.
PPS_RECLASS_RULE_KEY_PREFIXES = ("SERVC_QUAL_POST_", "SERVC_QUAL_PRE_")
# 판정기가 원문에 '고시금액 미만'을 명시한 키에 붙이는 표식입니다. 접미를 떼면 규칙 ID 입니다.
PPS_DECLARED_UNDER_SUFFIX = "@under"
_PPS_RECLASS_RULE_SETS: tuple[tuple[EvaluationRule, ...], ...] = (
    POST_20260727_RULES,
    POST_20260526_RULES,
    PRE_20250901_RULES,
    PRE_20230501_RULES,
)


# 규칙 키에서 별표 번호 접미('_ATTACH_01')를 떼어낼 때 쓰는 표식입니다. 판(제2026-260호,
# 제2026-390호 등)이 달라도 별표 번호는 같은 접미로 인쇄됩니다.
_PPS_RECLASS_ANNEX_MARKER = "_ATTACH_"


def _pps_reclass_annex_suffix(rule_key: str) -> str:
    """규칙 키에서 판 표식 뒤의 별표 번호 접미('_ATTACH_01')만 남깁니다."""
    _, marker, annex = rule_key.partition(_PPS_RECLASS_ANNEX_MARKER)
    if not marker or not annex:
        return ""
    return f"{marker}{annex}"


def _pps_rule_for_price_variant(
    rule: EvaluationRule,
    announced: date | None,
    estimated_price: Decimal | None,
) -> EvaluationRule:
    """같은 별표 안에서 고시금액·5억원 경계로 갈리는 상위 띠 규칙을 추정가격으로 고릅니다."""
    if announced is None or estimated_price is None:
        return rule
    suffix = _pps_reclass_annex_suffix(rule.rule_id)
    notice_amount = Decimal(str(notice_amount_for_year(announced.year)))
    target: str | None = None
    # 고시금액 미만/이상 두 별표로 갈리는 세부유형은 DB 추정가격이 상위 띠이면 상위 별표를
    # 고릅니다. 판정기는 띠 표기가 없을 때 하위 별표 ID 를 대표값으로 붙입니다.
    pair_high = {
        "_ATTACH_06": "_ATTACH_07",
        "_ATTACH_08": "_ATTACH_09",
        "_ATTACH_10": "_ATTACH_11",
        "_ATTACH_15": "_ATTACH_16",
        "_ATTACH_17": "_ATTACH_18",
        "_ATTACH_19": "_ATTACH_20",
    }
    if suffix in pair_high and estimated_price >= notice_amount:
        target = pair_high[suffix]
    elif suffix == "_ATTACH_05" and estimated_price >= notice_amount:
        target = "_ATTACH_21"
    elif suffix == "_ATTACH_03" and estimated_price >= Decimal("500000000"):
        target = "_ATTACH_03_HIGH"
    if target is None:
        return rule
    for candidate in _allocate_rules_for_announcement(announced, None):
        if candidate.rule_id.endswith(target):
            return candidate
    return rule


def _reclass_pinned_band_conflict(
    rule: EvaluationRule,
    estimated_price: Decimal | None,
    announced: date | None,
) -> bool:
    """원문이 지목한 띠와 DB 추정가격이 어긋나는지 봅니다.

    원문에 '고시금액 미만/이상' 이 적혀 별표를 골랐는데 DB 추정가격이 반대 띠이면
    다른 별표로 바꾸지 않고 수동 평가로 남깁니다(5.3 경로 5).
    """
    if announced is None or estimated_price is None:
        return False
    # 공고일 판에 같은 별표가 없어 인용한 판을 그대로 둔 경우에는 띠 충돌을 보지 않고
    # 시행일 대조(RULE_REGIME_MISMATCH)에 맡깁니다.
    if announced < date.fromisoformat(rule.effective_date):
        return False
    if rule.superseded_date is not None and announced >= date.fromisoformat(rule.superseded_date):
        return False
    notice_amount = Decimal(str(notice_amount_for_year(announced.year)))
    name = rule.table_name or ""
    if "고시금액 미만" in name and estimated_price >= notice_amount:
        return True
    if "고시금액 이상" in name and estimated_price < notice_amount:
        return True
    return "추정가격 5억원 이상" in name and estimated_price < Decimal("500000000")


def _pps_rule_for_reclass_key(
    rule_key: str | None,
    announced: date | None = None,
    estimated_price: Decimal | None = None,
) -> EvaluationRule | None:
    """재분류 판정의 인용 규칙 키를 조달청 일반용역 별표 규칙으로 찾습니다.

    키에 적힌 판을 그대로 쓰지 않고, 공고일이 속한 판에서 같은 별표 번호를 찾습니다.
    판정기는 판 구분 없는 '조달청 일반용역 적격심사 세부기준' 문구에 현행판 키를 붙이므로,
    2026-05-26 이전 공고가 현행판 키로 고정되면 시행일 대조에서 막힙니다. 같은 기간 원래
    적격심사(낙030001) 공고는 공고일 판의 별표로 계산하므로, 재분류도 공고일 판의 같은
    별표를 씁니다. 공고일 판에 같은 별표 번호가 없으면 다른 번호로 근사하지 않고 인용한
    판 그대로 돌려 시행일 대조에서 같은 차단(RULE_REGIME_MISMATCH)을 받게 합니다.
    공고일이 없거나 등록된 규칙 ID 가 아니면 지금 동작을 유지합니다. 접두가 조달청
    일반용역 별표가 아니면 None 이며, 별표를 추정하지 않고 기관 공고의 수동 선택 경로로
    보냅니다. 원문이 '고시금액 미만'을 명시한 키는 접미를 떼어 같은 별표로 고정하고,
    DB 추정가격이 상위 띠여도 상위 별표로 바꾸지 않습니다(뒤에서 수동 평가로 차단).
    """
    key = (rule_key or "").strip()
    declared_under = key.endswith(PPS_DECLARED_UNDER_SUFFIX)
    if declared_under:
        key = key[: -len(PPS_DECLARED_UNDER_SUFFIX)]
    if not key or not key.startswith(PPS_RECLASS_RULE_KEY_PREFIXES):
        return None
    pinned: EvaluationRule | None = None
    for rules in _PPS_RECLASS_RULE_SETS:
        for rule in rules:
            if rule.rule_id == key:
                pinned = rule
                break
        if pinned is not None:
            break
    if pinned is None or announced is None:
        return pinned
    annex = _pps_reclass_annex_suffix(key)
    if not annex:
        return pinned
    for rule in _rules_for_announcement_date(announced):
        if rule.rule_id.endswith(annex) and rule.rule_id.startswith(PPS_RECLASS_RULE_KEY_PREFIXES):
            if declared_under:
                return rule
            return _pps_rule_for_price_variant(rule, announced, estimated_price)
    return pinned


# 재분류 기술용역이 인용할 수 있는 행안부 예규 기술용역 별표 ID 입니다. 별표 1~3 은
# P.Q 대상·비대상·재난복구를 가르고, SERVC_LOCAL_MOIS_TECH_20250701_1E_2E 는 [별표 2] 의
# 추정가격 2억미만 1억이상 열만 인쇄한 규칙입니다.
MOIS_TECH_RECLASS_RULE_IDS = frozenset(
    {
        *(rule.rule_id for rule in MOIS_TECH_LOCAL_ANNEX_RULES),
        *(rule.rule_id for rule in MOIS_TECH_BAND_RULES),
    }
)
_MOIS_TECH_BAND_LOWER_BOUND = Decimal("100000000")
_MOIS_TECH_BAND_UPPER_BOUND = Decimal("200000000")


def _mois_tech_rule_for_reclass_key(
    rule_key: str | None, estimated_price: Decimal | None
) -> EvaluationRule | None:
    """재분류 판정의 인용 규칙 키를 행안부 기술용역 별표로 찾습니다.

    별표 1~3 ID 는 그대로 고정합니다. '2억미만 1억이상' 열 ID 는 인용 근거가 [별표 2]
    (P.Q 비대상)이므로 추정가격이 그 띠 안이면 해당 열을, 띠 밖이면 같은 [별표 2] 의
    전 구간 규칙을 씁니다. 추정가격이 없으면 띠를 추정하지 않고 None 입니다.
    """
    key = (rule_key or "").strip()
    if key not in MOIS_TECH_RECLASS_RULE_IDS:
        return None
    if key == MOIS_TECH_BAND_RULES[0].rule_id:
        if estimated_price is None:
            return None
        if _MOIS_TECH_BAND_LOWER_BOUND <= estimated_price < _MOIS_TECH_BAND_UPPER_BOUND:
            return MOIS_TECH_BAND_RULES[0]
        return MOIS_TECH_LOCAL_ANNEX_02
    for rule in MOIS_TECH_LOCAL_ANNEX_RULES:
        if rule.rule_id == key:
            return rule
    return None


# 재분류 기술용역이 인용할 수 있는 조달청 기술용역 별표 ID 입니다. 원문이 '조달청 기술용역
# 적격심사 세부기준' 을 적용·준용한다고 적은 경우 판정기가 이 키를 붙입니다. 판별기는 키에
# 적힌 판을 그대로 쓰지 않고 공고일이 속한 판(2026-05-26 개정 전/후)을 고릅니다.
PPS_TECH_RECLASS_RULE_IDS = frozenset(
    {
        SERVC_TECH_QUAL_ANNOUNCEMENT_LWLT.rule_id,
        SERVC_TECH_QUAL_ANNOUNCEMENT_LWLT_PRE_20260526.rule_id,
    }
)


def _pps_tech_rule_for_reclass_key(
    rule_key: str | None, announced: date | None
) -> EvaluationRule | None:
    """재분류 판정의 조달청 기술용역 키를 공고일 판 규칙으로 고정합니다."""
    key = (rule_key or "").strip()
    if key not in PPS_TECH_RECLASS_RULE_IDS:
        return None
    effective = date.fromisoformat(SERVC_TECH_QUAL_ANNOUNCEMENT_LWLT.effective_date)
    if announced is not None and announced < effective:
        return SERVC_TECH_QUAL_ANNOUNCEMENT_LWLT_PRE_20260526
    return SERVC_TECH_QUAL_ANNOUNCEMENT_LWLT


# 재분류 일반용역이 인용할 수 있는 시·도 자체 별표 규칙 ID 접두입니다.
LOCAL_RECLASS_RULE_PREFIX = "SERVC_LOCAL_"


_OWN_STANDARD_ATTACHMENT_MARKERS = ("적격심사", "세부기준")


def _announcement_attaches_own_standard(raw_data: Any) -> bool:
    """공고가 자체 적격심사 세부기준 파일을 첨부했는지 봅니다.

    기관이 기준 전문을 따로 붙인 공고는 그 문서가 지역 예규와 다르거나 수기로 일부
    조항을 배제할 수 있어(예: 인천테크노파크 종합시설관리, 2026-06-19) 시·도 규칙의
    다른 세부유형 행으로 자동 교정하지 않습니다.
    """
    if not isinstance(raw_data, dict):
        return False
    for index in range(1, 11):
        name = str(raw_data.get(f"ntceSpecFileNm{index}") or "")
        if any(marker in name for marker in _OWN_STANDARD_ATTACHMENT_MARKERS):
            return True
    return False


_LOCAL_SIMPLE_LABOR_CONTEXT_KEYWORDS = (
    "청소",
    "경비",
    "주차",
    "미화",
    "시설관리",
    "시설물",
    "위생",
    "파견",
    "인력공급",
    "운영보조",
    "가로녹지",
    "산림",
    "해수욕장",
    "환경관리",
)


def _has_announcement_service_context(raw_data: Any) -> bool:
    """공고명이 4개 업종 단순노무 성격 서비스를 가리키는지 봅니다.

    시·도 별표의 단순노무 행 보정은 공고명에 청소·경비·주차·파견 같은 업무 표지가
    있는 공고로만 한정합니다. 공원 조경·설계·폐기물처럼 같은 하한율 숫자가 우연히
    겹칠 수 있는 다른 업종 공고의 규칙 선택은 바꾸지 않습니다.
    """
    if not isinstance(raw_data, dict):
        return False
    name = str(raw_data.get("bidNtceNm") or "")
    return any(keyword in name for keyword in _LOCAL_SIMPLE_LABOR_CONTEXT_KEYWORDS)


def _reconcile_local_subtype_by_lwlt(
    rule: EvaluationRule,
    rule_key: str | None,
    raw_data: Any,
    announced: date | None,
    sucsfbid_lwlt_rate: Any,
    estimated_price: Decimal | None,
) -> EvaluationRule:
    """시·도 일반용역 키의 하한율이 같은 판본 단순노무 행과 일치하면 그 행으로 보정합니다.

    시·도 별표 하나가 '단순노무 외'와 '단순노무' 행을 함께 싣는 지역에서, 첨부 판정이
    공고문의 총칭 인용(일반용역 세부기준)만 보고 GENERAL 키를 냈더라도 공고가 밝힌
    낙찰하한율이 같은 판본 단순노무 행의 하한율과 정확히 같으면 그 행을 고릅니다.
    반대 방향(단순노무→일반)과, 자체 기준을 첨부한 공고·다른 판본·하한율이 어느 행과도
    맞지 않는 경우는 보정하지 않습니다.
    """
    if not str(rule_key or "").strip().startswith(LOCAL_RECLASS_RULE_PREFIX):
        return rule
    if rule.service_type != "GENERAL":
        return rule
    if announced is None:
        return rule
    if not _has_announcement_service_context(raw_data):
        return rule
    if _announcement_attaches_own_standard(raw_data):
        return rule
    if not _pinned_rule_lwlt_conflict(rule, sucsfbid_lwlt_rate, estimated_price):
        return rule
    candidates = [
        candidate
        for candidate in same_edition_local_rules(rule, service_type="SIMPLE_LABOR")
        if candidate.service_type == "SIMPLE_LABOR"
        and date.fromisoformat(candidate.effective_date) <= announced
        and (
            candidate.superseded_date is None
            or announced < date.fromisoformat(candidate.superseded_date)
        )
        and not _pinned_rule_lwlt_conflict(candidate, sucsfbid_lwlt_rate, estimated_price)
    ]
    if len(candidates) == 1:
        return candidates[0]
    return rule


def _infer_local_sido_name(raw_data: Any, announced: date | None) -> str | None:
    """수기심사 공고의 수요기관명·공고명에서 시·도 이름을 추정합니다.

    조달청 키로 판정된 수기심사 공고라도 원문이 시·도 기준을 인용한 경우, 기관명의
    시·도 접두로 지역 규칙 후보를 찾기 위한 보조 신호입니다. 확정하지 못하면 None 입니다.
    """
    if not isinstance(raw_data, dict):
        return None
    names = " ".join(str(raw_data.get(key) or "") for key in ("dminsttNm", "ntceInsttNm"))
    title = str(raw_data.get("bidNtceNm") or "")
    text = f"{names} {title}"
    from src.app.services.sajeong_rate_stats import derive_sido

    sido = derive_sido(names)
    if sido:
        return sido
    merged_change = date.fromisoformat("2026-07-16")
    if "광주" in text:
        if announced is not None and announced >= merged_change:
            return "전남광주통합특별시"
        return "광주광역시"
    return None


def _demand_institution_name(raw_data: Any) -> str | None:
    if not isinstance(raw_data, dict):
        return None
    return raw_data.get("dminsttNm") or raw_data.get("demandInsttNm")


def _local_reclass_service_type_hint(raw_data: Any, quote: str | None) -> str | None:
    if not isinstance(raw_data, dict):
        raw_data = {}
    text = f"{quote or ''} {raw_data.get('bidNtceNm') or ''}"
    if "단순노무" in text:
        return "SIMPLE_LABOR"
    if any(keyword in text for keyword in ("시설분야", "시설 분야", "시설물", "시설관리")):
        return "FACILITY"
    if "폐기물" in text:
        return "WASTE"
    return None


def _is_freight_annex_reclass_key(rule_key: str | None) -> bool:
    key = str(rule_key or "").strip()
    return key.startswith("SERVC_QUAL_") and key.endswith(("_ATTACH_10", "_ATTACH_11"))


def _local_rule_for_pps_reclass_fallback(
    pinned_rule: EvaluationRule,
    rule_key: str | None,
    raw_data: Any,
    announced: date | None,
    sucsfbid_lwlt_rate: Any,
    estimated_price: Decimal | None,
    quote: str | None,
) -> EvaluationRule | None:
    """조달청 키 수기심사 공고가 원문에서 시·도 기준을 가리킬 때 지역 규칙을 찾습니다.

    고정한 조달청 별표의 하한율이 공고 하한율과 다르고, 수요기관 시·도에 공고일 유효한
    지역 규칙이 공고 하한율과 일치하며 세부유형 신호까지 하나로 좁혀질 때만 바꿉니다.
    """
    key = str(rule_key or "").strip()
    if not key.startswith("SERVC_QUAL_") or "@" in key or announced is None:
        return None
    if not _pinned_rule_lwlt_conflict(pinned_rule, sucsfbid_lwlt_rate, estimated_price):
        return None
    region_name = _infer_local_sido_name(raw_data, announced)
    if region_name is None:
        return None
    candidates = []
    for rule in LOCAL_RULES:
        if rule.region_name != region_name:
            continue
        if rule.effective_date and date.fromisoformat(rule.effective_date) > announced:
            continue
        if rule.superseded_date and announced >= date.fromisoformat(rule.superseded_date):
            continue
        if _pinned_rule_lwlt_conflict(rule, sucsfbid_lwlt_rate, estimated_price):
            continue
        candidates.append(rule)
    if not candidates:
        return None
    hint = _local_reclass_service_type_hint(raw_data, quote)
    if hint is None:
        return None
    matched = [rule for rule in candidates if rule.service_type == hint]
    if len(matched) == 1:
        return matched[0]
    return None


def _gwangju_band_side(institution_name: str | None) -> str | None:
    """수요기관이 광주 지역제한 금액의 어느 쪽인지 판정합니다.

    "METRO" 는 시 본청·사업소(3.3억/3.5억), "DISTRICT" 는 자치구와 자치구 산하 공단(5억)
    입니다. 시 산하 공사·공단, 교육청처럼 어느 쪽인지 알 수 없으면 None 입니다.
    """
    text = re.sub(r"\s+", "", str(institution_name or ""))
    prefix = next((p for p in ("광주광역시", "전남광주통합특별시") if text.startswith(p)), None)
    if prefix is None or "교육청" in text:
        return None
    rest = text[len(prefix) :]
    if rest.startswith(("동구", "서구", "남구", "북구", "광산구")):
        return None if "공사" in rest or "재단" in rest else "DISTRICT"
    legacy = _legacy_merged_institution_code(text)
    if legacy is not None and legacy[0] != "29":
        return None
    if rest in ("", "본청", "광주청사") or rest.endswith(("사업소", "본부", "연구원")):
        return "METRO"
    return None


def _local_rule_for_reclass_key(
    rule_key: str | None, announced: date | None, institution_name: str | None = None
) -> EvaluationRule | None:
    """재분류 판정의 시·도 별표 키를 공고일 판의 같은 시·도·세부유형 규칙으로 고정합니다.

    별표 번호는 판본마다 바뀌므로(예: 경북 별표1/5 -> 별표4/3) 번호가 아니라 시·도와
    세부유형으로 찾습니다. 공고일 판에 같은 시·도·세부유형 규칙이 정확히 하나면 그 규칙을,
    광주처럼 지역제한 금액으로 갈리는 두 규칙이면 수요기관으로 고르고, 수요기관이 어느
    쪽인지 알 수 없으면 None 을 돌려 수동 평가로 남깁니다. 규칙을 찾지 못하면 다른 별표로 근사하지 않습니다.
    """
    key = (rule_key or "").strip()
    if not key.startswith(LOCAL_RECLASS_RULE_PREFIX):
        return None
    pinned = next((rule for rule in LOCAL_RULES if rule.rule_id == key), None)
    if pinned is None:
        return None
    if announced is None:
        return None
    active = [
        rule
        for rule in LOCAL_RULES
        if rule.region_code == pinned.region_code
        and rule.service_type == pinned.service_type
        and date.fromisoformat(rule.effective_date) <= announced
        and (rule.superseded_date is None or announced < date.fromisoformat(rule.superseded_date))
    ]
    if len(active) == 1:
        return active[0]
    metro = [rule for rule in active if "_METRO_" in rule.rule_id]
    if pinned.region_code == "29" and len(active) == 2 and len(metro) == 1:
        side = _gwangju_band_side(institution_name)
        if side is not None:
            return next(rule for rule in active if (rule in metro) == (side == "METRO"))
    # 공고일 판에 같은 시·도·세부유형 규칙이 없거나 여럿이면 다른 판으로 근사하지 않습니다.
    return None


# 2025-01 이후 용역 공고 356,655건에서 코드 하나가 계열 하나에만 대응함을 실측했습니다 (2026-09-14).
METHOD_FAMILY_BY_CODE: dict[str, str] = {
    "낙030001": METHOD_FAMILY_QUALIFICATION,
    "낙030002": "규격가격동시입찰",
    "낙030003": "2단계경쟁입찰",
    "낙030004": "다수공급자계약",
    "낙030005": "협상에의한계약",
    "낙030008": "경쟁적대화방식에의한계약",
    "낙030009": "수의시담",
    "낙030010": "수의시담(2인 이상)",
    "낙030017": "설계공모",
    "낙030018": "규격적합자중 최저가",
    "낙030021": "최저가낙찰제",
    "낙030022": "제한적최저가(낙찰하한율)",
    "낙030026": "종합심사낙찰제(기술용역)",
    "낙030029": "소액수의견적",
    "낙030031": "카탈로그계약",
    "낙030033": "안전점검수행기관지정",
}

NEGOTIATION_VARIANT_STANDARD = "STANDARD"
NEGOTIATION_VARIANT_SW = "SW"
NEGOTIATION_VARIANT_ENGINEERING = "ENGINEERING"
NEGOTIATION_VARIANT_CONSTRUCTION_ENGINEERING = "CONSTRUCTION_ENGINEERING"

_NEGOTIATION_VARIANTS: tuple[tuple[str, str], ...] = (
    ("건설엔지니어링", NEGOTIATION_VARIANT_CONSTRUCTION_ENGINEERING),
    ("엔지니어링", NEGOTIATION_VARIANT_ENGINEERING),
    ("SW사업", NEGOTIATION_VARIANT_SW),
    ("협상에 의한 낙찰자 결정", NEGOTIATION_VARIANT_STANDARD),
)


@dataclass(frozen=True)
class RuleResolutionResult:
    """적격심사 규칙 판별 결과 객체."""

    is_blocked: bool
    block_reason_code: str | None = None
    block_reason_message: str | None = None
    rule: EvaluationRule | None = None
    effective_lwlt_rate: Decimal | None = None
    rate_source: str | None = None  # "ANNOUNCEMENT" 또는 "RULE_DEFAULT"
    base_rate: Decimal | None = None
    warnings: list[str] = field(default_factory=list)
    negotiation_tech_eval_rate: Decimal | None = None
    negotiation_price_eval_rate: Decimal | None = None
    negotiation_variant: str | None = None
    method_source: str | None = None  # "ANNOUNCEMENT" 또는 "CODE"
    # 첨부 문구 재분류로 코드 계열 판정을 적격심사제로 바꿨을 때 "RECLASS_ATTACHMENT".
    method_reclass_source: str | None = None
    contract_regime: str | None = None
    institution_code: str | None = None
    institution_name: str | None = None
    region_code: str | None = None
    region_name: str | None = None
    scope_stage: str | None = None
    # 단가계약 공고에서 추정가격 칸의 단가 대신 구간 판정에 써야 하는 금액입니다.
    unit_price_band_amount: Decimal | None = None


def extract_contract_regime(
    raw_data: dict[str, Any] | None,
    cntrct_mthd_nm: str | None = None,
    institution_regime: str | None = None,
) -> str | None:
    """계약방법의 명시적 지방 표기를 우선하고 기관 기준정보 판정을 보조값으로 씁니다."""
    data = raw_data if isinstance(raw_data, dict) else {}
    methods = f"{data.get('cntrctCnclsMthdNm') or ''} {cntrct_mthd_nm or ''}"
    return "LOCAL" if "지방" in methods else institution_regime


def _clean_axis_value(value: Any) -> str | None:
    text = str(value).strip() if value is not None else ""
    return text or None


def _cleaned_institution_name(value: str | None) -> str:
    return re.sub(r"\s+", "", value) if value else ""


def _institution_name_matches(rule: EvaluationRule, institution_name: str | None) -> bool:
    """공고 수요기관명이 규칙 기관명 또는 name_aliases 와 공백 제거 후 같은지 봅니다.

    접두·부분 문자열 일치는 다른 기관 공고를 잘못 집어올 수 있어 쓰지 않습니다. 원문이
    하위 조직 적용을 명시한 기관의 접두 판정은 별도 선언(subunit_name_prefixes)으로만
    합니다.
    """
    cleaned = _cleaned_institution_name(institution_name)
    if not cleaned:
        return False
    names = (rule.institution_name, *rule.institution_aliases)
    return any(cleaned == _cleaned_institution_name(name) for name in names if name)


# 하위 조직으로 인정하는 첫 토막 표기(예: 대전지방국토관리청, 원주지방환경청, 서산지사).
# 정식명 뒤 첫 토막이 이 말을 포함하거나 청·원·소로 끝날 때만 하위 조직으로 봅니다.
_SUBUNIT_TOKEN_MARKERS = (
    "지역본부",
    "지사",
    "사업소",
    "본부",
    "지방국토관리청",
    "국토관리사무소",
    "유역환경청",
    "지방환경청",
)
_SUBUNIT_TOKEN_SUFFIXES = ("청", "원", "소")


def _is_subunit_token(token: str) -> bool:
    """정식명 뒤 첫 토막이 하위 조직 표기인지 봅니다."""
    return any(marker in token for marker in _SUBUNIT_TOKEN_MARKERS) or any(
        token.endswith(suffix) for suffix in _SUBUNIT_TOKEN_SUFFIXES
    )


def _institution_subunit_code_matches(rule: EvaluationRule, institution_code: str | None) -> bool:
    """공고 수요기관 코드가 규칙의 하위 조직 코드 대역에 속하는지 봅니다."""
    code = (institution_code or "").strip()
    if not code:
        return False
    return any(prefix and code.startswith(prefix) for prefix in rule.subunit_code_prefixes)


def _institution_subunit_name_matches(rule: EvaluationRule, institution_name: str | None) -> bool:
    """공고 수요기관명이 정식명 + 공백 접두이고 접두 뒤 첫 토막이 하위 조직 표기인지 봅니다.

    공백 경계가 없는 부분 문자열(예: 한국석유공사미포함기관)은 다른 기관 오탐을 막기 위해
    하위 조직으로 보지 않습니다.
    """
    if not rule.subunit_name_prefixes or not institution_name:
        return False
    name = re.sub(r"\s+", " ", institution_name).strip()
    for prefix in rule.subunit_name_prefixes:
        base = prefix.strip()
        if not base or not name.startswith(base):
            continue
        rest = name[len(base) :]
        if not rest.startswith(" "):
            continue
        first_token = rest.strip().split(" ", 1)[0]
        if _is_subunit_token(first_token):
            return True
    return False


# 통합특별시 출범(2026-07-16)으로 폐지된 옛 시·도 코드입니다. 통합 시·도 규칙(region_code "12")은
# 옛 계열 코드(전라남도 46·광주광역시 29)로도 매칭합니다. 통합 전 공고를 후보에 올려 두고,
# 구판·현행 선택은 공고일 대조(_narrow_to_current_regime)가 정하게 하기 위함입니다.
MERGED_REGION_CODE = "12"
REGION_CODE_EQUIVALENTS: dict[str, frozenset[str]] = {
    MERGED_REGION_CODE: frozenset({"46", "29"}),
}


def _axis_matches(
    rule: EvaluationRule,
    *,
    institution_code: str | None,
    institution_name: str | None,
    region_code: str | None,
    region_name: str | None,
    contract_regime: str | None,
) -> bool:
    if rule.contract_regime is not None and rule.contract_regime != contract_regime:
        return False
    if rule.institution_scope == RULE_SCOPE_INSTITUTION:
        # 규칙과 공고 양쪽에 코드가 있으면 코드 일치로만 판정하고, 한쪽이라도 코드가 없으면
        # 공백 제거 이름(또는 name_aliases) 일치로 판정합니다. 기관 코드가 본청과 다른 지사·
        # 사업소는 규칙별 정확 코드 목록(INSTITUTION_RULE_EXACT_CODES)도 코드 일치로 봅니다.
        # 이 목록은 이름 접두나 코드 대역이 아니라 읽기 전용 DB 조회로 확인한 명시 코드만
        # 담고, 판본마다 규칙 ID 가 달라 같은 코드를 판본별 규칙 ID 에 모두 붙입니다(D29).
        # 정확 일치가 실패하면 원문
        # 적용 범위 조항이 하위 조직 적용을 명시한 기관만 코드 대역·이름 접두로 2차
        # 판정합니다. 코드 대역을 선언한 규칙은 대역 밖 코드를 이름 접두로 되돌리지 않습니다.
        if rule.institution_code and institution_code:
            if rule.institution_code == institution_code:
                return True
            if institution_code.strip() in INSTITUTION_RULE_EXACT_CODES.get(rule.rule_id, ()):
                return True
            if _institution_subunit_code_matches(rule, institution_code):
                return True
            if rule.subunit_code_prefixes:
                return False
            return _institution_subunit_name_matches(rule, institution_name)
        if _institution_name_matches(rule, institution_name):
            return True
        return _institution_subunit_name_matches(rule, institution_name)
    if rule.institution_scope == RULE_SCOPE_REGION:
        if rule.region_code:
            if not region_code:
                return False
            if rule.region_code == region_code:
                return True
            return region_code in REGION_CODE_EQUIVALENTS.get(rule.region_code, frozenset())
        return bool(
            region_name
            and rule.region_name
            and re.sub(r"\s+", "", region_name) == re.sub(r"\s+", "", rule.region_name)
        )
    return True


def normalize_pattern_string(text: str) -> str:
    """공백 및 특수문자를 정규화하여 문자열 매칭 안정성을 보장합니다."""
    return re.sub(r"[\s\-_()\[\]]", "", text).lower()


def match_rule_by_mthd_nm(
    sucsfbid_mthd_nm: str,
    rules: Sequence[EvaluationRule] = POST_20260526_RULES,
) -> EvaluationRule | None:
    """sucsfbidMthdNm 문자열을 기준으로 등록된 별표 규칙과 매칭합니다.

    추정가격 구간으로 별표를 추론하지 않고 공고에 명시된 낙찰방법 문자열을 정본으로 삼습니다.
    구체적인 하위 별표가 일반 용역 별표보다 우선 매칭되도록 정규화 문자열 길이 역순으로 정렬 탐색합니다.
    """
    if not sucsfbid_mthd_nm or not sucsfbid_mthd_nm.strip():
        return None

    normalized_input = normalize_pattern_string(sucsfbid_mthd_nm)

    ordered_rules = list(rules)

    # 패턴 매칭 후보 목록 작성 (긴 패턴이 먼저 매칭되도록 정렬)
    pattern_rule_pairs: list[tuple[str, str, EvaluationRule]] = []
    for rule in ordered_rules:
        for p in rule.patterns:
            pattern_rule_pairs.append((p, normalize_pattern_string(p), rule))

    # 정규화 패턴 길이 내림차순 정렬
    pattern_rule_pairs.sort(key=lambda item: len(item[1]), reverse=True)

    for raw_pat, norm_pat, rule in pattern_rule_pairs:
        if raw_pat in sucsfbid_mthd_nm or norm_pat in normalized_input:
            return rule

    return None


def get_rule_by_id(
    rule_id: str,
    rules: Sequence[EvaluationRule] = POST_20260526_RULES,
) -> EvaluationRule | None:
    """규칙 ID로 선언형 평가 규칙을 단일 조회합니다."""
    for rule in rules:
        if rule.rule_id == rule_id:
            return rule
    return None


# 화면 기준 이름을 찾을 때 훑는 레지스트리 모음입니다. 재분류 판정의 rule_key 는
# 시·도·기관·조달청 판을 가리지 않으므로, 표시 단계에서는 한 벌이 아니라 전부를 봅니다.
_DISPLAY_RULE_COLLECTIONS: tuple[tuple[EvaluationRule, ...], ...] = (
    POST_20260727_RULES,
    POST_20260526_RULES,
    PRE_20250901_RULES,
    PRE_20230501_RULES,
    LOCAL_RULES,
    GN_HOUSEHOLD_SIMPLE_RULES,
    INSTITUTION_RULES,
    PREDECESSOR_INSTITUTION_RULES,
    QUALIFICATION_STANDARD_INSTITUTION_RULES,
    KECO_CITATION_INSTITUTION_RULES,
    REST_AREA_CITATION_INSTITUTION_RULES,
    MOIS_TECH_LOCAL_ANNEX_RULES,
    MOE_CDW_RULES,
    MOIS_ACADEMIC_BAND_RULES,
    MOIS_TECH_BAND_RULES,
    PPS_SERVC_EDITION_RULES,
)


def rule_for_key(rule_key: str | None) -> EvaluationRule | None:
    """규칙 키가 가리키는 레지스트리 규칙을 모든 축에서 찾아 돌려줍니다.

    첨부 판정의 rule_key 는 시·도·기관·조달청 판을 가리지 않으므로 표시·안내 단계에서는
    한 벌이 아니라 전부를 봅니다. 키에 붙은 판 표기(@...)는 무시합니다.
    """
    key = (rule_key or "").strip().partition("@")[0]
    if not key:
        return None
    for rules in _DISPLAY_RULE_COLLECTIONS:
        for rule in rules:
            if rule.rule_id == key:
                return rule
    return None


def display_rule_name_for_key(rule_key: str | None) -> str | None:
    """규칙 키가 가리키는 레지스트리 규칙의 기준 이름을 돌려줍니다.

    첨부 판정은 rule_key 를 정할 때 기준명을 문구 유형의 총칭(예: '기관 적격심사
    세부기준')으로 남깁니다. 화면에서 그 총칭을 그대로 보여 주면 실제 적용 별표와
    어긋나므로, 키가 가리키는 규칙의 table_name 으로 표시 이름을 정합니다.
    """
    rule = rule_for_key(rule_key)
    if rule is None:
        return None
    return rule.table_name or rule.description or None


def list_all_rules(
    rules: Sequence[EvaluationRule] = POST_20260526_RULES,
) -> list[EvaluationRule]:
    """등록된 모든 선언형 규칙 목록을 반환합니다."""
    return list(rules)


def resolve_method_name(
    sucsfbid_mthd_nm: str | None,
    sucsfbid_mthd_cd: str | None,
) -> tuple[str | None, str | None, list[str]]:
    """판별에 쓸 낙찰방법명과 그 출처를 정합니다.

    원문이 '공고서참조'이거나 비어 있으면 sucsfbidMthdCd 로 계열명을 대신 씁니다.
    2024년 이전 용역 공고는 원문이 전부 '공고서참조'라 코드가 유일한 단서입니다.
    """
    name = sucsfbid_mthd_nm.strip() if sucsfbid_mthd_nm else ""
    if name and name != METHOD_NAME_PLACEHOLDER:
        return sucsfbid_mthd_nm, METHOD_SOURCE_ANNOUNCEMENT, []

    code = sucsfbid_mthd_cd.strip() if sucsfbid_mthd_cd else ""
    family = METHOD_FAMILY_BY_CODE.get(code)
    if family is not None:
        return family, METHOD_SOURCE_CODE, []

    warnings = []
    if code:
        warnings.append(f"낙찰방법 코드({code})가 계열 대응표에 없어 낙찰방법을 추정하지 않습니다.")
    return sucsfbid_mthd_nm, METHOD_SOURCE_ANNOUNCEMENT, warnings


def is_qualification_method_name(name: str | None) -> bool:
    """낙찰방법명이 이미 적격심사 계열인지 확인합니다.

    '적격심사제', '적격심사제-관리규정외 수기심사', '적격심사' 처럼 하이픈 앞 계열명이
    적격심사로 시작하면 참입니다. 재분류가 이 이름을 '적격심사제' 로 덮어쓰면
    수기심사 같은 하위 판정이 사라지므로, 원문이 이미 적격심사 계열이면 그대로 둡니다.
    """
    family = name.split("-", 1)[0].strip() if name else ""
    return family.startswith("적격심사")


def _parse_announcement_date(value: date | str | None) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value).strip() if value is not None else ""
    try:
        return date.fromisoformat(text[:10])
    except ValueError:
        return None


def _rules_for_announcement_date(announced: date | None) -> tuple[EvaluationRule, ...]:
    """공고일이 속한 시행일 구간의 규칙 벌을 고릅니다.

    공고일이 없으면 현행 벌인 제2026-390호 벌을 쓰고, 가장 이른 구간보다 앞선 공고일은
    가장 이른 개정 전 벌을 돌려주어 시행일 대조에서 차단되게 합니다.
    """
    if announced is None:
        return POST_20260727_RULES
    for start, rules in RULE_REGIME_BOUNDARIES:
        if announced >= start:
            return rules
    return PRE_20230501_RULES


def _allocate_rules_for_announcement(
    announced: date | None,
    method_name: str | None,
) -> tuple[EvaluationRule, ...]:
    """기본 호출의 규칙 벌을 공고일로 고르고, 개정 전 벌 미매칭 시 현행 벌과 대조합니다.

    제2026-260호 벌과 제2026-390호 벌은 그 자체가 개정 후 벌이므로 그대로 돌려줍니다.
    개정 전 구간 공고라도 현행 벌에만 있는 이름(개정 전 별표에 없는 일반 띠)은
    현행 별표로 매칭해 시행일 대조에서 기존과 같이 RULE_REGIME_MISMATCH 로 차단합니다.
    """
    regime_rules = _rules_for_announcement_date(announced)
    if regime_rules is POST_20260526_RULES:
        # 별표 3 SW 비대상 고시금액 이상 보조 규칙은 표준 20종 벌 밖에서 함께 배분합니다.
        return (*regime_rules, *SW_NON_SME_NOTICE_ABOVE_RULES)
    if regime_rules is POST_20260727_RULES:
        # 여객 5억원 이상 열은 제2026-390호에만 있으므로 390판 배분에만 더합니다.
        return (
            *regime_rules,
            *SW_NON_SME_NOTICE_ABOVE_RULES,
            *PASSENGER_NOTICE_ABOVE_RULES,
        )
    if not method_name:
        return regime_rules
    if match_rule_by_mthd_nm(method_name, rules=regime_rules) is not None:
        return regime_rules
    if match_rule_by_mthd_nm(method_name, rules=POST_20260727_RULES) is not None:
        return POST_20260727_RULES
    return regime_rules


def _attachment_annex_is_academic(raw_data: dict[str, Any] | None) -> bool:
    """첨부 판별과 공고 근거가 조달청 [별표 1] 학술연구용역을 지목하는지 확인합니다.

    PPS 갈래는 별표 번호까지 전달하지 않으므로, 판별 근거(matched_rules·evidence)와
    공고의 낙찰방법 적용 기준·공고명에서 학술연구 표기를 확인합니다. 어느 것도 확인되지
    않으면 별표 유형을 정하지 못한 것으로 보고 구제하지 않습니다.
    """
    if not raw_data:
        return False
    matched = raw_data.get("matched_rules", raw_data.get("matchedRules"))
    if isinstance(matched, str):
        if "R7" in {token.strip() for token in matched.split(",")}:
            return True
    elif isinstance(matched, (list, tuple)) and "R7" in matched:
        return True
    for key in ("evidence", "sucsfbidMthdAppStd", "bidNtceNm"):
        value = raw_data.get(key)
        if isinstance(value, str) and "학술연구" in value:
            return True
    return False


def _select_pps_academic_under_notice_rule(announced: date | None) -> EvaluationRule | None:
    """공고일 판본의 조달청 학술연구용역 고시금액 미만 규칙을 고릅니다.

    공고일이 없거나 가장 이른 판본보다 앞서면 규칙을 확정하지 않고 None 을 돌려
    종전 차단을 유지합니다.
    """
    if announced is None:
        return None
    for rule in _rules_for_announcement_date(announced):
        if rule.service_type != "ACADEMIC" or "고시금액 미만" not in rule.table_name:
            continue
        if announced < date.fromisoformat(rule.effective_date):
            continue
        return rule
    return None


def _narrow_rule_scope(
    result: RuleResolutionResult,
    *,
    method_name: str | None,
    allocated_rules: Sequence[EvaluationRule],
    institution_code: str | None,
    institution_name: str | None,
    region_code: str | None,
    region_name: str | None,
    contract_regime: str | None,
) -> tuple[RuleResolutionResult, str | None]:
    """매칭된 별표를 기관·시·도 축으로 좁혀 적용 범위(scope_stage)를 확정합니다.

    매칭 규칙과 같은 식별 문자열 정밀도의 후보만 남기고 범위 순서
    (INSTITUTION -> REGION -> ALL)로 하나를 고릅니다. 후보가 없으면 RULE_NOT_FOUND 로,
    같은 범위 후보가 둘 이상이면 RULE_SCOPE_AMBIGUOUS 로 막습니다.
    """
    matched = result.rule
    if matched is None:
        return result, None
    matching_rules = [
        candidate
        for candidate in allocated_rules
        if candidate.service_type == matched.service_type
        and match_rule_by_mthd_nm(method_name or "", rules=(candidate,)) is not None
    ]
    base_specificity = max(
        (
            len(normalize_pattern_string(pattern))
            for pattern in matched.patterns
            if pattern in (method_name or "")
            or normalize_pattern_string(pattern) in normalize_pattern_string(method_name or "")
        ),
        default=0,
    )
    matching_rules = [
        candidate
        for candidate in matching_rules
        if any(
            len(normalize_pattern_string(pattern)) == base_specificity
            and (
                pattern in (method_name or "")
                or normalize_pattern_string(pattern) in normalize_pattern_string(method_name or "")
            )
            for pattern in candidate.patterns
        )
        and _axis_matches(
            candidate,
            institution_code=institution_code,
            institution_name=institution_name,
            region_code=region_code,
            region_name=region_name,
            contract_regime=contract_regime,
        )
    ]
    for stage in (RULE_SCOPE_INSTITUTION, RULE_SCOPE_REGION, RULE_SCOPE_ALL):
        stage_rules = [
            candidate for candidate in matching_rules if candidate.institution_scope == stage
        ]
        if len(stage_rules) > 1:
            return (
                replace(
                    result,
                    is_blocked=True,
                    block_reason_code=BLOCK_CODE_RULE_SCOPE_AMBIGUOUS,
                    block_reason_message=f"{stage} 범위에 일치하는 적격심사 규칙이 여러 개입니다.",
                    rule=None,
                    effective_lwlt_rate=None,
                    rate_source=None,
                ),
                stage,
            )
        if stage_rules:
            selected = stage_rules[0]
            if result.rate_source == "RULE_DEFAULT":
                warnings = _drop_stale_lwlt_warnings(result.warnings)
                if selected.lwlt_rate is None:
                    warnings.append(_BAND_LWLT_MISSING_WARNING)
                    return (
                        replace(
                            result,
                            rule=selected,
                            effective_lwlt_rate=None,
                            rate_source=None,
                            warnings=warnings,
                        ),
                        stage,
                    )
                warnings.append(
                    f"공고에 낙찰하한율이 명시되지 않아 별표 기본값({selected.lwlt_rate}%)을 적용합니다."
                )
                return (
                    replace(
                        result,
                        rule=selected,
                        effective_lwlt_rate=selected.lwlt_rate,
                        warnings=warnings,
                    ),
                    stage,
                )
            return replace(result, rule=selected), stage
    return (
        replace(
            result,
            is_blocked=True,
            block_reason_code=BLOCK_CODE_RULE_NOT_FOUND,
            block_reason_message="공고의 판정 문맥에 일치하는 적격심사 규칙이 없습니다.",
            rule=None,
            effective_lwlt_rate=None,
            rate_source=None,
        ),
        None,
    )


def _pass_threshold_for_price(rule: EvaluationRule, estimated_price: Decimal) -> Decimal | None:
    """추정가격 구간의 통과점수를 고르고, 구간이 없으면 규칙 대표값을 씁니다."""
    return next(
        (
            band.pass_threshold
            for band in rule.threshold_bands or ()
            if band.upper_bound is None or estimated_price < band.upper_bound
        ),
        rule.pass_threshold,
    )


# 공고문이 지목한 조달청 별표로 바꾼 결과에 붙이는 경고입니다.
STATED_PPS_ANNEX_WARNING = (
    "나라장터에 등록된 낙찰방법과 공고문이 지목한 조달청 별표가 달라 공고문 기준으로 계산했습니다."
)


def _stated_pps_annex_pin(
    result: RuleResolutionResult,
    rule_key: str | None,
    standard_issuer: str | None,
    pass_score: Decimal | None,
    sucsfbid_lwlt_rate: Any,
    estimated_price: Decimal | None,
    announced: date | None,
    *,
    recreation_forest_cleaning: bool = False,
) -> EvaluationRule | None:
    """낙찰방법명이 다른 조달청 별표로 잘못 등록된 공고의 판정 별표를 고릅니다.

    발행처가 조달청이고, 공고문 통과점수가 판정 별표와 같으면서 현재 별표와 다르고,
    공고 하한율까지 판정 별표와 맞을 때만 판정 별표를 돌려줍니다. 판본은 공고일로 고릅니다.
    산림사업 규칙이 잡힌 국립자연휴양림 청소용역은 발행처가 비어 있어도 같은 조건을 보며,
    공고문에 통과점수가 없으면 하한율만 맞춰 봅니다.
    """
    if result.is_blocked or result.rule is None or announced is None or estimated_price is None:
        return None
    current = result.rule
    issuers = ("조달청", None) if recreation_forest_cleaning else ("조달청",)
    if standard_issuer not in issuers or (pass_score is None and not recreation_forest_cleaning):
        return None
    if not recreation_forest_cleaning and not current.rule_id.startswith(
        PPS_RECLASS_RULE_KEY_PREFIXES
    ):
        return None
    rule = _pps_rule_for_reclass_key(rule_key, announced, estimated_price)
    if rule is None:
        return None
    # 5억원 이상 띠 규칙('_HIGH')은 같은 별표입니다.
    annex, current_annex = (
        _pps_reclass_annex_suffix(item.rule_id).removesuffix("_HIGH") for item in (rule, current)
    )
    if not recreation_forest_cleaning and (
        not annex or not current_annex or annex == current_annex
    ):
        return None
    if announced < date.fromisoformat(rule.effective_date) or (
        rule.superseded_date is not None and announced >= date.fromisoformat(rule.superseded_date)
    ):
        return None
    if _reclass_pinned_band_conflict(rule, estimated_price, announced):
        return None
    if pass_score is not None and (
        _pass_threshold_for_price(rule, estimated_price) != pass_score
        or _pass_threshold_for_price(current, estimated_price) == pass_score
    ):
        return None
    band_rate, _, _ = _band_lwlt_rate(rule, estimated_price)
    expected_lwlt = band_rate if band_rate is not None else rule.lwlt_rate
    if expected_lwlt is None or _normalized_price(sucsfbid_lwlt_rate) != expected_lwlt:
        return None
    return rule


def _stated_basis_pin(
    result: RuleResolutionResult,
    rule_key: str | None,
    standard_issuer: str | None,
    pass_score: Decimal | None,
    sucsfbid_lwlt_rate: Any,
    estimated_price: Decimal | None,
    announced: date | None,
    institution_name: str | None = None,
) -> tuple[EvaluationRule | None, str]:
    """조달청 규칙으로 간 공고를 판정 키의 시·도·기관 규칙으로 바꿀지 정합니다.

    바꿀 근거는 공고 하한율이 그 규칙과 맞거나 조항이 그 시·도(기관)를 지목한 것입니다.
    둘째 값은 바꾸지 않고 현재 결과에 덧붙일 경고입니다.
    """
    key = (rule_key or "").strip()
    if result.is_blocked or result.rule is None or announced is None or estimated_price is None:
        return None, ""
    current = result.rule.rule_id
    local = _local_rule_for_reclass_key(key, announced, institution_name)
    picked_by_institution = (
        local is not None and _local_rule_for_reclass_key(key, announced) is None
    )
    if picked_by_institution and estimated_price < UNIT_PRICE_CEILING:
        return None, ""
    if not current.startswith("SERVC_QUAL_") and not (
        current in SERVC_TECH_QUAL_RULE_IDS
        and local is not None
        and local.service_type == "GENERAL"
    ):
        return None, ""
    rule = local or institution_rule_for_stated_basis(key, announced)
    if rule is None or standard_issuer == "조달청":
        return None, ""
    if _reclass_pinned_band_conflict(rule, estimated_price, announced):
        return None, ""
    names = (
        {rule.region_name}
        if local is not None
        else {rule.institution_name, *rule.institution_aliases}
    )
    lwlt = str(sucsfbid_lwlt_rate or "").strip()
    lwlt_matches = bool(lwlt) and not _pinned_rule_lwlt_conflict(
        rule, sucsfbid_lwlt_rate, estimated_price
    )
    if not lwlt_matches and (picked_by_institution or standard_issuer not in names):
        return None, ""
    threshold = _pass_threshold_for_price(rule, estimated_price)
    if pass_score is not None and threshold is not None and pass_score != threshold:
        return None, (
            f"공고문 통과점수({pass_score.normalize():f}점)가 지목한 기준의 통과점수"
            f"({threshold}점)와 달라 지목 기준을 적용하지 않았습니다. 공고문을 확인해 주십시오."
        )
    return rule, ""


# 공고문에 단순노무라는 표현 없이 95점만 적힌 경남 생활폐기물 공고에 붙이는 경고입니다.
GN_SIMPLE_LABOR_BY_SCORE_WARNING = (
    "추정가격 10억원 이상에 통과점수 95점을 적어 단순노무 용역 산식으로 계산했습니다. "
    "경남 기준에서 10억원 이상 95점은 단순노무 용역에만 있습니다. 공고문을 확인해 주십시오."
)


def _apply_stated_pass_score(
    result: RuleResolutionResult,
    *,
    raw_data: dict[str, Any] | None,
    estimated_price: Decimal | str | float | int | None,
    announced: date | None,
    method_name: str | None,
    quote: str | None,
    pass_score: Decimal | None,
) -> RuleResolutionResult:
    """통과점수 단서가 있는 시·도 규칙을 고르고, 남는 불일치는 한 번만 경고합니다."""
    if result.is_blocked or result.rule is None:
        return result
    raw = raw_data if isinstance(raw_data, dict) else {}
    price = _normalized_price(raw.get("presmptPrce")) or _normalized_price(estimated_price)
    pass_score = _normalized_price(pass_score)
    rule = gg_household_waste_threshold_rule(result.rule, raw.get("bidNtceNm"), price, pass_score)
    labor_rule = gn_household_simple_labor_rule(rule, quote, pass_score, price)
    if labor_rule is not rule and "단순노무" not in (quote or ""):
        result = replace(result, warnings=[*result.warnings, GN_SIMPLE_LABOR_BY_SCORE_WARNING])
    rule = labor_rule
    result = replace(result, rule=rule)
    # 60점 미만은 '2점' 같은 배점 문구를, 100점 초과는 잘못 읽은 값이라 경고하지 않습니다.
    if pass_score is None or not 60 <= pass_score <= 100:
        return result
    if any("공고문 통과점수" in warning for warning in result.warnings):
        return result
    threshold = resolve_score_params(rule, price, announced, method_name).pass_threshold
    if threshold is None or threshold == pass_score:
        return result
    warning = (
        f"공고문 통과점수({pass_score.normalize():f}점)가 적용 기준의 통과점수"
        f"({threshold}점)와 다릅니다. 공고문을 확인해 주십시오."
    )
    return replace(result, warnings=[*result.warnings, warning])


def _settle_rule_unit_price(
    rule: EvaluationRule,
    raw_data: dict[str, Any],
    sucsfbid_lwlt_rate: Decimal | str | float | None,
    announced: date | datetime | str | None,
    method_name: str | None,
    quote: str | None,
) -> tuple[UnitPriceBand, bool] | None:
    """규칙의 배점·통과점수·배점표 경계를 모아 단가 공고의 구간 금액을 정합니다."""
    year = _announcement_year(announced)
    price_bands = _price_bands_for_announcement(rule, year) if rule.price_bands else ()
    threshold_bands = (
        _threshold_bands_for_announcement(rule, year) if rule.price_bands is not None else ()
    )
    tables = [
        table
        for table in (quant_score_table_for_rule(rule), local_quant_score_table_for_rule(rule))
        if table is not None
    ]
    breakpoints = {band.upper_bound for band in price_bands if band.upper_bound is not None}
    breakpoints.update(b.upper_bound for b in threshold_bands if b.upper_bound is not None)
    if rule.max_price_score_by_500m:
        breakpoints.add(Decimal("500000000"))
    if rule.multiplier_by_notice and year is not None:
        breakpoints.add(Decimal(notice_amount_for_year(year)))
    for table in tables:
        if table.is_institution:
            breakpoints.update(b.upper_bound for b in table.bands if b.upper_bound is not None)
        elif len(table.bands) > 1:
            breakpoints.add(Decimal(QUANT_ESTIMATED_PRICE_THRESHOLD))

    def price_band_of(price: Decimal) -> tuple[Decimal, Decimal | None]:
        _, index, _ = select_price_band(price_bands, price)
        if index is None:
            return Decimal("0"), None
        lower = price_bands[index - 1].upper_bound if index else None
        return lower or Decimal("0"), price_bands[index].upper_bound

    def lwlt_of(price: Decimal) -> Decimal | None:
        band, _, _ = select_price_band(price_bands, price)
        return (band.lwlt_rate if band is not None else None) or rule.lwlt_rate

    def conditions_of(price: Decimal) -> tuple[Any, ...]:
        params = resolve_score_params(rule, price, announced, method_name)
        quant = [select_quant_band(table, price, method_name)[0] for table in tables]
        return (
            params.max_price_score,
            params.multiplier,
            params.pass_threshold,
            params.base_rate,
            params.flat_ratio,
            params.flat_score,
            tuple((band.items, band.total_limit) if band else None for band in quant),
        )

    return settle_unit_price(
        breakpoints, price_band_of, lwlt_of, conditions_of, sucsfbid_lwlt_rate, raw_data, quote
    )


PINNED_LWLT_CONFLICT_MESSAGE = (
    "첨부 문구가 지목한 별표의 하한율과 공고 낙찰하한율이 달라 세부기준을 "
    "자동으로 고르지 않습니다. 상세 화면에서 시·도 및 세부유형을 선택해 주십시오."
)


def _every_total_conflicts_lwlt(
    rule: EvaluationRule,
    sucsfbid_lwlt_rate: Decimal | str | float | None,
    announced: date | datetime | str | None,
    quote: str | None,
) -> bool:
    """원문이 지목한 구간의 어느 총액을 넣어도 하한율 대조에서 막히는지 확인합니다."""
    bands = (
        _price_bands_for_announcement(rule, _announcement_year(announced))
        if rule.price_bands
        else ()
    )
    lower, upper = stated_price_range(quote) or (Decimal("0"), None)
    totals = [lower or UNIT_PRICE_CEILING] + [
        band.upper_bound
        for band in bands
        if band.upper_bound is not None
        and lower < band.upper_bound
        and (upper is None or band.upper_bound < upper)
    ]
    return all(_pinned_rule_lwlt_conflict(rule, sucsfbid_lwlt_rate, total) for total in totals)


def _stated_band_total_block(
    raw_data: dict[str, Any] | None,
    estimated_price: Decimal | str | float | int | None,
    quote: str | None,
) -> tuple[tuple[Decimal, Decimal | None], Decimal] | None:
    if unit_price_of(raw_data) is None:
        return None
    total = _normalized_price(estimated_price)
    if total is None or total < UNIT_PRICE_CEILING:
        return None
    stated = stated_price_range(quote)
    if stated is None or stated_range_contains(stated, total):
        return None
    return stated, total


def resolve_evaluation_rule(
    category: str | None,
    prearng_prce_dcsn_mthd_nm: str | None,
    sucsfbid_mthd_nm: str | None,
    sucsfbid_lwlt_rate: Decimal | str | float | None = None,
    tech_ablt_evl_rt: Decimal | str | float | None = None,
    bid_prce_evl_rt: Decimal | str | float | None = None,
    rules: Sequence[EvaluationRule] | None = None,
    srvce_div_nm: str | None = None,
    sucsfbid_mthd_cd: str | None = None,
    bid_ntce_dt: date | str | None = None,
    contract_regime: str | None = None,
    institution_code: str | None = None,
    institution_name: str | None = None,
    region_code: str | None = None,
    region_name: str | None = None,
    raw_data: dict[str, Any] | None = None,
    local_service_type: str | None = None,
    estimated_price: Decimal | str | float | int | None = None,
    announcement_institution_code: str | None = None,
    announcement_institution_name: str | None = None,
    education_institution: bool = False,
    attachment_regime: str | None = None,
    method_reclass: str | MethodReclassification | None = None,
    method_reclass_rule_key: str | None = None,
    method_reclass_quote: str | None = None,
    method_reclass_standard_issuer: str | None = None,
    method_reclass_pass_score: Decimal | None = None,
) -> RuleResolutionResult:
    pending_block = _stated_band_total_block(raw_data, estimated_price, method_reclass_quote)
    result = _resolve_evaluation_rule_core(
        category,
        prearng_prce_dcsn_mthd_nm,
        sucsfbid_mthd_nm,
        sucsfbid_lwlt_rate,
        tech_ablt_evl_rt,
        bid_prce_evl_rt,
        rules,
        srvce_div_nm,
        sucsfbid_mthd_cd,
        bid_ntce_dt,
        contract_regime,
        institution_code,
        institution_name,
        region_code,
        region_name,
        raw_data,
        local_service_type,
        estimated_price,
        announcement_institution_code,
        announcement_institution_name,
        education_institution,
        attachment_regime,
        method_reclass,
        method_reclass_rule_key,
        method_reclass_quote,
        method_reclass_standard_issuer,
        method_reclass_pass_score,
    )
    if pending_block is not None and not result.is_blocked and result.rule is not None:
        stated, entered = pending_block
        return replace(
            result,
            is_blocked=True,
            block_reason_code=BLOCK_CODE_ESTIMATED_PRICE_OUT_OF_STATED_BAND,
            block_reason_message=unit_price_out_of_band_message(stated, entered),
            effective_lwlt_rate=None,
            rate_source=None,
        )
    return result


def _resolve_evaluation_rule_core(
    category: str | None,
    prearng_prce_dcsn_mthd_nm: str | None,
    sucsfbid_mthd_nm: str | None,
    sucsfbid_lwlt_rate: Decimal | str | float | None = None,
    tech_ablt_evl_rt: Decimal | str | float | None = None,
    bid_prce_evl_rt: Decimal | str | float | None = None,
    rules: Sequence[EvaluationRule] | None = None,
    srvce_div_nm: str | None = None,
    sucsfbid_mthd_cd: str | None = None,
    bid_ntce_dt: date | str | None = None,
    contract_regime: str | None = None,
    institution_code: str | None = None,
    institution_name: str | None = None,
    region_code: str | None = None,
    region_name: str | None = None,
    raw_data: dict[str, Any] | None = None,
    local_service_type: str | None = None,
    estimated_price: Decimal | str | float | int | None = None,
    announcement_institution_code: str | None = None,
    announcement_institution_name: str | None = None,
    education_institution: bool = False,
    attachment_regime: str | None = None,
    method_reclass: str | MethodReclassification | None = None,
    method_reclass_rule_key: str | None = None,
    method_reclass_quote: str | None = None,
    method_reclass_standard_issuer: str | None = None,
    method_reclass_pass_score: Decimal | None = None,
) -> RuleResolutionResult:
    """낙찰방법 출처를 정하고 별표를 판별한 뒤 공고일과 별표 시행일을 대조합니다.

    [추가 판별]
    - 규칙 벌(rules)을 명시하지 않으면 공고일로 시행일 구간 벌을 고릅니다.
      공고일 2026-07-27 이상은 제2026-390호 벌, 2026-05-26 이상은 제2026-260호 벌,
      2025-09-01 이상은 제2025-257호 벌, 2023-05-01 이상은 제2023-53호 벌이며,
      공고일이 없으면 현행인 제2026-390호 벌을 씁니다.
      고른 벌에 이름이 없으면 현행 벌까지 대조하고, 어느 벌에도 없으면 RULE_NOT_FOUND 입니다.
    - 기술용역 적격심사는 공고일 2026-05-26 미만이면 개정 전 규칙(시행일 2022-11-01,
      기준비율 0.88)을, 그 밖에는 현행 규칙을 씁니다.
    - 원문 낙찰방법이 '공고서참조'면 sucsfbidMthdCd 계열명으로 판별
    - 수요기관이 기관 규칙(INSTITUTION_RULES) 대상이면 낙찰방법명의 서비스 표기로 기관
      규칙을 먼저 고릅니다(기관 > 시·도 > 조달청). announcement_institution_code/name 은
      공고기관 값이며, 공고기관이 조달청 대행이고 EXCLUDE_INSTITUTION_RULES_FOR_PPS_PROXY
      가 켜져 있으면 기관 규칙을 배제하고 종전 조달청 경로를 씁니다.
    - contract_regime == "LOCAL" 이면 조달청 규칙을 후보에서 배제하고 시·도 자체 별표
      (LOCAL_RULES)만 봅니다. region_code/region_name 은 수요기관 시·도 값입니다(5.4절).
      시·도 규칙이 없으면 LOCAL_RULE_NOT_FOUND 로 차단합니다(D8, 행안부 기본 규칙 없음).
    - education_institution(교육 계열 수요기관) 이고 region_code 가 없어 시·도 규칙을
      고르지 못한 LOCAL_RULE_NOT_FOUND 공고만 차단하지 않고 조달청 매칭 결과를 씁니다.
      지방계약법 시행령 제42조 제4항의 시·도 예규 대상에 교육청이 없고, 조달청 일반용역
      적격심사 세부기준 제3조가 시행령 제42조 제1항 일반용역을 심사대상으로 명시합니다.
      조달청 별표에도 없으면 RULE_NOT_FOUND 로 남습니다. 조달청 기준으로 풀린 결과에만
      경고(EDU_PPS_FALLBACK_WARNING)를 붙이고 범위 판정(scope_stage)은 조달청 기본 경로와
      같은 축 재선택 결과를 씁니다.
    - 지방공사·지방공단·대한적십자사 등 특수법인(기관 유형 필드 지방공기업·기타기관 또는
      이름 표기 공단·공사·적십자)이고 region_code 가 없어 시·도 규칙을 고르지 못한
      LOCAL_RULE_NOT_FOUND 공고도 같은 방식으로 조달청 매칭 결과를 씁니다. 이 법인들은
      지방계약법 제2조의 "지방자치단체"가 아니어서 시·도 예규 적용 대상이 아닙니다.
      조달청 별표에도 없으면 RULE_NOT_FOUND 로 남고, 시·도 매핑이 있으면 종전 판정을
      유지합니다. 조달청 기준으로 풀린 결과에만 경고(SIDO_RULE_EXCLUDED_PPS_WARNING)를
      붙입니다.
    - 전남광주통합특별시 일반용역 적격심사 세부지침(예규 제3호, 2026-07-16 시행) 적용
      공고 가운데 지침에 해당 유형 별표가 없어 LOCAL_RULE_NOT_FOUND 로 끝나고, 공고의
      낙찰방법 적용 기준(sucsfbidMthdAppStd)이 조달청 일반용역 적격심사 세부기준을
      명시하며, 조달청 매칭 결과가 있는 공고는 조달청 별표로 계산합니다. 지침 제4조
      제1항 단서가 별표 1~6 에 없는 용역의 평가기준을 공고에 명시해 달리 정할 수 있게
      하므로 근거는 지침 조항이 아니라 공고 명시입니다. 건설폐기물 띠 표기 공고는
      제외하고, 조달청 기준으로 풀린 결과에만 경고(JNGJ_STATED_PPS_WARNING)를 붙입니다.
    - 대구광역시 예규 제223호·충청남도 공고 제2019-2047호 적용 구간(각 현행 판본 시행일
      이전) 공고 가운데 해당 시·도 규칙에 유형 별표가 없어 LOCAL_RULE_NOT_FOUND 로 끝나고,
      공고의 낙찰방법 적용 기준(sucsfbidMthdAppStd)이 조달청 일반용역 적격심사 세부기준을
      명시하며, 조달청 매칭 결과가 있는 공고도 같은 방식으로 조달청 별표로 계산합니다.
      두 판본 모두 해당 유형 별표가 없고 준용 조항이 조달청을 지목하지 않으므로 근거는
      공고 명시이며, 조달청 기준으로 풀린 결과에만 같은 경고를 붙입니다.
    - 위 세 지역 밖의 공고도 시·도 규칙에 해당 유형 별표가 없어 LOCAL_RULE_NOT_FOUND 로
      끝나고 공고의 낙찰방법 적용 기준이 조달청 일반용역 적격심사 세부기준을 명시하며
      조달청 매칭 결과가 있으면 같은 방식으로 조달청 별표로 계산하고 같은 경고를 붙입니다.
      지역 기준을 명시한 공고(예규 제1075호 등)와 건설폐기물 띠 표기 공고는 제외합니다.
    - 수요기관 코드가 demand_institutions.PPS_CITED_LOCAL_INSTITUTION_CODES 에 들면
      contract_regime == "LOCAL" 이고 시·도 매핑이 있어도 시·도 규칙 후보를 만들지
      않고 조달청 매칭 결과를 씁니다. 공고문이 조달청 일반용역 적격심사 세부기준을
      인용한 지방공기업을 기관 단위로 옮긴 것입니다(사용자 결정 3). 조달청 기준으로
      풀린 결과에만 경고(PPS_CITED_LOCAL_INSTITUTION_WARNING)를 붙입니다.
    - 시·도 규칙을 확정한 공고라도 낙찰방법 적용 기준(sucsfbidMthdAppStd)이 조달청
      일반용역 적격심사 세부기준을 명시하면 조달청 매칭 결과로 계산하고
      JNGJ_STATED_PPS_WARNING 을 붙입니다(D13, 사용자 결정 2026-11-15). 같은 값이
      건설폐기물처리용역 적격업체 평가기준을 명시하면 낙찰방법명 띠에 맞는 환경부고시
      [별표] 제1~4호로 계산하고 MOE_CDW_STATED_WARNING 을 붙입니다. 조달청·환경부 쪽
      매칭 결과가 없거나 범위를 좁히지 못하면 시·도 판정을 그대로 둡니다. 명시가 없거나
      다른 기준을 명시한 공고, 기관 규칙·차단 공고는 종전 판정을 유지합니다.
    - 별표가 확정돼도 공고일이 별표 시행일보다 앞서면 계산 차단 (RULE_REGIME_MISMATCH).
      공고일이 없으면 대조하지 않고, 있는데 읽을 수 없으면 차단 대신 경고만 남깁니다.
    - 공고 하한율이 없으면 estimated_price 로 고른 구간의 하한율을 씁니다. 구간별
      하한율이 서로 다른데 추정가격이 없으면 하한율을 확정하지 않고(effective_lwlt_rate
      None) 호출부가 추정가격 입력을 요구합니다.
    - attachment_regime == "MOIS_ACADEMIC" 또는 "MOIS_TECH" 이고 낙찰방법명이
      '2억미만 1억이상' 띠를 담으며 국가계약이 아닌 공고는, 조달청 기본 경로에서
      규칙을 확정하지 못한 경우 기관 규칙 다음, 시·도 규칙보다 먼저 행안부 예규
      제2장의2 [별표 4] 학술연구용역 또는 [별표 2] 4. 기술용역의 2억미만 1억이상
      열로 계산합니다. 첨부 판별이 없거나 다른 값이면 판정은 종전과 같습니다.
    - attachment_regime == "PPS" 이고 낙찰방법명이 '2억미만 1억이상' 띠를 담으며
      조달청 기본 매칭이 RULE_NOT_FOUND 로 끝난 공고는, 판별 근거(matched_rules·
      evidence)나 공고의 낙찰방법 적용 기준·공고명이 [별표 1] 학술연구용역을
      지목한 경우에만 공고일 판에 맞는 조달청 학술연구용역 고시금액 미만 규칙으로
      계산합니다. 별표 유형을 확인하지 못하면 종전처럼 차단합니다.
    - 낙찰방법명이 화물 육상운송용역인데 조달분류가 여객(도로여객운송서비스 등)이면
      조달분류에 맞춰 여객 표기로 바꿔 조달청 경로에서 다시 판정합니다(화물->여객
      한 방향, 시·도 경로 제외. D16·D19·D21).
    - 여객 육상운송용역에는 '고시금액 미만' 규칙이 없습니다. 교정 뒤 그 띠로 떨어진
      공고는 다른 구간 규칙으로 근사하지 않고 RULE_NOT_FOUND 로 차단합니다(D17).
    - 전남 지역의 '추정가격 2억미만 1억이상' 띠 표기 공고는 조달분류가 학술연구 계열이
      아닐 때 조달청 일반용역 '추정가격 2억원 미만인 용역' 규칙으로 준용합니다(D24).
    - '추정가격 2억미만 1억이상' 띠는 조달분류가 학술연구 계열이면 행안부 예규
      제2장의2 [별표 4] 학술연구용역 해당 열로 확정합니다. attachment_regime 이 없어도
      됩니다(D25).
    - method_reclass == "qualification" 이면 낙찰방법 출처(ANNOUNCEMENT·CODE)와
      상관없이 낙찰방법을 적격심사제로 봅니다. 낙030022 같은 비적격 코드 공고와
      원문이 '제한적최저가(낙찰하한율)-...' 인 공고 모두 낙030001 공고와 같은 축
      선택·시행일 대조를 거치며, 결과에는 method_reclass_source="RECLASS_ATTACHMENT"
      를 남깁니다. 원문이 이미 적격심사 계열이면 이름을 바꾸지 않고, 그 밖의
      판정값(not_qualification·undetermined)이나 None 이면 종전과 같습니다.
    - 재분류 일반용역의 method_reclass_rule_key 가 조달청 일반용역 별표 ID
      (SERVC_QUAL_POST_*·SERVC_QUAL_PRE_*)이면 그 별표로 고정하고, 별표 안 추정가격
      띠는 presmptPrce 로 고릅니다. 다만 키에 적힌 판을 그대로 쓰지 않고, 공고일이
      속한 판에서 같은 별표 번호를 골라 고정합니다. 판정기는 판 구분 없는 문구에
      현행판 키를 붙이므로 2026-05-26 이전 공고가 현행판 키로 고정되면 시행일 대조에서
      막히는데, 같은 기간 원래 낙030001 공고는 공고일 판으로 계산하기 때문입니다.
      공고일 판에 같은 별표 번호가 없으면 다른 번호로 근사하지 않고 인용한 판 그대로 두어
      같은 차단(RULE_REGIME_MISMATCH)을 유지합니다. 공고일이 없으면 종전처럼 키의 판을
      그대로 씁니다. 추정가격이 없거나 0 이면 띠를 추정하지 않고 차단합니다. 조달청이
      아닌 기관 공고는 인용 키가 조달청 별표가 아니므로 다른 별표를 추정하지 않고
      MANUAL_EVALUATION(사용자 선택)으로 남깁니다.
    - 낙찰방법명이 조달청 이름이라 조달청 규칙(또는 일반용역 시·도 키인데 기술용역 규칙)으로
      끝났고 판정 키가 SERVC_LOCAL_·SERVC_INST_ 규칙이면, 공고 하한율이 그 규칙과 맞거나
      method_reclass_standard_issuer 가 그 시·도(기관)일 때 판정 키 규칙으로 계산합니다.
      이때는 sucsfbidMthdAppStd 의 조달청 명시보다 공고문 지목이 먼저입니다(사용자 결정
      2026-12-25). 인쇄 통과점수가 그 규칙과 다르면 바꾸지 않고 경고만 붙입니다. 수기심사
      공고와 MANUAL_EVAL_RECLASS_PIN_ENABLED 가 꺼진 환경에는 적용하지 않습니다.
    """
    total_price = _normalized_price(estimated_price)
    if (
        unit_price_of(raw_data) is not None
        and total_price is not None
        and total_price >= UNIT_PRICE_CEILING
    ):
        # 단가 공고에서 호출부가 총 추정가격을 주면 그 금액을 공고 추정가격으로 봅니다.
        # 구간 밖 차단은 다른 사유로 막히지 않고 실제 계산까지 가는 경우에만 wrapper 가 겁니다.
        raw_data = {**(raw_data or {}), "presmptPrce": str(total_price)}
    method_reclass, method_reclass_rule_key = reclass_verdict_and_rule_key(
        method_reclass, method_reclass_rule_key
    )
    method_name, method_source, method_warnings = resolve_method_name(
        sucsfbid_mthd_nm, sucsfbid_mthd_cd
    )
    # 첨부 문구 판정이 적격심사(qualification)로 재분류한 공고는 출처와 상관없이
    # 낙찰방법명을 낙030001 과 같은 적격심사제로 바꿉니다. 운영 공고의 낙찰방법명은
    # '제한적최저가(낙찰하한율)-...' 처럼 원문이 실려 있어 출처가 CODE 인 경우가
    # 드물므로, CODE 로 좁히면 재분류 양성이 거의 적용되지 않습니다. 이후 기관·지역·
    # 시행일 축 선택과 차단 판정은 낙030001 공고와 똑같이 진행합니다. 원문이 이미
    # 적격심사 계열이면 이름을 건드리지 않고, 다른 판정값이나 판정 행이 없으면(None)
    # 종전과 같습니다.
    method_reclass_source: str | None = None
    if method_reclass == METHOD_RECLASS_QUALIFICATION and not is_qualification_method_name(
        method_name
    ):
        method_name = METHOD_FAMILY_QUALIFICATION
        method_reclass_source = METHOD_SOURCE_RECLASS
    # 수기심사 공고는 원문이 이미 적격심사 계열이라 이름이 그대로 남아 아래
    # _resolve_by_method_name 3단계(무조건 MANUAL_EVALUATION)에 막힙니다. 첨부 판정이
    # qualification 과 등록된 규칙 키를 함께 찾은 경우에만 재분류와 같은 고정 경로를 태우고,
    # 키가 없거나 해석되지 않으면 종전처럼 수기심사 차단을 유지합니다(기능 플래그 기본 꺼짐).
    manual_eval_pin_candidate = bool(
        _manual_eval_reclass_pin_enabled()
        and method_reclass == METHOD_RECLASS_QUALIFICATION
        and method_reclass_source is None
        and method_name
        and MANUAL_EVAL_METHOD_MARKER in method_name
    )
    # 재분류 일반용역은 낙찰방법명이 총칭('적격심사제')이라 이름만으로 별표를 고를 수
    # 없습니다. 인용 규칙 키가 조달청 일반용역 별표 ID 이면 그 규칙으로 고정하고, 그 밖의
    # 기관 인용은 원래 낙030001 기관 일반용역처럼 사용자 선택(MANUAL_EVALUATION) 경로로
    # 보냅니다. 근거 없이 다른 별표를 추정하지 않습니다.
    reclass_pinned_rule: EvaluationRule | None = None
    picked_by_institution = False
    reclass_manual_block = False
    # 재분류 기술용역은 낙찰방법명이 총칭이라 P.Q 대상 여부·금액 띠가 사라집니다. 인용
    # 규칙 키가 행안부 예규 기술용역 별표이거나, 원문 공고가 행안부 예규를 명시하고
    # P.Q 표기(pqEvalYn·낙찰방법명)로 별표를 확정할 수 있을 때만 그 별표로 고정합니다.
    # 확정 근거가 없으면 조달청 총괄 규칙으로 추정하지 않고 MANUAL_EVALUATION 으로 남깁니다.
    # 원래 공고가 조달청 대행(PPS proxy)이면 원래 낙030001 기술용역도 조달청 총괄 규칙을
    # 쓰므로 종전 결과를 유지합니다.
    reclass_tech_rule: EvaluationRule | None = None
    reclass_tech_manual_block = False
    reclass_tech_price: Decimal | None = None
    announced = _parse_announcement_date(bid_ntce_dt)
    app_std = (
        re.sub(r"\s+", "", str(raw_data.get("sucsfbidMthdAppStd") or ""))
        if isinstance(raw_data, dict)
        else ""
    )
    if method_reclass_source == METHOD_SOURCE_RECLASS or manual_eval_pin_candidate:
        raw_ann_code = raw_data.get("ntceInsttCd") if isinstance(raw_data, dict) else None
        raw_ann_name = raw_data.get("ntceInsttNm") if isinstance(raw_data, dict) else None
        pps_proxy = _is_pps_proxy_announcement(
            announcement_institution_code or raw_ann_code,
            announcement_institution_name or raw_ann_name,
        )
        local_reclass_key = (
            str(method_reclass_rule_key or "").strip().startswith(LOCAL_RECLASS_RULE_PREFIX)
        )
        if srvce_div_nm == "일반용역" or (
            local_reclass_key
            and manual_eval_pin_candidate
            and _has_announcement_service_context(raw_data)
        ):
            # 원문 고시금액 띠 대신 DB presmptPrce 를 정본으로 써서 같은 별표 안 상위 띠
            # 규칙(소프트웨어 비대상 고시금액 이상·여객 5억원 이상)을 고릅니다.
            reclass_general_price = _normalized_price(
                raw_data.get("presmptPrce") if isinstance(raw_data, dict) else None
            )
            if reclass_general_price is None:
                reclass_general_price = _normalized_price(estimated_price)
            reclass_pinned_rule = _pps_rule_for_reclass_key(
                method_reclass_rule_key, announced, reclass_general_price
            )
            if reclass_pinned_rule is None:
                reclass_pinned_rule = _local_rule_for_reclass_key(
                    method_reclass_rule_key,
                    announced,
                    institution_name or _demand_institution_name(raw_data),
                )
                # 수요기관으로 고른 띠는 공고 하한율까지 맞아야 계산합니다.
                picked_by_institution = (
                    reclass_pinned_rule is not None
                    and _local_rule_for_reclass_key(method_reclass_rule_key, announced) is None
                )
            if reclass_pinned_rule is not None and str(
                method_reclass_rule_key or ""
            ).strip().startswith("SERVC_QUAL_"):
                reclass_pinned_rule = (
                    _local_rule_for_pps_reclass_fallback(
                        reclass_pinned_rule,
                        method_reclass_rule_key,
                        raw_data,
                        announced,
                        sucsfbid_lwlt_rate,
                        reclass_general_price,
                        method_reclass_quote,
                    )
                    or reclass_pinned_rule
                )
            if reclass_pinned_rule is None:
                reclass_pinned_rule = rest_area_rule_for_reclass_key(
                    method_reclass_rule_key, announced
                )
            if reclass_pinned_rule is None and manual_eval_pin_candidate:
                reclass_pinned_rule = institution_rule_for_verified_price_formula(
                    method_reclass_rule_key
                )
            if reclass_pinned_rule is not None and manual_eval_pin_candidate:
                reclass_pinned_rule = _reconcile_local_subtype_by_lwlt(
                    reclass_pinned_rule,
                    method_reclass_rule_key,
                    raw_data,
                    announced,
                    sucsfbid_lwlt_rate,
                    reclass_general_price,
                )
                reclass_pinned_rule = _audited_pre_edition_rule(
                    reclass_pinned_rule,
                    method_reclass_rule_key,
                    sucsfbid_lwlt_rate,
                    raw_data,
                    announced,
                )
            if reclass_pinned_rule is None:
                # 수기심사 후보이면서 고정 규칙을 찾지 못한 경우에는 재분류 수동 차단 문구로
                # 덮어쓰지 않고 3단계 수기심사 차단을 그대로 유지합니다.
                reclass_manual_block = (
                    method_reclass_source == METHOD_SOURCE_RECLASS and not pps_proxy
                )
        elif srvce_div_nm == "기술용역":
            reclass_tech_price = _normalized_price(
                raw_data.get("presmptPrce") if isinstance(raw_data, dict) else None
            )
            if reclass_tech_price is None:
                reclass_tech_price = _normalized_price(estimated_price)
            reclass_tech_rule = _mois_tech_rule_for_reclass_key(
                method_reclass_rule_key, reclass_tech_price
            )
            if reclass_tech_rule is None:
                reclass_tech_rule = _pps_tech_rule_for_reclass_key(
                    method_reclass_rule_key, announced
                )
            if reclass_tech_rule is None and MOIS_BIDDER_DECISION_STANDARD_MARKER in app_std:
                reclass_tech_rule = select_mois_tech_annex_rule(sucsfbid_mthd_nm, raw_data)
            if reclass_tech_rule is None:
                reclass_tech_manual_block = (
                    method_reclass_source == METHOD_SOURCE_RECLASS and not pps_proxy
                )
    # 고정 규칙을 실제로 찾은 수기심사 공고만 재분류와 같은 근거 표기를 남기고 3단계
    # 차단을 건너뜁니다. 규칙 키가 없거나 해석 실패·띠 충돌이면 종전 차단이 유지됩니다.
    manual_eval_pin_active = manual_eval_pin_candidate and (
        reclass_pinned_rule is not None or reclass_tech_rule is not None
    )
    if manual_eval_pin_active:
        method_reclass_source = METHOD_SOURCE_RECLASS
    # 조달청 경로에서만 낙찰방법명 화물 표기를 조달분류 여객 표기로 교정합니다
    # (D16·D19·D21). 시·도 규칙 선택은 원래 낙찰방법명을 그대로 쓰므로, 두 표기를 같은
    # 세부유형(LAND_TRANSPORT)으로 매핑하는 시·도 경로에는 교차 확인이 들어가지 않습니다.
    # 역방향(여객->화물) 교정은 하지 않습니다(D19).
    if _is_freight_annex_reclass_key(method_reclass_rule_key):
        pps_method_name, pps_method_corrected = method_name, False
    else:
        pps_method_name, pps_method_corrected = correct_passenger_method_name(method_name, raw_data)
    allocated_rules = (
        rules if rules is not None else _allocate_rules_for_announcement(announced, pps_method_name)
    )
    result = _resolve_by_method_name(
        category=category,
        prearng_prce_dcsn_mthd_nm=prearng_prce_dcsn_mthd_nm,
        sucsfbid_mthd_nm=pps_method_name,
        sucsfbid_lwlt_rate=sucsfbid_lwlt_rate,
        tech_ablt_evl_rt=tech_ablt_evl_rt,
        bid_prce_evl_rt=bid_prce_evl_rt,
        rules=allocated_rules,
        srvce_div_nm=srvce_div_nm,
        announced=announced,
        skip_manual_eval_block=manual_eval_pin_active,
    )
    if (
        result.rule is not None
        and result.rule.rule_id == SERVC_TECH_QUAL_ANNOUNCEMENT_LWLT.rule_id
        and reclass_tech_rule is None
        and MOIS_BIDDER_DECISION_STANDARD_MARKER in app_std
    ):
        # 기술용역 분기는 공고 명시 기준과 무관하게 조달청 현행 판본을 고릅니다. 공고가
        # 행안부 예규를 명시하면 규칙 자체를 예규 별표로 갈아 끼웁니다. 기준비율만 바꾸면
        # 평가 경로(resolve_score_params 가 rule.price_bands 에서 고르는 base_rate)와
        # 예측 경로(rule.base_rate)가 조달청 값 0.90 과 고시금액 4구간을 그대로 읽어
        # 경고 문구만 88 이 되므로, B·k·기준비율·통과점수를 예규 값으로 함께 바꿔야 합니다.
        # 낙찰방법명에 P.Q 수행 여부 표기가 없으면 나라장터 pqEvalYn 으로 가릅니다. 그것도
        # 없어 별표를 확정하지 못하면 조달청 규칙을 그대로 두고 종전처럼 기준비율만 예규
        # 값으로 채웁니다.
        mois_tech_rule = select_mois_tech_annex_rule(method_name, raw_data)
        if mois_tech_rule is not None:
            result = replace(
                result,
                rule=mois_tech_rule,
                base_rate=Decimal("0.88"),
                warnings=[*result.warnings, MOIS_TECH_BASE_RATE_WARNING],
            )
        else:
            result = replace(
                result,
                base_rate=Decimal("0.88"),
                warnings=[
                    *result.warnings,
                    MOIS_TECH_BASE_RATE_WARNING,
                    MOIS_TECH_ANNEX_UNRESOLVED_WARNING,
                ],
            )
    elif (
        result.rule is not None
        and result.rule.rule_id == SERVC_TECH_QUAL_ANNOUNCEMENT_LWLT.rule_id
        and announced is not None
        and (
            (
                app_std == KDHC_TECH_APP_STD_MARKER
                and KDHC_TECH_20260101_EFFECTIVE_DATE
                <= announced
                < KDHC_TECH_20260818_EFFECTIVE_DATE
            )
            or (
                app_std == IIAC_TECH_APP_STD_MARKER
                and announced >= IIAC_TECH_20230724_EFFECTIVE_DATE
            )
        )
    ):
        # 수요기관 자체 기술용역 기준을 명시한 공고도 규칙 선택은 조달청 현행 판본 그대로
        # 두고, 공고일이 속한 기관 원문 판본의 기준비율만 채웁니다.
        result = replace(
            result,
            base_rate=Decimal("0.88"),
            warnings=[*result.warnings, INST_TECH_BASE_RATE_WARNING],
        )
    scope_stage: str | None = None
    institution_selected: EvaluationRule | None = None
    institution_block: tuple[str, str] | None = None
    institution_warnings: list[str] = []
    pps_cited_local = _is_pps_cited_local_institution(institution_code)
    if (
        contract_regime != "LOCAL"
        and result.block_reason_code
        in (None, BLOCK_CODE_RULE_NOT_FOUND, BLOCK_CODE_MANUAL_EVALUATION)
        and not (result.rule is not None and result.rule.rule_id in SERVC_TECH_QUAL_RULE_IDS)
    ):
        (
            institution_selected,
            institution_block_code,
            institution_block_message,
            institution_warnings,
        ) = _select_institution_rule(
            method_name,
            raw_data,
            institution_code=institution_code,
            institution_name=institution_name,
            announcement_institution_code=announcement_institution_code,
            announcement_institution_name=announcement_institution_name,
        )
        # 수기심사 차단은 발주기관 자체 기준을 쓰라는 뜻이라, 기관 규칙 가운데 순위별
        # 가격점수형(최고점자 선정)만 수기심사 차단을 대체합니다. 그 밖의 기관 규칙은
        # 종전처럼 수기심사 차단을 유지해, 값이 없는 기준을 자동으로 고르지 않습니다.
        if result.block_reason_code == BLOCK_CODE_MANUAL_EVALUATION and not (
            institution_selected is not None
            and institution_selected.price_rank_scores
            and (
                announced is None or _rule_applies_to_announcement(institution_selected, announced)
            )
        ):
            institution_selected = None
            institution_block_code = None
            institution_block_message = ""
            institution_warnings = []
        if institution_block_code is not None:
            institution_block = (institution_block_code, institution_block_message)
    attachment_band: tuple[EvaluationRule, str] | None = None
    if (
        attachment_regime == "PPS"
        and all(marker in (method_name or "") for marker in _PPS_ATTACHMENT_BAND_MARKERS)
        and result.is_blocked
        and result.block_reason_code == BLOCK_CODE_RULE_NOT_FOUND
        and _attachment_annex_is_academic(raw_data)
    ):
        # 조달청 기준(PPS) 첨부가 [별표 1] 학술연구용역을 지목한 '2억미만 1억이상' 띠
        # 공고는 조달청 원문에 그 띠가 없어 낙찰방법명 매칭이 RULE_NOT_FOUND 로 끝납니다.
        # 이때만 공고일 판본의 학술연구용역 고시금액 미만 규칙으로 계산합니다. 별표 유형을
        # 확인하지 못한 PPS 공고와 띠 표기가 없는 공고는 종전 차단을 유지합니다.
        candidate_band_rule = _select_pps_academic_under_notice_rule(announced)
        if candidate_band_rule is not None:
            attachment_band = (candidate_band_rule, PPS_ACADEMIC_BAND_ATTACHMENT_WARNING)
    elif (
        attachment_regime in ("MOIS_ACADEMIC", "MOIS_TECH")
        and all(marker in (method_name or "") for marker in _MOIS_ACADEMIC_BAND_EXCLUDED_MARKERS)
        and contract_regime != "NATIONAL"
        and result.is_blocked
        and result.block_reason_code in _MOIS_ACADEMIC_BAND_FALLBACK_BLOCK_CODES
    ):
        # 첨부 원문 판별이 학술연구용역·기술용역을 확정한 '2억미만 1억이상' 띠 공고는
        # 기관 규칙 다음, 시·도 규칙보다 먼저 행안부 예규 제2장의2 해당 별표의
        # 2억미만 1억이상 열로 계산합니다. 낙찰방법명만으로는 기준 문서가 갈려 확정하지
        # 않으므로 조달청 기본 경로에서 풀지 못한 공고만 대상으로 하고 국가계약에는
        # 적용하지 않습니다.
        if attachment_regime == "MOIS_TECH":
            candidate_band_rule = get_mois_tech_attachment_rule("1E_2E")
            candidate_warning = MOIS_TECH_ATTACHMENT_WARNING
        else:
            candidate_band_rule = get_mois_academic_attachment_rule("1E_2E", announced)
            candidate_warning = MOIS_ACADEMIC_ATTACHMENT_WARNING
        if candidate_band_rule is not None and (
            announced is None or _rule_applies_to_announcement(candidate_band_rule, announced)
        ):
            attachment_band = (candidate_band_rule, candidate_warning)
    if (
        institution_selected is not None
        and institution_selected.price_rank_scores
        and (not result.is_blocked and result.rule is not None)
    ):
        # 공고가 조달청 별표를 직접 인용해 이미 가격 산식 규칙이 잡힌 경우에는 기관 자체
        # 순위표 규칙으로 덮지 않습니다(예: 주택관리공단 시설분야용역 적격심사).
        institution_selected = None
    if institution_selected is not None:
        # 수요기관 기관 규칙을 확정했으므로 조달청 매칭 단계의 차단·경고를 기관 규칙 기준으로
        # 다시 적용합니다. 공고 하한율이 있으면 언제나 공고값이 우선합니다.
        if institution_selected.price_rank_scores:
            # 순위별 고정점수형은 가격 배점한도·평점계수·기준비율·낙찰하한율·통과점수가
            # 없어 종전 가격 산식 경로를 타지 않습니다. 규칙은 결과에 남겨 화면이 순위별
            # 점수와 원문 위치를 안내할 수 있게 하고, 계산은 차단합니다.
            result = RuleResolutionResult(
                is_blocked=True,
                block_reason_code=BLOCK_CODE_RANK_PRICE_SCORES,
                block_reason_message=_rank_price_block_message(institution_selected),
                rule=institution_selected,
                warnings=[*result.warnings, *institution_warnings],
            )
            scope_stage = RULE_SCOPE_INSTITUTION
        else:
            result = replace(
                _apply_rule_lwlt(
                    result,
                    institution_selected,
                    sucsfbid_lwlt_rate,
                    estimated_price,
                    announced=announced,
                ),
                is_blocked=False,
                block_reason_code=None,
                block_reason_message=None,
            )
            scope_stage = RULE_SCOPE_INSTITUTION
    elif institution_block is not None:
        result = replace(
            result,
            is_blocked=True,
            block_reason_code=institution_block[0],
            block_reason_message=institution_block[1],
            rule=None,
            effective_lwlt_rate=None,
            rate_source=None,
        )
        scope_stage = RULE_SCOPE_INSTITUTION
    elif attachment_band is not None:
        attachment_band_rule, attachment_warning = attachment_band
        result = replace(
            _apply_rule_lwlt(
                result,
                attachment_band_rule,
                sucsfbid_lwlt_rate,
                estimated_price,
                announced=announced,
            ),
            is_blocked=False,
            block_reason_code=None,
            block_reason_message=None,
            warnings=[*result.warnings, attachment_warning],
        )
        scope_stage = RULE_SCOPE_ALL
    elif (
        contract_regime == "LOCAL"
        and pps_cited_local
        and result.block_reason_code in (None, BLOCK_CODE_RULE_NOT_FOUND)
        and not (result.rule is not None and result.rule.rule_id in SERVC_TECH_QUAL_RULE_IDS)
    ):
        # 공고문이 조달청 일반용역 적격심사 세부기준을 인용한 지방공기업은 시·도 매핑이
        # 있어도 시·도 세부기준 후보를 만들지 않고 조달청 기본 규칙으로 해석합니다.
        # 해석기는 실행 시 공고문을 읽지 않으므로 기관 단위 명시 목록으로 판정합니다.
        if result.rule is not None:
            result, scope_stage = _narrow_rule_scope(
                result,
                method_name=pps_method_name,
                allocated_rules=allocated_rules,
                institution_code=institution_code,
                institution_name=institution_name,
                region_code=region_code,
                region_name=region_name,
                contract_regime=contract_regime,
            )
        if result.rule is not None and not result.is_blocked:
            result = replace(
                result,
                warnings=[*result.warnings, PPS_CITED_LOCAL_INSTITUTION_WARNING],
            )
    elif (
        contract_regime == "LOCAL"
        and result.block_reason_code in (None, BLOCK_CODE_RULE_NOT_FOUND)
        and not (result.rule is not None and result.rule.rule_id in SERVC_TECH_QUAL_RULE_IDS)
    ):
        # 시·도 규칙을 확정하면 아래에서 result 를 덮어쓰므로, 공고 명시 기준 우선
        # 분기가 쓸 조달청 매칭 결과를 먼저 붙잡아 둡니다.
        pps_match_result = result
        selected, local_code, local_reason, local_warnings = _select_local_rule(
            method_name,
            raw_data,
            sido_code=region_code,
            sido_name=region_name,
            configured_service_type=local_service_type,
            announced=announced,
            institution_name=institution_name,
            announcement_institution_name=announcement_institution_name,
        )
        if selected is None:
            if (
                education_institution
                and region_code is None
                and local_code == BLOCK_CODE_LOCAL_RULE_NOT_FOUND
            ):
                # 시·도 예규 적용 대상에 교육청이 없고 조달청 일반용역 세부기준이 시행령
                # 제42조 제1항 일반용역을 심사대상으로 명시하므로, 시·도를 산출하지 못한
                # 교육 계열 공고만 조달청 매칭 결과를 그대로 씁니다. 조달청 별표에도 없으면
                # 아래 축 재선택이 RULE_NOT_FOUND 로 막습니다.
                if result.rule is not None:
                    result, scope_stage = _narrow_rule_scope(
                        result,
                        method_name=pps_method_name,
                        allocated_rules=allocated_rules,
                        institution_code=institution_code,
                        institution_name=institution_name,
                        region_code=region_code,
                        region_name=region_name,
                        contract_regime=contract_regime,
                    )
                if result.rule is not None:
                    result = replace(result, warnings=[*result.warnings, EDU_PPS_FALLBACK_WARNING])
            elif (
                region_code is None
                and local_code == BLOCK_CODE_LOCAL_RULE_NOT_FOUND
                and _is_sido_rule_excluded_institution(raw_data, institution_name)
            ):
                # 지방공사·지방공단·특수법인은 지방계약법 제2조의 "지방자치단체"가 아니어서
                # 시·도 예규 적용 대상이 아닙니다. 시·도 매핑이 없는 공고만 공고가 인용한
                # 조달청 기본 규칙으로 풀고, 매핑이 있으면 종전 판정을 유지합니다.
                if result.rule is not None:
                    result, scope_stage = _narrow_rule_scope(
                        result,
                        method_name=pps_method_name,
                        allocated_rules=allocated_rules,
                        institution_code=institution_code,
                        institution_name=institution_name,
                        region_code=region_code,
                        region_name=region_name,
                        contract_regime=contract_regime,
                    )
                if result.rule is not None:
                    result = replace(
                        result,
                        warnings=[*result.warnings, SIDO_RULE_EXCLUDED_PPS_WARNING],
                    )
            elif (
                local_code == BLOCK_CODE_LOCAL_RULE_NOT_FOUND
                and _is_jeonnam_pps_fallback_announcement(
                    region_code,
                    region_name,
                    announced,
                    institution_name,
                    raw_data,
                    method_name,
                    local_service_type,
                )
                and select_moe_cdw_rule(method_name) is None
            ):
                # 전남 예규 제1075호 제11조 ① 의 준용 조항으로, 전남 자체 별표가 없는
                # 유형만 조달청 매칭 결과로 계산합니다. 통합특별시 출범 전 공고는 지역
                # 코드가 12 로 잡혀도 수요기관명이 전남 계열이면 같은 준용을 적용하며,
                # 학술연구용역은 적용 범위가 확정되지 않아 제외합니다. 건설폐기물 띠 표기
                # 공고는 뒤의 환경부고시 경로가 처리하므로 여기서 가로채지 않습니다.
                if result.rule is not None:
                    result, scope_stage = _narrow_rule_scope(
                        result,
                        method_name=pps_method_name,
                        allocated_rules=allocated_rules,
                        institution_code=institution_code,
                        institution_name=institution_name,
                        region_code=region_code,
                        region_name=region_name,
                        contract_regime=contract_regime,
                    )
                if result.rule is not None:
                    result = replace(
                        result, warnings=[*result.warnings, JEONNAM_PPS_FALLBACK_WARNING]
                    )
            elif (
                local_code == BLOCK_CODE_LOCAL_RULE_NOT_FOUND
                and result.rule is not None
                and _is_jngj_pps_stated_announcement(
                    region_code,
                    region_name,
                    announced,
                    institution_name,
                    raw_data,
                )
                and select_moe_cdw_rule(method_name) is None
            ):
                # 전남광주통합특별시 지침(예규 제3호)에 해당 유형 별표가 없고 공고가 적용
                # 기준을 조달청 일반용역 적격심사 세부기준으로 명시한 공고는, 지침 제4조
                # 제1항 단서의 공고 명시를 근거로 조달청 매칭 결과로 계산합니다. 조달청
                # 매칭 결과가 없는 공고와 건설폐기물 띠 표기 공고는 종전 차단을 유지합니다.
                result, scope_stage = _narrow_rule_scope(
                    result,
                    method_name=pps_method_name,
                    allocated_rules=allocated_rules,
                    institution_code=institution_code,
                    institution_name=institution_name,
                    region_code=region_code,
                    region_name=region_name,
                    contract_regime=contract_regime,
                )
                if result.rule is not None:
                    result = replace(result, warnings=[*result.warnings, JNGJ_STATED_PPS_WARNING])
            elif (
                local_code == BLOCK_CODE_LOCAL_RULE_NOT_FOUND
                and result.rule is not None
                and _is_dgcn_pps_stated_announcement(region_code, announced, raw_data)
                and select_moe_cdw_rule(method_name) is None
            ):
                # 대구 예규 제223호·제238호와 충남 공고 제2019-2047호·제2026-1235호 판에는
                # 보험·수요기관 지정형 별표가 없고 별표 선택 조항도 조달청을 지목하지
                # 않습니다. 공고가 적용 기준을 조달청 일반용역 적격심사 세부기준으로 명시한
                # 공고만 통합특별시와 같은 공고 명시 근거로 조달청 매칭 결과를 씁니다.
                # 조달청 매칭 결과가 없는 공고는 종전 차단을 유지합니다.
                result, scope_stage = _narrow_rule_scope(
                    result,
                    method_name=pps_method_name,
                    allocated_rules=allocated_rules,
                    institution_code=institution_code,
                    institution_name=institution_name,
                    region_code=region_code,
                    region_name=region_name,
                    contract_regime=contract_regime,
                )
                if result.rule is not None:
                    result = replace(result, warnings=[*result.warnings, JNGJ_STATED_PPS_WARNING])
            elif (
                local_code == BLOCK_CODE_LOCAL_RULE_NOT_FOUND
                and result.rule is not None
                and not result.is_blocked
                and _PPS_STATED_MARKER in app_std
                and select_moe_cdw_rule(method_name) is None
                and (announced is None or _rule_applies_to_announcement(result.rule, announced))
            ):
                # 시·도 예규에 해당 유형 별표가 없어 LOCAL_RULE_NOT_FOUND 로 끝난 공고가
                # 적용 기준을 조달청 일반용역 적격심사 세부기준으로 명시하면, 지역을 가리지
                # 않고 공고 명시를 근거로 조달청 매칭 결과를 씁니다. 통합특별시·대구·충남은
                # 위 분기가 먼저 처리하므로 결과가 그대로이고, 조달청 매칭 결과가 없거나
                # 공고일이 그 규칙 시행일보다 앞서는 공고, 건설폐기물 띠 표기 공고는 종전
                # 차단을 유지합니다.
                result, scope_stage = _narrow_rule_scope(
                    result,
                    method_name=pps_method_name,
                    allocated_rules=allocated_rules,
                    institution_code=institution_code,
                    institution_name=institution_name,
                    region_code=region_code,
                    region_name=region_name,
                    contract_regime=contract_regime,
                )
                if result.rule is not None:
                    result = replace(result, warnings=[*result.warnings, JNGJ_STATED_PPS_WARNING])
            else:
                result = replace(
                    result,
                    is_blocked=True,
                    block_reason_code=local_code,
                    block_reason_message=local_reason,
                    rule=None,
                    effective_lwlt_rate=None,
                    rate_source=None,
                    warnings=[*result.warnings, *local_warnings],
                )
        else:
            # 시·도 규칙을 확정했으므로 조달청 매칭 단계에서 세워진 RULE_NOT_FOUND 차단을
            # 해제합니다. 이 플래그를 남기면 아래 조기 반환이 유효한 규칙을 차단합니다.
            result = replace(
                _apply_rule_lwlt(
                    replace(
                        result,
                        warnings=_drop_stale_lwlt_warnings(result.warnings),
                    ),
                    selected,
                    sucsfbid_lwlt_rate,
                    estimated_price,
                    announced=announced,
                ),
                is_blocked=False,
                block_reason_code=None,
                block_reason_message=None,
            )
            if local_warnings:
                result = replace(result, warnings=[*result.warnings, *local_warnings])
            scope_stage = RULE_SCOPE_REGION
            # 시·도 규칙을 확정했더라도 공고의 낙찰방법 적용 기준(sucsfbidMthdAppStd)이
            # 다음 기준을 명시하면 그 기준을 우선합니다(사용자 결정 2026-11-15, D13 확대).
            # (가) 조달청 일반용역 적격심사 세부기준: 조달청 매칭 결과로 계산합니다.
            #      조달청 매칭 결과가 없거나 범위를 좁히지 못하면 시·도 판정을 그대로 둡니다.
            # (나) 건설폐기물처리용역 적격업체 평가기준: 환경부고시 [별표] 제1~4호로
            #      계산합니다. 띠 표기가 고시 6종에 맞지 않아 고를 규칙이 없으면 시·도
            #      판정을 그대로 둡니다.
            # 명시 없음, 학술연구용역 등 다른 기준 명시, 기관 규칙·차단 공고는 이 분기에
            # 걸리지 않으므로 종전 판정을 유지합니다. 시·도 규칙 시행일이 공고일보다 늦어
            # 종전에 RULE_REGIME_MISMATCH 로 막히던 공고도 대상이 아닙니다.
            local_applies = announced is None or announced >= date.fromisoformat(
                selected.effective_date
            )
            if (
                local_applies
                and _PPS_STATED_MARKER in app_std
                and select_moe_cdw_rule(method_name) is None
                and not pps_match_result.is_blocked
            ):
                if pps_match_result.rule is not None:
                    stated_result, stated_scope = _narrow_rule_scope(
                        pps_match_result,
                        method_name=pps_method_name,
                        allocated_rules=allocated_rules,
                        institution_code=institution_code,
                        institution_name=institution_name,
                        region_code=region_code,
                        region_name=region_name,
                        contract_regime=contract_regime,
                    )
                    if stated_result.rule is not None:
                        result = replace(
                            stated_result,
                            warnings=[*stated_result.warnings, JNGJ_STATED_PPS_WARNING],
                        )
                        scope_stage = stated_scope
            elif local_applies and MOE_CDW_STATED_MARKER in app_std:
                stated_moe_rule = select_moe_cdw_rule(method_name)
                if stated_moe_rule is not None:
                    result = replace(
                        _apply_rule_lwlt(
                            result,
                            stated_moe_rule,
                            sucsfbid_lwlt_rate,
                            estimated_price,
                            announced=announced,
                        ),
                        is_blocked=False,
                        block_reason_code=None,
                        block_reason_message=None,
                        warnings=[*result.warnings, MOE_CDW_STATED_WARNING],
                    )
                    scope_stage = RULE_SCOPE_ALL
    elif result.rule is not None and result.rule.rule_id not in SERVC_TECH_QUAL_RULE_IDS:
        result, scope_stage = _narrow_rule_scope(
            result,
            method_name=pps_method_name,
            allocated_rules=allocated_rules,
            institution_code=institution_code,
            institution_name=institution_name,
            region_code=region_code,
            region_name=region_name,
            contract_regime=contract_regime,
        )
    elif result.rule is not None:
        scope_stage = RULE_SCOPE_ALL
    if (
        contract_regime != "NATIONAL"
        and result.is_blocked
        and result.block_reason_code in _MOIS_ACADEMIC_BAND_FALLBACK_BLOCK_CODES
        and result.block_reason_message != LOCAL_SIMPLE_LABOR_ONLY_REASON
    ):
        # 행안부 예규는 지방계약 기준이라 국가계약으로 확인된 공고에는 적용하지 않습니다.
        # 계약 법령 미상(지방공사·의료원 등)은 공고문이 이 예규를 지목해 적용합니다.
        # 시·도 자체 별표가 이 띠 표기를 규칙으로 확정하지 못한 공고만 행안부 예규 제2장의2
        # [별표 4] 학술연구용역 해당 열로 풉니다. 시·도 규칙으로 계산되던 공고는 위 분기에서
        # 이미 규칙이 확정돼 차단되지 않으므로 여기 오지 않습니다. '추정가격 2억미만
        # 1억이상' 띠는 조달분류가 학술연구 계열일 때만 확정하며(D25), 세부유형 선택
        # 대기(LOCAL_*)와 단순노무 단독 차단은 사용자가 고를 수 있으므로 건드리지 않습니다.
        # 조달청 기본 경로가 규칙을 세우지 못한 RULE_NOT_FOUND 와 시·도 별표가 해당 유형을
        # 두지 않은 LOCAL_RULE_NOT_FOUND 를 함께 받습니다. 전자는 띠 표기 학술 공고가
        # 시·도 규칙 없이 조달청 경로로 내려온 경우이고, 후자는 위 시·도 선택이
        # LOCAL_RULE_NOT_FOUND 로 끝난 경우입니다. 두 코드를 가르면 같은 띠 표기 학술
        # 공고가 어느 경로로 내려왔는지에 따라 갈리므로 여기서는 코드를 가르지 않습니다.
        # 다만 LOCAL_RULE_NOT_FOUND 는 시·도 별표 자체가 없는 공고라, 행안부 띠 규칙이
        # 공고일을 덮지 못하면(구판본 미등록) 새 차단 사유를 만들지 않고 종전 차단 코드를
        # 그대로 둡니다(묶음 16). RULE_NOT_FOUND 경로의 종전 동작은 바꾸지 않습니다.
        academic_band_rule = None
        if _is_band_only_method(method_name):
            if result.block_reason_code == BLOCK_CODE_RULE_NOT_FOUND:
                academic_band_rule = select_mois_academic_band_rule(
                    method_name, raw_data, announced
                )
            elif result.block_reason_code == BLOCK_CODE_LOCAL_RULE_NOT_FOUND:
                local_band_rule = select_mois_academic_band_rule(method_name, raw_data, announced)
                if local_band_rule is not None and (
                    announced is None or _rule_applies_to_announcement(local_band_rule, announced)
                ):
                    academic_band_rule = local_band_rule
        else:
            academic_band_rule = select_mois_academic_band_rule(method_name, raw_data, announced)
        if academic_band_rule is not None:
            result = replace(
                _apply_rule_lwlt(
                    result,
                    academic_band_rule,
                    sucsfbid_lwlt_rate,
                    estimated_price,
                    announced=announced,
                ),
                is_blocked=False,
                block_reason_code=None,
                block_reason_message=None,
                warnings=[*result.warnings, MOIS_ACADEMIC_BAND_WARNING],
            )
            scope_stage = RULE_SCOPE_ALL
    if (
        result.is_blocked
        and result.block_reason_code in (BLOCK_CODE_RULE_NOT_FOUND, BLOCK_CODE_LOCAL_RULE_NOT_FOUND)
        and _is_jeonnam_general_band_announcement(
            region_code, region_name, announced, institution_name, method_name, raw_data
        )
    ):
        # 전남 예규 제1075호에는 GENERAL 별표가 없습니다. 전남 일반용역 2억미만 띠 표기
        # 공고는 '전남만 조달청 준용' 결정에 따라 조달청 일반용역 '추정가격 2억원 미만인
        # 용역' 규칙으로 계산합니다(D24). 조달분류가 학술연구 계열인 공고는 위 D25 분기가
        # 먼저 확정하므로 여기 오지 않습니다.
        jeonnam_general_band_rule = _select_pps_general_under_2e_rule(announced)
        if jeonnam_general_band_rule is not None:
            result = replace(
                _apply_rule_lwlt(
                    result,
                    jeonnam_general_band_rule,
                    sucsfbid_lwlt_rate,
                    estimated_price,
                    announced=announced,
                ),
                is_blocked=False,
                block_reason_code=None,
                block_reason_message=None,
                warnings=[*result.warnings, JEONNAM_PPS_FALLBACK_WARNING],
            )
            scope_stage = RULE_SCOPE_ALL
    if (
        announced is not None
        and announced >= date.fromisoformat(MOE_CDW_EFFECTIVE_DATE)
        and _is_moe_cdw_fallback_target(result, stated_app_std=app_std, method_name=method_name)
    ):
        # 환경부고시 「건설폐기물처리용역 적격업체 평가기준」 [별표] 구간명을 옮긴 띠 표기 공고는
        # 조달청 별표에 대응 값이 없어 ATTACH_12~14(값 미상)로 잡히거나 규칙 미발견으로 막힙니다.
        # 그런 공고와, 공고가 적용 기준을 이 고시로 명시한 세부유형 선택 대기 공고만 고시 해당
        # 호로 풉니다. 시·도·기관 규칙으로 확정된 공고는 대상이 아닙니다.
        moe_rule = select_moe_cdw_rule(method_name)
        if moe_rule is not None:
            moe_warning = (
                MOE_CDW_STATED_WARNING
                if result.block_reason_code == BLOCK_CODE_LOCAL_SERVICE_TYPE_UNRESOLVED
                else MOE_CDW_WARNING
            )
            result = replace(
                _apply_rule_lwlt(
                    result,
                    moe_rule,
                    sucsfbid_lwlt_rate,
                    estimated_price,
                    announced=announced,
                ),
                is_blocked=False,
                block_reason_code=None,
                block_reason_message=None,
                warnings=[*result.warnings, moe_warning],
            )
            scope_stage = RULE_SCOPE_ALL
    # 재분류 일반용역의 별표 고정·수동 선택은 위 축 선택·구제 분기보다 우선합니다.
    # 인용 근거가 조달청 별표 ID 이면 그 별표만 쓰고, 기관 인용이면 별표를 추정하지 않고
    # 원래 낙030001 기관 일반용역과 같은 사용자 선택 경로로 남깁니다. 비예가처럼 원래
    # 공고도 막히는 판정은 재분류가 덮어쓰지 않습니다.
    reclass_hard_block = result.block_reason_code in (
        BLOCK_CODE_NON_PRED_PRICE,
        BLOCK_CODE_NOT_SERVC,
    )
    if (
        method_reclass_source == METHOD_SOURCE_RECLASS
        and srvce_div_nm == "기술용역"
        and not reclass_hard_block
        and not result.is_blocked
        and result.rule is not None
        and result.rule.rule_id
        in (
            SERVC_TECH_QUAL_ANNOUNCEMENT_LWLT.rule_id,
            SERVC_TECH_QUAL_ANNOUNCEMENT_LWLT_PRE_20260526.rule_id,
        )
    ):
        # 재분류 기술용역이 조달청 총괄 규칙으로 남은 경우입니다. 행안부 별표를 인용했거나
        # 원문 기준으로 P.Q 별표를 확정할 수 있으면 그 별표로 바꾸고, 확정 근거가 없으면
        # 엉뚱한 별표로 점수를 내지 않도록 수동 평가로 남깁니다. 조달청 대행 공고는 원래
        # 낙030001 기술용역도 조달청 총괄 규칙을 쓰므로 종전 결과를 유지합니다.
        if reclass_tech_rule is not None:
            result = replace(
                _apply_rule_lwlt(
                    result,
                    reclass_tech_rule,
                    sucsfbid_lwlt_rate,
                    reclass_tech_price,
                    announced=announced,
                ),
                is_blocked=False,
                block_reason_code=None,
                block_reason_message=None,
            )
            scope_stage = RULE_SCOPE_ALL
        elif reclass_tech_manual_block:
            result = RuleResolutionResult(
                is_blocked=True,
                block_reason_code=BLOCK_CODE_MANUAL_EVALUATION,
                block_reason_message=(
                    "첨부 문구로 적격심사 대상임은 확인했지만 재분류 기술용역의 낙찰방법명에 "
                    "P.Q 대상 여부와 추정가격 띠가 없고 행안부 지방 기술용역 별표를 인용한 "
                    "근거도 없어 세부기준을 자동으로 고르지 않습니다. 상세 화면에서 시·도 및 "
                    "세부유형을 선택해 주십시오."
                ),
                warnings=list(result.warnings),
            )
            scope_stage = None
    unit_band: UnitPriceBand | None = None
    if reclass_pinned_rule is not None and not reclass_hard_block:
        reclass_price = _normalized_price(
            raw_data.get("presmptPrce") if isinstance(raw_data, dict) else None
        )
        if reclass_price is None:
            reclass_price = _normalized_price(estimated_price)
        lwlt_check_active = manual_eval_pin_active or picked_by_institution
        if (
            lwlt_check_active
            and reclass_price is not None
            and _pinned_rule_lwlt_conflict(reclass_pinned_rule, sucsfbid_lwlt_rate, reclass_price)
            and not _reclass_lwlt_conflict_original_evidence(
                method_reclass_rule_key, sucsfbid_lwlt_rate, raw_data
            )
        ):
            year = _announcement_year(announced)
            unit_band = unit_price_band(
                _price_bands_for_announcement(reclass_pinned_rule, year)
                if year is not None and year >= _LEGACY_NOTICE_BOUNDARY_START_YEAR
                else (reclass_pinned_rule.price_bands or ()),
                sucsfbid_lwlt_rate,
                raw_data,
            )
            if unit_band is not None:
                reclass_price = unit_band.amount
        unit_price_unresolved = False
        if (
            lwlt_check_active
            and unit_band is None
            and reclass_price is not None
            and reclass_price < UNIT_PRICE_CEILING
            and unit_price_of(raw_data) is not None
        ):
            settled = _settle_rule_unit_price(
                reclass_pinned_rule,
                raw_data or {},
                sucsfbid_lwlt_rate,
                announced,
                method_name,
                method_reclass_quote,
            )
            if settled is None:
                unit_price_unresolved = True
            else:
                unit_band = settled[0]
                reclass_price = unit_band.amount
        if reclass_price is None:
            result = RuleResolutionResult(
                is_blocked=True,
                block_reason_code=BLOCK_CODE_RULE_NOT_FOUND,
                block_reason_message=(
                    "조달청 기준을 인용한 재분류 공고이지만 추정가격(presmptPrce)이 없어 "
                    "별표 안 추정가격 띠를 정할 수 없습니다."
                ),
                warnings=list(result.warnings),
            )
        elif unit_price_unresolved and not (
            _every_total_conflicts_lwlt(
                reclass_pinned_rule, sucsfbid_lwlt_rate, announced, method_reclass_quote
            )
            and not _reclass_lwlt_conflict_original_evidence(
                method_reclass_rule_key, sucsfbid_lwlt_rate, raw_data
            )
        ):
            # 단가만으로는 구간을 정할 수 없으면 가장 낮은 구간으로 계산하지 않습니다.
            result = RuleResolutionResult(
                is_blocked=True,
                block_reason_code=BLOCK_CODE_MANUAL_EVALUATION,
                block_reason_message=UNIT_PRICE_UNRESOLVED_MESSAGE,
                warnings=list(result.warnings),
            )
            scope_stage = None
        elif _reclass_pinned_band_conflict(reclass_pinned_rule, reclass_price, announced):
            # 원문이 지목한 고시금액 띠와 DB 추정가격이 다르면 다른 별표로 바꾸지 않습니다.
            result = RuleResolutionResult(
                is_blocked=True,
                block_reason_code=BLOCK_CODE_MANUAL_EVALUATION,
                block_reason_message=(
                    "첨부 문구가 지목한 별표의 추정가격 띠와 DB 추정가격(presmptPrce)이 "
                    "달라 세부기준을 자동으로 고르지 않습니다. 상세 화면에서 시·도 및 "
                    "세부유형을 선택해 주십시오."
                ),
                warnings=list(result.warnings),
            )
            scope_stage = None
        elif unit_price_unresolved or (
            lwlt_check_active
            and _pinned_rule_lwlt_conflict(reclass_pinned_rule, sucsfbid_lwlt_rate, reclass_price)
            and not _reclass_lwlt_conflict_original_evidence(
                method_reclass_rule_key, sucsfbid_lwlt_rate, raw_data
            )
        ):
            # 수기심사 공고는 공고 하한율이 고정 별표의 구간 하한율과 다르면 별표·세부유형을
            # 잘못 짚었을 가능성이 높아(2026-12-07 표본 120건 중 불일치 11건 가운데 9건) 점수를
            # 내지 않고 종전 수기심사 차단을 유지합니다.
            result = RuleResolutionResult(
                is_blocked=True,
                block_reason_code=BLOCK_CODE_MANUAL_EVALUATION,
                block_reason_message=PINNED_LWLT_CONFLICT_MESSAGE,
                warnings=list(result.warnings),
            )
            scope_stage = None
            method_reclass_source = None
        else:
            pinned_result = _apply_rule_lwlt(
                RuleResolutionResult(
                    is_blocked=False,
                    warnings=_drop_candidate_annex_warnings(result.warnings),
                ),
                reclass_pinned_rule,
                sucsfbid_lwlt_rate,
                reclass_price,
                announced=announced,
            )
            result = replace(
                pinned_result,
                is_blocked=False,
                block_reason_code=None,
                block_reason_message=None,
            )
            if unit_band is not None:
                result = replace(
                    result,
                    unit_price_band_amount=unit_band.amount,
                    warnings=[*result.warnings, unit_band.notice],
                )
            scope_stage = reclass_pinned_rule.institution_scope or RULE_SCOPE_ALL
    elif (
        reclass_manual_block
        and not reclass_hard_block
        and (
            result.rule is None
            or result.block_reason_code
            in (
                BLOCK_CODE_RULE_NOT_FOUND,
                BLOCK_CODE_LOCAL_RULE_NOT_FOUND,
                BLOCK_CODE_LOCAL_SERVICE_TYPE_UNRESOLVED,
            )
        )
    ):
        result = RuleResolutionResult(
            is_blocked=True,
            block_reason_code=BLOCK_CODE_MANUAL_EVALUATION,
            block_reason_message=(
                "첨부 문구로 적격심사 대상임은 확인했지만 인용 기준이 조달청 일반용역 "
                "적격심사 별표가 아니어서 세부기준을 자동으로 고르지 않습니다. "
                "상세 화면에서 시·도 및 세부유형을 선택해 주십시오."
            ),
            warnings=list(result.warnings),
        )
        scope_stage = None
    if (
        _manual_eval_reclass_pin_enabled()
        and method_reclass == METHOD_RECLASS_QUALIFICATION
        and method_reclass_source is None
        and MANUAL_EVAL_METHOD_MARKER not in (method_name or "")
    ):
        stated_price = _normalized_price(
            raw_data.get("presmptPrce") if isinstance(raw_data, dict) else None
        )
        stated_price = stated_price or _normalized_price(estimated_price)
        stated_rule, stated_warning = _stated_basis_pin(
            result,
            method_reclass_rule_key,
            method_reclass_standard_issuer,
            method_reclass_pass_score,
            sucsfbid_lwlt_rate,
            stated_price,
            announced,
            institution_name or _demand_institution_name(raw_data),
        )
        if stated_rule is not None:
            result = _apply_rule_lwlt(
                RuleResolutionResult(is_blocked=False),
                stated_rule,
                sucsfbid_lwlt_rate,
                stated_price,
                announced=announced,
            )
            method_reclass_source = METHOD_SOURCE_RECLASS
            scope_stage = stated_rule.institution_scope or RULE_SCOPE_ALL
            institution_warnings = []
        elif stated_warning:
            institution_warnings = [*institution_warnings, stated_warning]
        elif annex_rule := _stated_pps_annex_pin(
            result,
            method_reclass_rule_key,
            method_reclass_standard_issuer,
            method_reclass_pass_score,
            sucsfbid_lwlt_rate,
            stated_price,
            announced,
            recreation_forest_cleaning=result.rule is not None
            and is_recreation_forest_cleaning(
                result.rule.rule_id, institution_name, (raw_data or {}).get("bidNtceNm")
            ),
        ):
            result = _apply_rule_lwlt(
                RuleResolutionResult(
                    is_blocked=False,
                    warnings=[
                        *_drop_candidate_annex_warnings(_drop_stale_lwlt_warnings(result.warnings)),
                        STATED_PPS_ANNEX_WARNING,
                    ],
                ),
                annex_rule,
                sucsfbid_lwlt_rate,
                stated_price,
                announced=announced,
            )
            method_reclass_source = METHOD_SOURCE_RECLASS
            scope_stage = annex_rule.institution_scope or RULE_SCOPE_ALL
    if institution_warnings:
        result = replace(result, warnings=[*result.warnings, *institution_warnings])
    if (
        unit_price_of(raw_data) is not None
        and not result.is_blocked
        and result.rule is not None
        and not result.rule.price_score_absent
        and result.unit_price_band_amount is None
        # 시행일이 맞지 않는 별표는 아래 대조가 막으므로 그 차단 사유를 덮지 않습니다.
        and not (announced and announced < date.fromisoformat(result.rule.effective_date))
    ):
        settled = _settle_rule_unit_price(
            result.rule,
            raw_data or {},
            sucsfbid_lwlt_rate,
            announced,
            method_name,
            method_reclass_quote,
        )
        if settled is None:
            result = RuleResolutionResult(
                is_blocked=True,
                block_reason_code=BLOCK_CODE_MANUAL_EVALUATION,
                block_reason_message=UNIT_PRICE_UNRESOLVED_MESSAGE,
                warnings=list(result.warnings),
            )
            scope_stage = None
        elif settled[1]:
            unit_band = settled[0]
            result = replace(
                result,
                unit_price_band_amount=unit_band.amount,
                warnings=[*result.warnings, unit_band.notice],
            )
    result = _apply_stated_pass_score(
        result,
        raw_data=(
            {**(raw_data or {}), "presmptPrce": str(result.unit_price_band_amount)}
            if result.unit_price_band_amount is not None
            else raw_data
        ),
        estimated_price=estimated_price,
        announced=announced,
        method_name=method_name,
        quote=method_reclass_quote,
        pass_score=method_reclass_pass_score,
    )
    # 교차 확인 경고는 조달청 규칙으로 판정했거나 조달청 매칭에서 막힌 결과에만 붙입니다.
    # 시·도 규칙(REGION)으로 확정된 공고는 교정과 무관하므로 경고도 남기지 않습니다(D21).
    correction_applied = pps_method_corrected and (
        (result.rule is not None and result.rule.institution_scope == RULE_SCOPE_ALL)
        or result.block_reason_code == BLOCK_CODE_RULE_NOT_FOUND
    )
    if correction_applied:
        method_warnings = [*method_warnings, PASSENGER_METHOD_CORRECTION_WARNING]
    result = replace(
        result,
        method_source=method_source,
        method_reclass_source=method_reclass_source,
        warnings=method_warnings + result.warnings,
        contract_regime=contract_regime,
        institution_code=institution_code,
        institution_name=institution_name,
        region_code=region_code,
        region_name=region_name,
        scope_stage=scope_stage,
    )

    if (
        method_source == METHOD_SOURCE_CODE
        and result.block_reason_code == BLOCK_CODE_RULE_NOT_FOUND
    ):
        result = replace(
            result,
            block_reason_message=(
                f"낙찰방법이 '{METHOD_NAME_PLACEHOLDER}'라 코드({sucsfbid_mthd_cd})로 "
                "적격심사제 공고임은 확인했지만, 적용 별표는 공고서에서만 확인할 수 있습니다."
            ),
        )

    if pps_method_corrected and result.block_reason_code == BLOCK_CODE_RULE_NOT_FOUND:
        # 화물->여객 교정 뒤 여객 고시금액 미만 띠에 대응 규칙이 없습니다. 조달청 여객 별표는
        # 5억원 미만·이상 두 구간만 인쇄하므로 다른 구간 규칙으로 근사하지 않고 차단합니다(D17).
        result = replace(
            result,
            block_reason_message=(
                f"낙찰방법명을 조달분류에 맞춰 여객으로 교정했지만 "
                f"'{pps_method_name}'에 대응하는 여객 육상운송용역 별표가 없습니다. "
                "여객 별표는 추정가격 5억원 미만·이상 두 구간만 있어 다른 구간 규칙으로 "
                "근사하지 않습니다."
            ),
        )

    if result.is_blocked or result.rule is None:
        return result

    if bid_ntce_dt is None:
        return result
    effective_date = date.fromisoformat(result.rule.effective_date)
    if announced is None:
        return replace(
            result,
            warnings=[
                *result.warnings,
                f"공고일({bid_ntce_dt})을 읽을 수 없어 별표 시행일({effective_date}) 대조를 건너뛰었습니다.",
            ],
        )
    if announced < effective_date:
        return replace(
            result,
            is_blocked=True,
            block_reason_code=BLOCK_CODE_RULE_REGIME_MISMATCH,
            block_reason_message=(
                f"공고일({announced})이 별표 시행일({effective_date})보다 앞서 해당 별표로 "
                "계산하지 않습니다."
            ),
            effective_lwlt_rate=None,
            rate_source=None,
        )
    return result


def is_servc_tech_qualification(srvce_div_nm: str | None, sucsfbid_mthd_nm: str | None) -> bool:
    """기술용역 적격심사 공고인지 판별합니다. 적용 판본 선택은 호출자가 합니다."""
    return (
        srvce_div_nm == "기술용역"
        and bool(sucsfbid_mthd_nm)
        and "적격심사" in str(sucsfbid_mthd_nm)
    )


def _resolve_by_method_name(
    category: str | None,
    prearng_prce_dcsn_mthd_nm: str | None,
    sucsfbid_mthd_nm: str | None,
    sucsfbid_lwlt_rate: Decimal | str | float | None = None,
    tech_ablt_evl_rt: Decimal | str | float | None = None,
    bid_prce_evl_rt: Decimal | str | float | None = None,
    rules: Sequence[EvaluationRule] = POST_20260526_RULES,
    srvce_div_nm: str | None = None,
    announced: date | None = None,
    skip_manual_eval_block: bool = False,
) -> RuleResolutionResult:
    """일반용역 적격심사 대상 판별 순서에 따라 차단 조건 및 별표 규칙을 확정합니다.

    [판별 순서]
    1. category != 'Servc' -> 계산 차단 (NOT_SERVC)
    2. prearngPrceDcsnMthdNm == '비예가' -> 계산 차단 (NON_PRED_PRICE)
    3. sucsfbidMthdNm 이 '적격심사제-관리규정외 수기심사' -> 계산 차단 (MANUAL_EVALUATION).
       단, 호출자가 첨부 판정에서 등록된 규칙 키를 찾아 skip_manual_eval_block=True 로
       넘긴 경우에만 건너뜁니다(수기심사 재분류 고정, 기능 플래그 기본 꺼짐).
    4. 협상에의한계약 -> 평가비율만 제공 (NEGOTIATION_CONTRACT)
    5. 적격심사제가 아닌 알려진 낙찰방법 계열 -> 계산 차단 (NOT_QUALIFICATION_METHOD)
    6. 기술용역 적격심사 -> 공고 하한율 적용 (공고일 2026-05-26 미만은 개정 전 별표)
    7. sucsfbidMthdNm 을 별표 식별 문자열과 매칭 -> 별표 확정, 실패 시 계산 차단 (RULE_NOT_FOUND)
    8. 하한율 확정 우선순위:
       - 공고의 sucsfbidLwltRate 가 최우선
       - 결측이면 별표 기본값을 쓰되 '기본값 사용' 경고
       - 공고값과 별표 기본값이 다르면 공고값을 쓰고 '불일치' 경고
    """
    warnings: list[str] = []

    # 1. 용역(Servc) 검사
    if category != "Servc":
        return RuleResolutionResult(
            is_blocked=True,
            block_reason_code=BLOCK_CODE_NOT_SERVC,
            block_reason_message="일반용역(Servc) 공고만 적격심사 정량평가 대상입니다.",
            warnings=warnings,
        )

    # 2. 비예가 검사
    if prearng_prce_dcsn_mthd_nm and "비예가" in prearng_prce_dcsn_mthd_nm:
        return RuleResolutionResult(
            is_blocked=True,
            block_reason_code=BLOCK_CODE_NON_PRED_PRICE,
            block_reason_message=(
                "비예가 공고는 예정가격(기초금액)이 공고에 공개되지 않아 "
                "가격점수 산출 분모를 확정할 수 없습니다."
            ),
            warnings=warnings,
        )

    # 3. 관리규정외 수기심사 검사
    if (
        not skip_manual_eval_block
        and sucsfbid_mthd_nm
        and MANUAL_EVAL_METHOD_MARKER in sucsfbid_mthd_nm
    ):
        return RuleResolutionResult(
            is_blocked=True,
            block_reason_code=BLOCK_CODE_MANUAL_EVALUATION,
            block_reason_message=(
                "적격심사제-관리규정외 수기심사는 발주기관 자체 기준이 적용되므로 "
                "공고문 확인이 필요하여 계산을 차단합니다."
            ),
            warnings=warnings,
        )

    # 4. 협상에의한계약은 적격심사 별표가 아닌 별도 평가 체계입니다.
    negotiation_variant: str | None = None
    if sucsfbid_mthd_nm and "협상에의한계약" in sucsfbid_mthd_nm:
        for marker, variant in _NEGOTIATION_VARIANTS:
            if marker in sucsfbid_mthd_nm:
                negotiation_variant = variant
                break
        if negotiation_variant is None:
            negotiation_variant = NEGOTIATION_VARIANT_STANDARD

        parsed_rates: list[Decimal | None] = []
        rate_labels = ("기술능력 평가비율(techAbltEvlRt)", "입찰가격 평가비율(bidPrceEvlRt)")
        for label, value in zip(rate_labels, (tech_ablt_evl_rt, bid_prce_evl_rt), strict=True):
            parsed: Decimal | None = None
            try:
                text_value = str(value).strip() if value is not None else ""
                if text_value:
                    parsed = Decimal(str(value))
            except (ArithmeticError, TypeError, ValueError):
                parsed = None
            if parsed is None:
                warnings.append(
                    f"협상 공고의 {label} 값이 없거나 숫자가 아니어서 제공하지 않습니다."
                )
            parsed_rates.append(parsed)

        tech_rate, price_rate = parsed_rates
        if (
            tech_rate is not None
            and price_rate is not None
            and tech_rate + price_rate != Decimal("100")
        ):
            warnings.append(
                f"협상 공고의 기술능력·입찰가격 평가비율 합계({tech_rate + price_rate})가 100이 아닙니다."
            )
        return RuleResolutionResult(
            is_blocked=True,
            block_reason_code=BLOCK_CODE_NEGOTIATION_CONTRACT,
            block_reason_message=(
                "협상에의한계약 공고입니다. 적격심사 점수 산식은 적용하지 않으며 "
                "공고의 기술능력·입찰가격 평가비율만 제공합니다."
            ),
            warnings=warnings,
            negotiation_tech_eval_rate=tech_rate,
            negotiation_price_eval_rate=price_rate,
            negotiation_variant=negotiation_variant,
        )

    method_family = sucsfbid_mthd_nm.split("-", 1)[0].strip() if sucsfbid_mthd_nm else ""
    if (
        method_family in METHOD_FAMILY_BY_CODE.values()
        and method_family != METHOD_FAMILY_QUALIFICATION
    ):
        return RuleResolutionResult(
            is_blocked=True,
            block_reason_code=BLOCK_CODE_NOT_QUALIFICATION_METHOD,
            block_reason_message=(
                f"낙찰방법이 '{method_family}' 계열이라 적격심사 점수 산식을 적용하지 않습니다."
            ),
            warnings=warnings,
        )

    # 기술용역 적격심사는 협상 판별 이후, 일반용역 별표 매칭 이전에 판별합니다.
    if is_servc_tech_qualification(srvce_div_nm, sucsfbid_mthd_nm):
        tech_rule = SERVC_TECH_QUAL_ANNOUNCEMENT_LWLT
        if announced is not None and announced < date(2026, 5, 26):
            tech_rule = SERVC_TECH_QUAL_ANNOUNCEMENT_LWLT_PRE_20260526
        tech_parsed_lwlt_rate: Decimal | None = None
        if sucsfbid_lwlt_rate is not None:
            try:
                str_rate = str(sucsfbid_lwlt_rate).strip()
                if str_rate:
                    tech_parsed_lwlt_rate = Decimal(str_rate)
            except (ArithmeticError, TypeError, ValueError):
                tech_parsed_lwlt_rate = None

        if tech_parsed_lwlt_rate is None or tech_parsed_lwlt_rate <= Decimal("0"):
            return RuleResolutionResult(
                is_blocked=True,
                block_reason_code=BLOCK_CODE_TECH_SERVICE_MISSING_LWLT,
                block_reason_message=(
                    "기술용역 공고의 낙찰하한율이 없어 공고별 하한율을 적용할 수 없습니다."
                ),
                rule=tech_rule,
                effective_lwlt_rate=None,
                warnings=warnings,
            )

        return RuleResolutionResult(
            is_blocked=False,
            block_reason_code=None,
            block_reason_message=None,
            rule=tech_rule,
            effective_lwlt_rate=tech_parsed_lwlt_rate,
            rate_source="ANNOUNCEMENT",
            warnings=warnings,
        )

    # 5 & 6. 별표 규칙 매칭
    if not sucsfbid_mthd_nm:
        return RuleResolutionResult(
            is_blocked=True,
            block_reason_code=BLOCK_CODE_RULE_NOT_FOUND,
            block_reason_message="낙찰방법(sucsfbidMthdNm)이 누락되어 적격심사 별표를 매칭할 수 없습니다.",
            warnings=warnings,
        )

    matched_rule = match_rule_by_mthd_nm(sucsfbid_mthd_nm, rules=rules)
    if matched_rule is None:
        return RuleResolutionResult(
            is_blocked=True,
            block_reason_code=BLOCK_CODE_RULE_NOT_FOUND,
            block_reason_message=(
                f"공고의 낙찰방법('{sucsfbid_mthd_nm}')에서 일치하는 일반용역 적격심사 별표를 "
                "찾을 수 없습니다. 수동 규칙 선택이 필요합니다."
            ),
            warnings=warnings,
        )

    # 6 & 7. 하한율 우선순위 처리
    parsed_lwlt_rate: Decimal | None = None
    if sucsfbid_lwlt_rate is not None:
        try:
            str_rate = str(sucsfbid_lwlt_rate).strip()
            if str_rate:
                parsed_lwlt_rate = Decimal(str_rate)
        except Exception:
            parsed_lwlt_rate = None

    if parsed_lwlt_rate is None or parsed_lwlt_rate <= Decimal("0"):
        if matched_rule.lwlt_rate is None:
            effective_rate = None
            rate_source = None
            warnings.append(_BAND_LWLT_MISSING_WARNING)
        else:
            effective_rate = matched_rule.lwlt_rate
            rate_source = "RULE_DEFAULT"
            warnings.append(
                f"공고에 낙찰하한율이 명시되지 않아 별표 기본값({matched_rule.lwlt_rate}%)을 적용합니다."
            )
    elif matched_rule.lwlt_rate is not None and parsed_lwlt_rate != matched_rule.lwlt_rate:
        effective_rate = parsed_lwlt_rate
        rate_source = "ANNOUNCEMENT"
        warnings.append(
            f"공고 하한율({parsed_lwlt_rate}%)이 별표 기본값({matched_rule.lwlt_rate}%)과 "
            f"일치하지 않아 공고 하한율을 우선 적용합니다."
        )
    else:
        effective_rate = parsed_lwlt_rate
        rate_source = "ANNOUNCEMENT"

    return RuleResolutionResult(
        is_blocked=False,
        block_reason_code=None,
        block_reason_message=None,
        rule=matched_rule,
        effective_lwlt_rate=effective_rate,
        rate_source=rate_source,
        warnings=warnings,
    )


def resolve_evaluation_rule_from_raw_data(
    category: str | None,
    raw_data: dict[str, Any] | None,
    rules: Sequence[EvaluationRule] | None = None,
    institution_name_fallback: str | None = None,
    cntrct_mthd_nm: str | None = None,
    institution_regime: str | None = None,
    region_code: str | None = None,
    region_name: str | None = None,
    local_service_type: str | None = None,
    estimated_price: Decimal | str | float | int | None = None,
    education_institution: bool = False,
    attachment_regime: str | None = None,
    method_reclass: str | MethodReclassification | None = None,
    method_reclass_rule_key: str | None = None,
) -> RuleResolutionResult:
    """raw_data 딕셔너리에서 기관 필드를 추출하여 적격심사 규칙을 판별합니다.

    rules 를 명시하지 않으면 bidNtceDt 로 고른 시행일 구간 벌로 판별합니다.
    region_code/region_name 은 LOCAL 판정에서 수요기관 시·도 값을 담습니다(5.4절).
    local_service_type 은 사용자가 고른 시·도 별표 세부유형(D5)입니다.
    estimated_price 는 구간별 낙찰하한율을 고르는 추정가격입니다.
    education_institution 은 수요기관이 교육 계열인지이며, 시·도를 산출하지 못한
    교육 계열 공고를 조달청 일반용역 세부기준으로 푸는 데 씁니다.
    attachment_regime 은 첨부 원문 판별 갈래이며 resolve_evaluation_rule 로 넘깁니다.
    method_reclass 는 첨부 문구 재분류 판정값(qualification 등) 또는 저장소의
    MethodReclassification 이며, 'qualification' 이면 코드 계열 판정을 적격심사제로
    보고 나머지 축 선택은 낙030001 공고와 같이 진행합니다. method_reclass_rule_key 는
    그 판정이 인용한 규칙 키이며, 조달청 일반용역 별표 ID 이면 그 별표로 고정합니다.
    """
    if raw_data is None:
        raw_data = {}

    reclass_quote = getattr(method_reclass, "quote", None)
    reclass_issuer = getattr(method_reclass, "standard_issuer", None)
    reclass_pass_score = getattr(method_reclass, "pass_score", None)
    method_reclass, method_reclass_rule_key = reclass_verdict_and_rule_key(
        method_reclass, method_reclass_rule_key
    )
    prearng_mthd = raw_data.get("prearngPrceDcsnMthdNm")
    sucsfbid_mthd = raw_data.get("sucsfbidMthdNm")
    lwlt_rate = raw_data.get("sucsfbidLwltRate")
    tech_eval_rate = raw_data.get("techAbltEvlRt")
    price_eval_rate = raw_data.get("bidPrceEvlRt")
    srvce_div_nm = raw_data.get("srvceDivNm")

    return resolve_evaluation_rule(
        category=category,
        prearng_prce_dcsn_mthd_nm=prearng_mthd,
        sucsfbid_mthd_nm=sucsfbid_mthd,
        sucsfbid_lwlt_rate=lwlt_rate,
        tech_ablt_evl_rt=tech_eval_rate,
        bid_prce_evl_rt=price_eval_rate,
        rules=rules,
        srvce_div_nm=srvce_div_nm,
        sucsfbid_mthd_cd=raw_data.get("sucsfbidMthdCd"),
        bid_ntce_dt=raw_data.get("bidNtceDt"),
        contract_regime=extract_contract_regime(raw_data, cntrct_mthd_nm, institution_regime),
        institution_code=_clean_axis_value(raw_data.get("dminsttCd")),
        institution_name=(
            _clean_axis_value(raw_data.get("dminsttNm"))
            or _clean_axis_value(institution_name_fallback)
        ),
        announcement_institution_code=_clean_axis_value(raw_data.get("ntceInsttCd")),
        announcement_institution_name=_clean_axis_value(raw_data.get("ntceInsttNm")),
        region_code=_clean_axis_value(region_code),
        region_name=_clean_axis_value(region_name),
        raw_data=raw_data,
        local_service_type=local_service_type,
        estimated_price=estimated_price,
        education_institution=education_institution,
        attachment_regime=attachment_regime,
        method_reclass=method_reclass,
        method_reclass_rule_key=method_reclass_rule_key,
        method_reclass_quote=reclass_quote,
        method_reclass_standard_issuer=reclass_issuer,
        method_reclass_pass_score=reclass_pass_score,
    )


# =============================================================================
# 정량평가 심사항목 배점한도 (조달청 일반용역 적격심사 별표 1~9 원문 구조)
# =============================================================================
#
# 근거 문서: docs/analysis/servc_pre_rules_2025_2026_tables_20260929.md
#   - 별표 1~9 심사항목 배점한도: 48-136행
#   - 별표 10 경영상태(신용평가등급) 점수표: 187-198행
#   - 별표 11 신인도 가점·감점 항목표: 204-231행
#
# 각 항목은 (심사분야 번호, 항목명, 배점한도)를 함께 가지며, 추정가격 5억원 이상/미만
# 구간이 다르면 구간(band)별로 값을 갖습니다. 결격사유(-20)는 감점 항목이라 합계 100
# 정합성에서 제외하고 limit_kind="disqualification" 으로 구분합니다. 신인도는 가점 상한
# 4.25 와 감점 상한 -5.0 을 함께 갖습니다. 추측 금지 원칙에 따라 원문 표에 없는 값은
# limit=None(limit_kind="absent")으로 두고, 그 사실을 항목명과 사유에 남깁니다.

# 배점표에 없는 항목("-")은 배점한도 None 과 kind="absent" 로 표현합니다.
QUANT_LIMIT_KIND_SCORE = "score"
QUANT_LIMIT_KIND_ABSENT = "absent"
QUANT_LIMIT_KIND_RANGE = "range"
QUANT_LIMIT_KIND_CREDIT_GRADE = "credit_grade"
QUANT_LIMIT_KIND_REPUTATION = "reputation"
QUANT_LIMIT_KIND_PRICE = "price"
QUANT_LIMIT_KIND_DISQUALIFICATION = "disqualification"

# 배점한도 합계(합계 100 정합성)에서 제외하는 항목 종류입니다. 원문 배점표는 신인도를
# 가점/감점 범위로만 적고 계·합계에는 0으로 산입하며(docs/analysis/servc_pre_rules_2025_2026_tables_20260929.md:44),
# 결격사유(-20)는 감점 항목이라 별도 심사번호로 분리합니다. 두 항목을 빼고 더한 값이
# 배점표의 합계 100 과 같아야 합니다.
QUANT_LIMIT_KIND_TOTAL_EXCLUDED: frozenset[str] = frozenset(
    {QUANT_LIMIT_KIND_REPUTATION, QUANT_LIMIT_KIND_DISQUALIFICATION}
)
QUANT_FIXED_TOTAL_LIMIT = Decimal("100")

# 입력 항목 식별자. 화면 입력란과 서버 검증이 공유하는 안정 키입니다.
QUANT_ITEM_PERFORMANCE = "performance"
QUANT_ITEM_MANAGEMENT = "management"
QUANT_ITEM_TECHNICAL = "technical_capacity"
QUANT_ITEM_TECHNICAL_INPUT = "technical_input"
QUANT_ITEM_TECHNICAL_CREDIT = "technical_credit"
QUANT_ITEM_EQUIPMENT = "equipment"
QUANT_ITEM_LABOR_PLAN = "labor_plan"
QUANT_ITEM_REPUTATION = "reputation"
QUANT_ITEM_INSURANCE_ABILITY = "insurance_payment_ability"
QUANT_ITEM_AFTER_SERVICE = "after_service"
QUANT_ITEM_OTHER_PERFORMANCE = "other_performance"
QUANT_ITEM_PRICE = "price"
QUANT_ITEM_DISQUALIFICATION = "disqualification"

QUANT_BAND_OVER_500M = "over_500m"
QUANT_BAND_UNDER_500M = "under_500m"
QUANT_BAND_SINGLE = "single"

QUANT_BAND_LABELS: dict[str, str] = {
    QUANT_BAND_OVER_500M: "추정가격 5억원 이상",
    QUANT_BAND_UNDER_500M: "추정가격 5억원 미만",
    QUANT_BAND_SINGLE: "단일 구간",
}

QUANT_ESTIMATED_PRICE_THRESHOLD = Decimal("500000000")

_QUANT_SRC_ATTACH = "docs/analysis/servc_pre_rules_2025_2026_tables_20260929.md:48-136"
_QUANT_SRC_CREDIT = "docs/analysis/servc_pre_rules_2025_2026_tables_20260929.md:187-198"
_QUANT_SRC_REPUTATION = "docs/analysis/servc_pre_rules_2025_2026_tables_20260929.md:204-231"
_QUANT_SRC_BKT = "docs/analysis/servc_pre_rules_2025_2026_tables_20260929.md:152-179"

_QUANT_NOTE_ABSENT = "원문 배점표에 '-' 로 표기되어 입력할 수 없는 항목입니다."
_QUANT_NOTE_RANGE = "원문이 범위(예: 10점 이상 30점 이하)로 표기한 항목입니다."
_QUANT_NOTE_REPUTATION = (
    "신인도는 가점 상한 4.25·감점 상한 -5.0 범위이며 원문 계·합계에는 0으로 산입됩니다."
)
_QUANT_NOTE_RANGE_TOTAL = (
    "별표 9 는 수요기관이 심사분야별 배점한도를 20% 범위에서 조정하고 입찰가격을 60~70 사이에서 "
    "정하므로 항목 상한 합계가 100 과 다릅니다. 합계 100 은 수요기관 선택값으로 정해집니다."
)

# 심사분야 번호는 원문 표기를 그대로 씁니다(로마 숫자 I, II, III, IV). 표기 문자를
# 유니코드 이스케이프로 선언해 소스에는 ASCII 로 남깁니다.
QUANT_SECTION_1 = "\u2160"
QUANT_SECTION_2 = "\u2161"
QUANT_SECTION_3 = "\u2162"
QUANT_SECTION_4 = "\u2163"


@dataclass(frozen=True)
class QuantScoreItem:
    """별표 심사항목 한 줄. (심사분야 번호, 항목명, 배점한도)를 함께 갖습니다.

    limit_kind 는 입력 방식과 합계 포함 여부를 정합니다. limit 이 None 이면(absent)
    원문 배점표에 없는 항목이라 입력을 막습니다. limit_min 은 범위 하한(신인도 감점
    상한, 별표 9 범위 하한)입니다.
    """

    section_no: str
    section_name: str
    item_key: str
    item_name: str
    limit: Decimal | None
    limit_kind: str
    source: str
    limit_min: Decimal | None = None
    note: str | None = None


@dataclass(frozen=True)
class QuantScoreBand:
    """추정가격 구간 하나의 심사항목 배점한도 묶음.

    total_is_fixed 가 True 면 신인도·결격사유를 뺀 항목 배점한도 합이 total_limit 과
    같아야 합니다. 별표 9 처럼 수요기관이 배점을 정하는 범위 구조는 False 이며,
    합계 100 을 항목 상한 합으로 검증하지 않습니다.
    """

    band_key: str
    band_label: str
    items: tuple[QuantScoreItem, ...]
    total_limit: Decimal
    total_is_fixed: bool = True
    # 기관 배점표처럼 구간 경계가 추정가격(고시금액·5억·10억 등)으로 정해진 경우의 상한(원)
    # 입니다. 이 값 미만이 이 구간에 들어갑니다. None 이면 상한 없음(마지막 구간)이며, 조달청
    # 별표처럼 5억원 이상/미만 두 구간만 쓰는 표는 경계를 따로 두지 않습니다.
    upper_bound: Decimal | None = None


@dataclass(frozen=True)
class QuantScoreTable:
    """한 별표의 심사항목 배점한도. 구간(5억원 이상/미만)별 값을 함께 갖습니다."""

    attachment: str
    table_name: str
    source: str
    bands: tuple[QuantScoreBand, ...]
    note: str | None = None
    # 기관 자체 세부기준 배점표(quant_basis=INSTITUTION)면 True 입니다. 경영상태·신인도는
    # 조달청 별표 10·11 이 아니라 기관 원문 등급표·신인도표를 쓰므로, 조달청 등급 선택·신인도
    # 항목 입력 경로를 타지 않도록 이 값으로 구분합니다.
    is_institution: bool = False


# -----------------------------------------------------------------------------
# 시·도 배점표 공통 자료형
# -----------------------------------------------------------------------------
# 지역 모듈(evaluation_quant_local*)이 서로 순환 임포트 없이 쓰도록 여기에 둡니다.

QUANT_ITEM_REGION = "regional_participation"
QUANT_LIMIT_KIND_FIXED = "fixed"

LOCAL_BAND_KEYS = ("under_200m", "200m_500m", "500m_1b", "over_1b")
LOCAL_BAND_LABELS = (
    "추정가격 2억원 미만",
    "추정가격 2억원 이상 5억원 미만",
    "추정가격 5억원 이상 10억원 미만",
    "추정가격 10억원 이상",
)
LOCAL_BAND_UPPER: tuple[Decimal | None, ...] = (
    Decimal("200000000"),
    Decimal("500000000"),
    Decimal("1000000000"),
    None,
)

LOCAL_GRADE_UPPER_A = ("AAA", "AA+", "AA0", "AA-", "A+", "A0", "A-")
LOCAL_GRADE_BB = ("BB+", "BB0", "BB")
LOCAL_GRADE_B = ("B+", "B0", "B", "B-")
LOCAL_GRADE_CCC = ("CCC+", "CCC", "CCC-", "CC", "C", "D")
LOCAL_LOWEST_GRADE_LABEL = "없음(미제출)"
LOCAL_NO_GRADE_LABEL = "없음"


@dataclass(frozen=True)
class LocalCreditGrade:
    """신용평가등급 한 줄. 점수는 구간 순서(2억 미만부터 10억 이상)입니다."""

    grade_group: str
    grade_codes: tuple[str, ...]
    scores: tuple[Decimal, Decimal, Decimal, Decimal]

    def score_for(self, band_key: str) -> Decimal:
        return self.scores[LOCAL_BAND_KEYS.index(band_key)]


@dataclass(frozen=True)
class LocalQuantScoreTable(QuantScoreTable):
    """시·도 배점표. 지역별 등급표와 신인도 가산 한도 산정 범위를 함께 갖습니다."""

    grades: tuple[LocalCreditGrade, ...] = ()
    # True 면 공동수급 불허 공고의 지역업체 배점한도를 자동 반영합니다.
    region_auto: bool = True
    # True 면 지역업체 참여도가 수행능력 배점한도 안에 있어 신인도 가산 한도에 함께 들어갑니다.
    ability_includes_region: bool = False
    # True 면 근로조건 이행계획이 수행능력 배점한도 안에 있어 신인도 가산 한도에 함께 들어갑니다.
    ability_includes_labor: bool = False


def local_credit_grade(group: str, codes: tuple[str, ...], *scores: str) -> LocalCreditGrade:
    under_200m, to_500m, to_1b, over_1b = (Decimal(value) for value in scores)
    return LocalCreditGrade(group, codes, (under_200m, to_500m, to_1b, over_1b))


def local_quant_item(
    key: str,
    name: str,
    limit: str,
    *,
    kind: str,
    source: str,
    section: str = "해당용역 수행능력",
    limit_min: str | None = "0",
    note: str | None = None,
) -> QuantScoreItem:
    return QuantScoreItem(
        section_no="I" if section == "해당용역 수행능력" else "II",
        section_name=section,
        item_key=key,
        item_name=name,
        limit=Decimal(limit),
        limit_kind=kind,
        source=source,
        limit_min=Decimal(limit_min) if limit_min is not None else None,
        note=note,
    )


def local_quant_bands(
    items_by_band: tuple[tuple[QuantScoreItem, ...], ...],
) -> tuple[QuantScoreBand, ...]:
    """구간 순서(2억 미만부터)의 항목 묶음으로 네 구간을 만듭니다."""
    return tuple(
        QuantScoreBand(
            band_key=band_key,
            band_label=label,
            items=items,
            total_limit=Decimal("100"),
            upper_bound=upper,
        )
        for band_key, label, upper, items in zip(
            LOCAL_BAND_KEYS, LOCAL_BAND_LABELS, LOCAL_BAND_UPPER, items_by_band, strict=True
        )
    )


def _qi(
    section_no: str,
    section_name: str,
    item_key: str,
    item_name: str,
    limit: Decimal | None,
    *,
    kind: str = QUANT_LIMIT_KIND_SCORE,
    section_name_override: str | None = None,
    limit_min: Decimal | None = None,
    note: str | None = None,
    source: str = _QUANT_SRC_ATTACH,
) -> QuantScoreItem:
    """심사항목 한 줄을 만듭니다. 항목명과 배점한도, 근거 경로를 함께 남깁니다."""
    return QuantScoreItem(
        section_no=section_no,
        section_name=section_name_override or section_name,
        item_key=item_key,
        item_name=item_name,
        limit=limit,
        limit_kind=kind,
        source=source,
        limit_min=limit_min,
        note=note,
    )


def _reputation_item(section_no: str, section_name: str) -> QuantScoreItem:
    """신인도 항목. 가점 상한 4.25·감점 상한 -5.0 범위이며 계·합계에는 0으로 산입합니다.

    원문 배점표가 신인도를 가감분으로만 적고 계·합계에는 0을 넣으므로, 배점한도 합계에
    산입되는 limit 은 두지 않습니다. 가점 상한은 REPUTATION_MAX_BONUS 로만 노출합니다.
    """
    return _qi(
        section_no,
        section_name,
        QUANT_ITEM_REPUTATION,
        "신인도",
        None,
        kind=QUANT_LIMIT_KIND_REPUTATION,
        limit_min=Decimal("-5"),
        note=_QUANT_NOTE_REPUTATION,
        source=_QUANT_SRC_REPUTATION,
    )


def _price_item(
    section_no: str, limit: Decimal, *, kind: str = QUANT_LIMIT_KIND_PRICE
) -> QuantScoreItem:
    return _qi(
        section_no,
        "입찰가격",
        QUANT_ITEM_PRICE,
        "입찰가격",
        limit,
        kind=kind,
        source=_QUANT_SRC_BKT,
    )


def _disqualification_item(section_no: str) -> QuantScoreItem:
    """결격사유 -20. 감점 항목이라 합계 100 정합성에서 제외합니다."""
    return _qi(
        section_no,
        "결격사유",
        QUANT_ITEM_DISQUALIFICATION,
        "결격사유",
        Decimal("-20"),
        kind=QUANT_LIMIT_KIND_DISQUALIFICATION,
    )


def _performance_section(
    section_no: str,
    *,
    performance: Decimal | None,
    management: Decimal,
    technical: tuple[tuple[str, str, Decimal | None], ...] = (),
    management_kind: str = QUANT_LIMIT_KIND_CREDIT_GRADE,
) -> tuple[QuantScoreItem, ...]:
    """별표 1~5의2, 7 의 심사분야 I. 해당용역 수행능력 항목 묶음을 만듭니다."""
    items: list[QuantScoreItem] = [
        _qi(
            section_no,
            "해당용역 수행능력",
            QUANT_ITEM_PERFORMANCE,
            "이행실적",
            performance,
            kind=QUANT_LIMIT_KIND_SCORE if performance is not None else QUANT_LIMIT_KIND_ABSENT,
            note=None if performance is not None else _QUANT_NOTE_ABSENT,
        ),
        _qi(
            section_no,
            "해당용역 수행능력",
            QUANT_ITEM_MANAGEMENT,
            "경영상태(신용평가등급)",
            management,
            kind=management_kind,
        ),
    ]
    for key, name, limit in technical:
        items.append(
            _qi(
                section_no,
                "해당용역 수행능력",
                key,
                name,
                limit,
                kind=QUANT_LIMIT_KIND_SCORE if limit is not None else QUANT_LIMIT_KIND_ABSENT,
                note=None if limit is not None else _QUANT_NOTE_ABSENT,
            )
        )
    items.append(_reputation_item(section_no, "해당용역 수행능력"))
    return tuple(items)


def _band(
    band_key: str,
    *groups: tuple[QuantScoreItem, ...],
    total_limit: Decimal = QUANT_FIXED_TOTAL_LIMIT,
    total_is_fixed: bool = True,
) -> QuantScoreBand:
    """구간 하나를 만듭니다. 심사분야별 항목 묶음을 순서대로 이어 붙입니다."""
    items = tuple(item for group in groups for item in group)
    return QuantScoreBand(
        band_key=band_key,
        band_label=QUANT_BAND_LABELS[band_key],
        items=items,
        total_limit=total_limit,
        total_is_fixed=total_is_fixed,
    )


def _labor_item(section_no: str) -> QuantScoreItem:
    return _qi(
        section_no,
        "근로조건 이행계획의 적정성",
        QUANT_ITEM_LABOR_PLAN,
        "근로조건 이행계획의 적정성",
        Decimal("10"),
    )


def _attachment_1_table() -> QuantScoreTable:
    """별표 1 학술연구. 5억원 이상 40 + 입찰가격 60, 미만 30 + 70."""
    over = _band(
        QUANT_BAND_OVER_500M,
        _performance_section(
            QUANT_SECTION_1,
            performance=Decimal("20"),
            management=Decimal("10"),
            technical=((QUANT_ITEM_TECHNICAL, "기술능력(기술인력 보유)", Decimal("10")),),
        ),
        (_price_item(QUANT_SECTION_2, Decimal("60")), _disqualification_item(QUANT_SECTION_3)),
    )
    under = _band(
        QUANT_BAND_UNDER_500M,
        _performance_section(
            QUANT_SECTION_1,
            performance=Decimal("10"),
            management=Decimal("20"),
            technical=((QUANT_ITEM_TECHNICAL, "기술능력(기술인력 보유)", None),),
        ),
        (_price_item(QUANT_SECTION_2, Decimal("70")), _disqualification_item(QUANT_SECTION_3)),
    )
    return QuantScoreTable(
        attachment="별표 1",
        table_name="학술연구용역 적격심사",
        source=_QUANT_SRC_ATTACH,
        bands=(over, under),
    )


def _attachment_2_table() -> QuantScoreTable:
    """별표 2 시설분야. 근로조건 이행계획이 별도 심사번호인 유일한 별표."""
    over = _band(
        QUANT_BAND_OVER_500M,
        _performance_section(QUANT_SECTION_1, performance=Decimal("20"), management=Decimal("10")),
        (
            _labor_item(QUANT_SECTION_2),
            _price_item(QUANT_SECTION_3, Decimal("60")),
            _disqualification_item(QUANT_SECTION_4),
        ),
    )
    under = _band(
        QUANT_BAND_UNDER_500M,
        _performance_section(QUANT_SECTION_1, performance=None, management=Decimal("20")),
        (
            _labor_item(QUANT_SECTION_2),
            _price_item(QUANT_SECTION_3, Decimal("70")),
            _disqualification_item(QUANT_SECTION_4),
        ),
    )
    return QuantScoreTable(
        attachment="별표 2",
        table_name="시설분야용역 적격심사",
        source=_QUANT_SRC_ATTACH,
        bands=(over, under),
    )


def _attachment_3_table() -> QuantScoreTable:
    """별표 3 SW(비대상). 5억원 미만은 이행실적이 '-' 이고 기술능력 10 은 유지됩니다."""
    over = _band(
        QUANT_BAND_OVER_500M,
        _performance_section(
            QUANT_SECTION_1,
            performance=Decimal("20"),
            management=Decimal("10"),
            technical=((QUANT_ITEM_TECHNICAL, "기술능력(기술인력 보유 상황)", Decimal("10")),),
        ),
        (_price_item(QUANT_SECTION_2, Decimal("60")), _disqualification_item(QUANT_SECTION_3)),
    )
    under = _band(
        QUANT_BAND_UNDER_500M,
        _performance_section(
            QUANT_SECTION_1,
            performance=None,
            management=Decimal("20"),
            technical=((QUANT_ITEM_TECHNICAL, "기술능력(기술인력 보유 상황)", Decimal("10")),),
        ),
        (_price_item(QUANT_SECTION_2, Decimal("70")), _disqualification_item(QUANT_SECTION_3)),
    )
    return QuantScoreTable(
        attachment="별표 3",
        table_name="소프트웨어용역(중소기업자간 경쟁제품 비대상) 적격심사",
        source=_QUANT_SRC_ATTACH,
        bands=(over, under),
    )


def _attachment_3_2_table() -> QuantScoreTable:
    """별표 3의2 SW(대상). 배점 구성은 별표 3 과 같습니다."""
    table = _attachment_3_table()
    return QuantScoreTable(
        attachment="별표 3의2",
        table_name="소프트웨어용역(중소기업자간 경쟁제품 대상) 적격심사",
        source=table.source,
        bands=table.bands,
    )


def _attachment_4_table() -> QuantScoreTable:
    """별표 4 폐기물처리. 기술능력이 가. 기술인력 보유상황 9 + 나. 기술 보유상황 1 입니다."""
    technical = (
        (QUANT_ITEM_TECHNICAL, "기술능력 가. 기술인력 보유상황", Decimal("9")),
        (QUANT_ITEM_TECHNICAL_INPUT, "기술능력 나. 기술 보유상황", Decimal("1")),
    )
    over = _band(
        QUANT_BAND_OVER_500M,
        _performance_section(
            QUANT_SECTION_1,
            performance=Decimal("20"),
            management=Decimal("10"),
            technical=technical,
        ),
        (_price_item(QUANT_SECTION_2, Decimal("60")), _disqualification_item(QUANT_SECTION_3)),
    )
    under = _band(
        QUANT_BAND_UNDER_500M,
        _performance_section(
            QUANT_SECTION_1,
            performance=Decimal("10"),
            management=Decimal("10"),
            technical=technical,
        ),
        (_price_item(QUANT_SECTION_2, Decimal("70")), _disqualification_item(QUANT_SECTION_3)),
    )
    return QuantScoreTable(
        attachment="별표 4",
        table_name="폐기물처리용역 적격심사",
        source=_QUANT_SRC_ATTACH,
        bands=(over, under),
    )


def _attachment_5_table() -> QuantScoreTable:
    """별표 5 여객 육상운송. 기술능력은 안전성 정도 10."""
    over = _band(
        QUANT_BAND_OVER_500M,
        _performance_section(
            QUANT_SECTION_1,
            performance=Decimal("20"),
            management=Decimal("10"),
            technical=((QUANT_ITEM_TECHNICAL, "기술능력(안전성 정도)", Decimal("10")),),
        ),
        (_price_item(QUANT_SECTION_2, Decimal("60")), _disqualification_item(QUANT_SECTION_3)),
    )
    under = _band(
        QUANT_BAND_UNDER_500M,
        _performance_section(
            QUANT_SECTION_1,
            performance=Decimal("10"),
            management=Decimal("10"),
            technical=((QUANT_ITEM_TECHNICAL, "기술능력(안전성 정도)", Decimal("10")),),
        ),
        (_price_item(QUANT_SECTION_2, Decimal("70")), _disqualification_item(QUANT_SECTION_3)),
    )
    return QuantScoreTable(
        attachment="별표 5",
        table_name="여객 육상운송용역 적격심사",
        source=_QUANT_SRC_ATTACH,
        bands=(over, under),
    )


def _attachment_5_2_table() -> QuantScoreTable:
    """별표 5의2 화물 육상운송. 경영상태가 20점이고 기술능력 항목이 없습니다."""
    over = _band(
        QUANT_BAND_OVER_500M,
        _performance_section(QUANT_SECTION_1, performance=Decimal("20"), management=Decimal("20")),
        (_price_item(QUANT_SECTION_2, Decimal("60")), _disqualification_item(QUANT_SECTION_3)),
    )
    under = _band(
        QUANT_BAND_UNDER_500M,
        _performance_section(QUANT_SECTION_1, performance=Decimal("10"), management=Decimal("20")),
        (_price_item(QUANT_SECTION_2, Decimal("70")), _disqualification_item(QUANT_SECTION_3)),
    )
    return QuantScoreTable(
        attachment="별표 5의2",
        table_name="화물 육상운송용역 적격심사",
        source=_QUANT_SRC_ATTACH,
        bands=(over, under),
    )


def _attachment_6_table() -> QuantScoreTable:
    """별표 6 보험. 보험금 지급능력이 심사분야 I 항목 전체입니다."""
    over = _band(
        QUANT_BAND_OVER_500M,
        (
            _qi(
                QUANT_SECTION_1,
                "해당용역 수행능력",
                QUANT_ITEM_INSURANCE_ABILITY,
                "보험금 지급능력(지급여력비율)",
                Decimal("40"),
            ),
            _reputation_item(QUANT_SECTION_1, "해당용역 수행능력"),
            _price_item(QUANT_SECTION_2, Decimal("60")),
            _disqualification_item(QUANT_SECTION_3),
        ),
    )
    under = _band(
        QUANT_BAND_UNDER_500M,
        (
            _qi(
                QUANT_SECTION_1,
                "해당용역 수행능력",
                QUANT_ITEM_INSURANCE_ABILITY,
                "보험금 지급능력(지급여력비율)",
                Decimal("30"),
            ),
            _reputation_item(QUANT_SECTION_1, "해당용역 수행능력"),
            _price_item(QUANT_SECTION_2, Decimal("70")),
            _disqualification_item(QUANT_SECTION_3),
        ),
    )
    return QuantScoreTable(
        attachment="별표 6",
        table_name="보험용역 적격심사",
        source=_QUANT_SRC_ATTACH,
        bands=(over, under),
    )


def _attachment_7_table() -> QuantScoreTable:
    """별표 7 수리·점검. 기술능력은 기술신용평가등급이며 미만 구간은 0점입니다."""
    over = _band(
        QUANT_BAND_OVER_500M,
        _performance_section(
            QUANT_SECTION_1,
            performance=Decimal("20"),
            management=Decimal("10"),
            technical=((QUANT_ITEM_TECHNICAL_CREDIT, "기술능력(기술신용평가등급)", Decimal("10")),),
        ),
        (_price_item(QUANT_SECTION_2, Decimal("60")), _disqualification_item(QUANT_SECTION_3)),
    )
    under = _band(
        QUANT_BAND_UNDER_500M,
        _performance_section(
            QUANT_SECTION_1,
            performance=Decimal("10"),
            management=Decimal("20"),
            technical=((QUANT_ITEM_TECHNICAL_CREDIT, "기술능력(기술신용평가등급)", Decimal("0")),),
        ),
        (_price_item(QUANT_SECTION_2, Decimal("70")), _disqualification_item(QUANT_SECTION_3)),
    )
    return QuantScoreTable(
        attachment="별표 7",
        table_name="수리ㆍ점검용역 적격심사",
        source=_QUANT_SRC_ATTACH,
        bands=(over, under),
    )


def _attachment_8_table() -> QuantScoreTable:
    """별표 8 임대차. 이행실적·기술능력 없이 경영상태와 사후관리만 봅니다."""
    return QuantScoreTable(
        attachment="별표 8",
        table_name="임대차 적격심사",
        source=_QUANT_SRC_ATTACH,
        bands=(
            _band(
                QUANT_BAND_SINGLE,
                (
                    _qi(
                        QUANT_SECTION_1,
                        "해당용역 수행능력",
                        QUANT_ITEM_MANAGEMENT,
                        "경영상태(신용평가등급)",
                        Decimal("20"),
                        kind=QUANT_LIMIT_KIND_CREDIT_GRADE,
                    ),
                    _qi(
                        QUANT_SECTION_1,
                        "해당용역 수행능력",
                        QUANT_ITEM_AFTER_SERVICE,
                        "사후관리(A/S)",
                        Decimal("10"),
                    ),
                    _reputation_item(QUANT_SECTION_1, "해당용역 수행능력"),
                    _price_item(QUANT_SECTION_2, Decimal("70")),
                    _disqualification_item(QUANT_SECTION_3),
                ),
            ),
        ),
    )


def _attachment_9_table() -> QuantScoreTable:
    """별표 9 수요기관 지정형. 기본평가·선택평가와 입찰가격 60~70 범위 구조입니다.

    원문이 범위로 표기하므로 limit 은 상한, limit_min 은 하한입니다. 항목 상한을 모두
    더하면 165 이지만 합계 100 은 수요기관이 범위 안에서 정하므로, 별표 1~5의2 처럼
    항목 합으로 검증하지 않습니다(total_is_fixed=False).
    """
    return QuantScoreTable(
        attachment="별표 9",
        table_name="수요기관 지정형 적격심사",
        source=_QUANT_SRC_ATTACH,
        note=_QUANT_NOTE_RANGE_TOTAL,
        bands=(
            _band(
                QUANT_BAND_SINGLE,
                (
                    _qi(
                        QUANT_SECTION_1,
                        "해당용역 수행능력 기본평가항목",
                        QUANT_ITEM_MANAGEMENT,
                        "경영상태(신용평가등급)",
                        Decimal("30"),
                        kind=QUANT_LIMIT_KIND_CREDIT_GRADE,
                        limit_min=Decimal("10"),
                        note=_QUANT_NOTE_RANGE,
                    ),
                    _reputation_item(QUANT_SECTION_1, "해당용역 수행능력 기본평가항목"),
                    _qi(
                        "선택평가항목",
                        "선택평가항목",
                        QUANT_ITEM_PERFORMANCE,
                        "이행실적",
                        Decimal("30"),
                        kind=QUANT_LIMIT_KIND_RANGE,
                        note=_QUANT_NOTE_RANGE,
                    ),
                    _qi(
                        "선택평가항목",
                        "선택평가항목",
                        QUANT_ITEM_TECHNICAL,
                        "기술능력 가. 기술인력 보유상황",
                        Decimal("10"),
                        kind=QUANT_LIMIT_KIND_RANGE,
                        note=_QUANT_NOTE_RANGE,
                    ),
                    _qi(
                        "선택평가항목",
                        "선택평가항목",
                        QUANT_ITEM_TECHNICAL_CREDIT,
                        "기술능력 나. 기술신용평가등급",
                        Decimal("10"),
                        kind=QUANT_LIMIT_KIND_RANGE,
                        note=_QUANT_NOTE_RANGE,
                    ),
                    _qi(
                        "선택평가항목",
                        "선택평가항목",
                        QUANT_ITEM_AFTER_SERVICE,
                        "사후관리(A/S)",
                        Decimal("10"),
                        kind=QUANT_LIMIT_KIND_RANGE,
                        note=_QUANT_NOTE_RANGE,
                    ),
                    _qi(
                        "선택평가항목",
                        "선택평가항목",
                        QUANT_ITEM_OTHER_PERFORMANCE,
                        "기타 수행능력",
                        Decimal("5"),
                        kind=QUANT_LIMIT_KIND_RANGE,
                        note=_QUANT_NOTE_RANGE,
                    ),
                    _price_item(QUANT_SECTION_2, Decimal("70"), kind=QUANT_LIMIT_KIND_RANGE),
                    _disqualification_item(QUANT_SECTION_3),
                ),
                total_is_fixed=False,
            ),
        ),
    )


def _under_only(
    table: QuantScoreTable, *, attachment: str, table_name: str, note: str
) -> QuantScoreTable:
    """고시금액 미만 구간에만 존재하는 규칙의 배점표. 5억원 미만 구간 하나만 남깁니다.

    고시금액(용역 2.3억원)이 5억원 미만이므로 고시금액 미만 규칙은 항상 미만 구간입니다.
    """
    bands = tuple(band for band in table.bands if band.band_key == QUANT_BAND_UNDER_500M)
    return QuantScoreTable(
        attachment=attachment,
        table_name=table_name,
        source=table.source,
        bands=bands,
        note=note,
    )


_QUANT_NOTE_UNDER_ONLY = "고시금액(용역 2.3억원) 미만 구간 전용이라 5억원 미만 배점만 적용합니다."

# 규칙 ID 접미사(ATTACH_NN)로 별표 배점표를 찾습니다. 일반 띠(ATTACH_12~14)는 원문
# 별표 1~9 에 같은 이름이 없어 별표 귀속이 미확인이라 표를 선언하지 않습니다.
QUANT_SCORE_TABLES: dict[str, QuantScoreTable] = {
    "ATTACH_01": _attachment_2_table(),
    "ATTACH_02": _attachment_6_table(),
    "ATTACH_03": _attachment_5_table(),
    "ATTACH_04": _attachment_3_2_table(),
    "ATTACH_05": _attachment_3_table(),
    "ATTACH_06": _under_only(
        _attachment_1_table(),
        attachment="별표 1",
        table_name="학술연구용역 적격심사 (고시금액 미만)",
        note=_QUANT_NOTE_UNDER_ONLY,
    ),
    "ATTACH_07": _attachment_1_table(),
    "ATTACH_08": _under_only(
        _attachment_4_table(),
        attachment="별표 4",
        table_name="폐기물처리용역 적격심사 (고시금액 미만)",
        note=_QUANT_NOTE_UNDER_ONLY,
    ),
    "ATTACH_09": _attachment_4_table(),
    "ATTACH_10": _under_only(
        _attachment_5_2_table(),
        attachment="별표 5의2",
        table_name="화물 육상운송용역 적격심사 (고시금액 미만)",
        note=_QUANT_NOTE_UNDER_ONLY,
    ),
    "ATTACH_11": _attachment_5_2_table(),
    "ATTACH_15": _attachment_7_table(),
    "ATTACH_16": _attachment_8_table(),
    "ATTACH_17": _attachment_9_table(),
}

# 표준 별표 20종 벌 밖의 보조 규칙(같은 별표의 다른 띠)이 쓰는 배점표입니다. 표준 표
# 색인(QUANT_SCORE_TABLES)의 계약을 바꾸지 않도록 별도로 둡니다.
_SUPPLEMENTARY_QUANT_SCORE_TABLES: dict[str, QuantScoreTable] = {
    SW_NON_SME_NOTICE_ABOVE_RULES[0].rule_id: _attachment_3_table(),
    PASSENGER_NOTICE_ABOVE_RULES[0].rule_id: _attachment_5_table(),
}


_SRC_KECO_QUANT = (
    "한국환경공단 일반용역 적격심사 세부기준 [별표 2] 시설분야용역 배점표. 경영상태는 "
    "[별표 10], 신인도(+4.25 ~ -5.0)는 [별표 11]로 평가하며, 두 별표의 값은 2026-01-01 "
    "시행판(지침-554호) 기준입니다. [별표 10]은 2023-05-01 판과 값이 같고, 2023-05-01 "
    "판의 [별표 11]은 칸 대조를 하지 않았습니다."
)


def _keco_quant_band(
    band_key: str,
    band_label: str,
    upper_bound: Decimal | None,
    scored: tuple[tuple[str, str, str], ...],
    price_limit: str,
) -> QuantScoreBand:
    rows = (
        *((key, name, Decimal(limit), QUANT_LIMIT_KIND_SCORE) for key, name, limit in scored),
        (QUANT_ITEM_REPUTATION, "신인도", None, QUANT_LIMIT_KIND_REPUTATION),
        (QUANT_ITEM_PRICE, "입찰가격", Decimal(price_limit), QUANT_LIMIT_KIND_PRICE),
        (
            QUANT_ITEM_DISQUALIFICATION,
            "결격사유",
            Decimal("-20"),
            QUANT_LIMIT_KIND_DISQUALIFICATION,
        ),
    )
    return QuantScoreBand(
        band_key=band_key,
        band_label=band_label,
        total_limit=QUANT_FIXED_TOTAL_LIMIT,
        upper_bound=upper_bound,
        items=tuple(
            QuantScoreItem(
                section_no="",
                section_name=band_label,
                item_key=key,
                item_name=name,
                limit=limit,
                limit_kind=kind,
                source=_SRC_KECO_QUANT,
                note=None,
            )
            for key, name, limit, kind in rows
        ),
    )


# 생성 모듈(evaluation_quant_institution, YAML 명세 대상인 INSTITUTION_RULES 전용) 밖의
# 지목 인용 기관 규칙이 쓰는 배점표입니다.
_CITATION_INSTITUTION_QUANT_SCORE_TABLES: dict[str, QuantScoreTable] = {
    "SERVC_INST_KECO_20230501_ATTACH_02": QuantScoreTable(
        attachment="별표 2",
        table_name="한국환경공단 시설분야용역 적격심사 항목 및 배점한도",
        source=_SRC_KECO_QUANT,
        note=None,
        is_institution=True,
        bands=(
            _keco_quant_band(
                "under_500m",
                "추정가격 5억원 미만",
                Decimal("500000000"),
                (
                    (QUANT_ITEM_MANAGEMENT, "경영상태(신용평가등급)", "20"),
                    (QUANT_ITEM_LABOR_PLAN, "근로조건 이행계획의 적정성", "10"),
                ),
                "70",
            ),
            _keco_quant_band(
                "over_500m",
                "추정가격 5억원 이상",
                None,
                (
                    (QUANT_ITEM_PERFORMANCE, "이행실적", "20"),
                    (QUANT_ITEM_MANAGEMENT, "경영상태(신용평가등급)", "10"),
                    (QUANT_ITEM_LABOR_PLAN, "근로조건 이행계획의 적정성", "10"),
                ),
                "60",
            ),
        ),
    ),
}


def quant_score_table_for_rule(rule: EvaluationRule) -> QuantScoreTable | None:
    """규칙이 어느 별표인지에 따라 정량평가 배점표를 돌려줍니다.

    별표 귀속이 미확인인 규칙(일반 띠)은 표를 만들지 않고 None 을 돌려줍니다.
    기관 규칙(quant_basis=INSTITUTION)은 rule_id 로 기관 배점표를 찾습니다. LOCAL 시·도 규칙이나
    배점표가 확정되지 않은 기관 규칙(한국가스공사)처럼 기관 정량 배점표를 반영하지 않은 규칙은
    조달청 배점표를 잘못 적용하지 않도록 무조건 None 을 돌려줍니다.
    """
    if rule.quant_basis == QUANT_BASIS_INSTITUTION:
        # evaluation_quant_institution 은 이 모듈의 배점표 자료형을 쓰므로 모듈 최상단에서
        # 가져오면 순환 임포트가 됩니다. 조회 시점에 지연 임포트합니다.
        from src.app.services.evaluation_quant_institution import (
            INSTITUTION_QUANT_SCORE_TABLES,
        )
        from src.app.services.evaluation_quant_rest_area import REST_AREA_QUANT_SCORE_TABLES

        return (
            INSTITUTION_QUANT_SCORE_TABLES.get(rule.rule_id)
            or _CITATION_INSTITUTION_QUANT_SCORE_TABLES.get(rule.rule_id)
            or REST_AREA_QUANT_SCORE_TABLES.get(rule.rule_id)
        )
    if rule.quant_basis != QUANT_BASIS_REGISTRY:
        return None
    if rule.rule_id in _SUPPLEMENTARY_QUANT_SCORE_TABLES:
        # 표준 20종 벌 밖 보조 규칙도 원문 별표의 같은 배점표를 씁니다.
        return _SUPPLEMENTARY_QUANT_SCORE_TABLES[rule.rule_id]
    suffix = "_".join(rule.rule_id.rsplit("_", 2)[-2:])
    return QUANT_SCORE_TABLES.get(suffix)


def local_quant_score_table_for_rule(rule: EvaluationRule) -> QuantScoreTable | None:
    """시·도와 공고 지목 기관의 항목별 정량 배점표. 등록하지 않은 규칙은 None 입니다.

    quant_score_table_for_rule 은 이 규칙들에 항상 None 이라 총점 직접 입력 경로가 그대로이고,
    항목별 입력 경로만 이 함수를 씁니다.
    """
    # evaluation_quant_local 은 이 모듈의 자료형을 쓰므로 지연 임포트합니다.
    from src.app.services.evaluation_quant_institution_citation import (
        INSTITUTION_CITATION_QUANT_SCORE_TABLES,
    )
    from src.app.services.evaluation_quant_local import LOCAL_QUANT_SCORE_TABLES

    return LOCAL_QUANT_SCORE_TABLES.get(
        rule.rule_id
    ) or INSTITUTION_CITATION_QUANT_SCORE_TABLES.get(rule.rule_id)


def quant_band_scored_limit_total(band: QuantScoreBand) -> Decimal:
    """구간의 배점한도 합계. 신인도(가감분)와 결격사유(감점)는 산입하지 않습니다.

    원문 배점표는 신인도를 계·합계에 0으로 넣고 결격사유는 별도 심사번호로 분리합니다
    (docs/analysis/servc_pre_rules_2025_2026_tables_20260929.md:44,57). 두 항목을 빼고
    남은 배점한도를 더한 값이 별표 합계 100 과 같아야 합니다.
    """
    return sum(
        (
            item.limit
            for item in band.items
            if item.limit is not None and item.limit_kind not in QUANT_LIMIT_KIND_TOTAL_EXCLUDED
        ),
        Decimal("0"),
    )


@dataclass(frozen=True)
class QuantTotalAuditRow:
    """구간별 배점한도 합계 점검 한 줄.

    같은 별표를 고시금액 미만 전용 규칙과 공용 규칙이 함께 쓰므로(예: ATTACH_06·ATTACH_07)
    별표명만으로는 구간을 특정할 수 없습니다. table_key(규칙 ID 접미사)를 함께 갖습니다.
    """

    table_key: str
    attachment: str
    band_key: str
    scored_limit_total: Decimal
    total_limit: Decimal
    total_is_fixed: bool


def quant_score_tables_total_audit() -> tuple[QuantTotalAuditRow, ...]:
    """QUANT_SCORE_TABLES 의 모든 구간 합계를 신인도·결격사유 제외로 계산해 돌려줍니다."""
    return tuple(
        QuantTotalAuditRow(
            table_key=table_key,
            attachment=table.attachment,
            band_key=band.band_key,
            scored_limit_total=quant_band_scored_limit_total(band),
            total_limit=band.total_limit,
            total_is_fixed=band.total_is_fixed,
        )
        for table_key, table in QUANT_SCORE_TABLES.items()
        for band in table.bands
    )


def _select_institution_quant_band(
    table: QuantScoreTable,
    estimated_price: Decimal | int | float | str | None,
) -> tuple[QuantScoreBand | None, str | None]:
    """추정가격 상한(upper_bound)으로 기관 배점표 구간을 고릅니다.

    기관 배점표는 조달청 별표처럼 5억원 이상/미만 두 구간이 아니라 고시금액·2억·2.5억·
    10억·30억 등 기관 원문 구간을 씁니다. 각 구간에 원문 표기에서 옮긴 상한이 있으므로
    추정가격이 처음으로 상한 미만이 되는 구간을, 어느 상한에도 들지 않으면 상한 없는
    마지막 구간을 고릅니다. 구간이 하나면 추정가격과 무관하게 그 구간을 씁니다.
    """
    if len(table.bands) == 1:
        return table.bands[0], None
    price: Decimal | None = None
    try:
        price = Decimal(str(estimated_price)) if estimated_price not in (None, "") else None
        if price is not None and price <= 0:
            price = None
    except (ArithmeticError, TypeError, ValueError):
        price = None
    if price is None:
        return (
            None,
            "공고 추정가격이 없어 기관 배점표 구간을 정할 수 없습니다. 공고서의 추정가격을 확인하십시오.",
        )
    for band in table.bands:
        if band.upper_bound is not None and price < band.upper_bound:
            return band, None
    for band in table.bands:
        if band.upper_bound is None:
            return band, None
    return None, "추정가격에 대응하는 기관 배점표 구간이 없습니다."


def select_quant_band(
    table: QuantScoreTable,
    estimated_price: Decimal | int | float | str | None,
    method_name: str | None = None,
) -> tuple[QuantScoreBand | None, str | None]:
    """공식 기준인 추정가격 또는 낙찰방법명 표기로 5억원 구간을 고릅니다.

    구간이 하나면 추정가격과 무관하게 그 구간을 쓰고, 구간이 둘인데 추정가격을 읽을
    수 없으면 임의로 고르지 않고 사유와 함께 None 을 돌려줍니다. 기관 배점표
    (is_institution)는 기관 원문 추정가격 구간을 쓰므로 별도 판정을 씁니다.
    """
    if table.is_institution:
        return _select_institution_quant_band(table, estimated_price)
    if len(table.bands) == 1:
        return table.bands[0], None
    method_side = method_name_500m_side(method_name)
    price = None
    try:
        price = Decimal(str(estimated_price)) if estimated_price not in (None, "") else None
        if price is not None and price <= 0:
            price = None
    except (ArithmeticError, TypeError, ValueError):
        price = None
    price_side = None if price is None else price >= QUANT_ESTIMATED_PRICE_THRESHOLD
    if method_side is not None:
        note = None
        if price_side is not None and method_side != price_side:
            note = "낙찰방법명 구간과 추정가격의 정량평가 판정이 달라 낙찰방법명을 적용했습니다."
        band_key = QUANT_BAND_OVER_500M if method_side else QUANT_BAND_UNDER_500M
        return (
            next((band, note) for band in table.bands if band.band_key == band_key)
            if any(band.band_key == band_key for band in table.bands)
            else (None, "낙찰방법명 구간에 대응하는 배점표 구간이 없습니다.")
        )
    if price_side is None:
        return (
            None,
            "공고 추정가격이 없어 배점표 구간(추정가격 5억원 이상/미만)을 정할 수 없습니다. 공고서의 추정가격을 확인하십시오.",
        )
    band_key = QUANT_BAND_OVER_500M if price_side else QUANT_BAND_UNDER_500M
    for band in table.bands:
        if band.band_key == band_key:
            return band, None
    return None, "추정가격 구간에 대응하는 배점표 구간이 없습니다."


# -----------------------------------------------------------------------------
# 별표 10 경영상태(신용평가등급) 점수표
# -----------------------------------------------------------------------------


@dataclass(frozen=True)
class CreditGradeScore:
    """별표 10 신용평가등급 한 줄. 배점한도 20점 기준과 10점 기준을 함께 갖습니다."""

    grade_group: str
    grade_codes: tuple[str, ...]
    score_at_20: Decimal
    score_at_10: Decimal
    source: str = _QUANT_SRC_CREDIT


CREDIT_GRADE_SCORES: tuple[CreditGradeScore, ...] = (
    CreditGradeScore(
        "AAA ~ A-",
        ("AAA", "AA+", "AA0", "AA-", "A+", "A0", "A-"),
        Decimal("20"),
        Decimal("10"),
    ),
    CreditGradeScore("BBB+", ("BBB+",), Decimal("19.8"), Decimal("9.8")),
    CreditGradeScore("BBB0", ("BBB0", "BBB"), Decimal("19.6"), Decimal("9.6")),
    CreditGradeScore("BBB-", ("BBB-",), Decimal("19.4"), Decimal("9.4")),
    CreditGradeScore("BB+ ~ BB0", ("BB+", "BB0", "BB"), Decimal("19.2"), Decimal("9.2")),
    CreditGradeScore("BB-", ("BB-",), Decimal("19.0"), Decimal("9.0")),
    CreditGradeScore("B+ ~ B-", ("B+", "B0", "B-"), Decimal("18.8"), Decimal("8.8")),
    CreditGradeScore("CCC+ 이하", ("CCC+", "CCC", "CC", "C", "D"), Decimal("16.0"), Decimal("7.0")),
)


def _normalize_grade(text: str) -> str:
    """신용평가등급 비교용 정규화. 공백·물결을 제거하고 대문자로 맞춥니다."""
    return re.sub(r"[\s~]", "", text).upper()


def find_credit_grade(text: str | None) -> CreditGradeScore | None:
    """입력한 신용평가등급 표기를 별표 10 등급군으로 정규화합니다. 없으면 None."""
    if not text:
        return None
    target = _normalize_grade(text)
    # 하이픈은 BBB- 와 BBB 를 가르므로 그대로 먼저 비교합니다. 일치가 없을 때만 하이픈을
    # 지우고 비교해 A, AA, B 같은 표기를 받습니다.
    for ignored in ("", "-"):
        key = target.replace(ignored, "")
        for grade in CREDIT_GRADE_SCORES:
            names = (grade.grade_group, *grade.grade_codes)
            if any(key == _normalize_grade(name).replace(ignored, "") for name in names):
                return grade
    return None


def credit_score_for_grade(text: str | None, limit: Decimal) -> Decimal | None:
    """신용평가등급과 배점한도 기준으로 별표 10 점수를 돌려줍니다.

    배점한도 20점 기준과 10점 기준을 구분합니다. 등급을 해석하지 못하면 None 입니다.
    """
    grade = find_credit_grade(text)
    if grade is None:
        return None
    return grade.score_at_20 if limit >= Decimal("20") else grade.score_at_10


# -----------------------------------------------------------------------------
# 별표 9 수요기관 지정형 경영상태 상대 감점
# -----------------------------------------------------------------------------


@dataclass(frozen=True)
class DemandAgencyCreditDeduction:
    """별표 9 전용 경영상태. 배점한도(만점) 기준 상대 감점입니다."""

    grade_group: str
    deduction: Decimal
    source: str = _QUANT_SRC_CREDIT


DEMAND_AGENCY_CREDIT_DEDUCTIONS: tuple[DemandAgencyCreditDeduction, ...] = (
    DemandAgencyCreditDeduction("AAA ~ A-", Decimal("0")),
    DemandAgencyCreditDeduction("BBB+", Decimal("0.2")),
    DemandAgencyCreditDeduction("BBB0", Decimal("0.4")),
    DemandAgencyCreditDeduction("BBB-", Decimal("0.6")),
    DemandAgencyCreditDeduction("BB+ ~ BB0", Decimal("0.8")),
    DemandAgencyCreditDeduction("BB-", Decimal("1.0")),
    DemandAgencyCreditDeduction("B+ ~ B-", Decimal("1.2")),
    DemandAgencyCreditDeduction("CCC+ 이하", Decimal("5.0")),
)


def demand_agency_credit_deduction(text: str | None) -> Decimal | None:
    """별표 9 경영상태 상대 감점. 등급을 해석하지 못하면 None."""
    grade = find_credit_grade(text)
    if grade is None:
        return None
    for row in DEMAND_AGENCY_CREDIT_DEDUCTIONS:
        if row.grade_group == grade.grade_group:
            return row.deduction
    return None


# -----------------------------------------------------------------------------
# 별표 11 신인도 가점·감점 항목
# -----------------------------------------------------------------------------

REPUTATION_OPTION_CHOICE = "choice"
REPUTATION_OPTION_RANGE = "range"

REPUTATION_MAX_BONUS = Decimal("4.25")
REPUTATION_MAX_PENALTY = Decimal("-5.0")
REPUTATION_INDUSTRIAL_ACCIDENT_MAX_BONUS = Decimal("3.0")
REPUTATION_ITEM_INDUSTRIAL_ACCIDENT = "industrial_accident"


@dataclass(frozen=True)
class ReputationItem:
    """별표 11 신인도 항목 한 줄.

    option_kind="choice" 면 options 가 선택 가능한 평점 목록이고, "range" 면
    options 가 (하한, 상한) 입니다. 감점 항목은 음수입니다.
    """

    item_code: str
    item_name: str
    option_kind: str
    options: tuple[Decimal, ...]
    source: str = _QUANT_SRC_REPUTATION
    note: str | None = None


REPUTATION_ITEMS: tuple[ReputationItem, ...] = (
    ReputationItem(
        "sme_support",
        "가. 중소기업 ① 중소기업 지원",
        REPUTATION_OPTION_CHOICE,
        (Decimal("1.5"), Decimal("1.0")),
    ),
    ReputationItem(
        "sme_consortium",
        "가. 중소기업 ② 공동수급체 구성 지원",
        REPUTATION_OPTION_CHOICE,
        (Decimal("1.0"), Decimal("0.5"), Decimal("1.5"), Decimal("0.75")),
    ),
    ReputationItem(
        "woman_company",
        "나. 약자기업 ① 여성기업 지원",
        REPUTATION_OPTION_CHOICE,
        (Decimal("0.75"), Decimal("0.5"), Decimal("0.25")),
    ),
    ReputationItem(
        "disabled_company",
        "나. 약자기업 ② 장애인기업 지원",
        REPUTATION_OPTION_CHOICE,
        (Decimal("1.5"),),
    ),
    ReputationItem(
        "job_creation",
        "다. 고용창출 ① 일자리창출 우수기업",
        REPUTATION_OPTION_RANGE,
        (Decimal("1.0"), Decimal("3.0")),
    ),
    ReputationItem(
        "youth_employment",
        "다. 고용창출 ② 청년고용 우수기업",
        REPUTATION_OPTION_CHOICE,
        (Decimal("1.75"), Decimal("1.5"), Decimal("1.0")),
    ),
    ReputationItem(
        "woman_employment",
        "다. 고용창출 ③ 여성고용 우수기업",
        REPUTATION_OPTION_CHOICE,
        (Decimal("1.75"), Decimal("1.5"), Decimal("1.0"), Decimal("2.0")),
    ),
    ReputationItem(
        "disabled_employment",
        "다. 고용창출 ④ 장애인고용 우수기업",
        REPUTATION_OPTION_CHOICE,
        (Decimal("2.0"), Decimal("1.5")),
    ),
    ReputationItem(
        "employment_type_a",
        "다. 고용창출 ⑤ 고용형태 등에 따른 지원 A",
        REPUTATION_OPTION_CHOICE,
        (Decimal("2.0"), Decimal("1.5"), Decimal("1.0"), Decimal("0.5"), Decimal("0")),
    ),
    ReputationItem(
        "employment_type_b",
        "다. 고용창출 ⑤ 고용형태 등에 따른 지원 B(정규직 전환)",
        REPUTATION_OPTION_CHOICE,
        (Decimal("1.5"),),
    ),
    ReputationItem(
        "employment_stability",
        "다. 고용창출 ⑥ 고용안정 우수기업",
        REPUTATION_OPTION_CHOICE,
        (Decimal("1.5"), Decimal("1.25"), Decimal("1.0")),
    ),
    ReputationItem("low_birth", "라. 저출생 대응", REPUTATION_OPTION_CHOICE, (Decimal("2.0"),)),
    ReputationItem(
        "policy_support", "마. 정책지원", REPUTATION_OPTION_RANGE, (Decimal("0"), Decimal("2.0"))
    ),
    ReputationItem(
        "delayed_delivery",
        "바. 불공정 계약행위 ① 납품지연",
        REPUTATION_OPTION_RANGE,
        (Decimal("-2.0"), Decimal("-0.25")),
    ),
    ReputationItem(
        "unfair_subcontract",
        "바. 불공정 계약행위 ② 불공정 하도급거래",
        REPUTATION_OPTION_CHOICE,
        (Decimal("-1.0"), Decimal("-2.0")),
    ),
    ReputationItem(
        "waste_mishandling",
        "바. 불공정 계약행위 ③ 폐기물부적정 처리",
        REPUTATION_OPTION_CHOICE,
        (Decimal("-1.0"), Decimal("-2.0"), Decimal("-3.0")),
    ),
    ReputationItem(
        "wage_arrears",
        "고용 관련 법령 위반 ① 체불사업주",
        REPUTATION_OPTION_CHOICE,
        (Decimal("-2.0"),),
    ),
    ReputationItem(
        "employment_improvement",
        "고용 관련 법령 위반 ② 고용개선조치 미이행",
        REPUTATION_OPTION_CHOICE,
        (Decimal("-2.0"),),
    ),
    ReputationItem(
        REPUTATION_ITEM_INDUSTRIAL_ACCIDENT,
        "산업안전 ① 산업재해발생",
        REPUTATION_OPTION_CHOICE,
        (Decimal("-3.0"),),
    ),
    ReputationItem(
        "safety_health",
        "산업안전 ② 안전보건(KOSHA-MS 인증)",
        REPUTATION_OPTION_CHOICE,
        (Decimal("1.0"),),
    ),
)

REPUTATION_ITEMS_BY_CODE: dict[str, ReputationItem] = {
    item.item_code: item for item in REPUTATION_ITEMS
}


def find_reputation_item(item_code: str) -> ReputationItem | None:
    return REPUTATION_ITEMS_BY_CODE.get(item_code)
