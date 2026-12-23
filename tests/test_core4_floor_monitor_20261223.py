"""servc_core4_floor_v1 예측 구간 적중률 일일 감시 시험."""

from __future__ import annotations

import asyncio
import shutil
import subprocess
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest


def _load_monitor():
    try:
        from src.ml import core4_floor_monitor as monitor
    except Exception as exc:  # pragma: no cover - 기준 코드에서 단언 실패로 남긴다.
        monitor = None
        import_error = exc
    else:
        import_error = None
    assert monitor is not None, f"core4_floor_monitor 를 불러오지 못했습니다: {import_error}"
    return monitor


def _write_serving_model(root: Path, cutoff: str) -> None:
    slot = root / "servc_core4_floor_v1"
    generation = slot / "generations" / "v1"
    generation.mkdir(parents=True)
    (slot / "LIVE").write_text("v1\n", encoding="utf-8")
    (generation / "metadata.json").write_text(
        '{"training_cutoff": "' + cutoff + '"}\n', encoding="utf-8"
    )


def _add_sample(
    db: Any,
    no: str,
    opened_at: datetime,
    rate: str,
    *,
    institution: str = "기관A",
    license_code: str | None = "/1167",
    raw_data: dict[str, Any] | None = None,
) -> int:
    from src.app.models.bid_restrictions import BidAnnouncementLicenseLimit
    from src.app.models.bids import BidAnnouncement, BidResult

    payload = (
        {"sucsfbidMthdCd": "낙030001", "sucsfbidLwltRate": "88.0"} if raw_data is None else raw_data
    )
    announcement = BidAnnouncement(
        bid_ntce_no=no,
        bid_ntce_ord="001",
        category="Servc",
        bid_ntce_dt=opened_at - timedelta(days=14),
        openg_dt=opened_at,
        dminstt_nm=institution,
        raw_data=payload,
    )
    result = BidResult(
        bid_ntce_no=no,
        bid_ntce_ord="001",
        category="Servc",
        rl_openg_dt=opened_at,
        sucsf_bid_rate=Decimal(rate),
    )
    db.add_all([announcement, result])
    if license_code is not None:
        db.add(
            BidAnnouncementLicenseLimit(
                bid_ntce_no=no,
                bid_ntce_ord="001",
                lmt_grp_no="1",
                lmt_sno="1",
                lcns_lmt_nm=license_code,
            )
        )
    db.flush()
    return int(announcement.id)


def _ok_prediction(monitor: Any) -> dict[str, Any]:
    return {
        "model_id": monitor.CORE4_FLOOR_MODEL_ID,
        "fallback_used": False,
        "prediction_rate": 90.0,
        "rate_low": 88.0,
        "rate_high": 92.0,
    }


def _fake_asof(
    session: Any, *, institution_name: str, reference: datetime, category_code: str
) -> dict[str, Any] | None:
    if not institution_name:
        return None
    assert category_code == "Servc"
    return {"inst_hist_rate": 61.5, "inst_sample_cnt": 17, "inst_ewm_rate": 62.5}


def test_state_directory_is_gitignored(tmp_path):
    _load_monitor()
    root = Path(__file__).resolve().parents[1]
    git_bin = shutil.which("git")
    assert git_bin is not None
    # 게이트 11 은 .git 이 없는 복사본에서 시험을 돌리므로, 저장소의 .gitignore 를
    # 임시 저장소에 옮겨 규칙 자체를 판정합니다.
    shutil.copyfile(root / ".gitignore", tmp_path / ".gitignore")
    subprocess.run([git_bin, "init", "-q", str(tmp_path)], check=True)  # noqa: S603
    ignored = subprocess.run(  # noqa: S603
        [
            git_bin,
            "-c",
            "core.excludesFile=",
            "check-ignore",
            "-q",
            "data/core4_floor_monitor/state.json",
        ],
        cwd=tmp_path,
        check=False,
    )
    assert ignored.returncode == 0, "data/core4_floor_monitor/ 가 .gitignore 에 없습니다"
    tracked = subprocess.run(  # noqa: S603
        [git_bin, "ls-files", "--error-unmatch", "data/core4_floor_monitor/state.json"],
        cwd=root,
        check=False,
        capture_output=True,
        text=True,
    )
    assert tracked.returncode != 0


