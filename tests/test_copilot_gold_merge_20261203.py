"""검수 결정 병합 도구 시험.

실데이터 `data/gold/` 를 읽지 않고 tmp_path 에 만든 작은 합성 픽스처만
사용합니다. 새 모듈 import 는 시험 함수 안에서 하여 기준 코드에서 수집 오류가
아니라 시험 실패로 떨어지게 합니다.
"""

from __future__ import annotations

import csv
import json
from pathlib import Path
from typing import Any

import pytest

CLAUSES = ("delay_penalty", "unilateral_change", "performance_limit")
DECISION_HEADER = [
    "공고",
    "조항",
    "이유",
    "결정",
    "정답값",
    "메모",
    "A판정",
    "A값",
    "B판정",
    "B값",
]


def _label_columns() -> list[str]:
    columns = ["공고번호", "차수"]
    for clause in CLAUSES:
        columns.extend(
            [
                f"{clause}_scanner_value",
                f"{clause}_gold_value",
                f"{clause}_gold_present",
                f"{clause}_note",
            ]
        )
    return columns


def _write_csv(path: Path, header: list[str], rows: list[list[str]]) -> None:
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(header)
        writer.writerows(rows)


def _write_labels(path: Path) -> None:
    rows = [
        ["N1", "000", "1.5", "", "", "", "", "", "", "", "100", "", "", ""],
        # 이미 채워진 gold 값도 결정이 없으면 규칙대로 비웁니다.
        ["N2", "000", "", "", "", "", "", "", "", "", "", "9", "Y", ""],
        ["N3", "000", "", "", "", "", "", "", "", "", "", "", "", ""],
    ]
    _write_csv(path, _label_columns(), rows)


def _write_decisions(path: Path) -> None:
    rows = [
        ["N1_000", "delay_penalty", "표본", "없음", "", "", "Y", "1.5", "Y", "1.5"],
        ["N1_000", "unilateral_change", "표본", "A", "", "", "Y", "", "Y", ""],
        ["N2_000", "delay_penalty", "불일치", "A", "", "", "Y", "1.5", "Y", "1.6"],
        ["N2_000", "unilateral_change", "불일치", "B", "", "", "Y", "", "N", ""],
        ["N3_000", "delay_penalty", "", "", "", "보류", "Y", "1.25", "Y", "1.25"],
        [
            "N3_000",
            "performance_limit",
            "표본",
            "직접",
            "45000000",
            "",
            "Y",
            "50000000",
            "Y",
            "50000000",
        ],
        ["N3_000", "unilateral_change", "표본", "A", "", "", "N", "", "N", ""],
    ]
    _write_csv(path, DECISION_HEADER, rows)


def _write_labeler(path: Path, key: str, clauses: dict[str, tuple[bool, Any]]) -> None:
    payload = {
        "notice": key,
        "clauses": [
            {"clause": clause, "present": present, "value": value}
            for clause, (present, value) in clauses.items()
        ],
    }
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


def _fixture(tmp_path: Path) -> dict[str, Path]:
    labels = tmp_path / "labels.csv"
    decisions = tmp_path / "decisions.csv"
    labels_a = tmp_path / "labels_a"
    labels_b = tmp_path / "labels_b"
    labels_a.mkdir()
    labels_b.mkdir()
    _write_labels(labels)
    _write_decisions(decisions)
    _write_labeler(
        labels_a / "N1_000.json",
        "N1_000",
        {
            "delay_penalty": (True, 1.5),
            "unilateral_change": (True, None),
            "performance_limit": (False, None),
        },
    )
    _write_labeler(
        labels_b / "N1_000.json",
        "N1_000",
        {
            "delay_penalty": (True, 1.5),
            "unilateral_change": (True, None),
            "performance_limit": (False, None),
        },
    )
    _write_labeler(
        labels_a / "N2_000.json",
        "N2_000",
        {
            "delay_penalty": (True, 1.5),
            "unilateral_change": (True, None),
            "performance_limit": (True, 100000000),
        },
    )
    _write_labeler(
        labels_b / "N2_000.json",
        "N2_000",
        {
            "delay_penalty": (True, 1.6),
            "unilateral_change": (False, None),
            "performance_limit": (False, None),
        },
    )
    _write_labeler(
        labels_a / "N3_000.json",
        "N3_000",
        {
            "delay_penalty": (True, 1.25),
            "unilateral_change": (False, None),
            "performance_limit": (True, 50000000),
        },
    )
    _write_labeler(
        labels_b / "N3_000.json",
        "N3_000",
        {
            "delay_penalty": (True, 1.25),
            "unilateral_change": (False, None),
            "performance_limit": (True, 50000000),
        },
    )
    return {
        "labels": labels,
        "decisions": decisions,
        "labels_a": labels_a,
        "labels_b": labels_b,
        "out": tmp_path / "labels_merged.csv",
        "report": tmp_path / "report.json",
    }


def _run(paths: dict[str, Path]) -> int:
    from scripts.copilot_gold_merge import main

    return main(
        [
            "--labels",
            str(paths["labels"]),
            "--decisions",
            str(paths["decisions"]),
            "--labels-a",
            str(paths["labels_a"]),
            "--labels-b",
            str(paths["labels_b"]),
            "--out",
            str(paths["out"]),
            "--report",
            str(paths["report"]),
        ]
    )


