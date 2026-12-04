"""tests/test_industry_label_job_placement_20261204.py

2026-12-04 job_placement 업종 표기 정정 검증.

job_placement 업종은 국내·국외 유료직업소개사업(5603, 5604)과 국내·국외
무료직업소개사업(5601, 5602)을 함께 포함합니다. 화면과 상수 표기를 실제
면허 범위에 맞춰 '직업소개사업(유료·무료)' 로 두고, 코드 묶음은 그대로
유지합니다.
"""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_job_placement_label_matches_license_scope():
    from src.app.services import bid_queries

    groups = {key: (label, codes) for key, label, codes in bid_queries.BID_INDUSTRY_GROUPS}
    label, codes = groups["job_placement"]
    assert label == "직업소개사업(유료·무료)"
    assert codes == ("5603", "5604", "5601", "5602")


def test_templates_show_license_accurate_industry_label():
    for relative in (
        "src/app/templates/index.html",
        "src/app/templates/bids/compare.html",
        "src/app/templates/bids/results.html",
    ):
        text = (ROOT / relative).read_text(encoding="utf-8")
        assert "유료직업소개" not in text, relative
        assert "파견·경비·위생관리·직업소개" in text, relative