def test_screen_coverage_boundaries_are_inclusive_without_tolerance():
    monitor = _load_monitor()
    assert monitor.CORE4_FLOOR_MODEL_ID == "servc_core4_floor_v1"
    assert monitor.screen_interval_covered(Decimal("88.1234"), 88.1234, 92.3456) is True
    assert monitor.screen_interval_covered(Decimal("92.3456"), 88.1234, 92.3456) is True
    assert monitor.screen_interval_covered(Decimal("88.1233"), 88.1234, 92.3456) is False
    assert monitor.screen_interval_covered(Decimal("92.3457"), 88.1234, 92.3456) is False
    assert monitor.screen_interval_covered(Decimal("87.9999"), 88.0, 92.0) is False
    assert monitor.screen_interval_covered(Decimal("92.0001"), 88.0, 92.0) is False
    assert monitor.screen_interval_covered(None, 88.0, 92.0) is False


def test_threshold_window_and_insufficient_sample_rules():
    monitor = _load_monitor()
    assert monitor.WINDOW_SIZE == 300
    assert monitor.MIN_SAMPLE_SIZE == 200
    assert monitor.COVERAGE_THRESHOLD == 0.88
    assert monitor.classify_status(199, 199) == "insufficient_sample"
    assert monitor.classify_status(175, 200) == "below_threshold"
    assert monitor.classify_status(176, 200) == "ok"
    assert monitor.classify_status(263, 300) == "below_threshold"
    assert monitor.classify_status(264, 300) == "ok"
    assert monitor.classify_status(0, 0) == "insufficient_sample"


def test_notification_repeat_suppression_state_change_and_recovery():
    monitor = _load_monitor()
    now = datetime(2026, 12, 25, 5, 37)
    below = {"status": "below_threshold", "sample_count": 300, "coverage": 0.5}
    ok = {"status": "ok", "sample_count": 300, "coverage": 1.0}
    insufficient = {"status": "insufficient_sample", "sample_count": 10, "coverage": 0.5}
    unavailable = {"status": "model_unavailable", "reason": "model_not_installed"}
    failed = {"status": "prediction_failing", "sample_count": 0}

    first = monitor.decide_notification({}, below, now)
    assert first["notify"] is True
    assert first["kind"] == "warning"
    state = monitor.build_next_state(
        {}, below, now, notified=True, notification_reason=first["reason"]
    )
    assert state["last_notified_status"] == "below_threshold"

    same_next_day = monitor.decide_notification(state, below, now + timedelta(days=1))
    assert same_next_day["notify"] is False
    assert same_next_day["suppressed"] is True
    state_same = monitor.build_next_state(
        state, below, now + timedelta(days=1), notified=False, notification_reason="suppressed"
    )
    assert state_same["last_notified_at"] == now.isoformat()

    weekly = monitor.decide_notification(state_same, below, now + timedelta(days=7))
    assert weekly["notify"] is True
    assert weekly["reason"] == "repeat_interval"

    recovered = monitor.decide_notification(state, ok, now + timedelta(days=1))
    assert recovered["notify"] is True
    assert recovered["kind"] == "recovery"

    healthy = monitor.decide_notification(
        monitor.build_next_state(
            state, ok, now + timedelta(days=1), notified=True, notification_reason="recovered"
        ),
        ok,
        now + timedelta(days=2),
    )
    assert healthy["notify"] is False
    assert monitor.decide_notification({}, insufficient, now)["notify"] is False
    assert monitor.decide_notification({}, unavailable, now)["notify"] is True
    assert monitor.decide_notification({}, failed, now)["notify"] is True

    unavailable_state = monitor.build_next_state(
        {}, unavailable, now, notified=True, notification_reason="state_changed"
    )
    assert (
        monitor.decide_notification(unavailable_state, unavailable, now + timedelta(days=1))[
            "notify"
        ]
        is False
    )
    assert (
        monitor.decide_notification(unavailable_state, unavailable, now + timedelta(days=7))[
            "notify"
        ]
        is True
    )
    changed = monitor.decide_notification(unavailable_state, failed, now + timedelta(days=1))
    assert changed["notify"] is True
    assert changed["reason"] == "state_changed"
    recovered_from_failure = monitor.decide_notification(
        unavailable_state, ok, now + timedelta(days=1)
    )
    assert recovered_from_failure["kind"] == "recovery"


