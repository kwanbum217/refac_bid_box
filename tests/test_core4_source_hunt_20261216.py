"""4개 업종 미확보 8건의 첨부 원문 조사(2026-12-16) 결과를 고정한다.

인용 문장은 .orca/evidence/core4_source_hunt/text/ 와
.orca/evidence/core4_source_hunt/fetch/ 에 저장한 추출 텍스트에서 그대로 옮겼고, 조사표와
출처는 docs/analysis/core4_source_hunt_20261216.md 에 있습니다.
"""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

KAOIF_NOTICE_DATE = date(2026, 11, 11)
# 재단법인 한국안광학산업진흥원 R26BK01811857 붙임 1 입찰공고문 쪽 3 과 붙임 3(대구광역시
# 일반용역 적격심사 세부기준 예규 제223호) 쪽 3·쪽 8 의 문장입니다.
KAOIF_NOTICE_TEXT = (
    "나. 낙찰자 결정은 입찰자중 예정가격이하로서 낙찰하한율(87.745%)이상 최저가격으로 "
    "입찰한자 순으로 대구광역시 일반용역 적격심사 세부기준(예규 제223호) 별표1의 추정가격 "
    "2억원 미만에 따라 심사하여 낙찰자를 결정합니다. "
    "참고: 자치법규정보시스템 -> 자치법규검색 -> 대구광역시 일반용역 적격심사 세부기준"
    "(2022. 09. 30.) "
    "제4조(평가기준 및 평가방법) 1. 단순노무 일반용역 적격심사 평가기준 : 별표 1 "
    "제8조(낙찰자 결정) 계약담당자는 예정가격 이하로서 최저가 입찰자부터 순서대로 심사한 "
    "결과 종합평점이 85점(소프트웨어용역 및 육상운송용역의 중소기업자간 경쟁대상은 88점, "
    "이하 적격통과점수라 한다) 이상인 자를 낙찰자로 결정한다."
)


def _match(text: str, notice_date: date | None) -> str | None:
    from src.app.services.evaluation_rules_institution import (
        match_institution_registry_rule_key,
    )

    return match_institution_registry_rule_key((text,), notice_date=notice_date)


def test_kaoif_notice_citation_yields_daegu_223_key() -> None:
    """공고문이 대구광역시 예규 제223호 별표 1 을 인쇄하면 그 판본 키를 준다."""
    from src.app.services.evaluation_rules_institution import KAOIF_DAEGU223_RULE_ID

    assert _match(KAOIF_NOTICE_TEXT, KAOIF_NOTICE_DATE) == KAOIF_DAEGU223_RULE_ID


def test_registered_bands_equal_daegu_223_annex_1() -> None:
    """선언한 배점한도·평점계수·기준비율·통과점수·하한율이 별표 1 인쇄값과 같다."""
    from src.app.services import evaluation_rules_institution as registry

    rules = [
        rule
        for rule in registry.CORE4_CITATION_INSTITUTION_RULES
        if rule.rule_id == registry.KAOIF_DAEGU223_RULE_ID
    ]
    assert len(rules) == 1
    rule = rules[0]
    assert rule.institution_name == "대구광역시"
    assert rule.effective_date == "2022-09-30"
    assert rule.superseded_date is None
    assert rule.lwlt_rate is not None
    assert str(rule.lwlt_rate) == "87.745"
    bands = [
        (
            None if band.upper_bound is None else str(band.upper_bound),
            str(band.max_price_score),
            str(band.multiplier),
            str(band.base_rate),
            str(band.lwlt_rate),
        )
        for band in rule.price_bands
    ]
    assert bands == [
        ("200000000", "70", "60", "0.88", "87.745"),
        (None, "60", "60", "0.88", "87.745"),
    ]
    thresholds = [
        (None if band.upper_bound is None else str(band.upper_bound), str(band.pass_threshold))
        for band in rule.threshold_bands
    ]
    assert thresholds == [("200000000", "85"), (None, "85")]


def test_daegu_238_edition_notice_gets_no_223_key() -> None:
    """예규 제238호를 인쇄한 공고에는 제223호 별표 1 배점표를 붙이지 않는다."""
    text = KAOIF_NOTICE_TEXT.replace("예규 제223호", "예규 제238호")
    assert "예규 제238호" in text
    assert _match(text, KAOIF_NOTICE_DATE) is None


