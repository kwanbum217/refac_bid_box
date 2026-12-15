"""주택관리공단 적격심사 세부기준(용역·물품·잡수입) 2024.4 순위별 가격점수 규칙 시험 (2026-12-14).

정본:
 - .orca/capsules/task_dae887abb226/capsule.yaml
 - docs/analysis/core4_housing_rank_rule_20261214.md
 - docs/analysis/core4_inst_source_20261214.md 3.1·3.2절

공단 세부기준은 입찰가격(배점한도 30점)을 산식이 아니라 순위별 평점표로 인쇄합니다
(1순위 30.0 ~ 6순위 15.0). 통과점수와 낙찰하한율 문자열은 문서 전체에 0건이므로 값을
만들지 않고, 최고점자 선정·순위별 고정점수형으로 등록했습니다. 이 시험은
(1) 공고 5건이 새 기관 규칙 키와 차단 코드를 받는지, (2) 부산울산지사 코드가 같은
규칙에 붙는지, (3) 시행일 이전 공고와 다른 기관 수기심사 공고가 그대로인지,
(4) 규칙이 순위별 점수만 갖고 하한율·통과점수를 선언하지 못하는지, (5) 화면 안내가
하한율·통과 판정 대신 순위별 가격점수를 쓰는지 확인합니다.

새 심볼 import 는 시험 함수 안에서 합니다(기준 코드에서 수집 오류가 아니라 단언 실패가
되게 하기 위해서입니다).
"""

from __future__ import annotations

from datetime import date

KOHOM_RANK_RULE_ID = "SERVC_INST_KOHOM_20240411_RANK"
RANK_PRICE_BLOCK = "RANK_PRICE_SCORES"

# 나라장터 공고 5건의 원본 필드입니다(읽기 전용 DB 조회 값). 낙찰방법명은 모두
# "적격심사제-관리규정외 수기심사(총점입력)"이고 공고일은 2026-01-27·2026-11-05·2026-12-08 입니다.
_NOTICES: tuple[dict[str, object], ...] = (
    {
        "bidNtceNo": "R26BK01294956",
        "bidNtceOrd": "000",
        "bidNtceNm": "2군단 군 숙소 청소·경비 용역",
        "dminsttCd": "Z001428",
        "dminsttNm": "주택관리공단(주)",
        "presmptPrce": "818578040",
        "bidNtceDt": "2026-01-27 16:48:57",
    },
    {
        "bidNtceNo": "R26BK01295535",
        "bidNtceOrd": "000",
        "bidNtceNm": "3군단 주거지원센터 8개 지역 청소 용역",
        "dminsttCd": "Z001428",
        "dminsttNm": "주택관리공단(주)",
        "presmptPrce": "2295800100",
        "bidNtceDt": "2026-01-27 16:50:55",
    },
    {
        "bidNtceNo": "R26BK01812667",
        "bidNtceOrd": "000",
        "bidNtceNm": "2027년 종갓집공공실버주택 외 1개 단지 경비 용역 입찰 공고",
        "dminsttCd": "D305054",
        "dminsttNm": "주택관리공단(주)  부산울산지사",
        "presmptPrce": "450341500",
        "bidNtceDt": "2026-11-05 17:18:32",
    },
    {
        "bidNtceNo": "R26BK01812865",
        "bidNtceOrd": "000",
        "bidNtceNm": "2027년 종갓집공공실버주택 외 1개 단지 청소 용역 입찰 공고",
        "dminsttCd": "D305054",
        "dminsttNm": "주택관리공단(주)  부산울산지사",
        "presmptPrce": "231291360",
        "bidNtceDt": "2026-11-05 17:18:49",
    },
    {
        "bidNtceNo": "R26BK01888539",
        "bidNtceOrd": "000",
        "bidNtceNm": "36사단 통일아파트 청소용역 업체선정 입찰 재공고",
        "dminsttCd": "Z001428",
        "dminsttNm": "주택관리공단(주)",
        "presmptPrce": "446479200",
        "bidNtceDt": "2026-12-08 15:23:17",
    },
)

# 원문 첨부의 지목 문장과 【별표】 입찰가격 평점표입니다(공단 세부기준 2024.4, 추출본 인용).
_CITATION = (
    "「주택관리업자 및 사업자 선정지침」(국토교통부고시 제2024-196호, 2024.04.11.) "
    "[별표 6] 및 당사의 적격심사 세부기준에 따라 제출된 서류(적격심사 서류 포함)를 "
    "심사하여 적격업체를 낙찰자로 선정"
)
_RANK_TABLE = (
    "적격심사 세부기준 (용역ㆍ물품ㆍ잡수입) 2024. 4. "
    "【별표】 평가항목별 세부 배점기준 4. 입찰가격(30점) ▷ 입찰가격(배점한도 30점) "
    "유효한 입찰자 중 1순위 입찰자 30.0 2순위 입찰자 27.0 3순위 입찰자 24.0 "
    "4순위 입찰자 21.0 5순위 입찰자 18.0 6순위 입찰자 15.0 "
    "최저(고)가격 입찰자가 1순위이며 차 순위부터는 투찰금액이 낮은(높은) 순서대로 "
    "순위를 매겨 6순위까지 점수를 부여 한다."
)


