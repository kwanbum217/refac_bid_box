"""보고서가 판정 행의 배정 기준과 독소조항 빈 이유를 보여 주는지 확인합니다 (2026-12-26).

판정 행이 있으면 상세 화면과 같은 규칙·통과점수·낙찰하한율을 씁니다.
"""

from __future__ import annotations

from typing import Any

import pytest

from src.app.core.timeutil import utcnow
from src.app.models.attachments import BidAttachmentFile, BidAttachmentText, BidRiskFinding
from src.app.models.bid_restrictions import BidAnnouncementLicenseLimit
from src.app.models.bids import BidAnnouncement
from src.app.models.method_reclass import NoticeMethodReclassification
from src.app.services.copilot.risk_scan import RULE_VERSION as RISK_VERSION
from src.app.services.method_reclass_rules import RULE_VERSION as JUDGE_VERSION

RULE_KEY = "SERVC_LOCAL_GG_20250808_ATTACH_1_1"
METHOD = "적격심사제-관리규정외 수기심사(총점입력)"


def _seed_notice(db: Any, no: str) -> BidAnnouncement:
    now = utcnow()
    bid = BidAnnouncement(
        bid_ntce_no=no,
        bid_ntce_ord="000",
        bid_ntce_nm="청사 시설관리 용역",
        ntce_instt_nm="경기도 광주시",
        dminstt_nm="경기도 광주시",
        category="Servc",
        base_amount=119_397_999,
        presmpt_prce=108_543_636,
        bid_ntce_dt=now,
        bid_clse_dt=now,
        openg_dt=now,
        cntrct_mthd_nm="제한경쟁",
        collected_at=now,
        raw_data={
            "sucsfbidMthdNm": METHOD,
            "sucsfbidMthdCd": "낙030001",
            "sucsfbidLwltRate": "87.995",
            "bidNtceDt": "2026-12-01 10:00:00",
            "srvceDivNm": "일반용역",
            "presmptPrce": "108543636",
            "dminsttNm": "경기도 광주시",
        },
    )
    db.add(bid)
    db.commit()
    db.refresh(bid)
    return bid


def _judge(db: Any, bid: BidAnnouncement, verdict: str, rule_key: str | None) -> None:
    db.add(
        NoticeMethodReclassification(
            bid_ntce_no=bid.bid_ntce_no,
            bid_ntce_ord=bid.bid_ntce_ord,
            category=bid.category,
            source_method_code="낙030001",
            verdict=verdict,
            rule_key=rule_key,
            standard_issuer="경기도",
            rule_version=JUDGE_VERSION,
            judged_at=utcnow(),
        )
    )
    db.commit()


def _facts(db: Any, bid: BidAnnouncement) -> dict[str, Any]:
    from src.app.services.report.notice_facts import build_notice_report_facts

    return build_notice_report_facts(db, bid.id)


def _finding(db: Any, no: str, clause: str) -> None:
    db.add(
        BidRiskFinding(
            bid_ntce_no=no,
            bid_ntce_ord="000",
            clause=clause,
            value="2.0",
            unit="per_mille_per_day",
            level="high",
            method="rule",
            rule_version=RISK_VERSION,
            created_at=utcnow(),
        )
    )
    db.commit()


def _stored_file(db: Any, no: str) -> None:
    db.add(
        BidAttachmentFile(
            bid_ntce_no=no,
            bid_ntce_ord="000",
            seq=1,
            file_name="공고문.hwp",
            ext="hwp",
            size=10,
            sha256="0" * 64,
            status="stored",
        )
    )
    db.commit()


def _extracted_text(db: Any, no: str) -> None:
    file = db.query(BidAttachmentFile).filter_by(bid_ntce_no=no).one()
    db.add(BidAttachmentText(file_id=file.id, page_or_para=1, text="과업 내용", extractor="hwp"))
    db.commit()


def test_judged_rule_key_supplies_rule_and_pass_score(isolated_db, monkeypatch) -> None:
    from src.app.core.config import settings

    monkeypatch.setattr(settings, "MANUAL_EVAL_RECLASS_PIN_ENABLED", True)
    bid = _seed_notice(isolated_db, "R26JD00000001")
    _judge(isolated_db, bid, "qualification", RULE_KEY)

    evaluation = _facts(isolated_db, bid)["evaluation"]

    assert "경기도" in evaluation["rule_name"]
    assert evaluation["pass_score"] == 95.0
    assert evaluation["lower_limit_rate_percent"] == 87.995
    assert not any("계산을 차단" in note for note in evaluation["notes"])
    assert not any("입력하지 않아" in note for note in evaluation["notes"])


def test_notice_without_judgment_keeps_manual_block(isolated_db) -> None:
    bid = _seed_notice(isolated_db, "R26JD00000002")

    evaluation = _facts(isolated_db, bid)["evaluation"]

    assert evaluation["pass_score"] is None
    assert any("계산을 차단" in note for note in evaluation["notes"])


def test_not_qualification_judgment_shows_no_pass_score(isolated_db) -> None:
    bid = _seed_notice(isolated_db, "R26JD00000003")
    _judge(isolated_db, bid, "not_qualification", None)

    evaluation = _facts(isolated_db, bid)["evaluation"]

    assert evaluation["pass_score"] is None
    assert evaluation["notes"]


def test_risk_reason_without_stored_attachment_says_not_analyzed(isolated_db) -> None:
    bid = _seed_notice(isolated_db, "R26JD00000004")

    reason = _facts(isolated_db, bid)["missing"]["risk"]

    assert "아직 분석하지 않아" in reason


