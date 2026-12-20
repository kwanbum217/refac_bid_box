"""4개 업종 키 커버리지 이력과 하락 알림 시험.

일일 판정 고리 끝에 정본 모집단의 키 커버리지를 계산해
`data/judge_daily/coverage_history.jsonl` 에 한 줄 남기고, 100% 미만이면 키 없음
목록을 함께 기록하며, 전날보다 떨어지면 기존 notifier 로 알립니다. 분모 제외는
결정 목록(`config/core4_coverage_exclusions.yaml`)으로만 뺍니다.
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
    title: str = "청소 용역",
    dt: datetime = datetime(2026, 3, 2, 1),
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


def _add_judged(
    session: Any,
    bid_no: str,
    *,
    order: str = "000",
    version: str = RULE_VERSION,
    rule_key: str | None = "CHSO-1",
    verdict: str = "undetermined",
) -> None:
    session.add(
        NoticeMethodReclassification(
            bid_ntce_no=bid_no,
            bid_ntce_ord=order,
            category="Servc",
            verdict=verdict,
            rule_key=rule_key,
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


# ============================================================================
# 1. 분모 제외 목록 - 결정 사항을 설정 파일 하나로 고정합니다
# ============================================================================


def test_exclusions_config_marks_decided_notices() -> None:
    module = _load_module("src.tasks.core4_coverage_history")
    load_exclusions = _symbol(module, "load_exclusions")

    table = load_exclusions()

    expected = {
        "R26BK01882137": ("2026-12-15", "text_not_found"),
        "R26BK01680099": ("2026-12-16", "text_not_found"),
        "R26BK01726855": ("2026-12-16", "text_not_found"),
        "R26BK01783484": ("2026-12-16", "text_not_found"),
        "R26BK01809122": ("2026-12-16", "text_not_found"),
        "R26BK01277917": ("2026-12-16", "not_eligible_screening"),
        "R26BK01859078": ("2026-12-20", "not_eligible_screening"),
        "R26BK01344220": ("2026-12-20", "text_not_found"),
    }
    assert set(table) == set(expected)
    for bid_no, (decided_at, reason) in expected.items():
        entry = table[bid_no]
        assert entry["decided_at"] == decided_at
        assert entry["reason"] == reason


def test_load_exclusions_rejects_unknown_reason(tmp_path) -> None:
    module = _load_module("src.tasks.core4_coverage_history")
    load_exclusions = _symbol(module, "load_exclusions")
    path = tmp_path / "exclusions.yaml"
    path.write_text(
        "entries:\n"
        "  - bid_ntce_no: 'R26BK00000001'\n"
        "    decided_at: '2026-12-16'\n"
        "    reason: 'unknown_kind'\n",
        encoding="utf-8",
    )

    with pytest.raises(ValueError):
        load_exclusions(path)


# ============================================================================
# 2. 키 커버리지 계산 - 정본 모집단과 분모 제외
# ============================================================================


def test_coverage_subtracts_decided_exclusions_from_denominator(isolated_db) -> None:
    module = _load_module("src.tasks.core4_coverage_history")
    compute = _symbol(module, "compute_key_coverage")
    for index in range(1, 5):
        _add_notice(
            isolated_db,
            f"R26BK0000000{index}",
            dt=datetime(2026, 3, index + 1),
        )
    _add_judged(isolated_db, "R26BK00000001", rule_key="CHSO-1")
    _add_judged(isolated_db, "R26BK00000002", rule_key="CHSO-2")
    exclusions = {
        "R26BK00000004": {
            "decided_at": "2026-12-16",
            "reason": "text_not_found",
            "note": "원문 미지목",
        },
        "R26BK09999999": {
            "decided_at": "2026-12-16",
            "reason": "not_eligible_screening",
            "note": "모집단 밖 공고는 세지 않는다",
        },
    }

    record = compute(isolated_db, now=NOW, exclusions=exclusions)

    assert record["measured_date"] == "2026-12-16"
    assert record["population"] == 4
    assert record["excluded"] == 1
    assert record["excluded_by_reason"] == {"text_not_found": 1}
    assert record["denominator"] == 3
    assert record["with_key"] == 2
    assert record["without_key"] == 1
    assert record["coverage_pct"] == 66.67
    assert [item["bid_ntce_no"] for item in record["missing_keys"]] == ["R26BK00000003"]


def test_coverage_counts_key_from_any_order_and_any_rule_version(isolated_db) -> None:
    module = _load_module("src.tasks.core4_coverage_history")
    compute = _symbol(module, "compute_key_coverage")
    _add_notice(isolated_db, "R26BK00000101", order="001", dt=datetime(2026, 2, 1))
    _add_notice(isolated_db, "R26BK00000101", order="002", dt=datetime(2026, 2, 5))
    _add_notice(isolated_db, "R26BK00000102", dt=datetime(2026, 2, 6))
    _add_judged(
        isolated_db,
        "R26BK00000101",
        order="001",
        version="r1-20260101",
        rule_key="CHSO-1",
    )
    _add_judged(isolated_db, "R26BK00000102", rule_key=None)

    record = compute(isolated_db, now=NOW, exclusions={})

    assert record["denominator"] == 2
    assert record["with_key"] == 1
    assert record["without_key"] == 1
    assert record["coverage_pct"] == 50.0
    assert [item["bid_ntce_no"] for item in record["missing_keys"]] == ["R26BK00000102"]


def test_coverage_omits_missing_keys_at_full_coverage(isolated_db) -> None:
    module = _load_module("src.tasks.core4_coverage_history")
    compute = _symbol(module, "compute_key_coverage")
    _add_notice(isolated_db, "R26BK00000201", dt=datetime(2026, 4, 1))
    _add_notice(isolated_db, "R26BK00000202", dt=datetime(2026, 4, 2))
    _add_judged(isolated_db, "R26BK00000201", rule_key="CHSO-1")
    _add_judged(isolated_db, "R26BK00000202", rule_key="CHSO-2")

    record = compute(isolated_db, now=NOW, exclusions={})

    assert record["coverage_pct"] == 100.0
    assert record["without_key"] == 0
    assert "missing_keys" not in record


# ============================================================================
# 3. 이력 파일과 전날 비교
# ============================================================================


def test_record_coverage_history_appends_jsonl(isolated_db, tmp_path) -> None:
    module = _load_module("src.tasks.core4_coverage_history")
    record_history = _symbol(module, "record_coverage_history")
    runtime_dir = tmp_path / "runtime"
    _add_notice(isolated_db, "R26BK00000301", dt=datetime(2026, 5, 1))
    _add_judged(isolated_db, "R26BK00000301", rule_key="CHSO-1")

    first = record_history(isolated_db, runtime_dir=runtime_dir, now=NOW)
    second = record_history(
        isolated_db,
        runtime_dir=runtime_dir,
        now=NOW + timedelta(hours=6),
    )

    history = runtime_dir / "coverage_history.jsonl"
    lines = history.read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 2
    payloads = [json.loads(line) for line in lines]
    assert payloads[0]["measured_date"] == "2026-12-16"
    assert payloads[0]["coverage_pct"] == 100.0
    assert payloads[0]["population"] == 1
    assert payloads[0]["denominator"] == 1
    assert first["coverage_dropped"] is False
    assert second["measured_at"] != first["measured_at"]


def test_record_coverage_history_flags_drop_against_previous_day(isolated_db, tmp_path) -> None:
    module = _load_module("src.tasks.core4_coverage_history")
    record_history = _symbol(module, "record_coverage_history")
    runtime_dir = tmp_path / "runtime"
    _add_notice(isolated_db, "R26BK00000401", dt=datetime(2026, 12, 14))
    _add_judged(isolated_db, "R26BK00000401", rule_key="CHSO-1")

    day1 = record_history(
        isolated_db,
        runtime_dir=runtime_dir,
        now=datetime(2026, 12, 15, 18, 30),
    )
    assert day1["coverage_pct"] == 100.0
    assert day1["previous_coverage_pct"] is None
    assert day1["coverage_dropped"] is False

    _add_notice(isolated_db, "R26BK00000402", dt=datetime(2026, 12, 15, 2))
    day2 = record_history(
        isolated_db,
        runtime_dir=runtime_dir,
        now=datetime(2026, 12, 16, 3, 30),
    )
    assert day2["denominator"] == 2
    assert day2["coverage_pct"] == 50.0
    assert day2["previous_coverage_pct"] == 100.0
    assert day2["coverage_dropped"] is True

    # 같은 날 두 번째 실행은 하루 전 기록과 비교합니다.
    same_day = record_history(
        isolated_db,
        runtime_dir=runtime_dir,
        now=datetime(2026, 12, 16, 12, 40),
    )
    assert same_day["previous_coverage_pct"] == 100.0
    assert same_day["coverage_dropped"] is True


def test_record_coverage_history_keeps_quiet_when_coverage_recovers(isolated_db, tmp_path) -> None:
    module = _load_module("src.tasks.core4_coverage_history")
    record_history = _symbol(module, "record_coverage_history")
    runtime_dir = tmp_path / "runtime"
    _add_notice(isolated_db, "R26BK00000501", dt=datetime(2026, 12, 14))
    _add_notice(isolated_db, "R26BK00000502", dt=datetime(2026, 12, 14))
    _add_judged(isolated_db, "R26BK00000501", rule_key="CHSO-1")

    day1 = record_history(
        isolated_db,
        runtime_dir=runtime_dir,
        now=datetime(2026, 12, 15, 18, 30),
    )
    assert day1["coverage_pct"] == 50.0

    _add_judged(isolated_db, "R26BK00000502", rule_key="CHSO-2")
    day2 = record_history(
        isolated_db,
        runtime_dir=runtime_dir,
        now=datetime(2026, 12, 16, 3, 30),
    )

    assert day2["coverage_pct"] == 100.0
    assert day2["previous_coverage_pct"] == 50.0
    assert day2["coverage_dropped"] is False


# ============================================================================
# 4. 일일 판정 고리 연결과 알림
# ============================================================================


def _run_daily(isolated_db: Any, tmp_path: Any) -> dict[str, Any]:
    module = _load_module("src.tasks.judge_daily_task")
    run = _symbol(module, "_run_judge_daily")

    def _never(_url: str) -> bytes | None:  # pragma: no cover - 호출되면 실패
        raise AssertionError("첨부 URL 이 없으면 내려받지 않아야 합니다")

    return run(
        isolated_db,
        since=SINCE,
        text_cache=_FakeTextCache(),
        work_dir=tmp_path / "files",
        runtime_dir=tmp_path / "runtime",
        download=_never,
        now=NOW,
    )


def test_run_judge_daily_records_key_coverage_history(isolated_db, tmp_path) -> None:
    _add_notice(
        isolated_db,
        "20261216-411",
        dt=NOW - timedelta(hours=1),
        with_url=False,
    )

    result = _run_daily(isolated_db, tmp_path)

    coverage = result["key_coverage"]
    assert coverage["population"] == 1
    assert coverage["denominator"] == 1
    assert coverage["with_key"] == 0
    assert coverage["without_key"] == 1
    assert coverage["coverage_pct"] == 0.0
    assert [item["bid_ntce_no"] for item in coverage["missing_keys"]] == ["20261216-411"]
    history = tmp_path / "runtime" / "coverage_history.jsonl"
    lines = history.read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 1
    assert json.loads(lines[0])["coverage_pct"] == 0.0


def test_run_judge_daily_survives_coverage_failure(isolated_db, tmp_path, monkeypatch) -> None:
    module = _load_module("src.tasks.judge_daily_task")
    _symbol(module, "record_coverage_history")

    def _boom(*_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError("coverage boom")

    monkeypatch.setattr(module, "record_coverage_history", _boom)
    _add_notice(
        isolated_db,
        "20261216-421",
        dt=NOW - timedelta(hours=1),
        with_url=False,
    )

    result = _run_daily(isolated_db, tmp_path)

    assert result["status"] == "success"
    assert result["judged"] == 1
    assert "key_coverage" not in result
    assert result["key_coverage_error"]["error_type"] == "RuntimeError"
    assert "coverage boom" in result["key_coverage_error"]["error"]


def test_alert_reason_flags_key_coverage_drop() -> None:
    module = _load_module("src.tasks.judge_daily_task")
    reason_for = _symbol(module, "_alert_reason")
    lines_for = _symbol(module, "_alert_lines")
    coverage = {
        "coverage_pct": 99.5,
        "previous_coverage_pct": 100.0,
        "coverage_dropped": True,
        "denominator": 200,
        "with_key": 199,
        "without_key": 1,
        "excluded": 6,
        "missing_keys": [{"bid_ntce_no": "R26BK01234567"}],
    }
    dropped = {
        "status": "success",
        "overdue_24h": 0,
        "unjudged": 0,
        "key_coverage": coverage,
    }

    assert reason_for(dropped, 0) == "key_coverage_dropped"
    lines = lines_for(dropped, "key_coverage_dropped")
    assert any("커버리지" in line and "99.50%" in line for line in lines)
    assert any("100.00%" in line for line in lines)
    assert any("R26BK01234567" in line for line in lines)

    held = {**dropped, "key_coverage": {**coverage, "coverage_dropped": False}}
    assert reason_for(held, 0) is None


@pytest.mark.asyncio
async def test_task_notifies_when_key_coverage_drops(monkeypatch, tmp_path) -> None:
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
        "status": "success",
        "overdue_24h": 0,
        "unjudged": 0,
        "failures": [],
        "key_coverage": {
            "coverage_pct": 99.5,
            "previous_coverage_pct": 100.0,
            "coverage_dropped": True,
            "denominator": 200,
            "with_key": 199,
            "without_key": 1,
            "excluded": 6,
            "missing_keys": [{"bid_ntce_no": "R26BK01234567"}],
        },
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
    assert any("커버리지" in line for line in alerts[0]["lines"])
    assert outcome["alert_sent"] is True
