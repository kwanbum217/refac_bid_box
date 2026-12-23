"""2026-12-23 재분류 판정 필터 수정 회귀 시험.

적격심사 기준명 인용만으로 비적격으로 뒤집히던 P1_lock 필터를 되돌리고,
D3 보류 문서 규칙이 서약서·결격사유·법령 인용·유찰 시 수의시담 같은 약한
문장으로 비적격을 확정하지 않게 좁힌다. 상세 화면은 운영 RULE_VERSION 행만
읽는다.
"""

from __future__ import annotations

from datetime import timedelta

import pytest


def _judge(file_name: str, text: str):
    from src.app.services.method_reclass_rules import TextSegment, judge_notice_texts

    return judge_notice_texts([TextSegment(file_name=file_name, location="본문 1", text=text)])


def test_standard_citation_keeps_qualification_even_with_price_only_sentence() -> None:
    from src.app.services.method_reclass_rules import TextSegment, judge_notice_texts

    verdict = judge_notice_texts(
        [
            TextSegment(
                file_name="입찰공고문.hwpx",
                location="문단 70",
                text=(
                    "라. 낙찰자 결정은「국가를 당사자로 하는 계약에 관한 법률 시행령」제42조 및 "
                    "「기술용역 적격심사 및 협상에 의한 낙찰자 결정기준(환경부훈령 제1565호, "
                    "2022.9.6.)」에 따릅니다."
                ),
            ),
            TextSegment(
                file_name="입찰공고문.hwpx",
                location="문단 71",
                text=(
                    "- 동일가격의 전자입찰자가 2인 이상인 경우는 「국가를 당사자로 하는 계약에 "
                    "관한 법률 시행령」제47조의 낙찰자 결정방법을 따르며, 추첨은 시스템에 의한 "
                    "자동추첨방식으로 진행합니다."
                ),
            ),
        ]
    )
    assert verdict.verdict == "qualification"


@pytest.mark.parametrize(
    ("file_name", "text"),
    [
        (
            "용역개요.hwp",
            "입찰, 낙찰, 수의 시담, 계약체결 등과 관련하여 금품을 제공하지 않겠습니다.",
        ),
        (
            "공고문.hwp",
            "지방자치단체 수의계약 운영요령에 규정한 결격사유에 해당하지 않습니다.",
        ),
        (
            "공고문.hwp",
            "계약 담당자는 제25조(수의계약에 의할 수 있는 경우)에 따라 계약할 수 있다.",
        ),
        (
            "공고문.hwp",
            "재입찰에서도 낙찰자가 결정되지 아니할 경우 최저가 투찰자 순으로 "
            "수의 시담하여 낙찰자를 결정할 수 있다.",
        ),
        (
            "용역개요.hwp",
            "제출서류: 6. 서울특별시교육청 수의계약 통합서약서 1부(서식 붙임)",
        ),
        (
            "퇴직자영입현황확인서(양식).hwp",
            "상기 수의계약 건과 관련하여 당사는 퇴직자 영입현황을 확인합니다.",
        ),
    ],
)
def test_weak_method_citations_stay_undetermined(file_name: str, text: str) -> None:
    verdict = _judge(file_name, text)
    assert verdict.verdict == "undetermined"


@pytest.mark.parametrize(
    ("file_name", "text", "rule_id"),
    [
        (
            "공고서.hwp",
            "○ 입찰방법 : 수의계약\n○ 수의계약 사유 : 국가계약법 시행령 제26조 제1항 제5호 가목",
            "D3_other_method_private_contract",
        ),
        (
            "공고문.hwp",
            '○ 입찰방법 : "2단계 경쟁(규격-가격 분리 동시입찰)"로 규격과 가격입찰서를 '
            "동시에 제출합니다.",
            "D3_other_method_two_stage",
        ),
        (
            "공고문.hwp",
            "○ 입찰방법 : 카탈로그계약\n○ 적용 대상: 디지털서비스",
            "D3_other_method_catalog_contract",
        ),
        (
            "과업지시서.hwp",
            "「지적확정측량 업무수행자 선정 심사표」에 의거 심사에 따른 평가점수 평점이 "
            "고득점자 순으로 지적확정측량 업무수행자 선정",
            "D3_other_method_high_score",
        ),
    ],
)
def test_explicit_method_field_or_direct_selection_stays_negative(
    file_name: str, text: str, rule_id: str
) -> None:
    verdict = _judge(file_name, text)
    assert verdict.verdict == "not_qualification"
    assert verdict.rule_id == rule_id