def test_risk_reason_before_extraction_only_says_not_checked_yet(isolated_db) -> None:
    bid = _seed_notice(isolated_db, "R26JD00000005")
    _stored_file(isolated_db, bid.bid_ntce_no)

    reason = _facts(isolated_db, bid)["missing"]["risk"]

    assert "글자를 아직 확인하지 못해" in reason
    assert "읽지 못해" not in reason
    assert "원문을 확인" in reason


@pytest.mark.parametrize(
    ("no", "error"),
    [
        ("R26JD00000009", "텍스트를 추출하지 못했습니다: 암호화된 문서입니다."),
        ("R26JD00000010", "지원하지 않는 형식(zip)이라 텍스트를 추출하지 않았습니다."),
    ],
)
def test_risk_reason_with_recorded_extraction_failure_says_text_unreadable(
    isolated_db, no, error
) -> None:
    bid = _seed_notice(isolated_db, no)
    _stored_file(isolated_db, no)
    isolated_db.query(BidAttachmentFile).filter_by(bid_ntce_no=no).one().error = error
    isolated_db.commit()

    reason = _facts(isolated_db, bid)["missing"]["risk"]

    assert "글자를 읽지 못해" in reason
    assert "원문을 확인" in reason


def test_risk_reason_with_text_and_no_rows_does_not_claim_analysis(isolated_db) -> None:
    bid = _seed_notice(isolated_db, "R26JD00000008")
    _stored_file(isolated_db, bid.bid_ntce_no)
    _extracted_text(isolated_db, bid.bid_ntce_no)

    reason = _facts(isolated_db, bid)["missing"]["risk"]

    assert "확인된 독소조항 문구가 아직 없" in reason
    assert "원문을 함께 확인" in reason
    assert "분석했" not in reason


def test_contract_terms_only_is_explained_and_pdf_matches_screen(isolated_db) -> None:
    from src.app.services.report.report_text import section_texts

    bid = _seed_notice(isolated_db, "R26JD00000006")
    _finding(isolated_db, bid.bid_ntce_no, "delay_penalty")

    facts = _facts(isolated_db, bid)

    assert facts["risk"]["risk_findings"] == []
    assert "계약 조건 정보만" in facts["risk"]["empty_notice"]
    assert "독소조항에 해당하는 문구는 없고" in facts["risk"]["empty_notice"]
    assert section_texts(facts)["risk"] == []


def test_user_visible_sentences_have_no_developer_words() -> None:
    from src.app.services.report.report_text import section_texts

    texts = section_texts({"missing": {"risk": "이유입니다."}})

    joined = " ".join(line for lines in texts.values() for line in lines)
    assert "missing" not in joined
    assert "institution_history" not in joined


def test_duplicate_license_lines_are_shown_once(isolated_db) -> None:
    bid = _seed_notice(isolated_db, "R26JD00000007")
    for serial in ("1", "2"):
        isolated_db.add(
            BidAnnouncementLicenseLimit(
                bid_ntce_no=bid.bid_ntce_no,
                bid_ntce_ord="000",
                lmt_grp_no=serial,
                lmt_sno="1",
                lcns_lmt_nm="건물(시설)관리용역/1260",
                permsn_indstryty_list=None,
            )
        )
    isolated_db.commit()

    rows = _facts(isolated_db, bid)["notice"]["rows"]

    lines = next(row["value_lines"] for row in rows if row["label"] == "업종제한")
    assert lines == ["건물(시설)관리용역/1260"]


def test_pass_score_is_shown_when_only_company_scores_are_missing(isolated_db, monkeypatch) -> None:
    from src.app.api.v1 import evaluations
    from src.app.core.config import settings
    from src.app.services.method_reclass_store import lookup_method_reclassification_for_bid
    from src.app.services.report import notice_facts

    monkeypatch.setattr(settings, "MANUAL_EVAL_RECLASS_PIN_ENABLED", True)
    bid = _seed_notice(isolated_db, "R26JD00000009")
    _judge(isolated_db, bid, "qualification", RULE_KEY)
    captured: list[Any] = []
    original = evaluations._resolve_evaluation_inputs

    def spy(**kwargs: Any) -> Any:
        captured.append(original(**kwargs))
        return captured[-1]

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(notice_facts, "_resolve_evaluation_inputs", spy, raising=False)
        evaluation = _facts(isolated_db, bid)["evaluation"]

    assert lookup_method_reclassification_for_bid(isolated_db, bid) is not None
    assert evaluation["pass_score"] == 95.0
    assert captured[0].is_blocked
    assert captured[0].block_kind in {"local_quant", "quant_table"}


def test_blocked_rule_does_not_recompute_pass_score(isolated_db, monkeypatch) -> None:
    from src.app.services.report import notice_facts

    bid = _seed_notice(isolated_db, "R26JD00000010")
    _judge(isolated_db, bid, "qualification", None)
    calls: list[Any] = []
    monkeypatch.setattr(
        notice_facts, "_score_table", lambda *a, **k: calls.append(a), raising=False
    )

    evaluation = _facts(isolated_db, bid)["evaluation"]

    assert calls == []
    assert evaluation["pass_score"] is None
    assert any("계산을 차단" in note for note in evaluation["notes"])


def test_undetermined_judgment_matches_name_based_result(isolated_db) -> None:
    plain = _facts(isolated_db, _seed_notice(isolated_db, "R26JD00000011"))["evaluation"]
    bid = _seed_notice(isolated_db, "R26JD00000012")
    _judge(isolated_db, bid, "undetermined", None)

    evaluation = _facts(isolated_db, bid)["evaluation"]

    for key in ("rule_name", "pass_score", "lower_limit_rate_percent", "notes"):
        assert evaluation[key] == plain[key]
