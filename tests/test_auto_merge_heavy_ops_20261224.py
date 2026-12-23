from __future__ import annotations

import importlib
import subprocess
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest
from arq.jobs import serialize_job

KST = ZoneInfo("Asia/Seoul")


def _module():
    return importlib.import_module("scripts.orca_auto_merge")


def _check_heavy(module):
    checker = getattr(module, "check_heavy_operation_conflicts", None)
    assert checker is not None, "무거운 작업 회피 게이트가 없습니다"
    return checker


def _at(hour: int, minute: int, second: int = 0) -> datetime:
    return datetime(2026, 12, 24, hour, minute, second, tzinfo=KST)


class _FakeRedis:
    def __init__(self, keys: list[bytes], payloads: dict[str, bytes] | None = None, error=None):
        self.keys = keys
        self.payloads = payloads or {}
        self.error = error
        self.closed = False

    def scan_iter(self, match: str = "", count: int = 100):
        if self.error is not None:
            raise self.error
        assert match == "arq:in-progress:*"
        yield from self.keys

    def get(self, key: str):
        if self.error is not None:
            raise self.error
        return self.payloads.get(key)

    def close(self) -> None:
        self.closed = True


def _use_redis(monkeypatch, module, fake: _FakeRedis) -> _FakeRedis:
    monkeypatch.setattr(module, "_redis_client", lambda: fake)
    return fake


def _empty_redis(monkeypatch, module) -> _FakeRedis:
    return _use_redis(monkeypatch, module, _FakeRedis([]))


@pytest.fixture
def clean_merge_env(monkeypatch):
    module = _module()
    monkeypatch.setattr(module, "check_docker", lambda: True)
    monkeypatch.setattr(module, "find_busy_processes", lambda: [])
    monkeypatch.setattr(
        module, "check_main_ci_failures", lambda base="main", workflow="ci.yml": (False, "")
    )
    return module


def test_heavy_schedules_match_worker_cron_definitions() -> None:
    module = _module()
    schedules = getattr(module, "HEAVY_OPERATION_SCHEDULES_KST", None)
    assert schedules is not None, "무거운 작업 정기 시각 정의가 없습니다"
    worker = importlib.import_module("src.tasks.worker")
    expected: dict[str, set[tuple[int | None, int, int]]] = {}
    for task_name, weekday, hour, minute in schedules:
        expected.setdefault(task_name, set()).add((weekday, hour, minute))
    weekday_map = {"mon": 0, "tue": 1, "wed": 2, "thu": 3, "fri": 4, "sat": 5, "sun": 6}
    actual: dict[str, set[tuple[int | None, int, int]]] = {}
    for job in worker.WorkerSettings.cron_jobs:
        task_name = getattr(job.coroutine, "__name__", "")
        if task_name not in module.HEAVY_OPERATION_TASK_NAMES:
            continue
        weekday = job.weekday
        if isinstance(weekday, str):
            weekday = weekday_map[weekday]
        actual.setdefault(task_name, set()).add((weekday, job.hour, job.minute))
    assert actual == expected
    assert worker.HEAVY_TASK_NAMES <= module.HEAVY_OPERATION_TASK_NAMES


@pytest.mark.parametrize(
    ("moment", "task_name"),
    [
        (_at(0, 20), "core4_floor_retrain_task"),
        (_at(1, 50), "development_data_refresh_task"),
        (_at(1, 50), "nightly_schedule_task"),
        (_at(3, 20), "judge_daily_task"),
        (_at(3, 50), "drift_monitor_task"),
        (_at(5, 20), "ml_auto_promotion_task"),
        (_at(5, 27), "core4_floor_coverage_monitor_task"),
        (_at(21, 30), "judge_daily_task"),
    ],
)
def test_schedule_window_blocks_five_minutes_before_start(
    monkeypatch, moment: datetime, task_name: str
) -> None:
    module = _module()
    checker = _check_heavy(module)
    _empty_redis(monkeypatch, module)
    failures = checker(moment)
    upcoming = [item for item in failures if item["code"] == "heavy_operation_upcoming"]
    assert all(item["task"] for item in upcoming)
    assert task_name in [item["task"] for item in upcoming]


