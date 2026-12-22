"""화면 검증 게이트가 tests/e2e 의 모든 여정을 실행 대상으로 삼는지 확인합니다."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_command_targets_whole_e2e_directory() -> None:
    from scripts.frontend_verify import JOURNEY_COMMAND

    targets = [item for item in JOURNEY_COMMAND if item.startswith("tests/")]

    assert targets == ["tests/e2e"]


def test_command_collects_every_journey_file() -> None:
    """표지나 설정 때문에 조용히 빠지는 여정 파일이 없어야 합니다."""
    from scripts.frontend_verify import JOURNEY_COMMAND

    arguments = JOURNEY_COMMAND[JOURNEY_COMMAND.index("pytest") + 1 :]
    options = [item for item in arguments if item != "-v"]
    proc = subprocess.run(  # noqa: S603 - 저장소의 고정 명령으로 수집만 합니다
        [sys.executable, "-m", "pytest", *options, "--collect-only", "-q", "-n", "0"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
        check=False,
    )

    assert proc.returncode == 0, proc.stdout + proc.stderr
    collected = {line.split("::")[0] for line in proc.stdout.splitlines() if "::" in line}
    expected = {
        path.relative_to(ROOT).as_posix() for path in (ROOT / "tests" / "e2e").glob("test_*.py")
    }
    assert collected == expected
