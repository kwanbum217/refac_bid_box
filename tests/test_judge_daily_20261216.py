"""4개 업종 일일 판정 고리와 판정 지연 리포트 시험.

`AGENTS.md` 2026-12-16 결정(설계 A안 + B3, T1·T2·T3·T6)의 인수 조건을 고정합니다.

- 모집단: 최신 차수, 취소 제외, `낙030001` 또는 낙찰방법명 적격심사, 4개 업종
  코드·제목 라벨 (정본 `.orca/evidence/core4_prev/coverage.py` 와 같은 정의)
- 첨부 URL 이 없는 공고도 `undetermined` 기록으로 흔적을 남깁니다(G6).
- 연속 내려받기 실패 5건이면 실행을 멈추고 실패 목록을 런타임 파일에 남깁니다.
- 같은 `rule_version` 행이 있으면 다시 판정하지 않습니다(insert-only).
- 실패·잔량 정체는 웹훅 알림 1회로 보고합니다.
"""

from __future__ import annotations

import importlib
import json
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest

from src.app.models.bid_restrictions import BidAnnouncementLicenseLimit
from src.app.models.bids import BidAnnouncement
from src.app.models.method_reclass import NoticeMethodReclassification
from src.app.services.method_reclass_rules import RULE_VERSION

NOW = datetime(2026, 12, 16, 3, 30)
SINCE = datetime(2026, 12, 7)


def _load_module(name: str) -> Any:
    """기준 코드에 없는 모듈은 단언 실패로 떨어뜨립니다."""
    try:
        return importlib.import_module(name)
    except ImportError as exc:  # pragma: no cover - 기준 코드에서만 발생
        pytest.fail(f"{name} 를 불러오지 못했습니다: {exc}")


def _symbol(module: Any, name: str) -> Any:
    if not hasattr(module, name):
        pytest.fail(f"{module.__name__}.{name} 이(가) 없습니다")
    return getattr(module, name)


def _add_notice(
    session: Any,
    bid_no: str,
    *,
    order: str = "000",
    title: str = "일반 용역",
    dt: datetime = datetime(2026, 12, 10, 1),
    kind: str = "공고",
    mthd_cd: str = "낙030001",
    mthd_nm: str = "적격심사",
    category: str = "Servc",
    with_url: bool = True,
    license_name: str | None = None,
) -> None:
    raw: dict[str, Any] = {"sucsfbidMthdCd": mthd_cd, "sucsfbidMthdNm": mthd_nm}
    if with_url:
        raw["ntceSpecDocUrl1"] = f"https://example.test/{bid_no}-{order}.pdf"
    session.add(
        BidAnnouncement(
            bid_ntce_no=bid_no,
            bid_ntce_ord=order,
            bid_ntce_nm=title,
            bid_ntce_dt=dt,
            ntce_kind_nm=kind,
            category=category,
            raw_data=raw,
        )
    )
    if license_name is not None:
        session.add(
            BidAnnouncementLicenseLimit(
                bid_ntce_no=bid_no,
                bid_ntce_ord=order,
                lmt_grp_no="1",
                lmt_sno="1",
                lcns_lmt_nm=license_name,
            )
        )
    session.flush()


def _add_judged(session: Any, bid_no: str, *, order: str = "000", version: str) -> None:
    session.add(
        NoticeMethodReclassification(
            bid_ntce_no=bid_no,
            bid_ntce_ord=order,
            category="Servc",
            verdict="undetermined",
            rule_version=version,
            judged_at=NOW,
        )
    )
    session.flush()


class _FakeTextCache:
    """공유 텍스트 저장소 대역(tests 전용)."""

    def __init__(self) -> None:
        self.notices: dict[tuple[str, str], list[tuple[str, str]]] = {}
        self.hashes: dict[str, list[tuple[Any, ...]]] = {}

    def load_notice(self, bid_no: str, order: str) -> list[tuple[str, str]] | None:
        return self.notices.get((bid_no, order))

    def save_notice(
        self,
        bid_no: str,
        order: str,
        pairs: Any,
        *,
        backup: bool = False,
    ) -> None:
        self.notices[(bid_no, order)] = list(pairs)

    def load_hash(self, sha: str) -> list[tuple[Any, ...]] | None:
        return self.hashes.get(sha)

    def save_hash(self, sha: str, fields: Any) -> None:
        self.hashes[sha] = list(fields)


def _row_count(session: Any) -> int:
    return session.query(NoticeMethodReclassification).count()


# ============================================================================
# 1. 대상 선정 (T2) - 정본 모집단 정의
# ============================================================================