def test_serving_metadata_cutoff_and_missing_or_corrupt_model(tmp_path):
    monitor = _load_monitor()
    root = tmp_path / "models"
    _write_serving_model(root, "2026-12-20T10:00:00")
    cutoff, installed, reason = monitor.resolve_serving_training_cutoff(root)
    assert cutoff == datetime(2026, 12, 20, 10, 0)
    assert installed is True
    assert reason is None

    missing_root = tmp_path / "empty"
    cutoff, installed, reason = monitor.resolve_serving_training_cutoff(missing_root)
    assert cutoff is None
    assert installed is False
    assert reason == "model_not_installed"

    corrupt = tmp_path / "corrupt"
    slot = corrupt / "servc_core4_floor_v1"
    generation = slot / "generations" / "v1"
    generation.mkdir(parents=True)
    (slot / "LIVE").write_text("v1\n", encoding="utf-8")
    (generation / "metadata.json").write_text("{broken", encoding="utf-8")
    cutoff, installed, reason = monitor.resolve_serving_training_cutoff(corrupt)
    assert cutoff is None
    assert installed is True
    assert reason == "metadata_unreadable"


def test_filters_non_target_cutoff_unused_model_and_asof_overrides(isolated_db):
    monitor = _load_monitor()
    db = isolated_db
    cutoff = datetime(2026, 12, 20, 10, 0)
    before_cutoff = _add_sample(db, "C-BEFORE", cutoff - timedelta(minutes=1), "90.0000")
    at_cutoff = _add_sample(db, "C-EQUAL", cutoff, "90.0000")
    hit_id = _add_sample(db, "C-HIT", datetime(2026, 12, 21, 10, 0), "88.0000")
    fallback_id = _add_sample(db, "C-FALLBACK", datetime(2026, 12, 22, 10, 0), "80.0000")
    miss_id = _add_sample(db, "C-MISS", datetime(2026, 12, 23, 10, 0), "93.0000")
    no_institution_id = _add_sample(
        db,
        "C-NOINST",
        datetime(2026, 12, 24, 10, 0),
        "90.0000",
        institution="",
    )
    no_license_id = _add_sample(
        db,
        "C-NOLICENSE",
        datetime(2026, 12, 25, 10, 0),
        "90.0000",
        license_code=None,
    )
    no_floor_id = _add_sample(
        db,
        "C-NOFLOOR",
        datetime(2026, 12, 26, 10, 0),
        "90.0000",
        raw_data={"sucsfbidMthdCd": "낙030005", "sucsfbidLwltRate": "88.0"},
    )
    db.commit()

    predicted_ids: list[int] = []
    overrides_seen: list[dict[str, Any]] = []

    def fake_predict(session: Any, bid_id: int, overrides: dict[str, Any]) -> dict[str, Any]:
        predicted_ids.append(bid_id)
        overrides_seen.append(dict(overrides))
        if bid_id == fallback_id:
            return {
                "model_id": "servc_institution_v1",
                "fallback_used": True,
                "prediction_rate": 90.0,
                "rate_low": 88.0,
                "rate_high": 92.0,
            }
        return _ok_prediction(monitor)

    now = datetime(2026, 12, 27, 5, 37)
    report = monitor.evaluate_core4_floor_coverage(
        db,
        now=now,
        training_cutoff=cutoff,
        predict_fn=fake_predict,
        asof_fn=_fake_asof,
        window_size=10,
        min_sample_size=2,
        batch_size=2,
    )
    assert before_cutoff not in predicted_ids
    assert at_cutoff not in predicted_ids
    assert no_license_id not in predicted_ids
    assert no_floor_id not in predicted_ids
    assert no_institution_id not in predicted_ids
    assert sorted(predicted_ids) == sorted([hit_id, fallback_id, miss_id])
    assert report["sample_count"] == 2
    assert report["hit_count"] == 1
    assert report["coverage"] == pytest.approx(0.5)
    assert report["status"] == "below_threshold"
    assert report["candidate_count"] == 5
    assert report["target_count"] == 4
    assert report["non_target_count"] == 1
    assert report["excluded_count"] == 1
    assert report["prediction_attempt_count"] == 3
    assert report["prediction_failure_count"] == 1
    assert report["unused_model_count"] == 1
    assert report["period"] == {
        "start": datetime(2026, 12, 21, 10, 0).isoformat(),
        "end": datetime(2026, 12, 23, 10, 0).isoformat(),
    }
    assert report["avg_width"] == pytest.approx(4.0)
    assert report["avg_error"] == pytest.approx(2.5)
    assert report["training_cutoff"] == cutoff.isoformat()
    assert report["query_elapsed_ms"] >= 0.0
    assert report["applicability_elapsed_ms"] >= 0.0
    assert report["asof_elapsed_ms"] >= 0.0
    assert report["scan_elapsed_ms"] >= 0.0
    assert overrides_seen
    assert all(
        item == {"inst_hist_rate": 61.5, "inst_sample_cnt": 17, "inst_ewm_rate": 62.5}
        for item in overrides_seen
    )

    insufficient = monitor.evaluate_core4_floor_coverage(
        db,
        now=now,
        training_cutoff=cutoff,
        predict_fn=fake_predict,
        asof_fn=_fake_asof,
    )
    assert insufficient["status"] == "insufficient_sample"
    assert insufficient["sample_count"] == 2
    assert monitor.decide_notification({}, insufficient, now)["notify"] is False


