"""게이트 6 재실행 실패 상세의 실패 노드 id 기록 회귀 시험."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

from scripts.orca_contract import verify_verification_truth


def _mock_proc(stdout: str = "", stderr: str = "", returncode: int = 0):
    class _Proc:
        pass

    p = _Proc()
    p.returncode = returncode
    p.stdout = stdout
    p.stderr = stderr
    p.timed_out = False
    return p


def test_gate6_failure_detail_records_first_five_failed_node_ids(tmp_path: Path) -> None:
    """-rf 요약 출력의 FAILED 노드 id 앞 5개를 상세에 남긴다."""
    stdout = (
        "F....\n"
        "=========================== short test summary info ============================\n"
        "FAILED tests/e2e/test_a.py::test_one - AssertionError: bad\n"
        "FAILED tests/e2e/test_a.py::test_two - sqlalchemy.exc.IntegrityError\n"
        "FAILED tests/e2e/test_b.py::test_three[x y] - assert 1 == 0\n"
        "FAILED tests/e2e/test_b.py::test_four\n"
        "FAILED tests/e2e/test_c.py::test_five - AssertionError\n"
        "FAILED tests/e2e/test_c.py::test_six - AssertionError\n"
        "FAILED tests/e2e/test_c.py::test_seven - AssertionError\n"
        "1 failed, 1 passed in 1.23s\n"
    )
    verification = [{"command": "uv run pytest tests/ -q", "result": "1 passed in 1.0s"}]
    with patch("scripts.orca_contract.run_process_tree") as mock_run:
        mock_run.return_value = _mock_proc(stdout, returncode=1)
        ok, violations, details = verify_verification_truth(str(tmp_path), verification)

    assert not ok
    assert violations
    assert details[0].get("failed_nodes") == [
        "tests/e2e/test_a.py::test_one",
        "tests/e2e/test_a.py::test_two",
        "tests/e2e/test_b.py::test_three[x y]",
        "tests/e2e/test_b.py::test_four",
        "tests/e2e/test_c.py::test_five",
    ]


def test_gate6_failure_detail_falls_back_to_lastfailed_cache(tmp_path: Path) -> None:
    """요약 출력에 FAILED 줄이 없으면 .pytest_cache lastfailed 에서 앞 5개를 읽는다."""
    nodes = [f"tests/test_x.py::test_{i}" for i in range(7)]
    cache_dir = tmp_path / ".pytest_cache" / "v" / "cache"
    cache_dir.mkdir(parents=True)
    (cache_dir / "lastfailed").write_text(json.dumps(dict.fromkeys(nodes, True)), encoding="utf-8")
    stdout = "F......\n1 failed, 6 passed in 2.00s\n"
    verification = [{"command": "uv run pytest tests/ -q", "result": "6 passed in 2.0s"}]
    with patch("scripts.orca_contract.run_process_tree") as mock_run:
        mock_run.return_value = _mock_proc(stdout, returncode=1)
        ok, _violations, details = verify_verification_truth(str(tmp_path), verification)

    assert not ok
    assert details[0].get("failed_nodes") == nodes[:5]


def test_gate6_pass_detail_has_empty_failed_nodes(tmp_path: Path) -> None:
    """통과 재실행의 상세에는 실패 노드 id 가 비어 있다."""
    stdout = "12 passed in 1.00s\n"
    verification = [{"command": "uv run pytest tests/ -q", "result": "12 passed in 1.0s"}]
    with patch("scripts.orca_contract.run_process_tree") as mock_run:
        mock_run.return_value = _mock_proc(stdout, returncode=0)
        ok, violations, details = verify_verification_truth(str(tmp_path), verification)

    assert ok
    assert violations == []
    assert details[0].get("failed_nodes") == []
