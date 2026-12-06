"""전체 조항 재스캔 시험(2026-12-07).

기본 조항 5개(delay_penalty, defect_liability, period, unilateral_change,
performance_limit)와 업종 조항 5개를 모두 다시 스캔하는 `--all-clauses`
옵션과, 기본값(업종 조항만 재스캔, 기본 조항 scanner 열 유지) 동작을 검증합니다.
실데이터를 쓰지 않고 tmp_path 에 만든 합성 픽스처만 사용합니다.
"""

from __future__ import annotations

import csv
from pathlib import Path

BASE_CLAUSES = (
    "delay_penalty",
    "defect_liability",
    "period",
    "unilateral_change",
    "performance_limit",
)
INDUSTRY_CLAUSES = (
    "staff_replacement",
    "unilateral_termination",
    "payment_deduction",
    "liability_shift",
    "extra_compensation",
)
ALL_CLAUSES = BASE_CLAUSES + INDUSTRY_CLAUSES
SCANNER_SUFFIXES = ("scanner_value", "scanner_level", "scanner_quote")


def _label_columns(*, include_base: bool = True, include_industry: bool = True) -> list[str]:
    columns = ["공고번호", "차수"]
    if include_base:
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
                    f"{clause}_scanner_value",
                    f"{clause}_scanner_level",
                    f"{clause}_scanner_quote",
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


def _label_row(
    notice: str, order: str = "000", base_values: dict[str, str] | None = None
) -> list[str]:
    row = dict.fromkeys(_label_columns(), "")
    row["공고번호"] = notice
    row["차수"] = order
    if base_values:
        row.update(base_values)
    return [row[column] for column in _label_columns()]


def _write_label_input(directory: Path, notice: str, order: str, text: str) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    (directory / f"{notice}_{order}.txt").write_text(text, encoding="utf-8")


def test_rescan_default_preserves_base_scanner_columns(tmp_path: Path) -> None:
    """기본값(--all-clauses 없음)에서는 기본 5개 조항 scanner 열을 입력 CSV 값 그대로 둡니다."""
    try:
        from scripts.copilot_gold_rescan_industry import main as rescan_main
    except ImportError:
        rescan_main = None
    assert rescan_main is not None, "재스캔 스크립트가 없습니다."

    # 입력 labels.csv: 기본 조항 scanner 값 있음, 업종 조항 scanner 값 없음
    labels = tmp_path / "labels.csv"
    _write_csv(
        labels,
        _label_columns(),
        [
            _label_row(
                "N1",
                base_values={
                    "delay_penalty_scanner_value": "1.5",
                    "delay_penalty_scanner_level": "high",
                    "delay_penalty_scanner_quote": "지체상금 1.5/1000",
                    "period_scanner_value": "30",
                    "period_scanner_level": "caution",
                    "period_scanner_quote": "용역기간 30일",
                },
            ),
        ],
    )
    label_input = tmp_path / "label_input"
    _write_label_input(
        label_input,
        "N1",
        "000",
        "# 공고 N1-000 합성 용역\n"
        "# 첨부 terms.hwpx\n"
        "[para:1] 계약상대자는 원인여하를 불문하고 발주기관에 발생한 손해를 배상하여야 한다.\n"
        "[para:2] 사업수행자는 인력의 교체를 요구할 수 있고 공급자는 즉시 이에 응하여야 한다.\n",
    )
    out = tmp_path / "rescanned.csv"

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

    _, rows = _read_csv(out)
    row = rows[0]

    # 기본 조항 scanner 값은 입력 그대로 유지
    assert row["delay_penalty_scanner_value"] == "1.5"
    assert row["delay_penalty_scanner_level"] == "high"
    assert row["delay_penalty_scanner_quote"] == "지체상금 1.5/1000"
    assert row["period_scanner_value"] == "30"
    assert row["period_scanner_level"] == "caution"
    assert row["period_scanner_quote"] == "용역기간 30일"

    # 업종 조항 scanner 값은 새로 채워짐
    assert row["liability_shift_scanner_level"] == "high"
    assert "원인여하" in row["liability_shift_scanner_quote"]
    assert row["staff_replacement_scanner_level"] == "caution"

    # 리포트에 all_clauses: false
    import json

    report = json.loads((tmp_path / "report.json").read_text(encoding="utf-8"))
    assert report["all_clauses"] is False