def test_notice_title_private_contract_stays_negative() -> None:
    verdict = _judge(
        "공고서.hwp",
        "용역 수의(소액)계약 전자시담 안내 공고서\n전자시담 및 계약 방식 안내",
    )
    assert verdict.verdict == "not_qualification"
    assert verdict.rule_id == "D3_other_method_private_contract"


def _seed_bid(db, notice_no: str):
    from src.app.core.timeutil import utcnow
    from src.app.models.bids import BidAnnouncement

    now = utcnow()
    bid = BidAnnouncement(
        bid_ntce_no=notice_no,
        bid_ntce_ord="000",
        bid_ntce_nm="공고일 판정 버전 시험 공고",
        dminstt_nm="서울특별시",
        ntce_instt_nm="서울특별시",
        category="Servc",
        base_amount=400_000_000,
        presmpt_prce=400_000_000,
        bid_ntce_dt=now,
        bid_clse_dt=now,
        collected_at=now,
        raw_data={
            "sucsfbidMthdNm": "제한적최저가(낙찰하한율)-제한적최저가(낙찰하한율)",
            "sucsfbidMthdCd": "낙030022",
            "srvceDivNm": "일반용역",
            "presmptPrce": "400000000",
            "bidNtceDt": now.strftime("%Y-%m-%d %H:%M:%S"),
        },
    )
    db.add(bid)
    db.flush()
    return bid, now


@pytest.mark.parametrize(
    ("has_operational", "expected_verdict"),
    [(True, "qualification"), (False, None)],
)
def test_detail_reads_only_operational_rule_version(
    isolated_db, monkeypatch, has_operational: bool, expected_verdict: str | None
) -> None:
    from src.app.core.config import settings
    from src.app.models.method_reclass import NoticeMethodReclassification
    from src.app.services import bid_queries
    from src.app.services.method_reclass_rules import RULE_VERSION

    monkeypatch.setattr(settings, "MEILI_ENABLED", False, raising=False)

    bid, now = _seed_bid(isolated_db, f"R26P1FIX{int(has_operational):04d}")
    if has_operational:
        isolated_db.add(
            NoticeMethodReclassification(
                bid_ntce_no=bid.bid_ntce_no,
                bid_ntce_ord=bid.bid_ntce_ord,
                category=bid.category,
                source_method_code="낙030022",
                verdict="qualification",
                standard_name="조달청 일반용역 적격심사 세부기준",
                standard_issuer="기획재정부",
                standard_ref="별표 1",
                rule_key="SERVC_QUAL_POST_20260526_ATTACH_01",
                location="p.3",
                quote="운영 버전 인용",
                rule_version=RULE_VERSION,
                judged_at=now - timedelta(days=1),
            )
        )
    isolated_db.add(
        NoticeMethodReclassification(
            bid_ntce_no=bid.bid_ntce_no,
            bid_ntce_ord=bid.bid_ntce_ord,
            category=bid.category,
            source_method_code="낙030022",
            verdict="not_qualification",
            standard_name="조달청 일반용역 적격심사 세부기준",
            standard_issuer="기획재정부",
            standard_ref="별표 1",
            rule_key=None,
            location="p.4",
            quote="비교 버전 인용",
            rule_version="r21-20261223",
            judged_at=now,
        )
    )
    isolated_db.commit()

    detail = bid_queries.get_announcement_detail(isolated_db, bid.id)
    assert detail is not None
    block = detail.get("method_reclass")
    if expected_verdict is None:
        assert block is None
        return
    assert block is not None
    assert block["verdict"] == expected_verdict
    assert block["quote"] == "운영 버전 인용"
    assert block["rule_version"] == RULE_VERSION
