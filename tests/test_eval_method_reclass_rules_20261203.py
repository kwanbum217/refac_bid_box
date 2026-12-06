"""판정 규칙 평가 스크립트 시험.

합성 골드 3~5건과 gz 텍스트를 tmp_path 에 만들어 혼동표·정밀도·재현율 계산을
단언합니다. 실데이터 .cache/q1b_gold 는 읽지 않습니다. 평가 스크립트의 심볼은
기준 코드에 없으므로 import 를 시험 함수 안에서 합니다.
"""

from __future__ import annotations

import gzip
import importlib.util
import json
import sys
from pathlib import Path
from types import ModuleType


def _load_module() -> ModuleType:
    path = Path(__file__).resolve().parents[1] / "scripts" / "eval_method_reclass_rules.py"
    spec = importlib.util.spec_from_file_location("eval_method_reclass_rules", path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _write_text(path: Path, units: list[list[str]]) -> None:
    with gzip.open(path, "wt", encoding="utf-8") as handle:
        json.dump({"units": units, "formats": ["hwp"], "downloaded": 1, "extracted": 1}, handle)


def _build_fixture(tmp_path: Path) -> tuple[Path, Path]:
    texts = tmp_path / "texts"
    texts.mkdir()
    records = [
        (
            "R26BK00000001",
            "positive",
            "적격심사 결과 종합평점이 95점 이상인 자를 낙찰자로 결정합니다.",
        ),
        (
            "R26BK00000002",
            "negative",
            "협상에 의한 계약으로 제안서 기술평가와 정량평가를 실시한다.",
        ),
        (
            "R26BK00000003",
            "partial_reference",
            "조달청 일반용역 적격심사 세부기준에 따른다.",
        ),
        (
            "R26BK00000004",
            "negative",
            "본 입찰은 적격심사 대상 용역입니다.",
        ),
        (
            "R26BK00000005",
            "negative",
            None,
        ),
    ]
    gold = []
    for bid_no, verdict, text in records:
        gold.append(
            {
                "code": "낙030001",
                "bid_no": bid_no,
                "ord": "000",
                "verdict": verdict,
                "kinds": [],
                "evidence": [],
            }
        )
        if text is not None:
            _write_text(
                texts / f"{bid_no}_000.json.gz",
                [["입찰공고문.pdf#para1", text]],
            )
    gold_path = tmp_path / "gold.json"
    gold_path.write_text(json.dumps(gold, ensure_ascii=False), encoding="utf-8")
    return gold_path, texts


def test_confusion_and_metrics(tmp_path: Path) -> None:
    module = _load_module()
    gold_path, texts = _build_fixture(tmp_path)

    report = module.evaluate(module.load_gold(gold_path), texts)

    confusion = report["splits"]["all"]["confusion"]
    assert confusion["positive"]["positive"] == 1
    assert confusion["negative"]["negative"] == 1
    assert confusion["negative"]["positive"] == 1
    assert confusion["negative"]["hold"] == 1
    assert confusion["hold"]["hold"] == 1

    metrics = report["splits"]["all"]["metrics"]
    assert metrics["true_positive"] == 1
    assert metrics["false_positive"] == 1
    assert metrics["gold_positive"] == 1
    assert metrics["precision"] == 0.5
    assert metrics["recall"] == 1.0
    assert report["counts"]["records"] == 5
    assert report["counts"]["dev"] + report["counts"]["holdout"] == 5
    assert report["rule_version"] == _current_rule_version()


def test_errors_carry_bid_verdict_quote_and_rule(tmp_path: Path) -> None:
    module = _load_module()
    gold_path, texts = _build_fixture(tmp_path)

    report = module.evaluate(module.load_gold(gold_path), texts)
    errors = {entry["bid_no"]: entry for entry in report["errors"]}

    false_positive = errors["R26BK00000004"]
    assert false_positive["gold_label"] == "negative"
    assert false_positive["engine_label"] == "positive"
    assert false_positive["rule_id"] == "P2_target_declaration"
    assert "적격심사" in (false_positive["quote"] or "")

    missing_text = errors["R26BK00000005"]
    assert missing_text["engine_label"] == "hold"
    assert missing_text["engine_reason"] == "no_text"


def test_split_is_stratified_and_deterministic() -> None:
    module = _load_module()
    records = [
        module.GoldRecord(
            code=code,
            bid_no=f"R26BK{code_index:02d}{index:06d}",
            ord="000",
            verdict="negative",
        )
        for code_index, code in enumerate(
            ("낙030001", "낙030002", "낙030005", "낙030009", "낙030022", "낙030029")
        )
        for index in range(40)
    ]

    first = module.assign_splits(records)
    second = module.assign_splits(records)

    assert first == second
    assert sum(1 for split in first.values() if split == "dev") == 160
    assert sum(1 for split in first.values() if split == "holdout") == 80
    for code in ("낙030001", "낙030002", "낙030005", "낙030009", "낙030022", "낙030029"):
        dev_count = sum(
            1 for record in records if record.code == code and first[record.key] == "dev"
        )
        assert 26 <= dev_count <= 27, code


def test_cli_writes_report(tmp_path: Path, capsys) -> None:
    module = _load_module()
    gold_path, texts = _build_fixture(tmp_path)
    out_path = tmp_path / "eval.json"

    exit_code = module.main(
        [
            "--gold",
            str(gold_path),
            "--texts",
            str(texts),
            "--out",
            str(out_path),
        ]
    )

    assert exit_code == 0
    written = json.loads(out_path.read_text(encoding="utf-8"))
    assert written["counts"]["records"] == 5
    assert written["splits"]["all"]["metrics"]["precision"] == 0.5
    stdout = capsys.readouterr().out
    assert "precision=0.5" in stdout


def _current_rule_version() -> str:
    from src.app.services.method_reclass_rules import RULE_VERSION

    return RULE_VERSION