def _read_rows(path: Path) -> tuple[list[str], list[dict[str, str]]]:
    with path.open(encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        fieldnames = list(reader.fieldnames or [])
        return fieldnames, [dict(row) for row in reader]


def _cell(rows: list[dict[str, str]], notice: str, clause: str, suffix: str) -> str:
    row = next(row for row in rows if row["공고번호"] == notice)
    return row[f"{clause}_{suffix}"]


def test_merge_fills_gold_by_decision_and_agreement(tmp_path: Path) -> None:
    paths = _fixture(tmp_path)
    assert _run(paths) == 0
    _, rows = _read_rows(paths["out"])

    # 결정 A, B, 없음, 직접.
    assert (
        _cell(rows, "N2", "delay_penalty", "gold_present"),
        _cell(rows, "N2", "delay_penalty", "gold_value"),
    ) == ("Y", "1.5")
    assert (
        _cell(rows, "N2", "unilateral_change", "gold_present"),
        _cell(rows, "N2", "unilateral_change", "gold_value"),
    ) == ("N", "")
    assert (
        _cell(rows, "N1", "delay_penalty", "gold_present"),
        _cell(rows, "N1", "delay_penalty", "gold_value"),
    ) == ("N", "")
    assert (
        _cell(rows, "N3", "performance_limit", "gold_present"),
        _cell(rows, "N3", "performance_limit", "gold_value"),
    ) == ("Y", "45000000")

    # 미결정 일치 -> 라벨러 값. 미결정 불일치 -> 빈 칸.
    assert (
        _cell(rows, "N1", "unilateral_change", "gold_present"),
        _cell(rows, "N1", "unilateral_change", "gold_value"),
    ) == ("Y", "")
    assert (
        _cell(rows, "N1", "performance_limit", "gold_present"),
        _cell(rows, "N1", "performance_limit", "gold_value"),
    ) == ("N", "")
    assert (
        _cell(rows, "N2", "performance_limit", "gold_present"),
        _cell(rows, "N2", "performance_limit", "gold_value"),
    ) == ("", "")

    # 결정이 빈 값이면 일치하더라도 채점 제외.
    assert (
        _cell(rows, "N3", "delay_penalty", "gold_present"),
        _cell(rows, "N3", "delay_penalty", "gold_value"),
    ) == ("", "")

    report = json.loads(paths["report"].read_text(encoding="utf-8"))
    assert report["status"] == "ok"
    assert report["filled"] == 7
    assert report["filled_by_choice"] == {"A": 3, "B": 1, "없음": 1, "직접": 1}
    assert report["filled_from_agreement"] == 1
    assert report["skipped_empty_decision"] == 1
    assert report["unfilled_disagreement"] == 1


def test_output_keeps_columns_bom_and_does_not_touch_input(tmp_path: Path) -> None:
    paths = _fixture(tmp_path)
    before = paths["labels"].read_bytes()
    assert _run(paths) == 0

    assert paths["labels"].read_bytes() == before
    assert paths["out"].read_bytes().startswith(b"\xef\xbb\xbf")
    out_columns, _ = _read_rows(paths["out"])
    in_columns, _ = _read_rows(paths["labels"])
    assert out_columns == in_columns == _label_columns()


def test_refuses_to_overwrite_input_labels(tmp_path: Path) -> None:
    paths = _fixture(tmp_path)
    before = paths["labels"].read_bytes()
    paths["out"] = paths["labels"]
    assert _run(paths) == 2
    assert paths["labels"].read_bytes() == before


def test_unknown_notice_or_clause_is_reported_as_error(tmp_path: Path) -> None:
    paths = _fixture(tmp_path)
    with paths["decisions"].open("a", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(["N9_000", "delay_penalty", "불일치", "A", "", "", "Y", "1", "Y", "1"])
        writer.writerow(["N1_000", "unknown_clause", "불일치", "A", "", "", "Y", "1", "Y", "1"])

    assert _run(paths) == 1
    assert not paths["out"].exists()
    report = json.loads(paths["report"].read_text(encoding="utf-8"))
    assert report["status"] == "error"
    assert report["written"] is False
    assert report["unknown"] == [
        {"공고": "N9_000", "조항": "delay_penalty"},
        {"공고": "N1_000", "조항": "unknown_clause"},
    ]


def test_sample_review_error_rate_and_warning(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    paths = _fixture(tmp_path)
    assert _run(paths) == 0
    report = json.loads(paths["report"].read_text(encoding="utf-8"))
    sample = report["sample_review"]
    assert (sample["checked"], sample["errors"]) == (4, 2)
    assert sample["error_rate"] == 0.5
    assert sample["warn"] is True
    assert "경고" in capsys.readouterr().out


def test_agree_matches_review_page_rule() -> None:
    from scripts.copilot_gold_merge import agree

    assert agree({"present": False, "value": None}, {"present": False, "value": "9"}) is True
    assert agree({"present": True, "value": "1.5"}, {"present": True, "value": 1.5005}) is True
    assert agree({"present": True, "value": "1.5"}, {"present": True, "value": 1.6}) is False
    assert agree({"present": True, "value": None}, {"present": True, "value": "2"}) is False
    assert agree({"present": True, "value": "2"}, {"present": False, "value": None}) is False
