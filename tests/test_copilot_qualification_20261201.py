"""AI 입찰 코파일럿 01 카드(참가자격) 면허·지역 판정 엔진 시험.

설계서 5.2.2 판정 규칙과 2026-12-01 V0 확인 결과를 고정합니다. 운영 DB·Redis·
Docker 를 쓰지 않고 SQLite 인메모리에서만 돕니다. 새 심볼은 시험 함수 안에서
import 해서, 기준 코드에서 수집 오류가 아니라 시험 실패로 드러나게 합니다.
"""

from __future__ import annotations

import json
from collections.abc import Iterator

import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from src.app.core.db import Base
from src.app.models.bid_restrictions import (
    BidAnnouncementLicenseLimit,
    BidAnnouncementParticipationRegion,
)

USER_LICENSE = ["1253"]
USER_REGION = "gyeonggi"


def _q():
    from src.app.services.copilot import qualification

    return qualification


def _license_row(
    grp_no: str,
    sno: str,
    name: str | None,
    alternate: str | None = None,
):
    q = _q()
    return q.LicenseRow(
        lmt_grp_no=grp_no,
        lmt_sno=sno,
        lcns_lmt_nm=name,
        permsn_indstryty_list=alternate,
    )


def _region_row(sno: str, name: str | None):
    q = _q()
    return q.RegionRow(lmt_sno=sno, prtcpt_psbl_rgn_nm=name)


def _judge(
    license_rows,
    region_rows,
    *,
    user_license_codes=USER_LICENSE,
    user_region_code=USER_REGION,
):
    q = _q()
    return q.judge_qualification(
        license_rows,
        region_rows,
        user_license_codes=user_license_codes,
        user_region_code=user_region_code,
    )


def _item(judgment, key: str):
    return next(item for item in judgment.items if item["key"] == key)


@pytest.fixture
def engine() -> Iterator[Engine]:
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(
        engine,
        tables=[
            BidAnnouncementLicenseLimit.__table__,
            BidAnnouncementParticipationRegion.__table__,
        ],
    )
    try:
        yield engine
    finally:
        engine.dispose()


def test_no_restriction_returns_go_scope() -> None:
    judgment = _judge([], [])

    license_item = _item(judgment, "license")
    region_item = _item(judgment, "region")

    assert license_item["status"] == "ok"
    assert license_item["text"] == "면허 제한 없음"
    assert region_item["status"] == "ok"
    assert region_item["text"] == "지역 제한 없음"
    assert judgment.verdict == {
        "code": "GO_SCOPE",
        "label": "면허·지역 충족",
        "level": "ok",
    }
    assert [item["key"] for item in judgment.items] == [
        "license",
        "region",
        "performance",
        "sanction",
    ]
    for pending_key in ("performance", "sanction"):
        pending = _item(judgment, pending_key)
        assert pending["status"] == "unknown"
        assert pending["text"] == "준비 중"
    assert judgment.notices[0] == ("관심 업종 기준 판정입니다. 보유 면허를 등록하면 정확해집니다.")


def test_single_group_match_and_mismatch() -> None:
    rows = [_license_row("1", "1", "건설폐기물 중간처리업/1253")]

    matched = _judge(rows, [_region_row("1", "경기도")])
    assert _item(matched, "license")["status"] == "ok"
    assert _item(matched, "license")["text"] == "건설폐기물 중간처리업 제한 충족"
    assert matched.verdict["code"] == "GO_SCOPE"

    missed = _judge(rows, [_region_row("1", "경기도")], user_license_codes=["9999"])
    assert _item(missed, "license")["status"] == "fail"
    assert missed.verdict["code"] == "NO_GO"
    assert missed.verdict["label"] == "면허·지역 불충족"


def test_multi_group_is_or() -> None:
    rows = [
        _license_row("1", "1", "소프트웨어사업자/1468"),
        _license_row("1", "2", "정보시스템 감리법인/6146"),
        _license_row("2", "1", "개인정보 영향평가기관/6525"),
    ]

    matched = _judge(rows, [], user_license_codes=["6525"])
    assert _item(matched, "license")["status"] == "ok"
    assert _item(matched, "license")["text"] == "개인정보 영향평가기관 제한 충족"
    assert matched.verdict["code"] == "GO_SCOPE"

    missed = _judge(rows, [], user_license_codes=["1468"])
    assert _item(missed, "license")["status"] == "fail"
    assert missed.verdict["code"] == "NO_GO"


def test_group_requires_every_row() -> None:
    rows = [
        _license_row("1", "1", "건설폐기물 중간처리업/1253"),
        _license_row("1", "2", "건설폐기물 수집·운반업/6728"),
    ]

    judgment = _judge(rows, [], user_license_codes=["1253"])

    assert _item(judgment, "license")["status"] == "fail"
    assert judgment.verdict["code"] == "NO_GO"


