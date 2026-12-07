"""국방부 기술용역·산림청 산림사업 자체 적격심사 기준 등록 시험.

정본:
 - .orca/capsules/task_df18f25b8cb6/capsule.yaml
 - data/sources/qualification/files/mnd_tech/
   4646c4587376_「기술용역 적격심사기준에 관한 훈령」 전문.pdf
   (국방부훈령 제3177호, 2026-06-22 시행)
 - data/sources/qualification/files/forest/
   a3501201b0c2_산림청_산림사업_적격심사_세부기준_예규제728호_본문.html
   (산림청예규 제728호, 2025-12-01 시행) 및 별표 1~5 평가기준 PDF

규칙 키:
 - SERVC_INST_MND_20260622_TECH
 - SERVC_INST_KFS_20251201_FOREST

두 규칙의 구간별 배점한도(B)·평점계수(k)·기준비율·통과점수(T)·낙찰하한율과, 공고
첨부 문구가 그 규칙 키로 판정되는지를 함께 확인합니다. 대상 공고의 낙찰방법명은
'적격심사제-관리규정외 수기심사(총점입력)'라 기관 규칙 선택 전에 차단되므로, 기관
축과 금액 구간 선택은 일반 적격심사 낙찰방법명으로 확인합니다.
"""

from __future__ import annotations

from decimal import Decimal

MND_RULE_ID = "SERVC_INST_MND_20260622_TECH"
FOREST_RULE_ID = "SERVC_INST_KFS_20251201_FOREST"
METHOD = "일반용역"


def _resolve(institution_code: str, institution_name: str, title: str, price: str, date: str):
    from src.app.services.evaluation_rules import resolve_evaluation_rule_from_raw_data

    raw = {
        "dminsttCd": institution_code,
        "dminsttNm": institution_name,
        "ntceInsttCd": institution_code,
        "ntceInsttNm": institution_name,
        "sucsfbidMthdNm": METHOD,
        "bidNtceNm": title,
        "bidNtceDt": date,
    }
    return resolve_evaluation_rule_from_raw_data(
        category="Servc",
        raw_data=raw,
        estimated_price=Decimal(price),
    )


def _params(result, price: str):
    from src.app.services.evaluation_rules import resolve_score_params

    resolution = resolve_score_params(result.rule, Decimal(price), None, METHOD)
    return resolution


def _mnd(price: str, date: str = "2026-07-06"):
    return _resolve(
        "ZD00098", "육군항공사령부", "00부대 차량정비고 신축 등 3건 설계용역", price, date
    )


def _forest(price: str, date: str = "2026-07-01"):
    return _resolve(
        "1400453",
        "산림청 남부지방산림청",
        "2026년 산림유역관리사업 실시설계 용역(기번3)",
        price,
        date,
    )


def test_mnd_rule_is_selected_and_bands_follow_source() -> None:
    """국방부 기술용역 훈령 별표 1 의 금액 3구간을 원문 값으로 계산한다."""
    cases = (
        ("100000000", "70", "4", "95", "86.745", "0.8925", "65"),
        ("499999999", "70", "4", "95", "86.745", "0.8925", "65"),
        ("500000000", "50", "2", "95", "85.495", "0.905", "45"),
        ("999999999", "50", "2", "95", "85.495", "0.905", "45"),
        ("1000000000", "30", "1", "90", "77.995", None, None),
        ("5000000000", "30", "1", "90", "77.995", None, None),
    )
    for price, b, k, t, lwlt, flat_ratio, flat_score in cases:
        result = _mnd(price)
        assert not result.is_blocked, result.block_reason_message
        assert result.rule is not None
        assert result.rule.rule_id == MND_RULE_ID, price
        assert result.rule.institution_name == "국방부"
        assert result.rule.effective_date == "2026-06-22"
        resolution = _params(result, price)
        assert resolution.max_price_score == Decimal(b), price
        assert resolution.multiplier == Decimal(k), price
        assert resolution.pass_threshold == Decimal(t), price
        assert resolution.base_rate == Decimal("0.88"), price
        assert resolution.flat_ratio == (Decimal(flat_ratio) if flat_ratio is not None else None), (
            price
        )
        assert resolution.flat_score == (Decimal(flat_score) if flat_score is not None else None), (
            price
        )
        assert result.effective_lwlt_rate == Decimal(lwlt), price