def test_model_unavailable_and_switch_off(isolated_db, tmp_path, monkeypatch):
    monitor = _load_monitor()
    from src.app.core import config as app_config

    monkeypatch.setattr(app_config, "ML_CORE4_FLOOR_MODEL_ENABLED", True)
    state_path = tmp_path / "state.json"
    sent: list[tuple[str, list[str]]] = []
    now = datetime(2026, 12, 25, 5, 37)
    result = monitor.run_core4_floor_coverage_monitor(
        isolated_db,
        now=now,
        state_path=state_path,
        model_root=tmp_path / "missing-models",
        notify_fn=lambda title, lines: sent.append((title, lines)),
    )
    assert result["status"] == "model_unavailable"
    assert result["reason"] == "model_not_installed"
    assert result["sample_count"] == 0
    assert result["model_installed"] is False
    assert result["alert"]["notify"] is True
    assert result["notified"] is True
    assert len(sent) == 1
    assert "모델 사용 불가" in sent[0][0]
    assert "ML_CORE4_FLOOR_MODEL_ENABLED=false" in "\n".join(sent[0][1])
    persisted = monitor.load_state(state_path)
    assert persisted["status"] == "model_unavailable"
    assert persisted["reason"] == "model_not_installed"
    assert persisted["last_notified_status"] == "model_unavailable"

    before = state_path.read_text(encoding="utf-8")
    monkeypatch.setattr(app_config, "ML_CORE4_FLOOR_MODEL_ENABLED", False)
    skipped = monitor.run_core4_floor_coverage_monitor(
        isolated_db,
        now=now + timedelta(days=1),
        state_path=state_path,
        model_root=tmp_path / "missing-models",
    )
    assert skipped == {"status": "skipped", "reason": "disabled"}
    assert state_path.read_text(encoding="utf-8") == before