def test_alternate_industry_code_is_accepted() -> None:
    rows = [
        _license_row(
            "1",
            "1",
            "여행업/1250",
            "[종합여행업/1261],[국내외여행업/1262]",
        )
    ]

    judgment = _judge(rows, [], user_license_codes=["1262"])

    assert _item(judgment, "license")["status"] == "ok"
    assert _item(judgment, "license")["evidence"][0] == {
        "source": "g2b_license_limit",
        "ref": "lmt_grp_no=1, lmt_sno=1",
        "value": "여행업/1250",
    }


def test_none_string_alternate_list_is_empty() -> None:
    rows = [_license_row("1", "1", "정보통신공사업/0036", "None")]

    matched = _judge(rows, [], user_license_codes=["0036"])
    assert _item(matched, "license")["status"] == "ok"

    missed = _judge(rows, [], user_license_codes=["9999"])
    assert _item(missed, "license")["status"] == "fail"
    assert missed.verdict["code"] == "NO_GO"


def test_row_without_license_code_is_unknown() -> None:
    rows = [_license_row("1", "1", "기타 제한")]

    judgment = _judge(rows, [])

    assert _item(judgment, "license")["status"] == "unknown"
    assert judgment.verdict["code"] == "CHECK"
    assert judgment.verdict["label"] == "확인 필요"


@pytest.mark.parametrize(
    ("region_name", "expected_status", "expected_verdict"),
    [
        ("경기도", "ok", "GO_SCOPE"),
        ("부산광역시", "fail", "NO_GO"),
        ("경기도 수원시", "warn", "CHECK"),
    ],
)
def test_region_match_mismatch_and_subregion(
    region_name: str,
    expected_status: str,
    expected_verdict: str,
) -> None:
    judgment = _judge([], [_region_row("1", region_name)])

    assert _item(judgment, "region")["status"] == expected_status
    assert judgment.verdict["code"] == expected_verdict


def test_region_none_only_means_no_restriction() -> None:
    judgment = _judge([], [_region_row("1", "None"), _region_row("2", "")])

    assert _item(judgment, "region")["status"] == "ok"
    assert _item(judgment, "region")["text"] == "지역 제한 없음"


def test_composite_region_name_matches_two_codes() -> None:
    q = _q()
    codes = q.region_codes_for_name("전남광주통합특별시")

    assert set(codes) == {"gwangju", "jeonnam"}
    assert q.is_province_level_region_name("전남광주통합특별시") is True

    judgment = _judge([], [_region_row("1", "전남광주통합특별시")], user_region_code="jeonnam")
    assert _item(judgment, "region")["status"] == "ok"
    assert judgment.verdict["code"] == "GO_SCOPE"


def test_region_subregion_warns_even_when_province_matches() -> None:
    judgment = _judge([], [_region_row("1", "경기도 수원시")], user_region_code="gyeonggi")

    region_item = _item(judgment, "region")
    assert region_item["status"] == "warn"
    assert region_item["text"] == "시·군 단위 제한, 본사 소재지 확인 필요"
    assert judgment.verdict["code"] == "CHECK"


def test_missing_user_preferences_are_unknown_when_restricted() -> None:
    judgment = _judge(
        [_license_row("1", "1", "정보통신공사업/0036")],
        [_region_row("1", "부산광역시")],
        user_license_codes=[],
        user_region_code="",
    )

    assert _item(judgment, "license")["status"] == "unknown"
    assert _item(judgment, "region")["status"] == "unknown"
    assert judgment.verdict["code"] == "CHECK"
    assert "마이페이지에서 업종·지역을 등록하세요." in judgment.notices
    assert judgment.basis["user_basis"] == "interest_licenses"


def test_verdict_uses_only_license_and_region() -> None:
    judgment = _judge([], [])

    assert _item(judgment, "performance")["status"] == "unknown"
    assert _item(judgment, "sanction")["status"] == "unknown"
    assert judgment.verdict["code"] == "GO_SCOPE"


def test_card_schema_and_probability_wording() -> None:
    judgment = _judge(
        [_license_row("1", "1", "정보통신공사업/0036")],
        [_region_row("1", "서울특별시")],
    )
    card = judgment.as_dict()

    assert set(card) == {"verdict", "items", "basis", "notices"}
    assert card["basis"]["user_basis"] == "interest_licenses"
    assert card["basis"]["computed_at"].endswith("+09:00")
    for item in card["items"]:
        assert set(item) == {"key", "status", "text", "evidence"}
        assert item["status"] in {"ok", "warn", "fail", "unknown"}
        for evidence in item["evidence"]:
            assert evidence["source"] in {
                "g2b_license_limit",
                "g2b_region",
                "user_preference",
            }
    assert "확률" not in json.dumps(card, ensure_ascii=False)


def test_province_level_name_rule() -> None:
    q = _q()

    assert q.is_province_level_region_name("경기도") is True
    assert q.is_province_level_region_name("부산광역시") is True
    assert q.is_province_level_region_name("강원특별자치도") is True
    assert q.is_province_level_region_name("경기도 수원시") is False
    assert q.is_province_level_region_name("경기도수원시") is False
    assert q.is_province_level_region_name("None") is False
    assert q.is_province_level_region_name("") is False