def test_lead_margin_is_ten_minutes(monkeypatch) -> None:
    module = _module()
    monkeypatch.setattr(module, "HEAVY_OPERATION_LEAD_SECONDS", 10 * 60)
    checker = _check_heavy(module)
    _empty_redis(monkeypatch, module)
    at_edge = checker(_at(0, 20))
    assert any(
        item["code"] == "heavy_operation_upcoming" and item["task"] == "core4_floor_retrain_task"
        for item in at_edge
    )
    assert checker(datetime(2026, 12, 24, 0, 19, 59, tzinfo=KST)) == []


def test_lead_margin_is_fifteen_minutes(monkeypatch) -> None:
    module = _module()
    checker = _check_heavy(module)
    _empty_redis(monkeypatch, module)
    failures = checker(_at(0, 15, 1))
    assert any(
        item["code"] == "heavy_operation_upcoming" and item["task"] == "core4_floor_retrain_task"
        for item in failures
    )
    assert checker(_at(0, 14, 59)) == []


def test_weekly_retrain_window_only_on_monday(monkeypatch) -> None:
    module = _module()
    checker = _check_heavy(module)
    _empty_redis(monkeypatch, module)
    monday = datetime(2026, 12, 28, 2, 55, tzinfo=KST)
    tuesday = datetime(2026, 12, 29, 2, 55, tzinfo=KST)
    monday_tasks = [
        item["task"] for item in checker(monday) if item["code"] == "heavy_operation_upcoming"
    ]
    tuesday_tasks = [
        item["task"] for item in checker(tuesday) if item["code"] == "heavy_operation_upcoming"
    ]
    assert monday_tasks == ["weekly_retrain_task"]
    assert tuesday_tasks == []


def test_schedule_outside_margin_and_light_jobs_do_not_block(monkeypatch) -> None:
    module = _module()
    checker = _check_heavy(module)
    _check_heavy(module)
    assert hasattr(module, "_redis_client")
    fake = _use_redis(
        monkeypatch,
        module,
        _FakeRedis(
            [
                b"arq:in-progress:cron:warm_home_summary_task:1766000000000",
                b"arq:in-progress:cron:compare_stats_snapshot_warm_task:1766000000001",
                b"arq:in-progress:cron:refresh_institution_catalog_task:1766000000002",
                b"arq:in-progress:cron:basis_amount_hourly_task:1766000000003",
                b"arq:in-progress:arq-light-job",
            ],
            {"arq:job:arq-light-job": serialize_job("warm_home_summary_task", (), {}, 1, 0)},
        ),
    )
    assert checker(_at(12, 0)) == []
    assert fake.closed is True


def test_running_heavy_cron_and_manual_jobs_are_detected(monkeypatch) -> None:
    module = _module()
    checker = _check_heavy(module)
    assert hasattr(module, "_redis_client")
    _use_redis(
        monkeypatch,
        module,
        _FakeRedis(
            [
                b"arq:in-progress:cron:core4_floor_retrain_task:1766000000000",
                b"arq:in-progress:judge_after_intraday:2026122412",
                b"arq:in-progress:arq-heavy-manual",
                b"arq:in-progress:arq-light-manual",
            ],
            {
                "arq:job:arq-heavy-manual": serialize_job("manual_retrain_task", (), {}, 1, 0),
                "arq:job:arq-light-manual": serialize_job("warm_home_summary_task", (), {}, 1, 0),
            },
        ),
    )
    failures = checker(_at(12, 0))
    running = [item for item in failures if item["code"] == "heavy_operation_running"]
    assert sorted(item["task"] for item in running) == [
        "core4_floor_retrain_task",
        "judge_daily_task",
        "manual_retrain_task",
    ]
    assert all("실행 중" in item["detail"] for item in running)


def test_redis_unavailable_fails_closed_with_reason(monkeypatch) -> None:
    module = _module()
    checker = _check_heavy(module)
    assert hasattr(module, "_redis_client")
    _use_redis(monkeypatch, module, _FakeRedis([], error=ConnectionError("redis down")))
    failures = checker(_at(12, 0))
    assert [item["code"] for item in failures] == ["heavy_operation_status_unavailable"]
    detail = failures[0]["detail"]
    assert "확인할 수 없습니다" in detail
    assert "ConnectionError" in detail
    assert "redis down" not in detail


