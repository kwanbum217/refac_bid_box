"""규칙 버전을 올린 뒤 재분석 결과가 0건인 공고의 안내와 일괄 재분석 대상 시험.

옛 버전 행만 있고 현재 규칙으로 0건이면 분석 완료로 안내해야 하며, 결과가 나올
공고는 계속 재분석 대상이어야 합니다. SQLite 와 가짜 Redis 만 씁니다.
"""

from __future__ import annotations

import importlib
import io
from typing import Any

import pytest

from src.app.models.attachments import BidRiskFinding
from tests.test_copilot_risk_version_filter_20261204 import (
    NOTICE_NO,
    NOTICE_ORD,
    _add_finding,
    _FakeRedis,
    _seed_notice,
    _seed_stored_attachment,
    _temp_db,
)

CLEAN_TEXT = "본 사업의 과업 내용은 청사 경비 업무이다."
RISKY_TEXT = "지체상금률은 지체일수 1일당 1.5/1000로 한다."


def _seed_legacy(db: Any, text: str) -> Any:
    bid = _seed_notice(db)
    _seed_stored_attachment(db, texts=[("pdfplumber", 1, text)])
    _add_finding(db, rule_version="v1")
    return bid


def _trigger(monkeypatch: Any, queued: list[str], *, accept: bool = True) -> Any:
    trigger = importlib.import_module("src.app.services.copilot.collect_trigger")
    for name in ("_enqueue_reanalyze_job", "_enqueue_collect_job"):
        monkeypatch.setattr(trigger, name, lambda no, ord_: queued.append(no) or accept)
    return trigger


def _report_reason(db: Any, bid: Any) -> str:
    facts = importlib.import_module("src.app.services.report.notice_facts")
    return facts._risk_missing_reason(db, bid)


def _card(db: Any, redis: Any) -> dict[str, Any]:
    cards = importlib.import_module("src.app.services.copilot.cards")
    response = cards.load_cards(db, NOTICE_NO, NOTICE_ORD, user_id=0, redis=redis)
    return next(card for card in response["cards"] if card["card"] == cards.CARD_RISK)


def test_report_and_card_treat_rescanned_empty_notice_as_analyzed(isolated_db, monkeypatch) -> None:
    queued: list[str] = []
    _trigger(monkeypatch, queued)
    bid = _seed_legacy(isolated_db, CLEAN_TEXT)

    assert "분석했지만" in _report_reason(isolated_db, bid)
    card = _card(isolated_db, _FakeRedis())

    assert card["status"] == "ready"
    assert card["items"][0]["text"] == "확인된 독소조항 없음"
    assert queued == []


def test_report_view_and_preanalyze_skip_rescanned_empty_notice(isolated_db, monkeypatch) -> None:
    preanalyze = importlib.import_module("src.app.services.copilot.preanalyze")
    queued: list[str] = []
    trigger = _trigger(monkeypatch, queued)
    redis = _FakeRedis()
    monkeypatch.setattr(trigger, "get_collect_redis", lambda: redis)
    bid = _seed_legacy(isolated_db, CLEAN_TEXT)
    monkeypatch.setattr(
        preanalyze, "_open_deadlines", lambda session, now: [(bid.bid_clse_dt, NOTICE_NO, "000")]
    )

    assert preanalyze._request_for_notice(isolated_db, NOTICE_NO, NOTICE_ORD) is None
    assert preanalyze.find_targets(isolated_db, redis) == []
    assert queued == []


def test_legacy_notice_with_new_findings_is_still_reanalyzed(isolated_db, monkeypatch) -> None:
    queued: list[str] = []
    _trigger(monkeypatch, queued)
    bid = _seed_legacy(isolated_db, RISKY_TEXT)

    assert "아직 분석하지 않아" in _report_reason(isolated_db, bid)
    assert _card(isolated_db, _FakeRedis())["status"] == "collecting"
    assert queued == [NOTICE_NO]


def test_card_does_not_claim_analyzed_when_needed_reanalysis_cannot_be_queued(
    isolated_db, monkeypatch
) -> None:
    _trigger(monkeypatch, [], accept=False)
    _seed_legacy(isolated_db, RISKY_TEXT)

    card = _card(isolated_db, _FakeRedis())

    assert card["status"] == "pending"