def test_core4_selection_matches_canonical_population(isolated_db) -> None:
    module = _load_module("scripts.reclass_batch")
    select = _symbol(module, "iter_core4_candidates")

    # 제목 라벨 적중 + 적격심사 코드
    _add_notice(isolated_db, "20261210-001", title="사무실 청소용역")
    # 업종 코드 적중 + 낙찰방법명 적격심사
    _add_notice(
        isolated_db,
        "20261210-002",
        title="시설 용역",
        mthd_cd="낙030022",
        mthd_nm="제한경쟁 적격심사",
        license_name="/1162/건물위생관리업",
    )
    # 최신 차수가 취소공고
    _add_notice(isolated_db, "20261210-003", order="000", title="경비 용역")
    _add_notice(isolated_db, "20261210-003", order="001", title="경비 용역", kind="취소공고")
    # 적격심사가 아닌 낙찰방법
    _add_notice(
        isolated_db,
        "20261210-004",
        title="파견 용역",
        mthd_cd="낙030022",
        mthd_nm="제한경쟁",
    )
    # 창 밖 공고일
    _add_notice(isolated_db, "20261201-005", title="경비 용역", dt=datetime(2026, 12, 1, 1))
    # 4개 업종이 아닌 시설관리
    _add_notice(isolated_db, "20261210-006", title="시설관리 용역")
    # 첨부 URL 없음 (G6)
    _add_notice(isolated_db, "20261210-007", title="직업소개 용역", with_url=False)
    # 업무구분이 용역이 아님
    _add_notice(isolated_db, "20261210-008", title="경비 용역", category="Thng")
    # 업종 코드 경계: 11721 은 1172 가 아님
    _add_notice(
        isolated_db,
        "20261210-009",
        title="시설 용역",
        license_name="/11721/다른 업종",
    )
    # 최신 차수가 적격심사가 아님 (이전 차수가 적격심사)
    _add_notice(isolated_db, "20261210-010", order="000", title="경비 용역")
    _add_notice(
        isolated_db,
        "20261210-010",
        order="001",
        title="경비 용역",
        mthd_cd="낙030022",
        mthd_nm="제한경쟁",
    )

    targets = select(isolated_db, since=SINCE)
    selected = {target.bid_ntce_no for target in targets}

    assert selected == {"20261210-001", "20261210-002", "20261210-007"}
    target = next(item for item in targets if item.bid_ntce_no == "20261210-007")
    assert target.bid_ntce_ord == "000"
    assert target.category == "Servc"


def test_core4_selection_ignores_other_orders_industry_hit(isolated_db) -> None:
    module = _load_module("scripts.reclass_batch")
    select = _symbol(module, "iter_core4_candidates")

    # 다른 차수에 업종 낱말이 있으면 모집단입니다(정본 정의: 어느 차수든 라벨 적중).
    _add_notice(isolated_db, "20261210-101", order="000", title="사무실 청소용역")
    _add_notice(isolated_db, "20261210-101", order="001", title="일반 용역")

    targets = select(isolated_db, since=SINCE)

    assert [target.bid_ntce_no for target in targets] == ["20261210-101"]
    assert targets[0].bid_ntce_ord == "001"


# ============================================================================
# 2. 판정 지연 리포트 (T1, B3)
# ============================================================================


def test_freshness_report_counts_population_and_overdue(isolated_db) -> None:
    module = _load_module("scripts.report_judge_freshness")
    build = _symbol(module, "build_freshness_report")

    _add_notice(isolated_db, "20261210-201", title="청소 용역", dt=NOW - timedelta(hours=30))
    _add_notice(isolated_db, "20261210-202", title="경비 용역", dt=NOW - timedelta(hours=2))
    _add_notice(isolated_db, "20261210-203", title="파견 용역", dt=NOW - timedelta(hours=30))
    _add_notice(isolated_db, "20261210-204", title="위생 용역", dt=NOW - timedelta(hours=2))
    _add_judged(isolated_db, "20261210-201", version=RULE_VERSION)
    _add_judged(isolated_db, "20261210-202", version=RULE_VERSION)
    # 옛 규칙 버전 행은 현 버전 판정으로 세지 않습니다.
    _add_judged(isolated_db, "20261210-204", version="r16-test")

    report = build(isolated_db, now=NOW)

    assert report["population"] == 4
    assert report["judged"] == 2
    assert report["unjudged"] == 2
    assert report["overdue_24h"] == 1
    assert report["rule_version"] == RULE_VERSION
    assert report["max_delay_hours"] == pytest.approx(30.0)
    assert next(item["bid_ntce_no"] for item in report["oldest_unjudged"]) == "20261210-203"