def test_daily_suppression_weekly_repeat_and_recovery_alert(isolated_db, tmp_path, monkeypatch):
    monitor = _load_monitor()
    from sqlalchemy import select

    from src.app.core import config as app_config
    from src.app.models.bids import BidResult

    monkeypatch.setattr(app_config, "ML_CORE4_FLOOR_MODEL_ENABLED", True)
    model_root = tmp_path / "models"
    _write_serving_model(model_root, "2026-12-20T10:00:00")
    db = isolated_db
    _add_sample(db, "C-OK", datetime(2026, 12, 21, 10, 0), "90.0000")
    _add_sample(db, "C-MISS", datetime(2026, 12, 22, 10, 0), "80.0000")
    db.commit()

    def fake_predict(session: Any, bid_id: int, overrides: dict[str, Any]) -> dict[str, Any]:
        return _ok_prediction(monitor)

    state_path = tmp_path / "state.json"
    sent: list[tuple[str, list[str]]] = []

    def notify_fn(title: str, lines: list[str]) -> None:
        sent.append((title, lines))

    now = datetime(2026, 12, 25, 5, 37)
    first = monitor.run_core4_floor_coverage_monitor(
        db,
        now=now,
        state_path=state_path,
        predict_fn=fake_predict,
        asof_fn=_fake_asof,
        model_root=model_root,
        notify_fn=notify_fn,
        window_size=2,
        min_sample_size=2,
    )
    assert first["status"] == "below_threshold"
    assert first["coverage"] == pytest.approx(0.5)
    assert first["alert"]["notify"] is True
    assert first["notified"] is True
    assert len(sent) == 1
    title, lines = sent[0]
    body = "\n".join(lines)
    assert "경고" in title
    assert "50.00%" in body
    assert "표본: 최근 개찰 2건" in body
    assert "기간:" in body
    assert "평균 구간 폭" in body
    assert "평균 오차" in body
    assert "ML_CORE4_FLOOR_MODEL_ENABLED=false" in body
    assert monitor.core4_floor_flag_enabled() is True

    same_next_day = monitor.run_core4_floor_coverage_monitor(
        db,
        now=now + timedelta(days=1),
        state_path=state_path,
        predict_fn=fake_predict,
        asof_fn=_fake_asof,
        model_root=model_root,
        notify_fn=notify_fn,
        window_size=2,
        min_sample_size=2,
    )
    assert same_next_day["notified"] is False
    assert same_next_day["alert"]["suppressed"] is True
    assert len(sent) == 1
    assert monitor.load_state(state_path)["last_notified_at"] == now.isoformat()

    weekly = monitor.run_core4_floor_coverage_monitor(
        db,
        now=now + timedelta(days=8),
        state_path=state_path,
        predict_fn=fake_predict,
        asof_fn=_fake_asof,
        model_root=model_root,
        notify_fn=notify_fn,
        window_size=2,
        min_sample_size=2,
    )
    assert weekly["notified"] is True
    assert weekly["alert"]["reason"] == "repeat_interval"
    assert len(sent) == 2

    result_row = db.execute(
        select(BidResult).where(BidResult.rl_openg_dt == datetime(2026, 12, 22, 10, 0))
    ).scalar_one()
    result_row.sucsf_bid_rate = Decimal("90.0000")
    db.commit()

    recovered = monitor.run_core4_floor_coverage_monitor(
        db,
        now=now + timedelta(days=9),
        state_path=state_path,
        predict_fn=fake_predict,
        asof_fn=_fake_asof,
        model_root=model_root,
        notify_fn=notify_fn,
        window_size=2,
        min_sample_size=2,
    )
    assert recovered["status"] == "ok"
    assert recovered["coverage"] == pytest.approx(1.0)
    assert recovered["notified"] is True
    assert recovered["alert"]["kind"] == "recovery"
    assert len(sent) == 3
    assert "회복" in sent[2][0]
    assert "ML_CORE4_FLOOR_MODEL_ENABLED=false" in "\n".join(sent[2][1])

    healthy_again = monitor.run_core4_floor_coverage_monitor(
        db,
        now=now + timedelta(days=10),
        state_path=state_path,
        predict_fn=fake_predict,
        asof_fn=_fake_asof,
        model_root=model_root,
        notify_fn=notify_fn,
        window_size=2,
        min_sample_size=2,
    )
    assert healthy_again["notified"] is False
    assert len(sent) == 3