def test_mnd_rule_applies_only_from_its_effective_date() -> None:
    """제2987호 판 원문을 확보하지 못해 제3177호 시행일 이전 공고에는 적용하지 않는다."""
    before = _mnd("100000000", date="2026-06-21")
    on_day = _mnd("100000000", date="2026-06-22")
    assert before.rule is None or before.rule.rule_id != MND_RULE_ID
    assert on_day.rule is not None
    assert on_day.rule.rule_id == MND_RULE_ID


def test_mnd_unit_axis_covers_registered_demand_institutions() -> None:
    """읽기 전용 DB 조회로 확인한 수요기관 코드와 국방부 본청 이름이 기관 축에 걸린다."""
    from src.app.services.evaluation_rules import INSTITUTION_RULE_EXACT_CODES

    codes = INSTITUTION_RULE_EXACT_CODES[MND_RULE_ID]
    assert {"ZD00303", "ZD00098", "1290453", "ZZ00234"} <= codes

    by_code = _resolve(
        "ZD00303",
        "국방부 국군재정관리단",
        "00부대 설계용역",
        "4600000000",
        "2026-10-01",
    )
    assert by_code.rule is not None
    assert by_code.rule.rule_id == MND_RULE_ID

    by_name = _resolve(
        "",
        "국방부",
        "00부대 설계용역",
        "4600000000",
        "2026-10-01",
    )
    assert by_name.rule is not None
    assert by_name.rule.rule_id == MND_RULE_ID


def test_forest_rule_is_selected_and_bands_follow_source() -> None:
    """산림청예규 제728호 별표 1~5 의 금액 5구간을 원문 값으로 계산한다."""
    cases = (
        ("50000000", "90", "20", "87.745", "0.8825", "85"),
        ("99999999", "90", "20", "87.745", "0.8825", "85"),
        ("100000000", "90", "20", "87.745", "0.8825", "85"),
        ("299999999", "90", "20", "87.745", "0.8825", "85"),
        ("300000000", "80", "20", "87.745", "0.8825", "75"),
        ("999999999", "80", "20", "87.745", "0.8825", "75"),
        ("1000000000", "70", "4", "86.745", "0.8925", "65"),
        ("4999999999", "70", "4", "86.745", "0.8925", "65"),
        ("5000000000", "50", "2", "85.495", "0.905", "45"),
        ("20000000000", "50", "2", "85.495", "0.905", "45"),
    )
    for price, b, k, lwlt, flat_ratio, flat_score in cases:
        result = _forest(price)
        assert not result.is_blocked, result.block_reason_message
        assert result.rule is not None
        assert result.rule.rule_id == FOREST_RULE_ID, price
        assert result.rule.institution_name == "산림청"
        assert result.rule.effective_date == "2025-12-01"
        resolution = _params(result, price)
        assert resolution.max_price_score == Decimal(b), price
        assert resolution.multiplier == Decimal(k), price
        assert resolution.pass_threshold == Decimal("95"), price
        assert resolution.base_rate == Decimal("0.88"), price
        assert resolution.flat_ratio == Decimal(flat_ratio), price
        assert resolution.flat_score == Decimal(flat_score), price
        assert result.effective_lwlt_rate == Decimal(lwlt), price


def test_forest_rule_covers_subordinate_forest_offices() -> None:
    """지방산림청·국유림관리소 이름도 '산림청 ' 접두로 기관 축에 걸린다."""
    result = _resolve(
        "1400573",
        "산림청 국립산림품종관리센터",
        "2026년 산림유역관리사업 실시설계 용역",
        "200000000",
        "2026-07-01",
    )
    assert result.rule is not None
    assert result.rule.rule_id == FOREST_RULE_ID