def test_freshness_report_cli_prints_json(isolated_db, capsys) -> None:
    module = _load_module("scripts.report_judge_freshness")
    main = _symbol(module, "main")
    _add_notice(isolated_db, "20261210-301", title="청소 용역", dt=NOW - timedelta(hours=1))

    code = main(["--json"], session_factory=lambda: isolated_db, now=NOW)

    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["population"] == 1
    assert payload["unjudged"] == 1


# ============================================================================
# 3. 일일 판정 실행 (T3)
# ============================================================================


def _run_daily(
    isolated_db: Any,
    tmp_path: Any,
    *,
    download: Any = None,
    since: datetime = SINCE,
    limit: int = 0,
) -> dict[str, Any]:
    module = _load_module("src.tasks.judge_daily_task")
    run = _symbol(module, "_run_judge_daily")

    def _never(_url: str) -> bytes | None:  # pragma: no cover - 호출되면 실패
        raise AssertionError("첨부 URL 이 없으면 내려받지 않아야 합니다")

    return run(
        isolated_db,
        since=since,
        text_cache=_FakeTextCache(),
        work_dir=tmp_path / "files",
        runtime_dir=tmp_path / "runtime",
        download=download or _never,
        now=NOW,
        limit=limit,
    )


def test_run_records_undetermined_for_notice_without_attachment(isolated_db, tmp_path) -> None:
    _add_notice(
        isolated_db, "20261216-401", title="청소 용역", dt=NOW - timedelta(hours=1), with_url=False
    )

    result = _run_daily(isolated_db, tmp_path)

    assert result["status"] == "success"
    assert result["pending"] == 1
    assert result["judged"] == 1
    assert result["written"] == 1
    assert result["undetermined"] == 1
    row = isolated_db.query(NoticeMethodReclassification).one()
    assert row.verdict == "undetermined"
    assert row.rule_version == RULE_VERSION


def test_run_skips_notice_judged_with_current_rule_version(isolated_db, tmp_path) -> None:
    _add_notice(
        isolated_db, "20261216-501", title="청소 용역", dt=NOW - timedelta(hours=1), with_url=False
    )
    _add_judged(isolated_db, "20261216-501", version=RULE_VERSION)

    result = _run_daily(isolated_db, tmp_path)

    assert result["candidates"] == 1
    assert result["skipped_existing"] == 1
    assert result["pending"] == 0
    assert result["written"] == 0
    assert _row_count(isolated_db) == 1


def test_run_is_idempotent_across_rounds(isolated_db, tmp_path) -> None:
    _add_notice(
        isolated_db, "20261216-601", title="청소 용역", dt=NOW - timedelta(hours=1), with_url=False
    )

    first = _run_daily(isolated_db, tmp_path)
    second = _run_daily(isolated_db, tmp_path)

    assert first["written"] == 1
    assert second["pending"] == 0
    assert second["written"] == 0
    assert _row_count(isolated_db) == 1


def test_run_stops_after_five_consecutive_download_failures(isolated_db, tmp_path) -> None:
    for index in range(6):
        _add_notice(
            isolated_db,
            f"20261216-7{index:02d}",
            title="청소 용역",
            dt=NOW - timedelta(hours=index + 1),
        )

    result = _run_daily(isolated_db, tmp_path, download=lambda _url: None)

    assert result["status"] == "failed"
    assert result["consecutive_failure_stop"] is True
    assert len(result["failures"]) == 5
    assert result["judged"] == 5
    assert result["unjudged"] == 1
    log_path = tmp_path / "runtime" / result["failure_log"]
    assert log_path.exists(), "실패 목록 런타임 파일이 없습니다"
    payload = json.loads(log_path.read_text(encoding="utf-8"))
    assert len(payload["failures"]) == 5


def test_run_reports_success_with_judge_and_text(isolated_db, tmp_path) -> None:
    module = _load_module("src.tasks.judge_daily_task")
    run = _symbol(module, "_run_judge_daily")
    _add_notice(isolated_db, "20261216-801", title="청소 용역", dt=NOW - timedelta(hours=1))

    verdict = SimpleNamespace(
        verdict="qualification",
        standard_name="사무용역",
        standard_issuer=None,
        standard_ref=None,
        rule_key="CHSO-1",
        pass_score=None,
        location="문단 1",
        quote="적격심사",
        quote_basis=None,
        rule_id=None,
        rule_version=RULE_VERSION,
    )
    result = run(
        isolated_db,
        since=SINCE,
        text_cache=_FakeTextCache(),
        work_dir=tmp_path / "files",
        runtime_dir=tmp_path / "runtime",
        download=lambda _url: b"pdf-bytes",
        extractor=lambda _data, _name: [
            SimpleNamespace(unit_type="para", index=1, text="적격심사 안내")
        ],
        judge=lambda *_args, **_kwargs: verdict,
        now=NOW,
    )

    assert result["status"] == "success"
    assert result["judged"] == 1
    row = isolated_db.query(NoticeMethodReclassification).one()
    assert row.verdict == "qualification"
    assert row.rule_key == "CHSO-1"