def test_gather_preconditions_reports_heavy_conflict(tmp_path, clean_merge_env, monkeypatch):
    module = clean_merge_env
    _check_heavy(module)
    monkeypatch.setattr(module, "current_branch", lambda repo: "main")
    monkeypatch.setattr(module, "worktree_dirty_entries", lambda repo: [])
    monkeypatch.setattr(
        module,
        "check_heavy_operation_conflicts",
        lambda now=None: [
            {
                "code": "heavy_operation_running",
                "detail": "무거운 운영 작업 judge_daily_task 가 실행 중입니다.",
            }
        ],
    )
    preconditions = module.gather_preconditions(tmp_path, "main")
    assert preconditions["ok"] is False
    assert [item["code"] for item in preconditions["failures"]] == ["heavy_operation_running"]


@pytest.mark.parametrize(
    ("code", "detail", "avoided"),
    [
        (
            "heavy_operation_running",
            "무거운 운영 작업 judge_daily_task 가 실행 중입니다.",
            True,
        ),
        (
            "heavy_operation_upcoming",
            "무거운 운영 작업 nightly_schedule_task 가 시작합니다.",
            True,
        ),
        (
            "heavy_operation_status_unavailable",
            "Redis 의 arq:in-progress:* 키를 확인할 수 없습니다(ConnectionError).",
            False,
        ),
    ],
)
def test_heavy_gate_skips_without_notification_or_merge_chain(
    tmp_path, clean_merge_env, monkeypatch, code: str, detail: str, avoided: bool
):
    module = clean_merge_env
    _check_heavy(module)
    repo = tmp_path / "repo"
    repo.mkdir()
    notices: list[tuple] = []
    merge_calls: list[tuple] = []
    monkeypatch.setattr(
        module,
        "gather_preconditions",
        lambda repo_path, base: {
            "ok": False,
            "failures": [{"code": code, "detail": detail}],
        },
    )
    monkeypatch.setattr(
        module,
        "run_merge_chain",
        lambda *args, **kwargs: merge_calls.append((args, kwargs)),
    )
    monkeypatch.setattr(
        module,
        "send_notification",
        lambda *args, **kwargs: notices.append((args, kwargs)) or {"ok": True},
    )
    if avoided:
        monkeypatch.setattr(
            module,
            "load_notify_state",
            lambda repo_path: pytest.fail("heavy operation avoidance must not touch notify state"),
        )
    args = module.parse_arguments(
        [
            "--repo",
            str(repo),
            "--run-id",
            "run_test",
            "--once",
            "--notify",
            "term_coord",
        ]
    )
    payload, exit_code = module.process_once(args)
    assert exit_code == 0
    assert payload["status"] == "noop"
    assert payload["preconditions"]["failures"][0]["code"] == code
    assert merge_calls == []
    if avoided:
        assert payload["heavy_operation_avoided"] is True
        assert payload["notifications"] == []
        assert notices == []
    else:
        assert payload.get("heavy_operation_avoided") is not True
        assert len(payload["notifications"]) == 1
        assert len(notices) == 1
        assert "사전 조건" in notices[0][0][1]


def test_normal_path_merges_when_no_heavy_operations(tmp_path, clean_merge_env, monkeypatch):
    from tests.test_orca_auto_merge_20261221 import _init_repo, _run, _setup_single_pass

    module = clean_merge_env
    _check_heavy(module)
    repo = _init_repo(tmp_path)
    db_path = _setup_single_pass(repo, tmp_path, "kwanbum217/auto-normal")
    calls: list[tuple] = []
    monkeypatch.setattr(module, "check_heavy_operation_conflicts", lambda now=None: [])
    monkeypatch.setattr(
        module,
        "run_merge_chain",
        lambda *args, **kwargs: (
            calls.append((args, kwargs)) or subprocess.CompletedProcess(["merge"], 0, "{}", "")
        ),
    )
    payload, exit_code = _run(module, repo, db_path, "--once")
    assert exit_code == 0
    assert payload["status"] == "completed"
    assert [item["branch"] for item in payload["merged"]] == ["kwanbum217/auto-normal"]
    assert len(calls) == 1