def test_prediction_failures_alert_and_recover(isolated_db, tmp_path, monkeypatch):
    monitor = _load_monitor()
    from src.app.core import config as app_config

    monkeypatch.setattr(app_config, "ML_CORE4_FLOOR_MODEL_ENABLED", True)
    model_root = tmp_path / "models"
    _write_serving_model(model_root, "2026-12-20T10:00:00")
    db = isolated_db
    _add_sample(db, "C-FAIL-1", datetime(2026, 12, 21, 10, 0), "90.0000")
    _add_sample(db, "C-FAIL-2", datetime(2026, 12, 22, 10, 0), "90.0000")
    db.commit()

    def failing_predict(session: Any, bid_id: int, overrides: dict[str, Any]) -> dict[str, Any]:
        return {"error": "model unavailable", "error_code": "ModelError"}

    def ok_predict(session: Any, bid_id: int, overrides: dict[str, Any]) -> dict[str, Any]:
        return _ok_prediction(monitor)

    state_path = tmp_path / "state.json"
    sent: list[tuple[str, list[str]]] = []

    def notify_fn(title: str, lines: list[str]) -> None:
        sent.append((title, lines))

    now = datetime(2026, 12, 25, 5, 37)
    failed = monitor.run_core4_floor_coverage_monitor(
        db,
        now=now,
        state_path=state_path,
        predict_fn=failing_predict,
        asof_fn=_fake_asof,
        model_root=model_root,
        notify_fn=notify_fn,
        window_size=2,
        min_sample_size=2,
    )
    assert failed["status"] == "prediction_failing"
    assert failed["prediction_attempt_count"] == 2
    assert failed["prediction_failure_count"] == 2
    assert failed["prediction_failure_ratio"] == pytest.approx(1.0)
    assert failed["alert"]["notify"] is True
    assert failed["notified"] is True
    assert len(sent) == 1
    assert "예측 실패" in sent[0][0]
    assert "2/2건" in "\n".join(sent[0][1])

    suppressed = monitor.run_core4_floor_coverage_monitor(
        db,
        now=now + timedelta(days=1),
        state_path=state_path,
        predict_fn=failing_predict,
        asof_fn=_fake_asof,
        model_root=model_root,
        notify_fn=notify_fn,
        window_size=2,
        min_sample_size=2,
    )
    assert suppressed["notified"] is False
    assert len(sent) == 1

    recovered = monitor.run_core4_floor_coverage_monitor(
        db,
        now=now + timedelta(days=2),
        state_path=state_path,
        predict_fn=ok_predict,
        asof_fn=_fake_asof,
        model_root=model_root,
        notify_fn=notify_fn,
        window_size=2,
        min_sample_size=2,
    )
    assert recovered["status"] == "ok"
    assert recovered["notified"] is True
    assert recovered["alert"]["kind"] == "recovery"
    assert len(sent) == 2