@pytest.mark.parametrize(
    ("region_name", "expected_codes", "expected_province_level"),
    [
        ("부산광역시 해운대구", {"busan"}, False),
        ("경기도 광주시", {"gyeonggi"}, False),
        ("대구광역시 중구", {"daegu"}, False),
        ("광주광역시 광산구", {"gwangju"}, False),
        ("전남광주통합특별시 광양시", {"jeonnam"}, False),
        ("전남광주통합특별시 광산구", {"gwangju"}, False),
        ("전남광주통합특별시", {"gwangju", "jeonnam"}, True),
        ("서울특별시", {"seoul"}, True),
        ("세종특별자치시", {"sejong"}, True),
        ("제주특별자치도", {"jeju"}, True),
    ],
)
def test_region_first_token_mapping(
    region_name: str,
    expected_codes: set[str],
    expected_province_level: bool,
) -> None:
    q = _q()

    assert set(q.region_codes_for_name(region_name)) == expected_codes
    assert q.is_province_level_region_name(region_name) is expected_province_level


@pytest.mark.parametrize(
    ("region_name", "user_region", "expected_status", "expected_verdict"),
    [
        ("부산광역시 해운대구", "daegu", "fail", "NO_GO"),
        ("부산광역시 해운대구", "busan", "warn", "CHECK"),
        ("경기도 광주시", "gwangju", "fail", "NO_GO"),
        ("경기도 광주시", "gyeonggi", "warn", "CHECK"),
        ("대구광역시 중구", "daegu", "warn", "CHECK"),
        ("광주광역시 광산구", "gwangju", "warn", "CHECK"),
        ("전남광주통합특별시 광양시", "gwangju", "fail", "NO_GO"),
        ("전남광주통합특별시 광양시", "jeonnam", "warn", "CHECK"),
        ("전남광주통합특별시 광산구", "jeonnam", "fail", "NO_GO"),
        ("전남광주통합특별시 광산구", "gwangju", "warn", "CHECK"),
        ("전남광주통합특별시", "gwangju", "ok", "GO_SCOPE"),
        ("전남광주통합특별시", "jeonnam", "ok", "GO_SCOPE"),
        ("서울특별시", "seoul", "ok", "GO_SCOPE"),
        ("세종특별자치시", "sejong", "ok", "GO_SCOPE"),
        ("제주특별자치도", "jeju", "ok", "GO_SCOPE"),
    ],
)
def test_region_subregion_belongs_to_one_province(
    region_name: str,
    user_region: str,
    expected_status: str,
    expected_verdict: str,
) -> None:
    judgment = _judge([], [_region_row("1", region_name)], user_region_code=user_region)

    assert _item(judgment, "region")["status"] == expected_status
    assert judgment.verdict["code"] == expected_verdict


def test_bulk_loader_uses_two_queries_for_fifty_notices(engine: Engine) -> None:
    q = _q()
    notices = [(f"R26BK{i:08d}", "000") for i in range(49)]
    with Session(engine) as session:
        session.add_all(
            [
                BidAnnouncementLicenseLimit(
                    bid_ntce_no=notice_no,
                    bid_ntce_ord="000",
                    lmt_grp_no="2",
                    lmt_sno="2",
                    lcns_lmt_nm="정보통신공사업/0036",
                    permsn_indstryty_list="None",
                )
                for notice_no, _ord in notices
            ]
            + [
                BidAnnouncementLicenseLimit(
                    bid_ntce_no=notices[0][0],
                    bid_ntce_ord="000",
                    lmt_grp_no="1",
                    lmt_sno="1",
                    lcns_lmt_nm="소프트웨어사업자/1468",
                    permsn_indstryty_list="[국내외여행업/1262]",
                )
            ]
            + [
                BidAnnouncementParticipationRegion(
                    bid_ntce_no=notice_no,
                    bid_ntce_ord="000",
                    lmt_sno="1",
                    prtcpt_psbl_rgn_nm="경기도",
                )
                for notice_no, _ord in notices
            ]
        )
        session.commit()

        statements: list[str] = []

        def _count_queries(conn, cursor, statement, parameters, context, executemany):
            statements.append(statement)

        event.listen(engine, "before_cursor_execute", _count_queries)
        try:
            facts = q.load_notice_facts_bulk(session, [*notices, ("R26BK99999999", "000")])
        finally:
            event.remove(engine, "before_cursor_execute", _count_queries)

    assert len(statements) == 2
    assert len(facts) == 50
    licenses, regions = facts[notices[0]]
    assert [row.lmt_grp_no for row in licenses] == ["1", "2"]
    assert licenses[0].permsn_indstryty_list == "[국내외여행업/1262]"
    assert [row.prtcpt_psbl_rgn_nm for row in regions] == ["경기도"]
    assert facts[("R26BK99999999", "000")] == ([], [])


def test_bulk_loader_rejects_more_than_fifty_notices(engine: Engine) -> None:
    q = _q()
    notices = [(f"R26BK{i:08d}", "000") for i in range(51)]

    with Session(engine) as session, pytest.raises(ValueError):
        q.load_notice_facts_bulk(session, notices)