def test_mnd_attachment_quote_maps_to_new_rule_key() -> None:
    """공고문이 인용한 국방부 기술용역 훈령 문구가 새 규칙 키로 판정된다."""
    from src.app.services.method_reclass_rules import TextSegment, judge_notice_texts

    verdict = judge_notice_texts(
        [
            TextSegment(
                "입찰공고문.pdf",
                "쪽 1",
                "본 용역은 적격심사 대상용역이며 '국방부 기술용역적격심사기준에 관한 훈령'을 "
                "적용하니, 해당 훈령을 확인하고 입찰에 참여하기 바랍니다. 예정가격 이하로서 "
                "최저가격으로 입찰한 자 순으로 심사한 결과 종합평점 95점 이상일 경우 낙찰자를 "
                "결정합니다.",
            )
        ]
    )
    assert verdict.verdict == "qualification"
    assert verdict.rule_key == MND_RULE_ID


def test_forest_attachment_quote_maps_to_new_rule_key() -> None:
    """산림사업 적격심사 세부기준 인용 문장이 새 규칙 키로 판정된다."""
    from src.app.services.method_reclass_rules import TextSegment, judge_notice_texts

    verdict = judge_notice_texts(
        [
            TextSegment(
                "입찰공고문.pdf",
                "쪽 1",
                "본 입찰은 '산림청 산림사업 적격심사 세부기준'에 따른 적격심사 대상이며, "
                "종합평점이 95점 이상인 자를 낙찰자로 결정합니다.",
            )
        ]
    )
    assert verdict.verdict == "qualification"
    assert verdict.rule_key == FOREST_RULE_ID


def test_forest_standard_maps_even_when_decision_is_in_another_paragraph() -> None:
    """기준 인용 문단과 낙찰자 결정 문단이 떨어져 있어도 문서 단위로 규칙 키를 찾는다."""
    from src.app.services.method_reclass_rules import TextSegment, judge_notice_texts

    verdict = judge_notice_texts(
        [
            TextSegment(
                "공고문.pdf",
                "쪽 1",
                "평가기준은 '산림청 산림사업 적격심사 세부기준'에 따라 적격심사를 실시합니다.",
            ),
            TextSegment(
                "공고문.pdf",
                "쪽 2",
                "종합평점이 95점 이상인 자를 낙찰자로 결정합니다.",
            ),
        ]
    )
    assert verdict.verdict == "qualification"
    assert verdict.rule_key == FOREST_RULE_ID


def test_generic_standard_without_institution_name_stays_unmapped() -> None:
    """기관 이름이 없는 일반 적격심사 문구는 새 키로 추정하지 않는다."""
    from src.app.services.method_reclass_rules import TextSegment, judge_notice_texts

    verdict = judge_notice_texts(
        [
            TextSegment(
                "입찰공고문.pdf",
                "쪽 1",
                "당사 자체 적격심사 기준에 의한 종합평점이 90점 이상인 자를 낙찰자로 결정한다.",
            )
        ]
    )
    assert verdict.verdict == "qualification"
    assert verdict.rule_key is None


def test_existing_ce_quality_rule_is_unchanged() -> None:
    """기존 국토교통부 건설엔지니어링 규칙의 선택과 구간 값이 그대로다."""
    from src.app.services.evaluation_rules import resolve_evaluation_rule_from_raw_data

    raw = {
        "dminsttCd": "1613000",
        "dminsttNm": "국토교통부",
        "ntceInsttCd": "1613000",
        "ntceInsttNm": "국토교통부",
        "sucsfbidMthdNm": METHOD,
        "bidNtceNm": "건설엔지니어링 기본 및 실시설계 용역",
        "bidNtceDt": "2026-07-01",
    }
    result = resolve_evaluation_rule_from_raw_data(
        category="Servc",
        raw_data=raw,
        estimated_price=Decimal("1000000000"),
    )
    assert result.rule is not None
    assert result.rule.rule_id == "SERVC_INST_MOLIT_20260605_CE_QUAL"
    assert result.effective_lwlt_rate is None
    band = result.rule.price_bands[0]
    assert band.max_price_score == Decimal("70")
    assert band.multiplier == Decimal("20")
    assert band.flat_ratio == Decimal("0.9025")
    assert band.flat_score == Decimal("65")