def test_monitor_exception_writes_error_state_and_alerts_with_suppression(
    isolated_db, tmp_path, monkeypatch
):
    monitor = _load_monitor()
    from src.app.core import config as app_config

    monkeypatch.setattr(app_config, "ML_CORE4_FLOOR_MODEL_ENABLED", True)

    def raise_error(*args: Any, **kwargs: Any) -> dict[str, Any]:
        raise RuntimeError("db timeout")

    monkeypatch.setattr(monitor, "evaluate_core4_floor_coverage", raise_error)
    state_path = tmp_path / "error-state.json"
    sent: list[tuple[str, list[str]]] = []

    def notify_fn(title: str, lines: list[str]) -> None:
        sent.append((title, lines))

    now = datetime(2026, 12, 25, 5, 37)
    result = monitor.run_core4_floor_coverage_monitor(
        isolated_db,
        now=now,
        state_path=state_path,
        notify_fn=notify_fn,
    )
    assert result["status"] == "monitor_error"
    assert result["error_type"] == "RuntimeError"
    assert "db timeout" in result["error"]
    assert result["alert"]["notify"] is True
    assert result["notified"] is True
    assert len(sent) == 1
    assert "감시 실패" in sent[0][0]
    assert "RuntimeError" in "\n".join(sent[0][1])
    persisted = monitor.load_state(state_path)
    assert persisted["status"] == "monitor_error"
    assert persisted["last_notified_status"] == "monitor_error"

    suppressed = monitor.run_core4_floor_coverage_monitor(
        isolated_db,
        now=now + timedelta(days=1),
        state_path=state_path,
        notify_fn=notify_fn,
    )
    assert suppressed["status"] == "monitor_error"
    assert suppressed["notified"] is False
    assert len(sent) == 1

    repeated = monitor.run_core4_floor_coverage_monitor(
        isolated_db,
        now=now + timedelta(days=8),
        state_path=state_path,
        notify_fn=notify_fn,
    )
    assert repeated["notified"] is True
    assert len(sent) == 2


def test_evaluate_helper_converts_exception_to_error_report(monkeypatch):
    monitor = _load_monitor()
    from src.app.core import db as db_module

    class FakeSession:
        closed = False

        def close(self) -> None:
            self.closed = True

    fake_session = FakeSession()
    monkeypatch.setattr(db_module, "SessionLocal", lambda: fake_session)

    def raise_error(*args: Any, **kwargs: Any) -> dict[str, Any]:
        raise ValueError("session failure")

    monkeypatch.setattr(monitor, "evaluate_core4_floor_coverage", raise_error)
    report = monitor._evaluate_in_new_session(datetime(2026, 12, 25, 5, 37))
    assert report["status"] == "monitor_error"
    assert report["error_type"] == "ValueError"
    assert "session failure" in report["error"]
    assert fake_session.closed is True


@pytest.mark.asyncio
async def test_monitor_task_waits_for_auto_promotion_heavy_guard(tmp_path, monkeypatch):
    monitor = _load_monitor()
    from src.app.core import config as app_config
    from src.tasks import worker

    monkeypatch.setattr(app_config, "ML_CORE4_FLOOR_MODEL_ENABLED", True)
    monkeypatch.setattr(monitor, "default_state_path", lambda: tmp_path / "state.json")
    assert "ml_auto_promotion_task" in worker.HEAVY_TASK_NAMES
    assert "core4_floor_coverage_monitor_task" in worker.HEAVY_TASK_NAMES
    assert monitor.CORE4_FLOOR_COVERAGE_MONITOR_JOB_TIMEOUT_SECONDS == 10800
    assert monitor.CORE4_FLOOR_COVERAGE_MONITOR_TIMEZONE == "Asia/Seoul"

    worker.reset_heavy_task_lock()
    started = asyncio.Event()
    release = asyncio.Event()
    evaluated = asyncio.Event()

    def fake_evaluate(now: datetime) -> dict[str, Any]:
        evaluated.set()
        report = monitor._empty_report(now)
        report["status"] = "insufficient_sample"
        report["reason"] = "test"
        return report

    monkeypatch.setattr(monitor, "_evaluate_in_new_session", fake_evaluate)

    async def auto_promotion_holder() -> None:
        async with worker.heavy_task_guard("ml_auto_promotion_task"):
            started.set()
            await release.wait()

    holder = asyncio.create_task(auto_promotion_holder())
    await asyncio.wait_for(started.wait(), timeout=1)
    monitor_task = asyncio.create_task(monitor.core4_floor_coverage_monitor_task({}))
    await asyncio.sleep(0.05)
    try:
        assert evaluated.is_set() is False
        assert monitor_task.done() is False
        release.set()
        await asyncio.wait_for(holder, timeout=1)
        result = await asyncio.wait_for(monitor_task, timeout=2)
        assert evaluated.is_set() is True
        assert result["status"] == "insufficient_sample"
    finally:
        release.set()
        if not holder.done():
            await holder
        if not monitor_task.done():
            monitor_task.cancel()
        worker.reset_heavy_task_lock()


