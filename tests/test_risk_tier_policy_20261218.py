#!/usr/bin/env python3
"""
tests/test_risk_tier_policy_20261218.py

위험 등급 정책(게이트 0) 테스트 스위트.
- tier_floor_from_scope: 쓰기 범위 → 최소 등급 판정
- reject_below_floor: Intent risk 가 바닥 등급보다 낮으면 거부
- validate_intent_risk_tier: 종합 검증 (예외 포함)
- Run 바인딩 검증은 실제 orca CLI 필요하므로 모킹으로 테스트
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

# 프로젝트 루트를 sys.path에 추가
REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


def _risk_tier_module():
    """기준 코드에는 새 스크립트가 없으므로 import 를 시험 실행 시점까지 미룬다."""
    from scripts import orca_risk_tier

    return orca_risk_tier


def reject_below_floor(*args, **kwargs):
    return _risk_tier_module().reject_below_floor(*args, **kwargs)


def risk_to_tier(*args, **kwargs):
    return _risk_tier_module().risk_to_tier(*args, **kwargs)


def tier_floor_from_scope(*args, **kwargs):
    return _risk_tier_module().tier_floor_from_scope(*args, **kwargs)


def tier_value(*args, **kwargs):
    return _risk_tier_module().tier_value(*args, **kwargs)


def validate_intent_risk_tier(*args, **kwargs):
    return _risk_tier_module().validate_intent_risk_tier(*args, **kwargs)


class TestTierFloorFromScope:
    """tier_floor_from_scope 함수 테스트"""

    def test_empty_scope_returns_explore(self):
        """쓰기 범위가 비어 있으면 explore 반환"""
        assert tier_floor_from_scope([]) == "explore"
        assert tier_floor_from_scope(None) == "explore"

    def test_unknown_path_defaults_to_routine(self):
        """정책 목록에 없는 경로는 기본 routine 등급"""
        assert tier_floor_from_scope(["unknown/file.xyz"]) == "routine"

    def test_docs_only_returns_explore(self):
        """docs/**만 있으면 explore"""
        assert tier_floor_from_scope(["docs/README.md"]) == "explore"
        assert tier_floor_from_scope(["docs/ops/guide.md"]) == "explore"
        assert tier_floor_from_scope(["docs/analysis/report.md"]) == "explore"

    def test_tests_only_returns_routine(self):
        """tests/**만 있으면 routine"""
        assert tier_floor_from_scope(["tests/test_example.py"]) == "routine"
        assert tier_floor_from_scope(["tests/unit/test_x.py"]) == "routine"

    def test_scripts_only_returns_routine(self):
        """일반 scripts/**만 있으면 routine"""
        assert tier_floor_from_scope(["scripts/generate_report.py"]) == "routine"
        assert tier_floor_from_scope(["scripts/deploy.sh"]) == "routine"

    def test_src_general_returns_routine(self):
        """src/** 일반 경로는 routine (core 패턴에 매칭되지 않는 경로)"""
        assert tier_floor_from_scope(["src/utils/helpers.py"]) == "routine"
        assert tier_floor_from_scope(["src/frontend/components.tsx"]) == "routine"
        assert tier_floor_from_scope(["src/common/constants.py"]) == "routine"

    def test_skills_returns_routine(self):
        """.agents/skills/**는 routine"""
        assert tier_floor_from_scope([".agents/skills/my-skill/SKILL.md"]) == "routine"

    def test_core_script_paths_beat_generic_scripts_pattern(self):
        """구체적 core 스크립트 패턴은 scripts/** routine 보다 먼저 적용된다."""
        assert tier_floor_from_scope(["scripts/judge_autopilot.py"]) == "core"
        assert tier_floor_from_scope(["scripts/judge_review_loop.py"]) == "core"
        assert tier_floor_from_scope(["scripts/sync_model_files.py"]) == "core"
        assert tier_floor_from_scope(["scripts/check_vulnerability_allowlist.py"]) == "core"
        assert tier_floor_from_scope(["scripts/backup_db.py"]) == "core"
        assert tier_floor_from_scope(["scripts/restore_db.py"]) == "core"
        assert tier_floor_from_scope(["scripts/orca_taskctl.py"]) == "core"
        assert tier_floor_from_scope(["scripts/orca_risk_tier.py"]) == "core"
        assert tier_floor_from_scope(["scripts/orca_scope_guard.py"]) == "core"
        assert tier_floor_from_scope(["scripts/test_integrity_check.py"]) == "core"
        assert tier_floor_from_scope(["scripts/other_helper.py"]) == "routine"

    def test_ci_and_judge_config_paths_return_core(self):
        """잠금 파일, pre-commit, 마이그레이션 설정, 판정 설정은 core 등급이다."""
        assert tier_floor_from_scope([".pre-commit-config.yaml"]) == "core"
        assert tier_floor_from_scope(["uv.lock"]) == "core"
        assert tier_floor_from_scope(["alembic.ini"]) == "core"
        assert tier_floor_from_scope(["config/judge_autopilot.json"]) == "core"
        assert tier_floor_from_scope(["config/judge_voters.json"]) == "core"

    def test_docker_compose_returns_core(self):
        """docker-compose*.yml은 core"""
        assert tier_floor_from_scope(["docker-compose.yml"]) == "core"
        assert tier_floor_from_scope(["docker-compose.prod.yml"]) == "core"

    def test_dockerfile_returns_core(self):
        """Dockerfile*은 core"""
        assert tier_floor_from_scope(["Dockerfile"]) == "core"
        assert tier_floor_from_scope(["Dockerfile.prod"]) == "core"
        assert tier_floor_from_scope(["frontend/Dockerfile"]) == "core"

    def test_env_files_return_core(self):
        """.env* 파일은 core"""
        assert tier_floor_from_scope([".env"]) == "core"
        assert tier_floor_from_scope([".env.local"]) == "core"
        assert tier_floor_from_scope([".env.production"]) == "core"

    def test_pyproject_toml_returns_core(self):
        """pyproject.toml은 core"""
        assert tier_floor_from_scope(["pyproject.toml"]) == "core"

    def test_makefile_returns_core(self):
        """Makefile은 core"""
        assert tier_floor_from_scope(["Makefile"]) == "core"

    def test_src_ml_returns_core(self):
        """src/ml/**은 core"""
        assert tier_floor_from_scope(["src/ml/features.py"]) == "core"
        assert tier_floor_from_scope(["src/ml/trainer.py"]) == "core"
        assert tier_floor_from_scope(["src/ml/dataset.py"]) == "core"

    def test_src_db_returns_core(self):
        """src/db/**는 core"""
        assert tier_floor_from_scope(["src/db/models.py"]) == "core"
        assert tier_floor_from_scope(["src/db/migrations/001_init.py"]) == "core"

    def test_migrations_returns_core(self):
        """**/migrations/**는 core"""
        assert tier_floor_from_scope(["src/db/migrations/001_init.py"]) == "core"
        assert tier_floor_from_scope(["alembic/versions/001_init.py"]) == "core"

    def test_src_api_returns_core(self):
        """src/api/**는 core"""
        assert tier_floor_from_scope(["src/api/routes.py"]) == "core"
        assert tier_floor_from_scope(["src/api/schemas.py"]) == "core"

    def test_orca_config_returns_core(self):
        """.orca/**는 core"""
        assert tier_floor_from_scope([".orca/capsules/task_1/capsule.yaml"]) == "core"
        assert tier_floor_from_scope([".orca/templates/task_capsule_v2.yaml"]) == "core"

    def test_multiple_paths_returns_highest_tier(self):
        """여러 경로 중 가장 높은 등급 반환"""
        # explore + routine = routine
        assert tier_floor_from_scope(["docs/README.md", "tests/test_x.py"]) == "routine"
        # routine + core = core
        assert tier_floor_from_scope(["src/utils.py", "src/ml/features.py"]) == "core"
        # explore + core = core
        assert tier_floor_from_scope(["docs/README.md", "pyproject.toml"]) == "core"


class TestRiskToTier:
    """risk_to_tier 함수 테스트"""

    def test_low_maps_to_explore(self):
        assert risk_to_tier("low") == "explore"
        assert risk_to_tier("LOW") == "explore"

    def test_medium_maps_to_routine(self):
        assert risk_to_tier("medium") == "routine"
        assert risk_to_tier("MEDIUM") == "routine"

    def test_high_maps_to_core(self):
        assert risk_to_tier("high") == "core"
        assert risk_to_tier("HIGH") == "core"

    def test_unknown_defaults_to_routine(self):
        assert risk_to_tier("unknown") == "routine"
        assert risk_to_tier("") == "routine"


class TestTierValue:
    """tier_value 함수 테스트"""

    def test_explore_is_1(self):
        assert tier_value("explore") == 1

    def test_routine_is_2(self):
        assert tier_value("routine") == 2

    def test_core_is_3(self):
        assert tier_value("core") == 3

    def test_unknown_defaults_to_2(self):
        assert tier_value("unknown") == 2


class TestRejectBelowFloor:
    """reject_below_floor 함수 테스트"""

    def test_intent_equal_to_floor_passes(self):
        """Intent 등급이 바닥 등급과 같으면 통과"""
        rejected, _ = reject_below_floor("low", "explore")
        assert rejected is False

        rejected, _ = reject_below_floor("medium", "routine")
        assert rejected is False

        rejected, _ = reject_below_floor("high", "core")
        assert rejected is False

    def test_intent_above_floor_passes(self):
        """Intent 등급이 바닥 등급보다 높으면 통과"""
        rejected, _ = reject_below_floor("medium", "explore")
        assert rejected is False

        rejected, _ = reject_below_floor("high", "routine")
        assert rejected is False

        rejected, _ = reject_below_floor("high", "explore")
        assert rejected is False

    def test_intent_below_floor_rejected(self):
        """Intent 등급이 바닥 등급보다 낮으면 거부"""
        rejected, reason = reject_below_floor("low", "routine")
        assert rejected is True
        assert "낮습니다" in reason
        assert "explore" in reason
        assert "routine" in reason

        rejected, _ = reject_below_floor("low", "core")
        assert rejected is True

        rejected, _ = reject_below_floor("medium", "core")
        assert rejected is True


class TestValidateIntentRiskTier:
    """validate_intent_risk_tier 종합 검증 테스트"""

    def test_reviewer_role_always_explore(self):
        """리뷰어 역할은 항상 explore로 처리"""
        intent = {
            "role": "reviewer",
            "scope": ["src/ml/features.py"],  # core급 경로라도
            "risk": "low",
        }
        ok, _, detail = validate_intent_risk_tier(intent)
        assert ok is True
        assert detail["floor_tier"] == "explore"
        assert detail["intent_tier"] == "explore"
        assert "reviewer_role_explore" in detail["exceptions_applied"]

    def test_docs_only_exempt_passes(self):
        """문서 전용 면제 작업은 explore 허용"""
        intent = {
            "role": "builder",
            "scope": ["docs/README.md", "docs/guide.md"],
            "risk": "low",
            "tdd": "exempt(문서)",
        }
        ok, _, detail = validate_intent_risk_tier(intent)
        assert ok is True
        assert detail["floor_tier"] == "explore"
        assert "docs_only_exempt" in detail["exceptions_applied"]

    @patch("scripts.orca_risk_tier.check_run_binding", return_value=(True, "test_run_123"))
    def test_docs_only_exempt_requires_tdd_exempt(self, mock_check):
        """tdd: exempt(문서)가 없으면 면제 안 됨 (하지만 docs만 있으면 floor=explore라 통과)"""
        intent = {
            "role": "builder",
            "scope": ["docs/README.md"],
            "risk": "low",
            "tdd": "required",  # 면제 아님
        }
        ok, _, detail = validate_intent_risk_tier(intent)
        # docs/**만 있으면 floor가 explore이므로 통과해야 함
        assert ok is True
        assert detail["floor_tier"] == "explore"
        _ = mock_check  # 사용하지 않음

    @patch("scripts.orca_risk_tier.check_run_binding", return_value=(True, "test_run_123"))
    def test_docs_with_non_docs_not_exempt(self, mock_check):
        """문서 외 경로가 포함되면 면제 안 됨"""
        intent = {
            "role": "builder",
            "scope": ["docs/README.md", "src/api/routes.py"],  # core급 포함
            "risk": "low",
            "tdd": "exempt(문서)",
        }
        ok, _, detail = validate_intent_risk_tier(intent)
        assert ok is False
        assert detail["floor_tier"] == "core"
        assert "docs_only_exempt" not in detail["exceptions_applied"]
        _ = mock_check

    @patch("scripts.orca_risk_tier.check_run_binding", return_value=(True, "test_run_123"))
    def test_low_risk_with_core_scope_rejected(self, mock_check):
        """low risk에 core급 scope면 거부"""
        intent = {
            "role": "builder",
            "scope": ["src/ml/features.py"],
            "risk": "low",
            "tdd": "required",
        }
        ok, msg, detail = validate_intent_risk_tier(intent)
        assert ok is False
        assert detail["floor_tier"] == "core"
        assert detail["intent_tier"] == "explore"
        assert "낮습니다" in msg
        _ = mock_check

    @patch("scripts.orca_risk_tier.check_run_binding", return_value=(True, "test_run_123"))
    def test_medium_risk_with_core_scope_rejected(self, mock_check):
        """medium risk에 core급 scope면 거부"""
        intent = {
            "role": "builder",
            "scope": ["docker-compose.yml"],
            "risk": "medium",
            "tdd": "required",
        }
        ok, _, detail = validate_intent_risk_tier(intent)
        assert ok is False
        assert detail["floor_tier"] == "core"
        assert detail["intent_tier"] == "routine"
        _ = mock_check

    @patch("scripts.orca_risk_tier.check_run_binding", return_value=(True, "test_run_123"))
    def test_high_risk_with_core_scope_passes(self, mock_check):
        """high risk에 core급 scope면 통과"""
        intent = {
            "role": "builder",
            "scope": ["pyproject.toml"],
            "risk": "high",
            "tdd": "required",
        }
        ok, _, detail = validate_intent_risk_tier(intent)
        assert ok is True
        assert detail["floor_tier"] == "core"
        assert detail["intent_tier"] == "core"
        _ = mock_check

    @patch("scripts.orca_risk_tier.check_run_binding", return_value=(True, "test_run_123"))
    def test_routine_scope_with_medium_risk_passes(self, mock_check):
        """routine scope에 medium risk면 통과"""
        intent = {
            "role": "builder",
            "scope": ["src/utils.py"],
            "risk": "medium",
            "tdd": "required",
        }
        ok, _, detail = validate_intent_risk_tier(intent)
        assert ok is True
        assert detail["floor_tier"] == "routine"
        assert detail["intent_tier"] == "routine"
        _ = mock_check

    @patch("scripts.orca_risk_tier.check_run_binding", return_value=(True, "test_run_123"))
    def test_explore_scope_with_low_risk_passes(self, mock_check):
        """explore scope에 low risk면 통과"""
        intent = {
            "role": "builder",
            "scope": ["docs/README.md"],
            "risk": "low",
            "tdd": "required",
        }
        ok, _, detail = validate_intent_risk_tier(intent)
        assert ok is True
        assert detail["floor_tier"] == "explore"
        assert detail["intent_tier"] == "explore"
        _ = mock_check

    @patch("scripts.orca_risk_tier.subprocess.run")
    def test_run_binding_check_success(self, mock_run):
        """Run 바인딩 확인 성공"""
        mock_run.return_value = subprocess.CompletedProcess(
            args=["orca", "orchestration", "run-current", "--json"],
            returncode=0,
            stdout=json.dumps({"run_id": "run_abc123", "id": "run_abc123"}),
            stderr="",
        )

        intent = {
            "role": "builder",
            "scope": ["src/utils.py"],
            "risk": "medium",
            "tdd": "required",
        }
        ok, _, detail = validate_intent_risk_tier(intent)
        assert ok is True
        assert detail["run_binding"] == "run_abc123"

    @patch("scripts.orca_risk_tier.subprocess.run")
    def test_run_binding_check_parses_cli_result_run_id(self, mock_run):
        """orca CLI 실제 응답(result.runId)을 Run 바인딩으로 읽는다."""
        mock_run.return_value = subprocess.CompletedProcess(
            args=["orca", "orchestration", "run-current", "--json"],
            returncode=0,
            stdout=json.dumps({"ok": True, "result": {"runId": "run_cli_123"}}),
            stderr="",
        )

        intent = {
            "role": "builder",
            "scope": ["src/utils.py"],
            "risk": "medium",
            "tdd": "required",
        }
        ok, _msg, detail = validate_intent_risk_tier(intent)
        assert ok is True
        assert detail["run_binding"] == "run_cli_123"

    @patch("scripts.orca_risk_tier.subprocess.run")
    def test_run_binding_check_missing_run_gives_run_use_guidance(self, mock_run):
        """바인딩이 없으면 run-use --id 안내를 반환한다."""
        mock_run.return_value = subprocess.CompletedProcess(
            args=["orca", "orchestration", "run-current", "--json"],
            returncode=0,
            stdout=json.dumps({"ok": True, "result": {"runId": None}}),
            stderr="",
        )

        intent = {
            "role": "builder",
            "scope": ["src/utils.py"],
            "risk": "medium",
            "tdd": "required",
        }
        ok, msg, detail = validate_intent_risk_tier(intent)
        assert ok is False
        assert "바인딩된 Run" in msg
        assert "run-use --id" in msg
        assert detail["run_binding"] == msg

    @patch("scripts.orca_risk_tier.subprocess.run")
    def test_run_binding_check_failure(self, mock_run):
        """Run 바인딩 확인 실패 (명령 오류)"""
        mock_run.return_value = subprocess.CompletedProcess(
            args=["orca", "orchestration", "run-current", "--json"],
            returncode=1,
            stdout="",
            stderr="No run bound",
        )

        intent = {
            "role": "builder",
            "scope": ["src/utils.py"],
            "risk": "medium",
            "tdd": "required",
        }
        ok, msg, detail = validate_intent_risk_tier(intent)
        assert ok is False
        assert "바인딩된 Run" in msg
        assert detail["run_binding"] != "run_abc123"

    @patch("scripts.orca_risk_tier.subprocess.run")
    def test_run_binding_check_timeout(self, mock_run):
        """Run 바인딩 확인 타임아웃"""
        mock_run.side_effect = subprocess.TimeoutExpired(
            cmd=["orca", "orchestration", "run-current", "--json"], timeout=10
        )

        intent = {
            "role": "builder",
            "scope": ["src/utils.py"],
            "risk": "medium",
            "tdd": "required",
        }
        ok, msg, _ = validate_intent_risk_tier(intent)
        assert ok is False
        assert "타임아웃" in msg

    @patch("scripts.orca_risk_tier.subprocess.run")
    def test_run_binding_check_orca_not_found(self, mock_run):
        """orca CLI 없음"""
        mock_run.side_effect = FileNotFoundError("orca not found")

        intent = {
            "role": "builder",
            "scope": ["src/utils.py"],
            "risk": "medium",
            "tdd": "required",
        }
        ok, msg, _ = validate_intent_risk_tier(intent)
        assert ok is False
        assert "orca CLI" in msg

    @patch("scripts.orca_risk_tier.subprocess.run")
    def test_explicit_run_id_skips_run_current_subprocess(self, mock_run):
        """명시 run_id 가 있으면 orca run-current 를 호출하지 않는다."""
        mock_run.side_effect = AssertionError("run-current 가 호출되면 안 됩니다")

        intent = {
            "role": "builder",
            "scope": ["scripts/judge_autopilot.py"],
            "risk": "high",
            "tdd": "required",
        }
        ok, _msg, detail = validate_intent_risk_tier(intent, run_id="run_explicit")
        assert ok is True
        assert detail["run_binding"] == "run_explicit"
        assert detail["floor_tier"] == "core"
        mock_run.assert_not_called()

    def test_core_scope_low_risk_rejected(self):
        """core 스크립트 경로에 낮은 risk 를 적으면 거부한다."""
        intent = {
            "role": "builder",
            "scope": ["scripts/judge_autopilot.py"],
            "risk": "medium",
            "tdd": "required",
        }
        ok, msg, detail = validate_intent_risk_tier(intent, run_id="run_explicit")
        assert ok is False
        assert detail["floor_tier"] == "core"
        assert "낮습니다" in msg


class TestCLI:
    """CLI 진입점 테스트"""

    def _run_cli_with_mock_orca(
        self, intent_content: str, tmp_path: Path
    ) -> subprocess.CompletedProcess:
        """Mock orca 명령으로 CLI 실행 헬퍼"""
        import stat

        # Mock orca 스크립트 생성
        mock_bin = tmp_path / "mock_bin"
        mock_bin.mkdir()
        mock_orca = mock_bin / "orca"
        mock_orca.write_text(
            """#!/bin/bash
if [[ "$1" == "orchestration" && "$2" == "run-current" && "$3" == "--json" ]]; then
    echo '{"run_id": "test_run_123", "id": "test_run_123"}'
    exit 0
fi
echo 'Unknown command' >&2
exit 1
""",
            encoding="utf-8",
        )
        mock_orca.chmod(mock_orca.stat().st_mode | stat.S_IEXEC)

        # Intent 파일 생성
        intent_file = tmp_path / "intent.yaml"
        intent_file.write_text(intent_content, encoding="utf-8")

        # PATH에 mock_bin 추가하여 실행
        env = os.environ.copy()
        env["PATH"] = f"{mock_bin}:{env['PATH']}"

        return subprocess.run(  # noqa: S603
            [sys.executable, "scripts/orca_risk_tier.py", str(intent_file), "--json"],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            env=env,
        )

    @pytest.mark.skipif(
        sys.platform == "win32",
        reason="POSIX 셸 가짜 orca 실행기는 Windows 에서 실행할 수 없습니다",
    )
    def test_cli_with_valid_intent(self, tmp_path):
        """유효한 Intent 파일로 CLI 실행 (mock orca 사용)"""
        result = self._run_cli_with_mock_orca(
            """
scope:
  - docs/README.md
risk: low
role: builder
tdd: required
""",
            tmp_path,
        )
        assert result.returncode == 0
        data = json.loads(result.stdout)
        assert data["ok"] is True
        assert data["detail"]["floor_tier"] == "explore"

    @pytest.mark.skipif(
        sys.platform == "win32",
        reason="POSIX 셸 가짜 orca 실행기는 Windows 에서 실행할 수 없습니다",
    )
    def test_cli_with_invalid_intent(self, tmp_path):
        """거부되는 Intent 파일로 CLI 실행 (mock orca 사용)"""
        result = self._run_cli_with_mock_orca(
            """
scope:
  - src/ml/features.py
risk: low
role: builder
tdd: required
""",
            tmp_path,
        )
        assert result.returncode == 1
        data = json.loads(result.stdout)
        assert data["ok"] is False
        assert data["detail"]["floor_tier"] == "core"
        assert data["detail"]["intent_tier"] == "explore"

    def test_cli_file_not_found(self):
        """존재하지 않는 파일"""
        result = subprocess.run(
            [sys.executable, "scripts/orca_risk_tier.py", "nonexistent.yaml", "--json"],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
        )
        assert result.returncode == 2


class TestCreateApprovalGate:
    """orca_taskctl create 의 core 명시 승인 강제 테스트."""

    CORE_INTENT = """schema: ORCA_TASK_INTENT_V1
role: builder
objective: >
  core 판정 스크립트를 수정한다.
cause: >
  core 경로 판정 규칙이 현재 동작과 맞지 않는다.
preserve_behavior:
  - "기존 판정 스크립트의 정상 경로가 유지된다."
scope:
  - "scripts/judge_autopilot.py"
acceptance:
  - "pytest 통과"
constraints:
  - constraint: "기존 DB 스키마는 바꾸지 않는다."
    reason: "데이터 무손실 원칙을 지킨다."
risk: high
"""

    def test_create_rejects_core_without_allow_core(self, tmp_path, monkeypatch, capsys):
        from scripts import orca_taskctl

        intent_file = tmp_path / "core_intent.yaml"
        intent_file.write_text(self.CORE_INTENT, encoding="utf-8")
        calls = []

        def mock_run(cmd, cwd=None, timeout=30):
            calls.append(cmd)
            return 0, json.dumps({"ok": True, "result": {"taskId": "task_core"}}), ""

        monkeypatch.setattr("scripts.orca_taskctl._run_command", mock_run)
        code = orca_taskctl.main(
            [
                "create",
                "--intent",
                str(intent_file),
                "--run-id",
                "run_test_core",
                "--capsule-dir",
                str(tmp_path / "capsules"),
                "--json",
            ]
        )
        assert code == 6
        assert calls == []
        captured = capsys.readouterr()
        assert "core_approval_required" in captured.err + captured.out
        assert not (tmp_path / "capsules" / "task_core").exists()

    def test_create_rejects_core_risk_omitted_without_allow_core(
        self, tmp_path, monkeypatch, capsys
    ):
        from scripts import orca_taskctl

        omitted_intent = """schema: ORCA_TASK_INTENT_V1
role: builder
objective: >
  core 판정 스크립트를 수정한다.
scope:
  - "scripts/orca_taskctl.py"
acceptance:
  - "pytest 통과"
"""
        intent_file = tmp_path / "omitted_intent.yaml"
        intent_file.write_text(omitted_intent, encoding="utf-8")
        calls = []

        def mock_run(cmd, cwd=None, timeout=30):
            calls.append(cmd)
            return 0, json.dumps({"ok": True, "result": {"taskId": "task_omitted"}}), ""

        monkeypatch.setattr("scripts.orca_taskctl._run_command", mock_run)
        code = orca_taskctl.main(
            [
                "create",
                "--intent",
                str(intent_file),
                "--run-id",
                "run_test_core",
                "--skip-skill-receipt",
                "--capsule-dir",
                str(tmp_path / "capsules"),
                "--json",
            ]
        )
        assert code == 6
        assert calls == []
        captured = capsys.readouterr()
        assert "core_approval_required" in captured.err + captured.out
        assert not (tmp_path / "capsules" / "task_omitted").exists()

    def test_create_accepts_core_with_allow_core_and_warns_missing_model(
        self, tmp_path, monkeypatch, capsys
    ):
        from scripts import orca_taskctl

        intent_file = tmp_path / "core_intent.yaml"
        intent_file.write_text(self.CORE_INTENT, encoding="utf-8")
        calls = []

        def mock_run(cmd, cwd=None, timeout=30):
            calls.append(cmd)
            return 0, json.dumps({"ok": True, "result": {"taskId": "task_core_ok"}}), ""

        monkeypatch.setattr("scripts.orca_taskctl._run_command", mock_run)
        code = orca_taskctl.main(
            [
                "create",
                "--intent",
                str(intent_file),
                "--run-id",
                "run_test_core",
                "--allow-core",
                "--skip-skill-receipt",
                "--capsule-dir",
                str(tmp_path / "capsules"),
                "--json",
            ]
        )
        assert code == 0
        assert len(calls) == 1
        captured = capsys.readouterr()
        assert "모델 정보가 없습니다" in captured.err
        assert (tmp_path / "capsules" / "task_core_ok" / "capsule.yaml").exists()


class TestPolicyFile:
    """정책 파일 로드 및 구조 테스트"""

    def test_policy_file_exists(self):
        policy_path = REPO_ROOT / ".agents" / "policies" / "risk_tiers.yaml"
        assert policy_path.exists(), f"정책 파일 없음: {policy_path}"

    def test_policy_has_required_keys(self):
        import yaml

        policy_path = REPO_ROOT / ".agents" / "policies" / "risk_tiers.yaml"
        with policy_path.open("r", encoding="utf-8") as f:
            policy = yaml.safe_load(f)

        assert "tiers" in policy
        assert "scope_tier_floor" in policy
        assert "risk_to_tier" in policy
        assert "tier_order" in policy
        assert "run_binding_check" in policy

        # 3개 등급 확인
        tier_names = {t["name"] for t in policy["tiers"]}
        assert tier_names == {"explore", "routine", "core"}

        # scope_tier_floor 마지막은 ** 패턴 (기본값: 일상 등급)
        last = policy["scope_tier_floor"][-1]
        assert last["pattern"] == "**"
        assert last["tier"] == "routine"


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
