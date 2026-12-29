"""Astra 체험 예산 판정·원장·요약 도구 시험.

모든 시험은 임시 폴더의 합성 기록만 쓴다. 실제 홈 폴더(~/.codex)를 읽지 않는다.
새 심볼 import 는 시험 함수 안에서만 한다.
"""

from __future__ import annotations

import json
import subprocess  # CLI 진입점 시험용
import sys
from datetime import datetime
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "scripts" / "orchestration"
ROLES_PATH = REPO_ROOT / "docs" / "orchestration" / "roles.yaml"
LEDGER_PATH = REPO_ROOT / "data" / "orchestration" / "ledger.jsonl"

NOW = "2026-12-27T05:00:00Z"
FUTURE_5H = "2026-12-27T09:00:00Z"
FUTURE_WEEKLY = "2027-01-03T00:00:00Z"
PAST_5H = "2026-12-27T04:00:00Z"
PAST_WEEKLY = "2026-12-20T00:00:00Z"


def _epoch(iso: str) -> int:
    return int(datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp())


def _window(minutes: int, used_percent: float, resets_at: int) -> dict:
    return {
        "used_percent": used_percent,
        "window_minutes": minutes,
        "resets_at": resets_at,
    }


def _token_count(
    timestamp: str,
    *,
    limit_id: str = "codex",
    plan_type: str | None = "team",
    primary: dict | None = None,
    secondary: dict | None = None,
) -> dict:
    return {
        "timestamp": timestamp,
        "type": "event_msg",
        "payload": {
            "type": "token_count",
            "rate_limits": {
                "limit_id": limit_id,
                "plan_type": plan_type,
                "primary": primary,
                "secondary": secondary,
            },
            "info": {
                "total_token_usage": {
                    "input_tokens": 100,
                    "cached_input_tokens": 20,
                    "output_tokens": 10,
                    "reasoning_output_tokens": 5,
                    "total_tokens": 110,
                }
            },
        },
    }


def _write_session(root: Path, relative: str, lines: list[dict]) -> Path:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    text = "\n".join(json.dumps(line, ensure_ascii=False) for line in lines) + "\n"
    path.write_text(text, encoding="utf-8")
    return path


