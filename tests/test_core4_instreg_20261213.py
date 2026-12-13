"""4개 업종 인용 기준 3종 등록 시험 (2026-12-13).

정본:
 - .orca/capsules/task_core4_instreg_20261213/capsule.yaml
 - .orca/evidence/core4_rowsel_20261213.md 3절 G7, 4절 #15·#31·#97
 - docs/analysis/core4_instreg_20261213.md (등록 값과 원문 인용)

ROWSEL 조사가 미등록으로 남긴 기준 3종 가운데 원문으로 행이 확정된 2종을 기관 규칙으로
등록했습니다.
 (1) 서울주택도시개발공사 사옥 보안용역 적격심사 세부기준 별표 1 (공고 R26BK01345978)
 (2) 한국농어촌공사 일반용역 적격심사 세부기준 20251001판 별표 2 시설분야용역
     (공고 R26BK01585377)
 (3) 서울특별시 폐기물처리용역 적격심사 세부기준 별표1 (공고 R26BK01897527)은 등록하지
     않았습니다. 그 별표1 은 금액 4구간마다 폐기물처리용역과 생활폐기물 수집운반용역 두
     산식을 함께 인쇄해 업무명으로 행이 갈리는데, 판정 축에 업무명 판별이 없어 기준 수준
     키를 붙이면 다른 행에 걸리기 때문입니다(상세 docs/analysis/core4_instreg_20261213.md).
이 시험은 (1) 두 기준을 인용한 공고가 등록한 규칙 키를 받는지, (2) 기준 시행일 밖
공고일과 다른 별표를 인용한 문단에는 키를 주지 않는지, (3) 서울 폐기물처리용역 기준은
키를 주지 않는지, (4) 등록한 배점한도·평점계수·기준비율·통과점수·낙찰하한율·평탄 구간이
원문 값 그대로인지 확인합니다.

아래 공고 문단은 원문 추출본에서 옮긴 실제 인용문입니다. 새 심볼 import 는 시험 함수 안에서
합니다(기준 코드에서 수집 오류가 아니라 단언 실패가 되게 하기 위해서입니다).
"""

from __future__ import annotations

from datetime import date

SH_SECURITY = "SERVC_INST_SH_20260220_SECURITY"
KRC_20251001_FACILITY = "SERVC_INST_KRC_20251001_FACILITY"

# 원문 캐시 R26BK01345978 공고문[문단 19]과 첨부 세부기준 전문입니다.
_SH = (
    (
        "기타서류(SH전자공고 제2026-031호).Zip",
        "문단 19",
        "나. 본 용역은 적격심사 대상 용역으로서  ｢서울주택도시개발공사 사옥 보안용역 "
        "적격심사 세부기준｣〈별표1〉 ‘1. 추정가격 10억 원 미만 5억 원 이상인 용역’에 의해 "  # noqa: RUF001 - 원문 구두점
        "심사하고, 적격심사 대상자 중 예정가격 이하로서 낙찰하한율(87.745%) 이상 최저가격 "
        "입찰자부터 순서대로 적격심사 및 안전보건수준평가를 실시하여, 종합평점이 95점 이상, "
        "안전보건수준평가 결과 C등급(60점) 이상 얻은 자를 낙찰자로 결정하며, 이를 얻지 못하면 "
        "차순위 입찰자를 같은 방식으로 심사하여 결정합니다.",
    ),
    (
        "서울주택도시개발공사 사옥 보안용역 적격심사 세부기준.hwp",
        "문단 26",
        "제7조(낙찰자 결정) ① 계약담당자는 예정가격 이하로서 최저가로 입찰한 자 순으로 "
        "심사하여 종합평점이 95점이상인 자를 낙찰자로 결정한다.",
    ),
)
# 원문 캐시 R26BK01585377 과업지시서[쪽 1·3]입니다. 구판(20251001판) 적용 공고입니다.
_KRC = (
    (
        "과업지시서_종전부동산 및 청라지구 시설물관리,경비,청소 용역.hwp",
        "쪽 1",
        "한국농어촌공사 (용역)입찰 공고(긴급발주) 한국농어촌공사 토지개발사업단 공고 제2026-08호",
    ),
    (
        "과업지시서_종전부동산 및 청라지구 시설물관리,경비,청소 용역.hwp",
        "쪽 3",
        "① 우리공사 일반용역적격심사 세부기준(입찰공고일 현재용) 제4조 제1항 제2호의 "
        "[별표 2] 추정가격 5억원 미만에 의하여 평가합니다.",
    ),
    (
        "과업지시서_종전부동산 및 청라지구 시설물관리,경비,청소 용역.hwp",
        "쪽 3",
        "③ 예정가격이하로서 낙찰하한율 이상인 자를 대상으로 최저가격 입찰자 순으로 "
        "적격심사하여 종합평점이 85점 이상인자를 낙찰자로 결정합니다.",
    ),
)
# 원문 캐시 R26BK01897527 공고문. 서울특별시 폐기물처리용역 기준을 인용합니다.
_SEOUL_WASTE = (
    "적격심사는 「서울특별시 폐기물처리용역 적격심사 세부기준」 (별표1) 3. 추정가격 5억 원 "
    "미만 2억 원 이상인 용역(단순노무에 의한 용역)이 적용되며, 예정가격이하로서 "
    "낙찰하한율(87.745%)이상의 최저가로서 입찰자 순으로 적격심사하여 종합평점이 95점 이상인 "
    "자를 낙찰자로 결정합니다."
)