def test_taejae_notice_naming_no_standard_stays_unmapped() -> None:
    """태재대학교 공고문은 적격심사 낙찰제와 하한율만 인쇄하고 기준명·별표가 없다."""
    text = (
        "바. 입찰 및 낙찰자 선정방법: 제한(총액)입찰, 적격심사 낙찰제 "
        "이 입찰의 예정가격은 기초금액의 +-2% 범위 내에서 생성되는 15개의 복수예비가격 중 "
        "추첨한 산술평균 가격으로 결정되며, 예정가격 이하로서 최저가격으로 입찰한자 순서대로 "
        "적격 여부를 심사하여 결정. (낙찰하한율 89.995%)"
    )
    assert _match(text, date(2026, 8, 13)) is None


def test_hanam_cyber_self_evaluation_stays_unmapped() -> None:
    """한양사이버대학교 견적 공고는 가격 50% + 업체평가 50% 자체 평가라 적격심사가 아니다."""
    text = (
        "바. 업체선정방법 : 가격평가(50%)+업체평가(50%)를 통해 최고 득점 업체와 계약예정 "
        "나. 입찰등록 업체에 대해서 가격평가와 업체평가를 실시하여 최고 득점 업체를 낙찰자로 "
        "결정 함"
    )
    assert _match(text, date(2026, 10, 21)) is None
    assert _match(text, date(2026, 11, 4)) is None


def test_geoje_police_lowest_price_stays_unmapped() -> None:
    """거제경찰서 공고문은 하한율 이상 최저가 낙찰이라 적격심사 기준이 없다."""
    text = (
        "7. 낙찰자 결정방법 나. 예정가격 이하로서 예정가격의 낙찰하한율(87.995%)이상으로 "
        "견적서를 제출한 자 중 최저가격으로 제출한 자를 낙찰자로 결정합니다."
    )
    assert _match(text, date(2026, 1, 16)) is None


def test_jinbo_notice_citing_jodalcheong_annex_stays_unmapped() -> None:
    """금호중앙중학교 공고문은 조달청 세부기준 별표 2 를 지목하므로 기관 규칙 대상이 아니다."""
    text = (
        "다. 적격심사 대상으로서 조달청 일반용역 적격심사 세부기준 이 적용됩니다. "
        "마. 본 입찰은 예정가격 이하로서 예정가격 대비 입찰금액이 87.995% 이상으로 입찰한 자 "
        "중에서 최저가 입찰자 순으로 적격심사하여 종합평점이 85점 이상인 자를 낙찰자로 "
        "결정합니다. "
        "사. 본 건 적격심사에 적용되는 세부기준은 다음과 같습니다. 1) 평가기준: 조달청 "
        "일반용역적격심사세부기준 제5조 제1항 제2호([별표2] 추정가격 5억원 미만의 "
        "시설분야용역)를 적용합니다."
    )
    assert _match(text, date(2026, 2, 6)) is None


def test_kwang_tech_notice_citing_jodalcheong_annex_stays_unmapped() -> None:
    """한국광기술원 공고문도 조달청 세부기준 별표 2 를 지목해 기관 규칙 대상이 아니다."""
    text = (
        "본 용역은 총액으로 견적을 제출하여야 하며, 적격심사에 의한 최저가낙찰제"
        "(낙찰하한율 89.995%)를 낙찰자로 적용합니다. 적격심사 세부기준 - 평가기준 : "
        "조달청일반용역적격심사세부기준(조달청공고 제2026-606호, 2026.12.4) 제5조 제1항 "
        "제2호(별표2 : 추정가격 5억원이상의 시설분야 용역)를 적용"
    )
    assert _match(text, date(2026, 12, 10)) is None


def test_daegu_223_source_copy_is_registered_in_manifest() -> None:
    """인용한 예규 제223호 원문 사본이 자격기준 원문 manifest 에 등록되어 있다."""
    manifest = json.loads(
        Path("data/sources/qualification/manifest.json").read_text(encoding="utf-8")
    )
    daegu = {
        entry["path"]: entry
        for entry in manifest["files"]
        if entry["path"].startswith("files/daegu/")
    }
    original = daegu[
        "files/daegu/560b82365946_대구광역시 일반용역 적격심사세부기준"
        "(대구광역시예규제223호_2022.9.30).pdf"
    ]
    assert original["doc_number"] == "제223호"
    assert original["effective_date"] == "2022-09-30"
    assert "files/daegu/a15ebda73ce5_byp1.txt" in daegu
    assert "files/daegu/036ab03c59cf_tbl1_daegu.txt" in daegu
