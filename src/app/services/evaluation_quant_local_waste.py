"""경상북도 폐기물처리용역 적격심사의 정량평가 배점표.

값의 근거는 각 표의 source 에 적은 원문 파일(data/sources/qualification/files)입니다. 읽은 내용과
해석은 docs/analysis/quant_gb_waste_20261226.md 에 적습니다.
"""

from __future__ import annotations

from src.app.services.evaluation_quant_local_east import (
    _GB_MANAGEMENT_NOTE,
    _GB_REGION_NOTE,
    _GB_REPUTATION_NOTE,
    _GB_SIMPLE_GRADES,
    _band_items,
)
from src.app.services.evaluation_quant_local_rest import _SRC_GB_1559_COMMON
from src.app.services.evaluation_rules import LocalQuantScoreTable, local_quant_bands

_SRC_DIR = "data/sources/qualification/files"
_SRC_GB_WASTE_1568 = (
    f"{_SRC_DIR}/gb/f852af1f132b 별표 4 (예규 1568호, 개정 2020-11-30), {_SRC_GB_1559_COMMON}"
)
_SRC_GB_WASTE_1571 = (
    f"{_SRC_DIR}/gb/d6c1f8762125 별표 3, b8b235d864e7 별표 5, 6f9ba5dde4bc 별표 7, "
    "828d20a912ad 별표 6 (예규 1571호)"
)

_MANAGEMENT_NOTE = f"{_GB_MANAGEMENT_NOTE} 부도·파산 우려(재무위험)는 결격(-20점) 사유라 점수 입력에 넣지 않습니다."
_REPUTATION_NOTE = (
    f"{_GB_REPUTATION_NOTE} 폐기물 부적정 처리(별표 6 자목) 감점도 이 합계에 넣습니다."
)


def _performance_note(lowest: str, ladder: str) -> str:
    note = (
        "당해용역 기초금액 대비 최근 5년(창업·소기업·소상공인 7년) 동일용역 이행실적 "
        f"100%/70%/40%/{lowest} 이상: {ladder}점. 실적 평가기준은 공고를 확인하십시오."
    )
    if lowest != "0%":
        note += f" 원문은 {lowest} 미만의 점수를 정하지 않았습니다."
    return note


def _gb_waste(
    *, attachment: str, table_name: str, source: str, lowest: str
) -> LocalQuantScoreTable:
    """5억원 경계 두 열입니다. 별표 5 는 5억원 미만 10점, 이상 20점 열을 씁니다."""

    def column(performance: str, ladder: str, management: str, price: str):
        return _band_items(
            source=source,
            performance=(performance, _performance_note(lowest, ladder)),
            management=management,
            management_note=_MANAGEMENT_NOTE,
            region="4",
            region_note=_GB_REGION_NOTE,
            bonus="5",
            penalty="-5",
            reputation_note=_REPUTATION_NOTE,
            labor_note=None,
            price=price,
        )

    low = column("16", "16/14/12/10", "10", "70")
    high = column("26", "26/24/22/20", "20", "50")
    return LocalQuantScoreTable(
        attachment=attachment,
        table_name=table_name,
        source=source,
        bands=local_quant_bands((low, low, high, high)),
        is_institution=True,
        # 별표 5 의 10점·20점 열은 단순노무용역 표가 쓰는 값과 같습니다.
        grades=_GB_SIMPLE_GRADES,
        region_auto=False,
        ability_includes_region=False,
    )


REGION_TABLES: dict[str, LocalQuantScoreTable] = {
    "SERVC_LOCAL_GB_20241212_ATTACH_05": _gb_waste(
        attachment="별표 4",
        table_name="경상북도 폐기물처리용역 적격심사(예규 1568호)",
        source=_SRC_GB_WASTE_1568,
        lowest="10%",
    ),
    "SERVC_LOCAL_GB_20260108_ATTACH_03": _gb_waste(
        attachment="별표 3",
        table_name="경상북도 폐기물처리용역 적격심사",
        source=_SRC_GB_WASTE_1571,
        lowest="0%",
    ),
}