def test_each_candidate_rechecks_heavy_ops_and_preserves_notify_state(
    tmp_path, clean_merge_env, monkeypatch
):
    from tests.test_orca_auto_merge_20261221 import _init_repo, _run, _setup_single_pass

    module = clean_merge_env
    _check_heavy(module)
    repo = _init_repo(tmp_path)
    db_path = _setup_single_pass(repo, tmp_path, "kwanbum217/auto-heavy")
    calls: list[tuple] = []
    notices: list[tuple] = []
    checks = iter(
        [
            [],
            [
                {
                    "code": "heavy_operation_running",
                    "detail": "무거운 운영 작업 judge_daily_task 가 실행 중입니다.",
                }
            ],
        ]
    )
    monkeypatch.setattr(module, "check_heavy_operation_conflicts", lambda now=None: next(checks))
    monkeypatch.setattr(
        module,
        "run_merge_chain",
        lambda *args, **kwargs: (
            calls.append((args, kwargs)) or subprocess.CompletedProcess(["merge"], 0, "{}", "")
        ),
    )
    monkeypatch.setattr(
        module,
        "send_notification",
        lambda *args, **kwargs: notices.append((args, kwargs)) or {"ok": True},
    )
    state_path = module.notify_state_path(repo)
    module.save_notify_state(repo, "ok", {"status": "completed"})
    before = state_path.read_text(encoding="utf-8")

    payload, exit_code = _run(module, repo, db_path, "--notify", "term_coord")

    assert exit_code == 0
    assert payload["status"] == "noop"
    assert payload["merged"] == []
    assert calls == []
    assert notices == []
    assert payload["heavy_operation_avoided"] is True
    assert payload["skipped"][-1]["reason"] == "heavy_operation_running"
    assert "judge_daily_task" in payload["skipped"][-1]["detail"]
    assert state_path.read_text(encoding="utf-8") == before


def test_candidate_avoidance_without_prior_state_sends_no_notification(
    tmp_path, clean_merge_env, monkeypatch
):
    from tests.test_orca_auto_merge_20261221 import _init_repo, _run, _setup_single_pass

    module = clean_merge_env
    _check_heavy(module)
    repo = _init_repo(tmp_path)
    db_path = _setup_single_pass(repo, tmp_path, "kwanbum217/auto-heavy-first")
    notices: list[tuple] = []
    checks = iter(
        [
            [],
            [
                {
                    "code": "heavy_operation_upcoming",
                    "detail": "무거운 운영 작업 judge_daily_task 가 시작합니다.",
                }
            ],
        ]
    )
    monkeypatch.setattr(module, "check_heavy_operation_conflicts", lambda now=None: next(checks))
    monkeypatch.setattr(
        module,
        "send_notification",
        lambda *args, **kwargs: notices.append((args, kwargs)) or {"ok": True},
    )
    payload, exit_code = _run(module, repo, db_path, "--notify", "term_coord")
    assert exit_code == 0
    assert payload["status"] == "noop"
    assert payload["notifications"] == []
    assert notices == []
    assert not module.notify_state_path(repo).exists()


def test_recovery_round_after_avoidance_does_not_duplicate_state_notification(
    tmp_path, clean_merge_env, monkeypatch
):
    from tests.test_orca_auto_merge_20261221 import _init_repo, _make_db, _run

    module = clean_merge_env
    _check_heavy(module)
    repo = _init_repo(tmp_path)
    db_path = _make_db(tmp_path, [])
    notices: list[tuple] = []
    monkeypatch.setattr(
        module, "send_notification", lambda *args, **kwargs: notices.append((args, kwargs))
    )
    module.save_notify_state(repo, "ok", {"status": "completed"})
    checks = iter(
        [
            [
                {
                    "code": "heavy_operation_running",
                    "detail": "무거운 운영 작업 judge_daily_task 가 실행 중입니다.",
                }
            ],
            [],
        ]
    )
    monkeypatch.setattr(module, "check_heavy_operation_conflicts", lambda now=None: next(checks))

    avoided, _ = _run(module, repo, db_path, "--notify", "term_coord")
    recovered, _ = _run(module, repo, db_path, "--notify", "term_coord")

    assert avoided["notifications"] == []
    assert recovered["notifications"] == []
    assert notices == []