def _raw(notice: dict[str, object]) -> dict[str, object]:
    """DB 원본 필드에 공고 공통 필드를 채운 raw_data 를 만듭니다."""
    raw = {
        "ntceInsttCd": notice["dminsttCd"],
        "ntceInsttNm": notice["dminsttNm"],
        "sucsfbidMthdCd": "낙030001",
        "sucsfbidMthdNm": "적격심사제-관리규정외 수기심사(총점입력)",
        "sucsfbidLwltRate": "89.995",
        "srvceDivNm": "일반용역",
        "cntrctCnclsMthdNm": "일반경쟁",
    }
    raw.update(notice)
    return raw


def _resolve(notice: dict[str, object]):
    from src.app.services.evaluation_rules import resolve_evaluation_rule_from_raw_data

    return resolve_evaluation_rule_from_raw_data(
        category="Servc",
        raw_data=_raw(notice),
        institution_name_fallback=str(notice["dminsttNm"]),
        estimated_price=int(str(notice["presmptPrce"])),
    )


def _expect_rule_id(rule, expected: str | None) -> None:
    """규칙 키를 비교합니다. gitleaks 의 key=value 오탐을 피하려고 변수로 받습니다."""
    assert (rule.rule_id if rule is not None else None) == expected


def test_housing_notices_get_rank_price_rule() -> None:
    """공고 5건이 새 기관 규칙 키와 순위별 가격점수 차단 코드를 받는다."""
    for notice in _NOTICES:
        result = _resolve(notice)
        _expect_rule_id(result.rule, KOHOM_RANK_RULE_ID)
        assert result.is_blocked is True
        assert result.block_reason_code == RANK_PRICE_BLOCK
        assert result.effective_lwlt_rate is None
        assert result.rule is not None
        assert result.rule.price_bands is None
        assert result.rule.pass_threshold is None
        assert result.rule.threshold_bands is None
        assert result.rule.lwlt_rate is None


def test_branch_office_code_matches_same_rule() -> None:
    """부산울산지사 코드(D305054)도 본청(Z001428)과 같은 규칙에 붙는다."""
    branch = _resolve(_NOTICES[2])
    _expect_rule_id(branch.rule, KOHOM_RANK_RULE_ID)
    assert branch.rule is not None
    assert branch.rule.institution_code == "Z001428"


def test_notice_before_effective_date_stays_manual() -> None:
    """시행일(2024-04-11) 이전 공고는 새 규칙을 받지 않고 종전 수기심사 차단을 유지한다."""
    notice = dict(_NOTICES[0])
    notice["bidNtceDt"] = "2024-04-10 10:00:00"
    result = _resolve(notice)
    assert result.is_blocked is True
    assert result.block_reason_code == "MANUAL_EVALUATION"
    _expect_rule_id(result.rule, None)


def test_other_manual_evaluation_notice_is_unchanged() -> None:
    """다른 기관의 같은 수기심사 낙찰방법명 공고는 종전처럼 수기심사로 차단한다."""
    notice = dict(_NOTICES[0])
    notice["dminsttCd"] = "Z999999"
    notice["dminsttNm"] = "가상기관"
    notice["bidNtceNm"] = "가상기관 청소 용역"
    result = _resolve(notice)
    assert result.is_blocked is True
    assert result.block_reason_code == "MANUAL_EVALUATION"
    _expect_rule_id(result.rule, None)


def test_rank_rule_declares_printed_scores_only() -> None:
    """규칙은 원문에 인쇄된 순위별 점수만 갖고 하한율·통과점수는 비어 있다."""
    from src.app.services import evaluation_rules_institution as registry

    rules = [
        rule
        for rule in registry.QUALIFICATION_STANDARD_INSTITUTION_RULES
        if rule.rule_id == KOHOM_RANK_RULE_ID
    ]
    assert len(rules) == 1
    rule = rules[0]
    assert rule.effective_date == "2024-04-11"
    assert rule.superseded_date is None
    assert rule.lwlt_rate is None
    assert rule.max_price_score is None
    assert rule.multiplier is None
    assert rule.pass_threshold is None
    assert rule.price_bands is None
    assert [(item.rank, str(item.score)) for item in rule.price_rank_scores] == [
        (1, "30.0"),
        (2, "27.0"),
        (3, "24.0"),
        (4, "21.0"),
        (5, "18.0"),
        (6, "15.0"),
    ]
    assert KOHOM_RANK_RULE_ID in {
        candidate.rule_id for candidate in registry.CORE4_CITATION_INSTITUTION_RULES
    }


