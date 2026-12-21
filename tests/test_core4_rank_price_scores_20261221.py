"""4개 업종 적격심사 순위별 가격점수 12건 화면 계산 지원 시험 (2026-12-21).

정본:
 - .orca/capsules/task_core4_rank_price_scores_20261221/capsule.yaml
 - docs/analysis/core4_rank_price_scores_20261221.md

조달청 키 SERVC_QUAL_POST_20260526_ATTACH_01 로 분류되는 주택관리공단 공고 7건은
공고문이 조달청 일반용역 적격심사 세부기준 [별표 2](시설분야)를 인용하므로 기관 자체
순위표 규칙이 덮어쓰지 않아야 합니다. 기관 키 SERVC_INST_KOHOM_20240411_RANK 공고 5건은
순위별 고정점수형이라 단일 금액을 만들지 않고, 화면에서 투찰 순위별 가격점수 표와
목표 총점에 필요한 최소 순위·가격점수를 계산할 수 있어야 합니다.
"""

from __future__ import annotations

from decimal import Decimal

PPS_RULE_ID = "SERVC_QUAL_POST_20260526_ATTACH_01"
KOHOM_RANK_RULE_ID = "SERVC_INST_KOHOM_20240411_RANK"

_PPS_NOTICES: tuple[dict[str, object], ...] = (
    {
        "bidNtceNo": "R26BK01907001",
        "bidNtceOrd": "000",
        "bidNtceNm": "2027년 럭키주거지원사업소외 3개단지 청소용역 (군주거시설)",
        "presmptPrce": "476453040",
        "bidNtceDt": "2026-12-15 18:33:39",
        "sucsfbidMthdNm": "적격심사제-시설분야용역 적격심사 추정가격 5억원 미만",
    },
    {
        "bidNtceNo": "R26BK01906926",
        "bidNtceOrd": "001",
        "bidNtceNm": "2027년 럭키주거지원사업소외 3개단지 경비용역",
        "presmptPrce": "150005550",
        "bidNtceDt": "2026-12-15 18:47:42",
        "sucsfbidMthdNm": "적격심사제-시설분야용역 적격심사 추정가격 5억원 미만",
    },
    {
        "bidNtceNo": "R26BK01907026",
        "bidNtceOrd": "000",
        "bidNtceNm": "2027년 럭키주거지원사업소외 3개단지 시설관리용역",
        "presmptPrce": "1938457300",
        "bidNtceDt": "2026-12-15 19:07:04",
        "sucsfbidMthdNm": "적격심사제-시설분야용역 적격심사 추정가격 5억원 이상",
    },
    {
        "bidNtceNo": "R26BK01907166",
        "bidNtceOrd": "000",
        "bidNtceNm": "2027년 럭키주거지원사업소외 3개단지 경비용역",
        "presmptPrce": "100401040",
        "bidNtceDt": "2026-12-15 20:28:43",
        "sucsfbidMthdNm": "적격심사제-시설분야용역 적격심사 추정가격 5억원 미만",
    },
    {
        "bidNtceNo": "R26BK01907080",
        "bidNtceOrd": "001",
        "bidNtceNm": "2027년 럭키주거지원사업소외 3개단지 청소용역",
        "presmptPrce": "204508800",
        "bidNtceDt": "2026-12-18 11:26:16",
        "sucsfbidMthdNm": "적격심사제-시설분야용역 적격심사 추정가격 5억원 미만",
    },
    {
        "bidNtceNo": "R26BK01907213",
        "bidNtceOrd": "001",
        "bidNtceNm": "2027년 럭키주거지원사업소외 3개단지 시설관리용역",
        "presmptPrce": "102254400",
        "bidNtceDt": "2026-12-18 11:28:57",
        "sucsfbidMthdNm": "적격심사제-시설분야용역 적격심사 추정가격 5억원 미만",
    },
    {
        "bidNtceNo": "R26BK01882807",
        "bidNtceOrd": "000",
        "bidNtceNm": "2027년 럭키주거지원사업소외 3개단지 청소용역",
        "presmptPrce": "166800000",
        "bidNtceDt": "2026-12-07 10:58:16",
        "sucsfbidMthdNm": "적격심사제-시설분야용역 적격심사 추정가격 5억원 미만",
    },
)