def test_unavailable_alert_once_then_recovery_once_across_avoidance(
    tmp_path, clean_merge_env, monkeypatch
):
    from tests.test_orca_auto_merge_20261221 import _init_repo, _make_db, _run

    module = clean_merge_env
    _check_heavy(module)
    repo = _init_repo(tmp_path)
    db_path = _make_db(tmp_path, [])
    notices: list[tuple] = []
    monkeypatch.setattr(
        module,
        "send_notification",
        lambda *args, **kwargs: notices.append((args, kwargs)) or {"ok": True},
    )
    unavailable = {
        "code": "heavy_operation_status_unavailable",
        "detail": "Redis 의 arq:in-progress:* 키를 확인할 수 없습니다(ConnectionError).",
    }
    avoidance = {
        "code": "heavy_operation_running",
        "detail": "무거운 운영 작업 judge_daily_task 가 실행 중입니다.",
    }
    checks = iter(
        [
            [dict(unavailable)],
            [dict(unavailable)],
            [dict(avoidance)],
            [dict(unavailable)],
            [],
        ]
    )
    monkeypatch.setattr(module, "check_heavy_operation_conflicts", lambda now=None: next(checks))

    runs = [_run(module, repo, db_path, "--notify", "term_coord")[0] for _ in range(5)]

    assert [len(run["notifications"]) for run in runs] == [1, 0, 0, 0, 1]
    assert len(notices) == 2
    assert "사전 조건" in notices[0][0][1]
    assert "정상" in notices[1][0][1]
    assert runs[2]["heavy_operation_avoided"] is True
    assert "heavy_operation_status_unavailable" in notices[0][0][2]


def test_candidate_unavailable_uses_state_transition_notification(
    tmp_path, clean_merge_env, monkeypatch
):
    from tests.test_orca_auto_merge_20261221 import _init_repo, _run, _setup_single_pass

    module = clean_merge_env
    _check_heavy(module)
    repo = _init_repo(tmp_path)
    db_path = _setup_single_pass(repo, tmp_path, "kwanbum217/auto-unavailable")
    notices: list[tuple] = []
    merge_calls: list[tuple] = []
    unavailable = {
        "code": "heavy_operation_status_unavailable",
        "detail": "Redis 의 arq:in-progress:* 키를 확인할 수 없습니다(ConnectionError).",
    }
    avoidance = {
        "code": "heavy_operation_running",
        "detail": "무거운 운영 작업 judge_daily_task 가 실행 중입니다.",
    }
    checks = iter(
        [
            [],
            [dict(unavailable)],
            [],
            [dict(unavailable)],
            [],
            [dict(avoidance)],
            [],
            [dict(unavailable)],
        ]
    )
    monkeypatch.setattr(module, "check_heavy_operation_conflicts", lambda now=None: next(checks))
    monkeypatch.setattr(
        module,
        "run_merge_chain",
        lambda *args, **kwargs: (
            merge_calls.append((args, kwargs))
            or subprocess.CompletedProcess(["merge"], 0, "{}", "")
        ),
    )
    monkeypatch.setattr(
        module,
        "send_notification",
        lambda *args, **kwargs: notices.append((args, kwargs)) or {"ok": True},
    )

    runs = [_run(module, repo, db_path, "--notify", "term_coord")[0] for _ in range(4)]

    assert [len(run["notifications"]) for run in runs] == [1, 0, 0, 0]
    assert len(notices) == 1
    assert runs[0]["skipped"][-1]["reason"] == "heavy_operation_status_unavailable"
    assert runs[0]["preconditions"]["failures"][-1]["code"] == "heavy_operation_status_unavailable"
    assert runs[2]["heavy_operation_avoided"] is True
    assert merge_calls == []