def test_worker_cron_registers_kst_time_without_overlap():
    monitor = _load_monitor()
    from src.tasks.worker import WorkerSettings

    assert monitor.CORE4_FLOOR_COVERAGE_MONITOR_TIMEZONE == "Asia/Seoul"
    assert monitor.CORE4_FLOOR_COVERAGE_MONITOR_HOUR == 5
    assert monitor.CORE4_FLOOR_COVERAGE_MONITOR_MINUTE == 37

    function_names = [
        getattr(getattr(fn, "coroutine", fn), "__name__", "") for fn in WorkerSettings.functions
    ]
    assert "core4_floor_coverage_monitor_task" in function_names

    jobs = [
        job
        for job in WorkerSettings.cron_jobs
        if getattr(getattr(job, "coroutine", job), "__name__", "")
        == "core4_floor_coverage_monitor_task"
    ]
    assert len(jobs) == 1
    job = jobs[0]
    assert job.hour in (5, {5})
    assert job.minute in (37, {37})
    assert job.run_at_startup is False
    assert job.timeout_s == monitor.CORE4_FLOOR_COVERAGE_MONITOR_JOB_TIMEOUT_SECONDS

    def covers(field: Any, target: int) -> bool:
        if field is None:
            return True
        if isinstance(field, (set, frozenset, list, tuple)):
            return target in field
        if isinstance(field, range):
            return target in field
        return field == target

    for other in WorkerSettings.cron_jobs:
        if other is job:
            continue
        other_name = getattr(getattr(other, "coroutine", other), "__name__", "")
        if other_name == "core4_floor_coverage_monitor_task":
            continue
        assert not (
            covers(getattr(other, "hour", None), 5) and covers(getattr(other, "minute", None), 37)
        ), f"기존 작업 {other_name} 과 KST 05:37 이 겹칩니다"


def test_corrupt_metadata_alerts_model_unavailable(isolated_db, tmp_path, monkeypatch):
    monitor = _load_monitor()
    from src.app.core import config as app_config

    monkeypatch.setattr(app_config, "ML_CORE4_FLOOR_MODEL_ENABLED", True)
    root = tmp_path / "corrupt-models"
    slot = root / "servc_core4_floor_v1"
    generation = slot / "generations" / "v1"
    generation.mkdir(parents=True)
    (slot / "LIVE").write_text("v1\n", encoding="utf-8")
    (generation / "metadata.json").write_text("{broken", encoding="utf-8")
    state_path = tmp_path / "state.json"
    sent: list[tuple[str, list[str]]] = []

    def notify_fn(title: str, lines: list[str]) -> None:
        sent.append((title, lines))

    result = monitor.run_core4_floor_coverage_monitor(
        isolated_db,
        now=datetime(2026, 12, 25, 5, 37),
        state_path=state_path,
        model_root=root,
        notify_fn=notify_fn,
    )
    assert result["status"] == "model_unavailable"
    assert result["reason"] == "metadata_unreadable"
    assert result["model_installed"] is True
    assert result["notified"] is True
    assert len(sent) == 1
    assert "모델 사용 불가" in sent[0][0]
    assert "metadata_unreadable" in "\n".join(sent[0][1])
    assert monitor.load_state(state_path)["reason"] == "metadata_unreadable"
