"""판정 엔진 승격 게이트·증거 JSON 시험(2026-12-05).

설계 9.2절 증거 필드와 9.3절 게이트 기준을 합성 입력으로 확인합니다. 운영 DB·네트워크·
실제 정답 파일에 닿지 않고 임시 디렉터리 파일만 씁니다.

새 심볼 import 는 기준 코드에서 수집 오류가 나지 않도록 시험 함수 안에서 합니다.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

REQUIRED_EVIDENCE_KEYS = {
    "schema",
    "version",
    "domain",
    "rule_version",
    "base_version",
    "branch",
    "commit",
    "baseline_snapshot_hash",
    "gold_files",
    "checks",
    "result",
    "rejection_reasons",
}


def _write_text(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _write_json(path: Path, payload: Any) -> Path:
    return _write_text(path, json.dumps(payload, ensure_ascii=False))


def _confusion(positive_negative: int = 1, hold_positive: int = 0) -> dict[str, dict[str, int]]:
    return {
        "positive": {"positive": 3, "negative": positive_negative, "hold": 0},
        "negative": {"positive": 1, "negative": 4, "hold": 0},
        "hold": {"positive": hold_positive, "negative": 0, "hold": 2},
    }


def _confusion_single_positive_negative() -> dict[str, dict[str, int]]:
    """confirmed_errors = 1 (only positive->negative), total records = 2."""
    return {
        "positive": {"positive": 0, "negative": 1, "hold": 0},
        "negative": {"positive": 0, "negative": 1, "hold": 0},
        "hold": {"positive": 0, "negative": 0, "hold": 0},
    }


def _confusion_one_positive_one_negative() -> dict[str, dict[str, int]]:
    """confirmed_errors = 1 (positive->negative), total records = 2."""
    return {
        "positive": {"positive": 0, "negative": 1, "hold": 0},
        "negative": {"positive": 0, "negative": 1, "hold": 0},
        "hold": {"positive": 0, "negative": 0, "hold": 0},
    }


def _method_files(tmp_path: Path, **overrides: Any) -> dict[str, Any]:
    baseline = _write_text(tmp_path / "baseline.tsv", "bid_ntce_no\tverdict\n")
    gold = _write_json(
        tmp_path / "gold.json",
        [
            {"key": "R25BK0001", "source": "human"},
            {"key": "R25BK0002", "source": "human"},
        ],
    )
    comparison = _write_json(
        tmp_path / "gold_comparison.json",
        {
            "cases": [
                {"key": "R25BK0001", "expected": "qualification", "actual": "qualification"},
                {
                    "key": "R25BK0002",
                    "expected": "not_qualification",
                    "actual": "not_qualification",
                },
            ]
        },
    )
    snapshot = _write_json(
        tmp_path / "diff.json",
        {
            "counts": {"changed_notices": 0},
            "changed_notices": [],
            "expect": {
                "matched": True,
                "expected_count": 1,
                "changed_count": 0,
                "unexpected": [],
                "missing": [],
            },
        },
    )
    files: dict[str, Any] = {
        "baseline_snapshot": baseline,
        "gold_paths": (gold,),
        "gold_comparison_paths": (comparison,),
        "snapshot_diff": snapshot,
    }
    files.update(overrides)
    return files


def test_evidence_has_design_9_2_fields_and_promotes(tmp_path: Path) -> None:
    from src.app.services.judge.evaluate import ConfusionMatrix, PromotionRequest, evaluate

    files = _method_files(tmp_path)
    evidence = evaluate(
        PromotionRequest(
            domain="method_reclass",
            rule_version="r14-20261204",
            base_version="r13-20261204",
            branch="kwanbum217/cp-judge-stage2",
            commit="0123456789abcdef",
            base_confusion=ConfusionMatrix(_confusion()),
            candidate_confusion=ConfusionMatrix(_confusion()),
            **files,
        )
    )

    assert set(evidence) == REQUIRED_EVIDENCE_KEYS
    assert evidence["schema"] == "JUDGE_PROMOTION_EVIDENCE_V1"
    assert evidence["version"] == "1.0.0"
    assert evidence["result"] == "promoted"
    assert evidence["rejection_reasons"] == []
    assert [check["id"] for check in evidence["checks"]] == [
        "gold_regression",
        "snapshot_unexpected",
        "confusion_confirmed_errors",
    ]
    assert all(check["result"] == "ok" for check in evidence["checks"])
    assert (
        evidence["baseline_snapshot_hash"]
        == hashlib.sha256(files["baseline_snapshot"].read_bytes()).hexdigest()
    )
    assert evidence["gold_files"] == [
        {
            "path": files["gold_paths"][0].as_posix(),
            "sha256": hashlib.sha256(files["gold_paths"][0].read_bytes()).hexdigest(),
        }
    ]


def test_gold_regression_blocks_promotion(tmp_path: Path) -> None:
    from src.app.services.judge.evaluate import ConfusionMatrix, PromotionRequest, evaluate

    files = _method_files(
        tmp_path,
        gold_paths=(
            _write_json(
                tmp_path / "gold_bad.json",
                [
                    {"key": "R25BK0003", "source": "human"},
                    {"key": "R25BK0004", "source": "human"},
                ],
            ),
        ),
        gold_comparison_paths=(
            _write_json(
                tmp_path / "gold_comparison_bad.json",
                {
                    "cases": [
                        {
                            "key": "R25BK0003",
                            "expected": "qualification",
                            "actual": "undetermined",
                        },
                        {
                            "key": "R25BK0004",
                            "expected": "not_qualification",
                            "actual": "not_qualification",
                        },
                    ]
                },
            ),
        ),
    )
    evidence = evaluate(
        PromotionRequest(
            domain="method_reclass",
            rule_version="r15",
            base_version="r14-20261204",
            branch="b",
            commit="c",
            base_confusion=ConfusionMatrix(_confusion()),
            candidate_confusion=ConfusionMatrix(_confusion()),
            **files,
        )
    )

    assert evidence["result"] == "rejected"
    assert evidence["rejection_reasons"] == ["gold_regression"]
    gold_check = next(check for check in evidence["checks"] if check["id"] == "gold_regression")
    assert gold_check["count"] == 1
    assert gold_check["result"] == "not_met"


def test_snapshot_outside_expect_blocks_promotion(tmp_path: Path) -> None:
    from src.app.services.judge.evaluate import ConfusionMatrix, PromotionRequest, evaluate

    files = _method_files(
        tmp_path,
        snapshot_diff=_write_json(
            tmp_path / "diff_bad.json",
            {
                "counts": {"changed_notices": 1},
                "changed_notices": ["R25BK0009"],
                "expect": {
                    "matched": False,
                    "expected_count": 1,
                    "changed_count": 1,
                    "unexpected": ["R25BK0009"],
                    "missing": ["R25BK0010"],
                },
            },
        ),
    )
    evidence = evaluate(
        PromotionRequest(
            domain="method_reclass",
            rule_version="r15",
            base_version="r14-20261204",
            branch="b",
            commit="c",
            base_confusion=ConfusionMatrix(_confusion()),
            candidate_confusion=ConfusionMatrix(_confusion()),
            **files,
        )
    )

    assert evidence["result"] == "rejected"
    assert evidence["rejection_reasons"] == ["snapshot_unexpected"]
    snapshot_check = next(
        check for check in evidence["checks"] if check["id"] == "snapshot_unexpected"
    )
    assert snapshot_check["count"] == 2


def test_confusion_error_increase_blocks_promotion(tmp_path: Path) -> None:
    from src.app.services.judge.evaluate import ConfusionMatrix, PromotionRequest, evaluate

    files = _method_files(tmp_path)
    evidence = evaluate(
        PromotionRequest(
            domain="method_reclass",
            rule_version="r15",
            base_version="r14-20261204",
            branch="b",
            commit="c",
            base_confusion=ConfusionMatrix(_confusion(positive_negative=1)),
            candidate_confusion=ConfusionMatrix(_confusion(positive_negative=3, hold_positive=5)),
            **files,
        )
    )

    assert evidence["result"] == "rejected"
    assert evidence["rejection_reasons"] == ["confusion_confirmed_errors"]
    confusion_check = next(
        check for check in evidence["checks"] if check["id"] == "confusion_confirmed_errors"
    )
    assert confusion_check["count"] == 2


def test_gold_comparison_key_mismatch_is_rejected(tmp_path: Path) -> None:
    from src.app.services.judge.evaluate import ConfusionMatrix, PromotionRequest, evaluate

    files = _method_files(
        tmp_path,
        gold_comparison_paths=(
            _write_json(
                tmp_path / "gold_comparison_mismatch.json",
                {
                    "cases": [
                        {"key": "R25BK9999", "expected": "qualification", "actual": "qualification"}
                    ]
                },
            ),
        ),
    )
    evidence = evaluate(
        PromotionRequest(
            domain="method_reclass",
            rule_version="r15",
            base_version="r14-20261204",
            branch="b",
            commit="c",
            base_confusion=ConfusionMatrix(_confusion()),
            candidate_confusion=ConfusionMatrix(_confusion()),
            **files,
        )
    )

    assert evidence["result"] == "rejected"
    assert evidence["rejection_reasons"] == ["sample_mismatch"]


def test_risk_domain_marks_precision_not_applicable_before_gold_review(
    tmp_path: Path,
) -> None:
    from src.app.services.judge.evaluate import PromotionRequest, evaluate

    evidence = evaluate(
        PromotionRequest(
            domain="copilot_risk",
            rule_version="v3",
            base_version="v2",
            branch="b",
            commit="c",
            baseline_snapshot=_write_text(tmp_path / "risk_baseline.tsv", "risk\n"),
            snapshot_diff=_write_json(
                tmp_path / "risk_diff.json",
                {
                    "input_keys": {
                        "matched": True,
                        "before_count": 1,
                        "after_count": 1,
                        "only_before": [],
                        "only_after": [],
                    },
                    "expect": {
                        "provided": True,
                        "expected_keys": 1,
                        "intended": 0,
                        "unintended": [],
                        "unintended_count": 0,
                    },
                },
            ),
        )
    )

    assert set(evidence) == REQUIRED_EVIDENCE_KEYS
    assert evidence["result"] == "promoted"
    checks = {check["id"]: check for check in evidence["checks"]}
    assert set(checks) == {"risk_snapshot_unexpected", "risk_precision_recall"}
    assert checks["risk_precision_recall"]["result"] == "not_applicable"


def test_risk_precision_regression_blocks_promotion(tmp_path: Path) -> None:
    from src.app.services.judge.evaluate import PromotionRequest, evaluate

    evidence = evaluate(
        PromotionRequest(
            domain="copilot_risk",
            rule_version="v3",
            base_version="v2",
            branch="b",
            commit="c",
            baseline_snapshot=_write_text(tmp_path / "risk_baseline.tsv", "risk\n"),
            snapshot_diff=_write_json(
                tmp_path / "risk_diff.json",
                {
                    "input_keys": {
                        "matched": True,
                        "before_count": 1,
                        "after_count": 1,
                        "only_before": [],
                        "only_after": [],
                    },
                    "expect": {
                        "provided": True,
                        "expected_keys": 1,
                        "intended": 0,
                        "unintended": [],
                        "unintended_count": 0,
                    },
                },
            ),
            base_precision_recall=(0.90, 0.80),
            candidate_precision_recall=(0.85, 0.80),
        )
    )

    assert evidence["result"] == "rejected"
    assert evidence["rejection_reasons"] == ["risk_precision_recall"]


def test_write_evidence_roundtrips_utf8_json(tmp_path: Path) -> None:
    from src.app.services.judge.evaluate import write_evidence

    path = write_evidence(tmp_path / "evidence" / "method.json", {"domain": "적격심사"})

    assert json.loads(path.read_text(encoding="utf-8")) == {"domain": "적격심사"}


def _eval_report_payload(
    confusion: dict[str, dict[str, int]], errors: list[dict[str, Any]]
) -> dict[str, Any]:
    """평가 결과 JSON 페이로드를 만듭니다."""
    records = sum(sum(row.values()) for row in confusion.values())
    return {
        "rule_version": "r15",
        "seed": "q2b20261203",
        "counts": {"records": records, "dev": records, "holdout": 0},
        "splits": {
            "all": {
                "records": records,
                "confusion": confusion,
                "metrics": {
                    "true_positive": 0,
                    "false_positive": 0,
                    "false_negative": 0,
                    "true_negative": 0,
                    "gold_positive": 0,
                    "predicted_positive": 0,
                    "precision": None,
                    "recall": None,
                },
            }
        },
        "by_code": {},
        "by_split_code": {},
        "errors": errors,
    }


def _gold_comparison_matching(tmp_path: Path, gold_cases: list[dict[str, Any]]) -> Path:
    """골드 케이스와 키 형식이 일치하는 골드 비교 파일을 만듭니다."""
    comparison_cases = []
    for case in gold_cases:
        key = case["key"] if "key" in case else f"{case['code']}|{case['bid_no']}|{case['ord']}"
        verdict_map = {"positive": "qualification", "negative": "not_qualification", "hold": "hold"}
        expected = verdict_map.get(case.get("verdict", "hold"), "hold")
        comparison_cases.append({"key": key, "expected": expected, "actual": expected})
    return _write_json(
        tmp_path / "gold_comparison_test.json",
        {"cases": comparison_cases},
    )


def test_eval_report_error_key_outside_gold_is_rejected(tmp_path: Path) -> None:
    from src.app.services.judge.evaluate import ConfusionMatrix, PromotionRequest, evaluate

    gold_cases = [
        {"code": "R", "bid_no": "R25BK0001", "ord": "1", "verdict": "positive"},
        {"code": "R", "bid_no": "R25BK0002", "ord": "1", "verdict": "negative"},
    ]
    gold = _write_json(tmp_path / "gold_test.json", gold_cases)
    gold_comparison = _gold_comparison_matching(tmp_path, gold_cases)
    # error key R|R25BK9999|1 is not in gold
    eval_report = _write_json(
        tmp_path / "eval.json",
        _eval_report_payload(
            _confusion(positive_negative=1),
            [
                {
                    "code": "R",
                    "bid_no": "R25BK9999",
                    "ord": "1",
                    "gold_label": "positive",
                    "engine_label": "negative",
                }
            ],
        ),
    )
    files = _method_files(
        tmp_path,
        gold_paths=(gold,),
        gold_comparison_paths=(gold_comparison,),
        eval_report_paths=((eval_report, eval_report),),
    )
    evidence = evaluate(
        PromotionRequest(
            domain="method_reclass",
            rule_version="r15",
            base_version="r14",
            branch="b",
            commit="c",
            base_confusion=ConfusionMatrix(_confusion()),
            candidate_confusion=ConfusionMatrix(_confusion()),
            **files,
        )
    )
    assert evidence["result"] == "rejected"
    assert "error_key_outside_gold" in evidence["rejection_reasons"]


def test_eval_report_duplicate_error_keys_is_rejected(tmp_path: Path) -> None:
    from src.app.services.judge.evaluate import ConfusionMatrix, PromotionRequest, evaluate

    gold_cases = [
        {"code": "R", "bid_no": "R25BK0001", "ord": "1", "verdict": "positive"},
        {"code": "R", "bid_no": "R25BK0002", "ord": "1", "verdict": "negative"},
    ]
    gold = _write_json(tmp_path / "gold_test.json", gold_cases)
    gold_comparison = _gold_comparison_matching(tmp_path, gold_cases)
    # duplicate error key R|R25BK0001|1
    eval_report = _write_json(
        tmp_path / "eval.json",
        _eval_report_payload(
            _confusion_one_positive_one_negative(),
            [
                {
                    "code": "R",
                    "bid_no": "R25BK0001",
                    "ord": "1",
                    "gold_label": "positive",
                    "engine_label": "negative",
                },
                {
                    "code": "R",
                    "bid_no": "R25BK0001",
                    "ord": "1",
                    "gold_label": "positive",
                    "engine_label": "negative",
                },
            ],
        ),
    )
    files = _method_files(
        tmp_path,
        gold_paths=(gold,),
        gold_comparison_paths=(gold_comparison,),
        eval_report_paths=((eval_report, eval_report),),
    )
    evidence = evaluate(
        PromotionRequest(
            domain="method_reclass",
            rule_version="r15",
            base_version="r14",
            branch="b",
            commit="c",
            base_confusion=ConfusionMatrix(_confusion()),
            candidate_confusion=ConfusionMatrix(_confusion()),
            **files,
        )
    )
    assert evidence["result"] == "rejected"
    assert "duplicate_error_key" in evidence["rejection_reasons"]


def test_eval_report_error_count_mismatch_is_rejected(tmp_path: Path) -> None:
    from src.app.services.judge.evaluate import ConfusionMatrix, PromotionRequest, evaluate

    gold_cases = [
        {"code": "R", "bid_no": "R25BK0001", "ord": "1", "verdict": "positive"},
        {"code": "R", "bid_no": "R25BK0002", "ord": "1", "verdict": "negative"},
    ]
    gold = _write_json(tmp_path / "gold_test.json", gold_cases)
    gold_comparison = _gold_comparison_matching(tmp_path, gold_cases)
    # confusion has 1 confirmed error (positive->negative), but errors list has 2 entries
    eval_report = _write_json(
        tmp_path / "eval.json",
        _eval_report_payload(
            _confusion_single_positive_negative(),
            [
                {
                    "code": "R",
                    "bid_no": "R25BK0001",
                    "ord": "1",
                    "gold_label": "positive",
                    "engine_label": "negative",
                },
                {
                    "code": "R",
                    "bid_no": "R25BK0002",
                    "ord": "1",
                    "gold_label": "negative",
                    "engine_label": "positive",
                },
            ],
        ),
    )
    files = _method_files(
        tmp_path,
        gold_paths=(gold,),
        gold_comparison_paths=(gold_comparison,),
        eval_report_paths=((eval_report, eval_report),),
    )
    evidence = evaluate(
        PromotionRequest(
            domain="method_reclass",
            rule_version="r15",
            base_version="r14",
            branch="b",
            commit="c",
            base_confusion=ConfusionMatrix(_confusion_single_positive_negative()),
            candidate_confusion=ConfusionMatrix(_confusion_single_positive_negative()),
            **files,
        )
    )
    assert evidence["result"] == "rejected"
    assert "error_count_mismatch" in evidence["rejection_reasons"]


def test_eval_report_valid_errors_promotes(tmp_path: Path) -> None:
    from src.app.services.judge.evaluate import ConfusionMatrix, PromotionRequest, evaluate

    gold_cases = [
        {"code": "R", "bid_no": "R25BK0001", "ord": "1", "verdict": "positive"},
        {"code": "R", "bid_no": "R25BK0002", "ord": "1", "verdict": "negative"},
    ]
    gold = _write_json(tmp_path / "gold_test.json", gold_cases)
    gold_comparison = _gold_comparison_matching(tmp_path, gold_cases)
    # confusion has 1 confirmed error, errors list has 1 matching entry
    eval_report = _write_json(
        tmp_path / "eval.json",
        _eval_report_payload(
            _confusion_single_positive_negative(),
            [
                {
                    "code": "R",
                    "bid_no": "R25BK0001",
                    "ord": "1",
                    "gold_label": "positive",
                    "engine_label": "negative",
                }
            ],
        ),
    )
    files = _method_files(
        tmp_path,
        gold_paths=(gold,),
        gold_comparison_paths=(gold_comparison,),
        eval_report_paths=((eval_report, eval_report),),
    )
    evidence = evaluate(
        PromotionRequest(
            domain="method_reclass",
            rule_version="r15",
            base_version="r14",
            branch="b",
            commit="c",
            base_confusion=ConfusionMatrix(_confusion_single_positive_negative()),
            candidate_confusion=ConfusionMatrix(_confusion_single_positive_negative()),
            **files,
        )
    )
    assert evidence["result"] == "promoted"
    assert evidence["rejection_reasons"] == []