def test_rank_rule_rejects_price_formula_and_threshold() -> None:
    """순위별 점수 규칙에 낙찰하한율·통과점수를 섞어 선언할 수 없다."""
    import dataclasses
    from decimal import Decimal

    from src.app.services import evaluation_rules_institution as registry

    rule = next(
        candidate
        for candidate in registry.QUALIFICATION_STANDARD_INSTITUTION_RULES
        if candidate.rule_id == KOHOM_RANK_RULE_ID
    )
    for field_name, value in (
        ("lwlt_rate", Decimal("89.995")),
        ("pass_threshold", Decimal("85")),
    ):
        try:
            dataclasses.replace(rule, **{field_name: value})
        except ValueError:
            continue
        raise AssertionError(f"순위별 가격점수 규칙이 {field_name} 선언을 허용했습니다.")


def _judge(segments: tuple[tuple[str, str, str], ...], notice_date: date | None):
    from src.app.services.method_reclass_rules import TextSegment, judge_notice_texts

    prepared = [TextSegment(file_name, location, text) for file_name, location, text in segments]
    return judge_notice_texts(prepared, notice_date=notice_date)


def test_judge_notice_texts_returns_rule_key_with_rank_table() -> None:
    """지목 문장과 순위표를 함께 실은 첨부는 새 기관 규칙 키를 받는다."""
    verdict = _judge(
        (
            (
                "01. 2027년 경비용역 입찰공고.hwp",
                "문단 9",
                f"주택관리공단(주) 입찰공고 {_CITATION}",
            ),
            ("적격심사 세부기준.hwp", "문단 254", _RANK_TABLE),
        ),
        date(2026, 11, 5),
    )
    assert verdict.verdict == "qualification"
    assert verdict.rule_key == KOHOM_RANK_RULE_ID


def test_citation_sentence_alone_stays_unmapped() -> None:
    """지목 문장 한 줄만 있는 발췌문에는 키를 주지 않는다(순위표·기관명 확인 필요)."""
    verdict = _judge((("계약서 및 지침서.hwp", "문단 15", _CITATION),), date(2026, 1, 27))
    assert verdict.verdict == "qualification"
    assert verdict.rule_key is None


def test_detail_badge_and_guidance_use_rank_scores() -> None:
    """상세 화면 안내는 차단 사유를 순위별 가격점수로 바꾸고 하한율·통과 판정을 보이지 않는다."""
    from src.app.models.bids import BidAnnouncement
    from src.app.services import bid_queries

    notice = _NOTICES[0]
    bid = BidAnnouncement(
        bid_ntce_no=str(notice["bidNtceNo"]),
        bid_ntce_ord="000",
        bid_ntce_nm=str(notice["bidNtceNm"]),
        dminstt_nm=str(notice["dminsttNm"]),
        category="Servc",
        presmpt_prce=int(str(notice["presmptPrce"])),
        raw_data=_raw(notice),
    )
    assert bid_queries.qualification_calculation_block(bid) == RANK_PRICE_BLOCK
    assert "순위별" in bid_queries.qualification_block_text(RANK_PRICE_BLOCK)
    guidance = bid_queries.qualification_rank_price_guidance(bid)
    assert guidance is not None
    assert guidance["award_basis"] == "최고점자 선정"
    assert guidance["no_threshold_note"] == "통과점수·낙찰하한율 없음"
    assert guidance["scores"] == [
        {"rank": 1, "score": "30.0"},
        {"rank": 2, "score": "27.0"},
        {"rank": 3, "score": "24.0"},
        {"rank": 4, "score": "21.0"},
        {"rank": 5, "score": "18.0"},
        {"rank": 6, "score": "15.0"},
    ]
    # 통상 공고는 순위별 안내가 없다.
    other = BidAnnouncement(
        bid_ntce_no="EVAL-RANK-OTHER-001",
        bid_ntce_ord="000",
        bid_ntce_nm="일반 청소 용역",
        dminstt_nm="가상기관",
        category="Servc",
        presmpt_prce=100_000_000,
        raw_data={
            "sucsfbidMthdCd": "낙030001",
            "sucsfbidMthdNm": "적격심사제",
            "dminsttCd": "Z999999",
            "dminsttNm": "가상기관",
        },
    )
    assert bid_queries.qualification_rank_price_guidance(other) is None