# ============================================================================
# 4. 알림 판정과 크론 등록
# ============================================================================


def test_alert_reason_rules() -> None:
    module = _load_module("src.tasks.judge_daily_task")
    reason_for = _symbol(module, "_alert_reason")

    assert reason_for({"status": "failed", "overdue_24h": 0}, None) == "status:failed"
    assert reason_for({"status": "partial", "overdue_24h": 0}, 0) == "status:partial"
    assert reason_for({"status": "success", "overdue_24h": 0}, None) is None
    # 잔량이 줄지 않으면 알립니다.
    assert reason_for({"status": "success", "overdue_24h": 7}, 7) == "backlog_not_decreasing"
    assert reason_for({"status": "success", "overdue_24h": 7}, None) == "backlog_not_decreasing"
    # 줄었으면 알리지 않습니다.
    assert reason_for({"status": "success", "overdue_24h": 3}, 7) is None


@pytest.mark.asyncio
async def test_task_notifies_once_when_run_fails(monkeypatch, tmp_path) -> None:
    module = _load_module("src.tasks.judge_daily_task")
    task = _symbol(module, "judge_daily_task")
    statuses = _symbol(module, "ScheduleClaimStatus")
    sent: list[dict[str, Any]] = []

    monkeypatch.setattr(
        module,
        "_acquire_judge_daily_claim",
        lambda: SimpleNamespace(acquired=False, status=statuses.REDIS_UNAVAILABLE, token=None),
    )
    result = {
        "status": "failed",
        "overdue_24h": 0,
        "unjudged": 12,
        "failures": [{"bid_ntce_no": "1"}],
    }
    monkeypatch.setattr(module, "_run_judge_daily_thread", lambda: dict(result))
    monkeypatch.setattr(module, "_load_state", lambda _path: {"overdue_24h": 0})
    monkeypatch.setattr(
        module, "_save_state", lambda _path, payload: sent.append({"state": payload})
    )

    async def _fake_notify(title: str, lines: list[str], *, level: str = "info") -> None:
        sent.append({"title": title, "lines": lines, "level": level})

    monkeypatch.setattr(module, "notify", _fake_notify)
    monkeypatch.setattr(module, "JUDGE_DAILY_STATE_PATH", tmp_path / "state.json", raising=False)

    outcome = await task({})

    alerts = [item for item in sent if "title" in item]
    assert len(alerts) == 1
    assert alerts[0]["level"] == "warning"
    assert outcome["alert_sent"] is True


@pytest.mark.asyncio
async def test_task_skips_when_flag_disabled(monkeypatch) -> None:
    module = _load_module("src.tasks.judge_daily_task")
    task = _symbol(module, "judge_daily_task")
    enabled = _symbol(module, "_judge_daily_enabled")
    monkeypatch.setenv("JUDGE_DAILY_ENABLED", "0")

    assert enabled() is False
    outcome = await task({})

    assert outcome["status"] == "skipped"
    assert outcome["reason"] == "disabled"


def test_cron_registers_two_daily_runs() -> None:
    worker = _load_module("src.tasks.worker")
    task = _symbol(_load_module("src.tasks.judge_daily_task"), "judge_daily_task")

    jobs = [
        job
        for job in worker.WorkerSettings.cron_jobs
        if getattr(job.coroutine, "__name__", "") == task.__name__
    ]

    assert len(jobs) == 2
    assert {(job.hour, job.minute) for job in jobs} == {(18, 30), (12, 40)}
    assert {job.timeout_s for job in jobs} == {3600}
    assert all(job.run_at_startup is False for job in jobs)


# ============================================================================
# 5. 적재기 확장 (T2)
# ============================================================================


def test_apply_judge_results_isolates_invalid_record(isolated_db) -> None:
    module = _load_module("scripts.load_method_reclass")
    apply_results = _symbol(module, "apply_judge_results")

    good = {
        "bid_ntce_no": "20261216-901",
        "bid_ntce_ord": "000",
        "category": "Servc",
        "verdict": "undetermined",
        "rule_version": RULE_VERSION,
        "judged_at": NOW.isoformat(),
    }
    broken = {"bid_ntce_ord": "000", "category": "Servc", "verdict": "undetermined"}

    summary = apply_results(isolated_db, [good, broken])

    assert summary["written"] == 1
    assert summary["accepted"] == 1
    assert len(summary["errors"]) == 1
    assert summary["verdicts"] == {"undetermined": 1}
    assert _row_count(isolated_db) == 1