_RANK_NOTICES: tuple[dict[str, object], ...] = (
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


def _pps_raw(notice: dict[str, object]) -> dict[str, object]:
    raw: dict[str, object] = {
        "dminsttCd": "Z001428",
        "dminsttNm": "주택관리공단(주)",
        "ntceInsttCd": "Z001428",
        "ntceInsttNm": "주택관리공단(주)",
        "sucsfbidMthdCd": "낙030001",
        "sucsfbidMthdAppStd": "조달청 일반용역 적격심사 세부기준",
        "sucsfbidLwltRate": "89.995",
        "srvceDivNm": "일반용역",
        "cntrctCnclsMthdNm": "일반경쟁",
    }
    raw.update(notice)
    return raw


def _rank_raw(notice: dict[str, object]) -> dict[str, object]:
    raw: dict[str, object] = {
        "ntceInsttCd": notice["dminsttCd"],
        "ntceInsttNm": notice["dminsttNm"],
        "sucsfbidMthdCd": "낙030001",
        "sucsfbidMthdNm": "적격심사제-관리규정외 수기심사(총점입력)",
        "sucsfbidMthdAppStd": "관리규정외(기타)",
        "sucsfbidLwltRate": "89.995",
        "srvceDivNm": "일반용역",
        "cntrctCnclsMthdNm": "일반경쟁",
    }
    raw.update(notice)
    return raw


def test_pps_notices_keep_standard_facility_formula() -> None:
    """조달청 기준을 인용한 7건은 기관 순위표 규칙에 덮이지 않고 별표 2 산식을 쓴다."""
    from src.app.services.evaluation_rules import resolve_evaluation_rule_from_raw_data

    for notice in _PPS_NOTICES:
        raw = _pps_raw(notice)
        resolution = resolve_evaluation_rule_from_raw_data(
            category="Servc",
            raw_data=raw,
            institution_name_fallback=str(raw["dminsttNm"]),
            estimated_price=int(str(notice["presmptPrce"])),
        )
        assert resolution.is_blocked is False, notice["bidNtceNo"]
        assert resolution.block_reason_code is None, notice["bidNtceNo"]
        assert resolution.rule is not None, notice["bidNtceNo"]
        assert resolution.rule.rule_id == PPS_RULE_ID, notice["bidNtceNo"]
        assert resolution.rule.max_price_score_by_500m == (Decimal("70"), Decimal("60"))
        assert resolution.rule.multiplier == Decimal("5")
        assert resolution.rule.pass_threshold == Decimal("85")
        assert resolution.effective_lwlt_rate == Decimal("89.995")
        assert resolution.rule.price_rank_scores == ()


def test_pps_notices_are_calculable_on_screen() -> None:
    """7건은 화면 계산 가능 판정과 목록 계산 지원 자격을 받는다."""
    from src.app.models.bids import BidAnnouncement
    from src.app.services import bid_queries

    for notice in _PPS_NOTICES:
        raw = _pps_raw(notice)
        bid = BidAnnouncement(
            bid_ntce_no=str(notice["bidNtceNo"]),
            bid_ntce_ord=str(notice["bidNtceOrd"]),
            bid_ntce_nm=str(notice["bidNtceNm"]),
            dminstt_nm=str(raw["dminsttNm"]),
            category="Servc",
            presmpt_prce=int(str(notice["presmptPrce"])),
            raw_data=raw,
        )
        assert bid_queries.qualification_calculation_block(bid) is None, notice["bidNtceNo"]
        assert bid_queries.is_qualification_analyzable(bid) is True
        assert bid_queries.qualification_rank_price_guidance(bid) is None


def test_rank_notices_screen_calculation_support() -> None:
    """기관 순위표 5건은 화면 계산 지원으로 열리고 순위표와 결정 지원 자료가 있다."""
    from src.app.models.bids import BidAnnouncement
    from src.app.services import bid_queries

    for notice in _RANK_NOTICES:
        bid = BidAnnouncement(
            bid_ntce_no=str(notice["bidNtceNo"]),
            bid_ntce_ord=str(notice["bidNtceOrd"]),
            bid_ntce_nm=str(notice["bidNtceNm"]),
            dminstt_nm=str(notice["dminsttNm"]),
            category="Servc",
            presmpt_prce=int(str(notice["presmptPrce"])),
            raw_data=_rank_raw(notice),
        )
        assert (
            bid_queries.qualification_calculation_block(
                bid, method_reclass_rule_key=KOHOM_RANK_RULE_ID
            )
            is None
        ), notice["bidNtceNo"]
        assert (
            bid_queries.is_qualification_analyzable(bid, method_reclass_rule_key=KOHOM_RANK_RULE_ID)
            is True
        )
        guidance = bid_queries.qualification_rank_price_guidance(bid)
        assert guidance is not None
        assert guidance["rule_id"] == KOHOM_RANK_RULE_ID
        assert len(guidance["scores"]) == 6
        assert guidance["decision_support"]["no_threshold_note"]
        assert guidance["decision_support"]["input_note"]


def test_rank_decision_support_minimum_rank_and_score() -> None:
    """목표 총점에 필요한 최소 가격점수와 상위 순위 한계를 계산한다."""
    from src.app.services.evaluation_scoring import calculate_rank_price_decision_support

    support = calculate_rank_price_decision_support(
        [
            (1, Decimal("30.0")),
            (2, Decimal("27.0")),
            (3, Decimal("24.0")),
            (4, Decimal("21.0")),
            (5, Decimal("18.0")),
            (6, Decimal("15.0")),
        ],
        non_price_score=Decimal("60"),
        target_total=Decimal("85"),
    )
    assert support.required_price_score == Decimal("25")
    assert support.possible is True
    assert support.rank_limit == 2
    assert support.rank_limit_price_score == Decimal("27.0")
    assert support.rows[0].total_score == Decimal("90.0")
    assert support.rows[0].meets_target is True
    assert support.rows[2].total_score == Decimal("84.0")
    assert support.rows[2].meets_target is False

    all_ranks = calculate_rank_price_decision_support(
        [
            (1, Decimal("30.0")),
            (2, Decimal("27.0")),
            (3, Decimal("24.0")),
            (4, Decimal("21.0")),
            (5, Decimal("18.0")),
            (6, Decimal("15.0")),
        ],
        non_price_score=Decimal("70"),
        target_total=Decimal("80"),
    )
    assert all_ranks.required_price_score == Decimal("10")
    assert all_ranks.rank_limit == 6
    assert all_ranks.rank_limit_price_score == Decimal("15.0")

    impossible = calculate_rank_price_decision_support(
        [
            (1, Decimal("30.0")),
            (2, Decimal("27.0")),
            (3, Decimal("24.0")),
            (4, Decimal("21.0")),
            (5, Decimal("18.0")),
            (6, Decimal("15.0")),
        ],
        non_price_score=Decimal("50"),
        target_total=Decimal("90"),
    )
    assert impossible.required_price_score == Decimal("40")
    assert impossible.possible is False
    assert impossible.rank_limit is None
    assert impossible.rank_limit_price_score is None


def test_rank_decision_support_without_target_shows_table() -> None:
    """목표 총점이 없으면 순위별 가격점수와 내 비가격 점수 기준 총점만 보여 준다."""
    from src.app.services.evaluation_scoring import calculate_rank_price_decision_support

    support = calculate_rank_price_decision_support(
        [(1, Decimal("30.0")), (2, Decimal("27.0"))],
        non_price_score=Decimal("60"),
    )
    assert support.required_price_score is None
    assert support.possible is None
    assert support.rank_limit is None
    assert [row.total_score for row in support.rows] == [Decimal("90.0"), Decimal("87.0")]
    assert all(row.meets_target is None for row in support.rows)


def test_detail_template_renders_rank_decision_support() -> None:
    """상세 화면은 순위별 가격점수 표와 목표 총점 기준 최소 순위 계산 입력을 포함한다."""
    from pathlib import Path

    template = Path("src/app/templates/bids/detail.html").read_text(encoding="utf-8")
    assert 'id="rank-decision-support"' in template
    assert 'id="rank-non-price-score"' in template
    assert 'id="rank-target-total"' in template
    assert 'id="rank-decision-result"' in template
    assert "최소 순위" in template
    assert "추천 금액" in template
