"""tests/test_industry_label_job_placement_20261204.py

2026-12-04 4개 업종 공식 표기 정정 검증.

조달청 '업종 및 근거법규 내역'(UI-ADOBAA-001R) 대조 결과에 맞춰 그룹 라벨을
근로자파견사업, 경비업, 건물위생관리업, 직업소개사업으로 두고, 경비업 묶음에
1166 신변보호업무를 더합니다. 화면 문구도 같은 표기를 씁니다.
"""

from pathlib import Path

from sqlalchemy import select

ROOT = Path(__file__).resolve().parents[1]


def test_four_groups_use_official_labels():
    from src.app.services import bid_queries

    labels = {key: label for key, label, _codes in bid_queries.BID_INDUSTRY_GROUPS}
    assert labels == {
        "dispatch": "근로자파견사업",
        "security": "경비업",
        "sanitation": "건물위생관리업",
        "job_placement": "직업소개사업",
        "facility": "시설관리",
    }


def test_security_group_includes_1166_and_total_is_twelve():
    from src.app.services import bid_queries

    groups = {key: codes for key, _label, codes in bid_queries.BID_INDUSTRY_GROUPS}
    assert groups["security"] == ("1164", "1167", "1165", "1168", "2775", "1166")
    # 2026-12-26 시설관리(1260)를 화면 대상에 더했고 모델 대상은 12개 그대로입니다.
    assert len(bid_queries.MODEL_INDUSTRY_CODES) == 12
    assert (*bid_queries.MODEL_INDUSTRY_CODES, "1260") == bid_queries.BID_INDUSTRY_CODES
    assert "1166" in bid_queries.BID_INDUSTRY_CODE_SET


def test_templates_use_official_industry_labels():
    from src.app.services import bid_queries

    # 화면은 업종 목록에서 이름을 만듭니다. 템플릿에는 변수만 남깁니다.
    assert "·".join(bid_queries.industry_short_names()) == (
        "근로자파견·경비·건물위생관리·직업소개·시설관리"
    )
    for relative in (
        "src/app/templates/index.html",
        "src/app/templates/bids/compare.html",
        "src/app/templates/bids/results.html",
    ):
        text = (ROOT / relative).read_text(encoding="utf-8")
        assert "유료직업소개" not in text, relative
        assert "위생관리용역" not in text, relative
        assert "{{ industry_names }}" in text, relative


def test_1166_only_announcement_matches_default_industry_scope(isolated_db):
    from src.app.core.timeutil import utcnow
    from src.app.models.bid_restrictions import BidAnnouncementLicenseLimit
    from src.app.models.bids import BidAnnouncement
    from src.app.services import bid_queries

    now = utcnow()
    announcement = BidAnnouncement(
        bid_ntce_no="IND-1166-ONLY",
        bid_ntce_ord="000",
        bid_ntce_nm="신변보호업무 공고",
        category="Servc",
        bid_ntce_dt=now,
        collected_at=now,
    )
    isolated_db.add(announcement)
    isolated_db.commit()
    isolated_db.add(
        BidAnnouncementLicenseLimit(
            bid_ntce_no="IND-1166-ONLY",
            bid_ntce_ord="000",
            lmt_grp_no="1",
            lmt_sno="1",
            lcns_lmt_nm="신변보호업무/1166",
            collected_at=now,
        )
    )
    isolated_db.commit()

    stmt = select(BidAnnouncement).where(
        bid_queries.license_match_clause(bid_queries.BID_INDUSTRY_CODES)
    )
    ids = {row.id for row in isolated_db.execute(stmt).scalars()}

    assert announcement.id in ids