def _run_cli(script_name: str, args: list[str]) -> subprocess.CompletedProcess[str]:
    script = SCRIPTS_DIR / script_name
    assert script.is_file(), f"스크립트가 없습니다: {script}"
    return subprocess.run(  # noqa: S603
        [sys.executable, str(script), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        check=False,
    )


def test_roles_yaml_holds_sheet_and_astra_initial_values() -> None:
    assert ROLES_PATH.is_file(), "roles.yaml 이 없습니다."
    text = ROLES_PATH.read_text(encoding="utf-8")
    assert "scripts/orca_model_router.py" in text
    assert ".agents/policies/risk_tiers.yaml" in text

    import yaml

    data = yaml.safe_load(text)
    sheet = data["sheet"]
    assert sheet["model"] == "gpt-6.3-astra"
    assert sheet["plan_type"] == "team"
    assert sheet["limit_id"] == "codex"
    assert sheet["concurrent_sessions"] == 1
    assert sheet["five_hour"] == {
        "window_minutes": 300,
        "warn_percent": 50,
        "block_percent": 85,
    }
    assert sheet["weekly"]["window_minutes"] == 10080
    assert sheet["weekly"]["block_percent"] == 80

    astra = data["astra"]
    review = astra["review"]
    assert review["effort"] == "high"
    assert len(review["targets"]) == 3
    assert review["wait_cap"] == 3
    assert review["rereview"] == {
        "default": 1,
        "max": 8,
        "max_requires_user_approval": True,
    }
    design = astra["design_decision"]
    assert design["effort"] == "medium"
    assert "high" in design["high_effort_condition"]
    assert len(design["domains"]) == 8
    assert len(design["call_conditions"]) == 2
    assert data["trial"]["started_on"] == "2026-12-27"
    assert "초기값" in data["trial"]["status"]


@pytest.mark.parametrize(
    ("five_used", "weekly_used", "expected_decision", "expected_exit"),
    [
        (49.9, 0.0, "allow", 0),
        (50.0, 0.0, "warn", 10),
        (84.9, 0.0, "warn", 10),
        (85.0, 0.0, "block", 20),
        (0.0, 79.9, "allow", 0),
        (0.0, 80.0, "block", 20),
    ],
)
def test_budget_thresholds(
    tmp_path: Path,
    five_used: float,
    weekly_used: float,
    expected_decision: str,
    expected_exit: int,
) -> None:
    assert ROLES_PATH.is_file(), "roles.yaml 이 없습니다."
    root = tmp_path / "sessions"
    record = _token_count(
        "2026-12-27T04:50:21Z",
        primary=_window(300, five_used, _epoch(FUTURE_5H)),
        secondary=_window(10080, weekly_used, _epoch(FUTURE_WEEKLY)),
    )
    _write_session(root, "2026/12/27/rollout-threshold.jsonl", [record])

    proc = _run_cli(
        "budget_check.py",
        ["--sessions-root", str(root), "--now", NOW, "--json"],
    )
    assert proc.returncode == expected_exit, proc.stdout + proc.stderr
    result = json.loads(proc.stdout)
    assert result["decision"] == expected_decision
    assert result["exit_code"] == expected_exit
    assert result["evidence"]["recorded_at"].startswith("2026-12-27T04:50:21")


def test_budget_human_output_reports_evidence_and_hides_conversation(
    tmp_path: Path,
) -> None:
    assert ROLES_PATH.is_file(), "roles.yaml 이 없습니다."
    root = tmp_path / "sessions"
    conversation = {
        "timestamp": "2026-12-27T04:50:22Z",
        "type": "response_item",
        "payload": {
            "type": "message",
            "content": [
                {
                    "type": "output_text",
                    "text": "token_count SECRET_TRANSCRIPT person@example.com",
                }
            ],
        },
    }
    record = _token_count(
        "2026-12-27T04:50:21Z",
        primary=_window(300, 60.0, _epoch(FUTURE_5H)),
        secondary=_window(10080, 10.0, _epoch(FUTURE_WEEKLY)),
    )
    _write_session(root, "2026/12/27/rollout-privacy.jsonl", [conversation, record])

    proc = _run_cli(
        "budget_check.py",
        ["--sessions-root", str(root), "--now", NOW],
    )
    assert proc.returncode == 10, proc.stdout + proc.stderr
    assert "경고" in proc.stdout
    assert "근거 기록 시각" in proc.stdout
    assert "웹 채팅" in proc.stdout
    assert "SECRET_TRANSCRIPT" not in proc.stdout + proc.stderr
    assert "person@example.com" not in proc.stdout + proc.stderr


def test_newer_non_sheet_records_are_ignored(tmp_path: Path) -> None:
    assert ROLES_PATH.is_file(), "roles.yaml 이 없습니다."
    root = tmp_path / "sessions"
    older_valid = _token_count(
        "2026-12-27T04:00:00Z",
        primary=_window(300, 12.5, _epoch(FUTURE_5H)),
        secondary=_window(10080, 7.5, _epoch(FUTURE_WEEKLY)),
    )
    newer_premium = _token_count(
        "2026-12-27T04:50:21Z",
        limit_id="premium",
        plan_type="free",
        primary=None,
        secondary=None,
    )
    newer_free = _token_count(
        "2026-12-27T04:55:00Z",
        limit_id="codex",
        plan_type="free",
        primary=_window(300, 95.0, _epoch(FUTURE_5H)),
        secondary=_window(10080, 90.0, _epoch(FUTURE_WEEKLY)),
    )
    newer_other_window = _token_count(
        "2026-12-27T04:56:00Z",
        limit_id="codex",
        plan_type="team",
        primary=_window(43200, 99.0, _epoch(FUTURE_5H)),
        secondary=None,
    )
    _write_session(
        root,
        "2026/12/27/rollout-a.jsonl",
        [older_valid],
    )
    _write_session(
        root,
        "2026/12/27/rollout-b.jsonl",
        [newer_premium, newer_free, newer_other_window],
    )

    proc = _run_cli(
        "budget_check.py",
        ["--sessions-root", str(root), "--now", NOW, "--json"],
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    result = json.loads(proc.stdout)
    assert result["decision"] == "allow"
    assert result["evidence"]["recorded_at"].startswith("2026-12-27T04:00:00")
    assert result["evidence"]["five_hour"]["used_percent"] == 12.5
    assert result["evidence"]["weekly"]["used_percent"] == 7.5


def test_reset_passed_windows_are_zero_and_estimated(tmp_path: Path) -> None:
    assert ROLES_PATH.is_file(), "roles.yaml 이 없습니다."
    five_reset = tmp_path / "five_reset"
    record = _token_count(
        "2026-12-27T03:00:00Z",
        primary=_window(300, 95.0, _epoch(PAST_5H)),
        secondary=_window(10080, 10.0, _epoch(FUTURE_WEEKLY)),
    )
    _write_session(five_reset, "2026/12/27/rollout-a.jsonl", [record])
    proc = _run_cli(
        "budget_check.py",
        ["--sessions-root", str(five_reset), "--now", NOW, "--json"],
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    result = json.loads(proc.stdout)
    assert result["decision"] == "allow"
    five_hour = result["evidence"]["five_hour"]
    assert five_hour["used_percent"] == 0.0
    assert five_hour["recorded_used_percent"] == 95.0
    assert five_hour["reset_passed"] is True
    assert five_hour["estimated"] is True
    assert any("추정" in note for note in result["notes"])

    weekly_reset = tmp_path / "weekly_reset"
    record = _token_count(
        "2026-12-26T03:00:00Z",
        primary=_window(300, 10.0, _epoch(FUTURE_5H)),
        secondary=_window(10080, 92.0, _epoch(PAST_WEEKLY)),
    )
    _write_session(weekly_reset, "2026/12/26/rollout-b.jsonl", [record])
    proc2 = _run_cli(
        "budget_check.py",
        ["--sessions-root", str(weekly_reset), "--now", NOW, "--json"],
    )
    assert proc2.returncode == 0, proc2.stdout + proc2.stderr
    result2 = json.loads(proc2.stdout)
    assert result2["decision"] == "allow"
    weekly = result2["evidence"]["weekly"]
    assert weekly["used_percent"] == 0.0
    assert weekly["recorded_used_percent"] == 92.0
    assert weekly["estimated"] is True


def test_no_valid_record_blocks(tmp_path: Path) -> None:
    assert ROLES_PATH.is_file(), "roles.yaml 이 없습니다."
    empty_root = tmp_path / "empty"
    empty_root.mkdir()
    proc = _run_cli(
        "budget_check.py",
        ["--sessions-root", str(empty_root), "--now", NOW, "--json"],
    )
    assert proc.returncode == 20, proc.stdout + proc.stderr
    result = json.loads(proc.stdout)
    assert result["decision"] == "block"
    assert result["evidence"] is None
    assert result["reason"]

    missing_root = tmp_path / "missing"
    proc2 = _run_cli(
        "budget_check.py",
        ["--sessions-root", str(missing_root), "--now", NOW, "--json"],
    )
    assert proc2.returncode == 20, proc2.stdout + proc2.stderr
    assert json.loads(proc2.stdout)["decision"] == "block"

    corrupt_root = tmp_path / "corrupt"
    path = corrupt_root / "2026" / "12" / "27" / "rollout-corrupt.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    corrupt_lines = [
        "{not json",
        json.dumps(
            _token_count(
                "2026-12-27T04:50:21Z",
                primary=_window(300, 999.0, _epoch(FUTURE_5H)),
                secondary=_window(10080, 0.0, _epoch(FUTURE_WEEKLY)),
            )
        ),
        json.dumps(
            _token_count(
                "2026-12-27T04:51:00Z",
                primary=_window(300, 0.0, _epoch(FUTURE_5H)),
                secondary=None,
            )
        ),
        json.dumps(
            _token_count(
                "2026-12-27T04:52:00Z",
                limit_id="premium",
                plan_type=None,
                primary=None,
                secondary=None,
            )
        ),
    ]
    path.write_text("\n".join(corrupt_lines) + "\n", encoding="utf-8")
    proc3 = _run_cli(
        "budget_check.py",
        ["--sessions-root", str(corrupt_root), "--now", NOW, "--json"],
    )
    assert proc3.returncode == 20, proc3.stdout + proc3.stderr
    assert json.loads(proc3.stdout)["decision"] == "block"


def test_broken_config_never_allows(tmp_path: Path) -> None:
    assert ROLES_PATH.is_file(), "roles.yaml 이 없습니다."
    sessions_root = tmp_path / "sessions"
    sessions_root.mkdir()

    invalid_yaml = tmp_path / "invalid.yaml"
    invalid_yaml.write_text("sheet: [\n", encoding="utf-8")
    proc = _run_cli(
        "budget_check.py",
        [
            "--roles",
            str(invalid_yaml),
            "--sessions-root",
            str(sessions_root),
            "--now",
            NOW,
            "--json",
        ],
    )
    assert proc.returncode == 2, proc.stdout + proc.stderr
    result = json.loads(proc.stdout)
    assert result["decision"] != "allow"

    import yaml

    data = yaml.safe_load(ROLES_PATH.read_text(encoding="utf-8"))
    del data["sheet"]["five_hour"]["block_percent"]
    broken_values = tmp_path / "broken_values.yaml"
    broken_values.write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")
    proc2 = _run_cli(
        "budget_check.py",
        [
            "--roles",
            str(broken_values),
            "--sessions-root",
            str(sessions_root),
            "--now",
            NOW,
            "--json",
        ],
    )
    assert proc2.returncode == 2, proc2.stdout + proc2.stderr
    assert json.loads(proc2.stdout)["decision"] != "allow"

    missing_roles = tmp_path / "missing.yaml"
    proc3 = _run_cli(
        "budget_check.py",
        [
            "--roles",
            str(missing_roles),
            "--sessions-root",
            str(sessions_root),
            "--now",
            NOW,
            "--json",
        ],
    )
    assert proc3.returncode == 2, proc3.stdout + proc3.stderr
    assert json.loads(proc3.stdout)["decision"] != "allow"


def test_usage_log_records_unknowns_as_null_and_updates_defect(
    tmp_path: Path,
) -> None:
    ledger = tmp_path / "ledger.jsonl"
    proc = _run_cli(
        "usage_log.py",
        [
            "add",
            "--ledger",
            str(ledger),
            "--recorded-at",
            "2026-12-27T05:00:00Z",
            "--role",
            "design",
            "--task-id",
            "task_design",
            "--field",
            "DB 스키마와 저장 구조",
            "--model",
            "gpt-6.3-astra",
            "--effort",
            "medium",
            "--input-tokens",
            "1000",
            "--cached-input-tokens",
            "400",
            "--output-tokens",
            "200",
            "--start-five-hour-used-percent",
            "10.0",
            "--start-five-hour-resets-at",
            FUTURE_5H,
            "--end-five-hour-used-percent",
            "12.5",
            "--end-five-hour-resets-at",
            FUTURE_5H,
            "--verdict",
            "block",
            "--block-count",
            "1",
            "--recommendation-count",
            "2",
        ],
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    lines = ledger.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1
    row = json.loads(lines[0])
    assert row["recorded_at"] == "2026-12-27T05:00:00Z"
    assert row["task_id"] == "task_design"
    assert row["role"] == "design"
    assert row["field"] == "DB 스키마와 저장 구조"
    assert row["model"] == "gpt-6.3-astra"
    assert row["effort"] == "medium"
    assert row["tokens"] == {
        "input_tokens": 1000,
        "cached_input_tokens": 400,
        "output_tokens": 200,
        "reasoning_output_tokens": None,
        "total_tokens": None,
    }
    assert row["start"]["five_hour"] == {
        "used_percent": 10.0,
        "resets_at": "2026-12-27T09:00:00Z",
    }
    assert row["start"]["weekly"] == {"used_percent": None, "resets_at": None}
    assert row["end"]["five_hour"] == {
        "used_percent": 12.5,
        "resets_at": "2026-12-27T09:00:00Z",
    }
    assert row["duration_seconds"] is None
    assert row["attempt"] is None
    assert row["verdict"] == "block"
    assert row["block_count"] == 1
    assert row["recommendation_count"] == 2
    assert row["block_was_actual_defect"] is None
    assert row["merged"] is None

    defect = _run_cli(
        "usage_log.py",
        [
            "defect",
            "--ledger",
            str(ledger),
            "--recorded-at",
            "2026-12-27T05:00:00Z",
            "--actual-defect",
            "yes",
        ],
    )
    assert defect.returncode == 0, defect.stdout + defect.stderr
    rows = [json.loads(line) for line in ledger.read_text(encoding="utf-8").splitlines()]
    assert len(rows) == 1
    assert rows[0]["block_was_actual_defect"] is True
    assert rows[0]["field"] == "DB 스키마와 저장 구조"
    assert rows[0]["tokens"]["input_tokens"] == 1000

    missing = _run_cli(
        "usage_log.py",
        [
            "defect",
            "--ledger",
            str(ledger),
            "--recorded-at",
            "2026-12-28T00:00:00Z",
            "--actual-defect",
            "no",
        ],
    )
    assert missing.returncode == 2

    invalid_role = _run_cli(
        "usage_log.py",
        ["add", "--ledger", str(ledger), "--role", "reviewer"],
    )
    assert invalid_role.returncode != 0


def test_usage_log_concurrent_writes_keep_lines(tmp_path: Path) -> None:
    script = SCRIPTS_DIR / "usage_log.py"
    assert script.is_file(), "usage_log.py 가 없습니다."
    ledger = tmp_path / "ledger.jsonl"
    processes = [
        subprocess.Popen(  # noqa: S603
            [
                sys.executable,
                str(script),
                "add",
                "--ledger",
                str(ledger),
                "--role",
                "gate",
                "--task-id",
                f"task_{index}",
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
        )
        for index in range(8)
    ]
    for process in processes:
        _out, err = process.communicate(timeout=60)
        assert process.returncode == 0, err

    lines = [line for line in ledger.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert len(lines) == 8
    rows = [json.loads(line) for line in lines]
    assert {row["task_id"] for row in rows} == {f"task_{index}" for index in range(8)}
    assert all(row["role"] == "gate" for row in rows)


def _window_data(used_percent: float, resets_at: str) -> dict:
    return {"used_percent": used_percent, "resets_at": resets_at}


def _side(five_used: float, five_resets: str, weekly_used: float, weekly_resets: str) -> dict:
    return {
        "five_hour": _window_data(five_used, five_resets),
        "weekly": _window_data(weekly_used, weekly_resets),
    }


def _summary_entry(
    *,
    recorded_at: str,
    task_id: str | None,
    role: str = "gate",
    tokens_total: int | None,
    start: dict | None,
    end: dict | None,
    duration_seconds: float | None = None,
    verdict: str | None,
    block_count: int | None = None,
    recommendation_count: int | None = None,
    defect: bool | None = None,
    merged: bool | None = None,
) -> dict:
    return {
        "recorded_at": recorded_at,
        "task_id": task_id,
        "role": role,
        "field": "인증과 보안",
        "model": "gpt-6.3-astra",
        "effort": "high",
        "tokens": {
            "input_tokens": None,
            "cached_input_tokens": None,
            "output_tokens": None,
            "reasoning_output_tokens": None,
            "total_tokens": tokens_total,
        },
        "start": start,
        "end": end,
        "duration_seconds": duration_seconds,
        "attempt": 1,
        "verdict": verdict,
        "block_count": block_count,
        "recommendation_count": recommendation_count,
        "block_was_actual_defect": defect,
        "merged": merged,
    }


def test_trial_summary_metrics_and_empty_ledger(tmp_path: Path) -> None:
    from scripts.orchestration import common as orchestration_common

    assert ROLES_PATH.is_file(), "roles.yaml 이 없습니다."
    default_ledger = getattr(orchestration_common, "DEFAULT_LEDGER_PATH", None)
    assert default_ledger is not None, "기본 원장 경로가 없습니다."
    main_root = getattr(orchestration_common, "main_repo_root", lambda path: path)(REPO_ROOT)
    assert default_ledger == main_root / "data" / "orchestration" / "ledger.jsonl"
    assert LEDGER_PATH.name == "ledger.jsonl"
    assert not (REPO_ROOT / "docs" / "orchestration" / "ledger.jsonl").exists(), (
        "추적 원장 파일이 남아 있습니다."
    )
    ledger = tmp_path / "ledger.jsonl"
    entries = [
        _summary_entry(
            recorded_at="2026-12-27T05:00:00Z",
            task_id="t1",
            tokens_total=1000,
            start=_side(10.0, FUTURE_5H, 5.0, FUTURE_WEEKLY),
            end=_side(20.0, FUTURE_5H, 8.0, FUTURE_WEEKLY),
            duration_seconds=60,
            verdict="allow",
            block_count=0,
            recommendation_count=2,
            defect=None,
            merged=True,
        ),
        _summary_entry(
            recorded_at="2026-12-27T06:00:00Z",
            task_id="t2",
            tokens_total=5000,
            start=_side(40.0, FUTURE_5H, 70.0, FUTURE_WEEKLY),
            end=_side(60.0, FUTURE_5H, 85.0, FUTURE_WEEKLY),
            duration_seconds=120,
            verdict="block",
            block_count=3,
            recommendation_count=1,
            defect=True,
            merged=False,
        ),
        _summary_entry(
            recorded_at="2026-12-27T07:00:00Z",
            task_id="t3",
            tokens_total=2000,
            start=_side(60.0, "2026-12-27T06:00:00Z", 75.0, FUTURE_WEEKLY),
            end=_side(5.0, "2026-12-27T11:00:00Z", 79.9, FUTURE_WEEKLY),
            duration_seconds=90,
            verdict="block",
            block_count=2,
            recommendation_count=0,
            defect=False,
            merged=True,
        ),
        _summary_entry(
            recorded_at="2026-12-27T08:00:00Z",
            task_id=None,
            role="design",
            tokens_total=None,
            start=None,
            end=None,
            duration_seconds=None,
            verdict=None,
            block_count=None,
            recommendation_count=None,
            defect=None,
            merged=None,
        ),
    ]
    ledger.write_text(
        "\n".join(json.dumps(entry, ensure_ascii=False) for entry in entries) + "\n",
        encoding="utf-8",
    )

    proc = _run_cli(
        "trial_summary.py",
        ["--ledger", str(ledger), "--roles", str(ROLES_PATH), "--json"],
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    summary = json.loads(proc.stdout)
    assert summary["record_count"] == 4
    assert summary["verdict_counts"] == {"allow": 1, "block": 2, "미상": 1}
    assert summary["block_count_total"] == 5
    assert summary["block_count_records"] == 3
    assert summary["recommendation_count_total"] == 3
    assert summary["recommendation_count_records"] == 3
    assert summary["defect_ratio"] == pytest.approx(0.5)
    assert summary["defect_actual"] == 1
    assert summary["defect_confirmed"] == 2
    five_change = summary["usage_change"]["five_hour"]
    assert five_change["mean"] == pytest.approx(15.0)
    assert five_change["samples"] == 2
    assert five_change["reset_excluded"] == 1
    assert five_change["incomplete"] == 1
    weekly_change = summary["usage_change"]["weekly"]
    assert weekly_change["mean"] == pytest.approx(22.9 / 3)
    assert weekly_change["samples"] == 3
    assert weekly_change["reset_excluded"] == 0
    assert weekly_change["incomplete"] == 1
    heaviest = summary["heaviest_task"]
    assert heaviest["task_id"] == "t2"
    assert heaviest["metric"] == "total_tokens"
    assert heaviest["value"] == 5000
    assert summary["threshold_windows"]["warn"] == {
        "total": 2,
        "five_hour": 2,
        "weekly": 0,
    }
    assert summary["threshold_windows"]["block"] == {
        "total": 1,
        "five_hour": 0,
        "weekly": 1,
    }

    human = _run_cli(
        "trial_summary.py",
        ["--ledger", str(ledger), "--roles", str(ROLES_PATH)],
    )
    assert human.returncode == 0, human.stdout + human.stderr
    assert "50.0%" in human.stdout
    assert "리셋 제외 1건" in human.stdout
    assert "t2" in human.stdout
    assert "경고 기준에 닿은 창: 2" in human.stdout
    assert "차단 기준에 닿은 창: 1" in human.stdout

    empty_ledger = tmp_path / "empty.jsonl"
    empty_ledger.write_text("", encoding="utf-8")
    empty = _run_cli(
        "trial_summary.py",
        ["--ledger", str(empty_ledger), "--roles", str(ROLES_PATH)],
    )
    assert empty.returncode == 0, empty.stdout + empty.stderr
    assert "자료 없음" in empty.stdout

    missing_ledger = _run_cli(
        "trial_summary.py",
        [
            "--ledger",
            str(tmp_path / "missing.jsonl"),
            "--roles",
            str(ROLES_PATH),
            "--json",
        ],
    )
    assert missing_ledger.returncode == 0, missing_ledger.stdout + missing_ledger.stderr
    empty_summary = json.loads(missing_ledger.stdout)
    assert empty_summary["record_count"] == 0
    assert empty_summary["defect_ratio"] is None
    assert empty_summary["usage_change"]["five_hour"]["mean"] is None