def _judge(segments: tuple[tuple[str, str, str], ...], notice_date: date | None):
    from src.app.services.method_reclass_rules import TextSegment, judge_notice_texts

    prepared = [TextSegment(file_name, location, text) for file_name, location, text in segments]
    return judge_notice_texts(prepared, notice_date=notice_date)


def _expect_rule_key(verdict, expected: str | None) -> None:
    """규칙 키를 비교합니다. gitleaks 의 key=value 오탐을 피하려고 변수로 받습니다."""
    assert verdict.rule_key == expected


def test_sh_security_notice_gets_registry_rule_key() -> None:
    """사옥 보안용역 공고가 자기 기준명과 별표1을 인용하면 신설 기관 키를 받는다."""
    verdict = _judge(_SH, date(2026, 2, 20))
    assert verdict.verdict == "qualification"
    _expect_rule_key(verdict, SH_SECURITY)


def test_sh_security_notice_before_edition_stays_unmapped() -> None:
    """공고일이 판본 효력 시작(2026-02-20)보다 앞서면 키를 주지 않는다."""
    verdict = _judge(_SH, date(2026, 1, 5))
    assert verdict.verdict == "qualification"
    _expect_rule_key(verdict, None)


def test_krc_facility_notice_gets_predecessor_rule_key() -> None:
    """농어촌공사 구판 시행 구간 공고가 [별표 2]를 인용하면 20251001판 키를 받는다."""
    verdict = _judge(_KRC, date(2026, 6, 16))
    assert verdict.verdict == "qualification"
    _expect_rule_key(verdict, KRC_20251001_FACILITY)


def test_krc_notice_after_predecessor_regime_stays_unmapped() -> None:
    """현행판(2026-06-24) 시행 이후 공고는 구판 키를 받지 않는다."""
    verdict = _judge(_KRC, date(2026, 7, 1))
    assert verdict.verdict == "qualification"
    _expect_rule_key(verdict, None)


def test_krc_notice_citing_other_annex_stays_unmapped() -> None:
    """같은 기준명을 인용해도 [별표 3]을 지목하면 시설분야(별표 2) 키를 주지 않는다."""
    verdict = _judge(
        (
            _KRC[0],
            (
                "과업지시서_종전부동산 및 청라지구 시설물관리,경비,청소 용역.hwp",
                "쪽 3",
                "① 우리공사 일반용역적격심사 세부기준(입찰공고일 현재용) 제4조 제1항 제3호의 "
                "[별표 3] 추정가격 5억원 미만에 의하여 평가합니다.",
            ),
            _KRC[2],
        ),
        date(2026, 6, 16),
    )
    assert verdict.verdict == "qualification"
    _expect_rule_key(verdict, None)


def _registry_key(text: str, notice_date: date | None) -> str | None:
    from src.app.services.evaluation_rules_institution import match_institution_registry_rule_key

    return match_institution_registry_rule_key((text,), notice_date=notice_date)


def test_seoul_waste_citation_stays_unregistered() -> None:
    """서울 폐기물처리용역 기준은 업무명으로 행이 갈려 기관 키를 주지 않는다.

    별표1 이 폐기물처리용역과 생활폐기물 수집운반용역 두 산식을 같은 구간에 인쇄하고,
    판정 축에 업무명 판별이 없어 기준 수준 키를 붙이면 다른 행에 걸립니다. 등록하지 않은
    상태를 고정해 두고, 행 판별이 생기면 이 시험을 등록 시험으로 바꿉니다.
    """
    assert _registry_key(_SEOUL_WASTE, date(2026, 12, 11)) is None


def _rule(rule_id: str):
    from src.app.services import evaluation_rules_institution as registry

    # 기관 규칙 선택(_select_institution_rule)과 화면 기준 이름 조회가 보는 벌입니다.
    # 기준 코드에도 있는 이름이라, 등록 전이면 아래 단언에서 길이 0 으로 떨어집니다.
    found = [
        rule
        for rule in registry.QUALIFICATION_STANDARD_INSTITUTION_RULES
        if rule.rule_id == rule_id
    ]
    assert len(found) == 1
    # 4개 업종 인용 기준 전용 벌에도 함께 실려야 합니다.
    assert rule_id in {
        rule.rule_id for rule in getattr(registry, "CORE4_CITATION_INSTITUTION_RULES", ())
    }
    return found[0]


def _band_values(rule) -> list[tuple[str, str, str, str, str | None, str | None, str | None]]:
    values = []
    for price, threshold in zip(rule.price_bands, rule.threshold_bands, strict=True):
        values.append(
            (
                str(price.max_price_score),
                str(price.multiplier),
                str(price.base_rate),
                str(threshold.pass_threshold),
                str(price.lwlt_rate) if price.lwlt_rate is not None else None,
                str(price.flat_ratio) if price.flat_ratio is not None else None,
                str(price.flat_score) if price.flat_score is not None else None,
            )
        )
    return values


def test_registered_band_values_match_source_documents() -> None:
    """등록한 배점한도·계수·기준비율·통과점수·낙찰하한율·평탄구간이 원문 값과 같다."""
    sh = _rule(SH_SECURITY)
    assert sh.effective_date == "2026-02-20"
    assert _band_values(sh) == [("50", "20", "0.88", "95", "87.745", "0.8825", "45")]
    krc = _rule(KRC_20251001_FACILITY)
    assert krc.effective_date == "2025-10-01"
    assert krc.superseded_date == "2026-06-24"
    assert _band_values(krc) == [
        ("70", "5", "0.91", "85", None, "0.94", "55"),
        ("60", "5", "0.91", "85", None, "0.94", "45"),
    ]