@pytest.mark.parametrize("open_only", [False, True])
def test_script_all_stored_covers_notices_without_any_rows(tmp_path, open_only) -> None:
    script = importlib.import_module("scripts.copilot_risk_reanalyze")
    factory = _temp_db(tmp_path)
    with factory() as session:
        _seed_notice(session)
        _seed_stored_attachment(session, texts=[("pdfplumber", 1, RISKY_TEXT)])
    argv = ["--all-stored", "--apply"] + (["--open-only"] if open_only else [])

    args = script.build_parser().parse_args(argv)
    summary = script.reanalyze_legacy_notices(
        factory,
        apply=args.apply,
        all_stored=args.all_stored,
        open_only=args.open_only,
        out=io.StringIO(),
    )

    assert summary["targets"] == 1
    assert summary["success"] == 1
    with factory() as session:
        assert session.query(BidRiskFinding).count() >= 1
    again = script.reanalyze_legacy_notices(factory, all_stored=True, out=io.StringIO())
    assert again["targets"] == 0


def _run_script(factory: Any, **options: Any) -> tuple[dict[str, Any], str]:
    script = importlib.import_module("scripts.copilot_risk_reanalyze")
    out = io.StringIO()
    return script.reanalyze_legacy_notices(factory, out=out, **options), out.getvalue()


def test_script_default_skips_legacy_notice_confirmed_empty(tmp_path) -> None:
    factory = _temp_db(tmp_path)
    with factory() as session:
        _seed_legacy(session, CLEAN_TEXT)

    summary, printed = _run_script(factory)

    assert summary["targets"] == 0
    assert summary["no_new_result"] == 1
    assert "새로 쓸 결과가 없음 1건" in printed


@pytest.mark.parametrize("legacy", [False, True])
def test_script_all_stored_counts_empty_notices_apart_from_targets(tmp_path, legacy) -> None:
    factory = _temp_db(tmp_path)
    with factory() as session:
        _seed_notice(session)
        _seed_stored_attachment(session, texts=[("pdfplumber", 1, CLEAN_TEXT)])
        if legacy:
            _add_finding(session, rule_version="v1")

    summary, _printed = _run_script(factory, all_stored=True)

    assert summary["targets"] == 0
    assert summary["no_new_result"] == 1


@pytest.mark.parametrize("all_stored", [False, True])
def test_script_second_run_has_no_targets(tmp_path, all_stored) -> None:
    factory = _temp_db(tmp_path)
    with factory() as session:
        _seed_legacy(session, RISKY_TEXT)
        _seed_notice(session, no="R26BK00000202")
        _seed_stored_attachment(session, no="R26BK00000202", texts=[("pdfplumber", 1, CLEAN_TEXT)])
        _add_finding(session, no="R26BK00000202", rule_version="v1")

    first, _printed = _run_script(factory, apply=True, all_stored=all_stored)
    second, _printed = _run_script(factory, apply=True, all_stored=all_stored)

    assert first["targets"] == 1
    assert second["targets"] == 0


def test_script_limit_is_not_used_up_by_empty_notices(tmp_path) -> None:
    factory = _temp_db(tmp_path)
    with factory() as session:
        _seed_legacy(session, CLEAN_TEXT)
        _seed_notice(session, no="R26BK00000202")
        _seed_stored_attachment(session, no="R26BK00000202", texts=[("pdfplumber", 1, RISKY_TEXT)])
        _add_finding(session, no="R26BK00000202", rule_version="v1")

    summary, printed = _run_script(factory, limit=1)

    assert summary["targets"] == 1
    assert "R26BK00000202/000" in printed


def _summary_risk_line(db: Any) -> str:
    summary = importlib.import_module("src.app.services.copilot.summary")
    key = (NOTICE_NO, NOTICE_ORD)
    facts = summary.load_notice_facts(db, [key], user_id=0)[key]
    lines = summary.notice_summary(facts)["lines"]
    return next(line["text"] for line in lines if line["key"] == "risk")


@pytest.mark.parametrize(
    ("error", "state"),
    [("텍스트를 추출하지 못했습니다", "읽지 못해"), (None, "아직 확인하지 못해")],
)
def test_textless_attachment_is_not_reported_as_analyzed(
    isolated_db, monkeypatch, error, state
) -> None:
    queued: list[str] = []
    _trigger(monkeypatch, queued)
    bid = _seed_notice(isolated_db)
    stored = _seed_stored_attachment(isolated_db, texts=[])
    stored.error = error
    isolated_db.commit()

    reason = _report_reason(isolated_db, bid)
    card = _card(isolated_db, _FakeRedis())

    assert state in reason
    assert card["items"][0]["text"] == reason
    assert card["verdict"]["code"] == "CHECK"
    assert not any("분석했습니다" in notice for notice in card["notices"])
    assert "확인된 독소조항" not in _summary_risk_line(isolated_db)
    assert "발견 0건" not in _summary_risk_line(isolated_db)
    assert queued == []


def test_summary_line_follows_analysis_state(isolated_db) -> None:
    summary = importlib.import_module("src.app.services.copilot.summary")
    _seed_legacy(isolated_db, RISKY_TEXT)

    assert _summary_risk_line(isolated_db) == summary.RISK_LINE_TEMPLATE.format(count=0)