def test_rescan_all_clauses_overwrites_base_scanner_columns(tmp_path: Path) -> None:
    """--all-clauses 로 실행하면 기본 5개 조항 scanner 열도 비우고 현재 스캐너로 다시 채웁니다."""
    try:
        from scripts.copilot_gold_rescan_industry import main as rescan_main
    except ImportError:
        rescan_main = None
    assert rescan_main is not None, "재스캔 스크립트가 없습니다."

    labels = tmp_path / "labels.csv"
    _write_csv(
        labels,
        _label_columns(),
        [
            _label_row(
                "N1",
                base_values={
                    "delay_penalty_scanner_value": "9.9",  # 틀린 값
                    "delay_penalty_scanner_level": "high",
                    "delay_penalty_scanner_quote": "옛 인용",
                    "period_scanner_value": "999",  # 틀린 값
                    "period_scanner_level": "normal",
                    "period_scanner_quote": "옛 인용",
                    "unilateral_change_scanner_value": "",
                    "unilateral_change_scanner_level": "",
                    "unilateral_change_scanner_quote": "",
                },
            ),
        ],
    )
    label_input = tmp_path / "label_input"
    # 지체상금 1.5/1000, 계약기간 30일, 일방적 변경 문구 포함
    _write_label_input(
        label_input,
        "N1",
        "000",
        "# 공고 N1-000 합성 용역\n"
        "# 첨부 terms.hwpx\n"
        "[para:1] 지체상금률은 계약금액의 1.5/1000으로 한다.\n"
        "[para:2] 용역기간은 착수일로부터 30일로 한다.\n"
        "[para:3] 발주기관은 필요하다고 인정하는 경우 과업 내용을 변경할 수 있다.\n"
        "[para:4] 계약상대자는 원인여하를 불문하고 발주기관에 발생한 손해를 배상하여야 한다.\n"
        "[para:5] 사업수행자는 인력의 교체를 요구할 수 있고 공급자는 즉시 이에 응하여야 한다.\n",
    )
    out = tmp_path / "rescanned.csv"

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
                "--all-clauses",
            ]
        )
        == 0
    )

    _, rows = _read_csv(out)
    row = rows[0]

    # 기본 조항 scanner 값이 현재 스캐너 결과로 갱신됨
    assert row["delay_penalty_scanner_value"] == "1.5"
    assert row["delay_penalty_scanner_level"] == "high"
    assert "1.5/1000" in row["delay_penalty_scanner_quote"]

    assert row["period_scanner_value"] == "30"
    assert row["period_scanner_level"] == "info"
    assert "30일" in row["period_scanner_quote"]

    assert row["unilateral_change_scanner_level"] == "caution"
    assert "필요하다고 인정" in row["unilateral_change_scanner_quote"]

    # 업종 조항도 정상 작동
    assert row["liability_shift_scanner_level"] == "high"
    assert row["staff_replacement_scanner_level"] == "caution"

    # 리포트에 all_clauses: true
    import json

    report = json.loads((tmp_path / "report.json").read_text(encoding="utf-8"))
    assert report["all_clauses"] is True


def test_rescan_all_clauses_adds_missing_base_scanner_columns(tmp_path: Path) -> None:
    """입력 CSV 에 기본 조항 scanner 열이 없어도 --all-clauses 로 실행하면 생성됩니다."""
    try:
        from scripts.copilot_gold_rescan_industry import main as rescan_main
    except ImportError:
        rescan_main = None
    assert rescan_main is not None, "재스캔 스크립트가 없습니다."

    # 기본 조항 scanner 열 없는 labels.csv
    labels = tmp_path / "labels.csv"
    header = ["공고번호", "차수"]
    for clause in INDUSTRY_CLAUSES:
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
    _write_csv(labels, header, [["N1", "000"] + [""] * (len(header) - 2)])

    label_input = tmp_path / "label_input"
    _write_label_input(
        label_input,
        "N1",
        "000",
        "# 공고 N1-000 합성 용역\n"
        "# 첨부 terms.hwpx\n"
        "[para:1] 지체상금률은 계약금액의 1.5/1000으로 한다.\n"
        "[para:2] 용역기간은 착수일로부터 30일로 한다.\n"
        "[para:3] 발주기관은 필요하다고 인정하는 경우 과업 내용을 변경할 수 있다.\n",
    )
    out = tmp_path / "rescanned.csv"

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
                "--all-clauses",
            ]
        )
        == 0
    )

    _, rows = _read_csv(out)
    row = rows[0]

    # 기본 조항 scanner 열이 새로 생겨서 값이 채워짐
    assert "delay_penalty_scanner_value" in row
    assert row["delay_penalty_scanner_value"] == "1.5"
    assert "period_scanner_value" in row
    assert row["period_scanner_value"] == "30"
    assert "unilateral_change_scanner_level" in row
    assert row["unilateral_change_scanner_level"] == "caution"

    import json

    report = json.loads((tmp_path / "report.json").read_text(encoding="utf-8"))
    assert report["all_clauses"] is True


def test_rescan_all_clauses_help_shows_option(tmp_path: Path) -> None:
    """--help 에 --all-clauses 옵션이 나타납니다."""
    try:
        from scripts.copilot_gold_rescan_industry import build_parser
    except ImportError:
        build_parser = None
    assert build_parser is not None, "파서가 없습니다."

    parser = build_parser()
    help_text = parser.format_help()
    assert "--all-clauses" in help_text
    assert "기본 5개 조항도 포함" in help_text
