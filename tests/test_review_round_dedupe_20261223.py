from __future__ import annotations

from pathlib import Path


def _write_capsule(root: Path, folder: str, text: str) -> Path:
    target = root / folder
    target.mkdir(parents=True, exist_ok=True)
    (target / "capsule.yaml").write_text(text, encoding="utf-8")
    return target


def test_duplicate_review_folders_count_as_one_review(tmp_path: Path) -> None:
    from scripts.orca_level1_gate import review_round_status

    capsule_dir = tmp_path / "capsules"
    _write_capsule(capsule_dir, "task_b", 'task_id: "task_b"\n')
    _write_capsule(
        capsule_dir,
        "task_b_review_1",
        'task_id: "task_b_review_1"\nreview_target_task_id: "task_b"\n',
    )
    # 같은 리뷰 Task 에 Capsule 폴더가 두 개 남은 상태입니다.
    _write_capsule(
        capsule_dir,
        "task_basis_review_20261222",
        'task_id: "task_b_review_2"\nreview_target_task_id: "task_b"\n',
    )
    _write_capsule(
        capsule_dir,
        "task_aaaa1111bbbb",
        'task_id: "task_b_review_2"\nreview_target_task_id: "task_b"\n',
    )

    status = review_round_status(capsule_dir, "task_b")
    assert status["prior_review_count"] == 2
    assert status["judged_round"] == 3
    assert status["review_tasks"] == ["task_b_review_1", "task_b_review_2"]

    second = review_round_status(capsule_dir, "task_b", task_id="task_b_review_2")
    assert second["current_round"] == 2
    assert second["round_basis"] == "task_position"


def test_distinct_reviews_and_unreadable_capsules_are_still_counted(tmp_path: Path) -> None:
    from scripts.orca_level1_gate import review_round_status

    capsule_dir = tmp_path / "capsules"
    _write_capsule(capsule_dir, "task_b", 'task_id: "task_b"\n')
    _write_capsule(
        capsule_dir,
        "task_b_review_1",
        'task_id: "task_b_review_1"\nreview_target_task_id: "task_b"\n',
    )
    _write_capsule(
        capsule_dir,
        "task_b_review_2",
        'task_id: "task_b_review_2"\nreview_target_task_id: "task_b"\n',
    )
    # task_id 가 없는 Capsule 은 폴더 하나를 한 건으로 셉니다.
    _write_capsule(
        capsule_dir,
        "task_b_review_3",
        'review_target_task_id: "task_b"\n',
    )
    # 빈 task_id 도 빠짐없이 셉니다.
    _write_capsule(
        capsule_dir,
        "task_b_review_4",
        'task_id: ""\nreview_target_task_id: "task_b"\n',
    )

    status = review_round_status(capsule_dir, "task_b")
    assert status["prior_review_count"] == 4
    assert status["judged_round"] == 5
    assert status["review_tasks"] == [
        "task_b_review_1",
        "task_b_review_2",
        "task_b_review_3",
        "task_b_review_4",
    ]


def test_gate12_counts_review_self_position_by_capsule_task_id(tmp_path: Path) -> None:
    from scripts.orca_level1_gate import run_gate12_rework_round_cap

    capsule_dir = tmp_path / "capsules"
    _write_capsule(capsule_dir, "task_b", 'task_id: "task_b"\n')
    _write_capsule(
        capsule_dir,
        "task_b_review_1",
        'task_id: "task_b_review_1"\nreview_target_task_id: "task_b"\n',
    )
    _write_capsule(
        capsule_dir,
        "task_basis_review_20261222",
        'task_id: "task_b_review_2"\nreview_target_task_id: "task_b"\n',
    )
    duplicate = _write_capsule(
        capsule_dir,
        "task_aaaa1111bbbb",
        'task_id: "task_b_review_2"\nreview_target_task_id: "task_b"\n',
    )
    _write_capsule(
        capsule_dir,
        "task_b_review_3",
        'task_id: "task_b_review_3"\nreview_target_task_id: "task_b"\n',
    )

    outcome = run_gate12_rework_round_cap(duplicate / "capsule.yaml", allow_exceed=False)
    assert outcome.status == "pass"
    assert outcome.raw_data["current_round"] == 2
    assert outcome.raw_data["prior_review_count"] == 3
