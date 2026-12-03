"""업종 정답 세트 병합·재스캔·채점 시험(2026-12-03).

실데이터 `data/gold/` 를 읽지 않고 tmp_path 에 만든 합성 픽스처만 사용합니다.
새 심볼 import 는 시험 함수 안에서 하고, 없는 모듈은 ImportError 를 잡아
단언 실패로 바꿉니다. 기준 코드에서는 수집 오류가 아니라 단언 실패로
떨어져야 합니다.
"""

from __future__ import annotations

import csv
import json
from pathlib import Path
from typing import Any

INDUSTRY_CLAUSES = (
    "staff_replacement",
    "unilateral_termination",
    "payment_deduction",
    "liability_shift",
    "extra_compensation",
)
BASE_CLAUSES = (
    "delay_penalty",
    "defect_liability",
    "period",
    "unilateral_change",
    "performance_limit",
)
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


def _label_columns(*, include_industry: bool = True) -> list[str]:
    columns = ["공고번호", "차수"]
    for clause in BASE_CLAUSES:
        columns.extend(
            [
                f"{clause}_scanner_value",
                f"{clause}_scanner_level",
                f"{clause}_scanner_quote",
                f"{clause}_gold_value",
                f"{clause}_gold_present",
                f"{clause}_note",
            ]
        )
    if include_industry:
        for clause in INDUSTRY_CLAUSES:
            columns.extend(
                [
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


def _read_csv(path: Path) -> tuple[list[str], list[dict[str, str]]]:
    with path.open(encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        fieldnames = list(reader.fieldnames or [])
        return fieldnames, [dict(row) for row in reader]


def _label_row(notice: str, **values: str) -> list[str]:
    row = dict.fromkeys(_label_columns(), "")
    row["공고번호"] = notice
    row["차수"] = "000"
    row.update(values)
    return [row[column] for column in _label_columns()]


def _write_new_labeler(
    path: Path,
    notice: str,
    order: str,
    labels: dict[str, dict[str, str]],
) -> None:
    payload = {
        "공고번호": notice,
        "차수": order,
        "업종": ["dispatch"],
        "labels": labels,
        "소모품": "",
    }
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


def _write_old_labeler(
    path: Path,
    key: str,
    clauses: dict[str, tuple[bool, Any]],
) -> None:
    payload = {
        "notice": key,
        "clauses": [
            {"clause": clause, "present": present, "value": value}
            for clause, (present, value) in clauses.items()
        ],
    }
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


def _labeled(present: str, value: str = "", note: str = "") -> dict[str, str]:
    return {"present": present, "value": value, "note": note}


def _merge_main(
    labels: Path,
    decisions: Path,
    labels_a: Path,
    labels_b: Path,
    out: Path,
    report: Path,
) -> int:
    from scripts.copilot_gold_merge import main

    return main(
        [
            "--labels",
            str(labels),
            "--decisions",
            str(decisions),
            "--labels-a",
            str(labels_a),
            "--labels-b",
            str(labels_b),
            "--out",
            str(out),
            "--report",
            str(report),
        ]
    )


def _cell(rows: list[dict[str, str]], notice: str, clause: str, suffix: str) -> str:
    row = next(row for row in rows if row["공고번호"] == notice)
    return row[f"{clause}_{suffix}"]


def test_load_labeler_reads_new_format_and_skips_unjudged(tmp_path: Path) -> None:
    from scripts.copilot_gold_merge import load_labeler_dir

    directory = tmp_path / "labels_b"
    directory.mkdir()
    _write_new_labeler(
        directory / "R26BK00000001_000.json",
        "R26BK00000001",
        "000",
        {
            "delay_penalty": _labeled("Y", "1.5"),
            "period": _labeled("N"),
            "staff_replacement": _labeled("미판정"),
            "liability_shift": _labeled("Y", "", "[cell:3] 원인여하 문구"),
        },
    )

    index = load_labeler_dir(directory)

    assert list(index) == ["R26BK00000001_000"]
    clauses = index["R26BK00000001_000"]
    assert clauses is not None
    delay = clauses.get("delay_penalty")
    assert delay is not None
    assert delay["present"] is True
    period = clauses.get("period")
    assert period is not None
    assert period["present"] is False
    assert clauses.get("staff_replacement") is None
    liability = clauses.get("liability_shift")
    assert liability is not None
    assert liability["note"] == "[cell:3] 원인여하 문구"


def _compat_fixture(tmp_path: Path) -> dict[str, Path]:
    labels = tmp_path / "labels.csv"
    _write_csv(labels, _label_columns(), [_label_row("N1"), _label_row("N2")])
    decisions = tmp_path / "decisions.csv"
    _write_csv(decisions, DECISION_HEADER, [])
    new_a = tmp_path / "new_a"
    new_b = tmp_path / "new_b"
    old_a = tmp_path / "old_a"
    old_b = tmp_path / "old_b"
    for directory in (new_a, new_b, old_a, old_b):
        directory.mkdir()

    same = {
        "delay_penalty": _labeled("Y", "1.5"),
        "staff_replacement": _labeled("Y", "", "[para:2] 교체 강요"),
        "liability_shift": _labeled("N"),
    }
    _write_new_labeler(new_a / "N1_000.json", "N1", "000", same)
    _write_new_labeler(new_b / "N1_000.json", "N1", "000", same)
    _write_new_labeler(
        new_a / "N2_000.json",
        "N2",
        "000",
        {"extra_compensation": _labeled("Y"), "payment_deduction": _labeled("Y")},
    )
    _write_new_labeler(
        new_b / "N2_000.json",
        "N2",
        "000",
        {"extra_compensation": _labeled("Y"), "payment_deduction": _labeled("N")},
    )

    old_same = {
        "delay_penalty": (True, 1.5),
        "staff_replacement": (True, None),
        "liability_shift": (False, None),
    }
    _write_old_labeler(old_a / "N1_000.json", "N1_000", old_same)
    _write_old_labeler(old_b / "N1_000.json", "N1_000", old_same)
    _write_old_labeler(
        old_a / "N2_000.json",
        "N2_000",
        {"extra_compensation": (True, None), "payment_deduction": (True, None)},
    )
    _write_old_labeler(
        old_b / "N2_000.json",
        "N2_000",
        {"extra_compensation": (True, None), "payment_deduction": (False, None)},
    )
    return {
        "labels": labels,
        "decisions": decisions,
        "new_a": new_a,
        "new_b": new_b,
        "old_a": old_a,
        "old_b": old_b,
    }


def test_new_format_merge_matches_old_format_and_fills_industry(tmp_path: Path) -> None:
    paths = _compat_fixture(tmp_path)
    new_out = tmp_path / "new_out.csv"
    old_out = tmp_path / "old_out.csv"
    assert (
        _merge_main(
            paths["labels"],
            paths["decisions"],
            paths["new_a"],
            paths["new_b"],
            new_out,
            tmp_path / "new_report.json",
        )
        == 0
    )
    assert (
        _merge_main(
            paths["labels"],
            paths["decisions"],
            paths["old_a"],
            paths["old_b"],
            old_out,
            tmp_path / "old_report.json",
        )
        == 0
    )

    _, new_rows = _read_csv(new_out)
    _, old_rows = _read_csv(old_out)
    for clause in (*BASE_CLAUSES, *INDUSTRY_CLAUSES):
        for notice in ("N1", "N2"):
            for suffix in ("gold_present", "gold_value"):
                assert _cell(new_rows, notice, clause, suffix) == _cell(
                    old_rows, notice, clause, suffix
                ), (notice, clause, suffix)

    assert _cell(new_rows, "N1", "staff_replacement", "gold_present") == "Y"
    assert _cell(new_rows, "N1", "staff_replacement", "note") == "[para:2] 교체 강요"
    assert _cell(new_rows, "N2", "extra_compensation", "gold_present") == "Y"
    # 두 라벨러가 불일치하면 업종 조항도 채점 제외(빈 칸)입니다.
    assert _cell(new_rows, "N2", "payment_deduction", "gold_present") == ""


def test_industry_merge_obeys_decision_rules(tmp_path: Path) -> None:
    labels = tmp_path / "labels.csv"
    _write_csv(labels, _label_columns(), [_label_row("N1")])
    decisions = tmp_path / "decisions.csv"
    _write_csv(
        decisions,
        DECISION_HEADER,
        [
            ["N1_000", "staff_replacement", "불일치", "B", "", "", "", "", "", ""],
            ["N1_000", "liability_shift", "표본", "직접", "", "", "", "", "", ""],
            ["N1_000", "payment_deduction", "표본", "없음", "", "", "", "", "", ""],
            ["N1_000", "extra_compensation", "", "", "", "", "", "", "", ""],
        ],
    )
    labels_a = tmp_path / "labels_a"
    labels_b = tmp_path / "labels_b"
    labels_a.mkdir()
    labels_b.mkdir()
    _write_new_labeler(
        labels_a / "N1_000.json",
        "N1",
        "000",
        {
            "staff_replacement": _labeled("N"),
            "liability_shift": _labeled("Y"),
            "payment_deduction": _labeled("N"),
            "extra_compensation": _labeled("Y"),
            "unilateral_termination": _labeled("Y"),
        },
    )
    _write_new_labeler(
        labels_b / "N1_000.json",
        "N1",
        "000",
        {
            "staff_replacement": _labeled("Y", "", "B 라벨 비고"),
            "liability_shift": _labeled("Y"),
            "payment_deduction": _labeled("N"),
            "extra_compensation": _labeled("Y"),
            "unilateral_termination": _labeled("N"),
        },
    )

    out = tmp_path / "out.csv"
    assert (
        _merge_main(
            labels,
            decisions,
            labels_a,
            labels_b,
            out,
            tmp_path / "report.json",
        )
        == 0
    )
    _, rows = _read_csv(out)

    assert _cell(rows, "N1", "staff_replacement", "gold_present") == "Y"
    assert _cell(rows, "N1", "staff_replacement", "note") == "B 라벨 비고"
    assert _cell(rows, "N1", "liability_shift", "gold_present") == "Y"
    assert _cell(rows, "N1", "payment_deduction", "gold_present") == "N"
    # 결정이 빈 값이면 라벨러가 일치해도 채점 제외입니다.
    assert _cell(rows, "N1", "extra_compensation", "gold_present") == ""
    # 결정이 없고 불일치면 채점 제외입니다.
    assert _cell(rows, "N1", "unilateral_termination", "gold_present") == ""


def test_rescan_fills_industry_scanner_columns_and_restores_flag(tmp_path: Path) -> None:
    try:
        from scripts.copilot_gold_rescan_industry import main as rescan_main
    except ImportError:
        rescan_main = None
    assert rescan_main is not None, "업종 재스캔 스크립트가 없습니다."

    labels = tmp_path / "labels.csv"
    _write_csv(
        labels,
        _label_columns(),
        [
            _label_row("N1", delay_penalty_scanner_value="1.5"),
            _label_row("N2"),
        ],
    )
    label_input = tmp_path / "label_input"
    label_input.mkdir()
    (label_input / "N1_000.txt").write_text(
        "# 공고 N1-000 합성 용역\n"
        "# 첨부 terms.hwpx\n"
        "[para:1] 계약상대자는 원인여하를 불문하고 발주기관에 발생한 손해를 배상하여야 한다.\n"
        "[para:2] 사업수행자는 인력의 교체를 요구할 수 있고 공급자는 즉시 이에 응하여야 한다.\n",
        encoding="utf-8",
    )
    (label_input / "N2_000.txt").write_text(
        "# 공고 N2-000 합성 용역\n"
        "# 첨부 terms.hwpx\n"
        "[para:1] 계약금액은 물가 변동에 따라 조정할 수 있다.\n",
        encoding="utf-8",
    )
    before = labels.read_bytes()
    out = tmp_path / "rescanned.csv"

    from src.app.core.config import settings

    original_flag = settings.COPILOT_RISK_INDUSTRY_CLAUSES_ENABLED
    assert (
        rescan_main(
            [
                "--labels",
                str(labels),
                "--label-input",
                str(label_input),
                "--out",
                str(out),
                "--report",
                str(tmp_path / "report.json"),
            ]
        )
        == 0
    )

    assert labels.read_bytes() == before
    fieldnames, rows = _read_csv(out)
    assert all(f"{clause}_scanner_level" in fieldnames for clause in INDUSTRY_CLAUSES)
    assert _cell(rows, "N1", "liability_shift", "scanner_level") == "high"
    assert "원인여하" in _cell(rows, "N1", "liability_shift", "scanner_quote")
    assert _cell(rows, "N1", "staff_replacement", "scanner_level") == "caution"
    assert _cell(rows, "N1", "delay_penalty", "scanner_value") == "1.5"
    assert _cell(rows, "N2", "liability_shift", "scanner_level") == ""
    assert _cell(rows, "N2", "staff_replacement", "scanner_quote") == ""

    # 플래그는 원래 값으로 돌아와야 합니다.
    assert original_flag == settings.COPILOT_RISK_INDUSTRY_CLAUSES_ENABLED
    from src.app.services.copilot.risk_scan import industry_clauses_enabled

    assert industry_clauses_enabled() is bool(original_flag)

    # 원복 확인: 같은 입력을 다시 스캔하면 업종 조항이 나오지 않습니다.
    from scripts.copilot_gold_rescan_industry import parse_label_input
    from src.app.services.copilot.risk_scan import scan_risks

    units = parse_label_input((label_input / "N1_000.txt").read_text(encoding="utf-8"))
    findings = scan_risks(units, contract_kind="service", contract_scope="national")
    assert not [finding for finding in findings if finding.clause in INDUSTRY_CLAUSES]


def test_score_industry_presence_only(tmp_path: Path) -> None:
    from scripts.copilot_gold_score import format_report, score_labels

    header = _label_columns()
    rows: list[dict[str, str]] = []
    cases = [
        ("N1", "caution", "quote", "Y"),
        ("N2", "", "", "Y"),
        ("N3", "caution", "quote", "N"),
        ("N4", "", "", "N"),
        ("N5", "caution", "quote", ""),
    ]
    for notice, level, quote, present in cases:
        row = dict.fromkeys(header, "")
        row["공고번호"] = notice
        row["차수"] = "000"
        row["staff_replacement_scanner_level"] = level
        row["staff_replacement_scanner_quote"] = quote
        row["staff_replacement_gold_present"] = present
        row["liability_shift_scanner_level"] = "high" if present == "Y" else ""
        row["liability_shift_scanner_quote"] = "q" if present == "Y" else ""
        row["liability_shift_gold_present"] = present
        row["liability_shift_gold_value"] = "메모" if present == "Y" else ""
        rows.append(row)

    report = score_labels(rows)
    assert report["include_industry"] is True
    clauses = report["clauses"]
    assert isinstance(clauses, dict)
    entry = clauses.get("staff_replacement")
    assert entry is not None
    assert entry["labelled"] == 4
    assert (entry["tp"], entry["fp"], entry["fn"], entry["tn"]) == (1, 1, 1, 1)
    assert entry["precision"] == 0.5
    assert entry["recall"] == 0.5
    # 업종 조항은 존재 여부만 채점하고 값 일치율은 None 입니다.
    assert entry["value_checked"] == 0
    assert entry["value_match_rate"] is None
    assert entry["passed"] is False
    assert "staff_replacement" in report["below"]

    text = format_report(report)
    assert "업종 조항" in text
    assert text.index("실적 제한") < text.index("업종 조항")
    assert text.index("업종 조항") < text.index("인력 교체 강요")


def test_score_without_industry_columns_is_unchanged(tmp_path: Path) -> None:
    from scripts.copilot_gold_score import format_report, score_labels

    header = ["공고번호", "차수"]
    for clause in BASE_CLAUSES:
        header.extend(
            [
                f"{clause}_scanner_value",
                f"{clause}_scanner_level",
                f"{clause}_scanner_quote",
                f"{clause}_gold_value",
                f"{clause}_gold_present",
                f"{clause}_note",
            ]
        )
    rows = [dict.fromkeys(header, "") for _ in range(2)]
    for row, notice in zip(rows, ("N1", "N2"), strict=True):
        row["공고번호"] = notice
        row["차수"] = "000"
    rows[0]["delay_penalty_scanner_value"] = "1.5"
    rows[0]["delay_penalty_scanner_level"] = "high"
    rows[0]["delay_penalty_scanner_quote"] = "q"
    rows[0]["delay_penalty_gold_value"] = "1.5/1000"
    rows[0]["delay_penalty_gold_present"] = "Y"
    rows[1]["delay_penalty_gold_present"] = "N"

    report = score_labels(rows)
    assert report["include_industry"] is False
    clauses = report["clauses"]
    assert isinstance(clauses, dict)
    assert set(clauses) == set(BASE_CLAUSES)
    delay = clauses["delay_penalty"]
    assert isinstance(delay, dict)
    assert (delay["tp"], delay["fp"], delay["fn"], delay["tn"]) == (1, 0, 0, 1)
    assert delay["value_match_rate"] == 1.0

    text = format_report(report)
    assert "업종 조항" not in text
    assert "인력 교체 강요" not in text
    assert len(text.splitlines()) == len(BASE_CLAUSES) + 2
