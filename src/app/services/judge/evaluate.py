"""판정 규칙 버전의 평가·승격 게이트 실행 골격.

설계 정본 9.2절의 증거 JSON 형식과 9.3절의 게이트 기준을 그대로 씁니다. 이 단계에서는
계약과 실행 골격만 만들고 실제 운영 판정에는 쓰지 않습니다.

게이트 기준은 상수입니다.

| 게이트 | 상수 | 기준 |
| --- | --- | --- |
| (가) 사용자 정답 회귀 | `GOLD_MAX_REGRESSIONS` | 회귀 0건 |
| (나) 대상 밖 변경 | `SNAPSHOT_MAX_CHANGES` | `--expect` 밖 변경 0건 |
| (다) 확정 판정 오류 | `CONFUSION_MAX_ERROR_INCREASE` | 확정 오판 비증가 |
| (라) 독소조항 대상 밖 변경 | `SNAPSHOT_MAX_CHANGES` | `--expect` 밖 변경 0건 |
| (마) 정밀도·재현율 | `PRECISION_MAX_REGRESSION` | 비회귀, 정답 확정 전 `not_applicable` |

게이트를 우회하는 강제 인자는 두지 않습니다(`src/ml/promotion.py` 의 `force` 와 다름).
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

EVIDENCE_SCHEMA = "JUDGE_PROMOTION_EVIDENCE_V1"
EVIDENCE_VERSION = "1.0.0"

DOMAIN_METHOD_RECLASS = "method_reclass"
DOMAIN_COPILOT_RISK = "copilot_risk"
DOMAINS = (DOMAIN_METHOD_RECLASS, DOMAIN_COPILOT_RISK)

GOLD_MAX_REGRESSIONS = 0
SNAPSHOT_MAX_CHANGES = 0
CONFUSION_MAX_ERROR_INCREASE = 0
PRECISION_MAX_REGRESSION = 0.0

CHECK_GOLD = "gold_regression"
CHECK_SNAPSHOT = "snapshot_unexpected"
CHECK_CONFUSION = "confusion_confirmed_errors"
CHECK_RISK_SNAPSHOT = "risk_snapshot_unexpected"
CHECK_RISK_PRECISION = "risk_precision_recall"

GATE_OK = "ok"
GATE_NOT_MET = "not_met"
RESULT_NOT_APPLICABLE = "not_applicable"
RESULT_PROMOTED = "promoted"
RESULT_REJECTED = "rejected"

CONFIRMED_LABELS = frozenset({"positive", "negative"})


@dataclass(frozen=True)
class ConfusionMatrix:
    """`scripts/eval_method_reclass_rules.py` 의 혼동표(gold -> engine -> count)."""

    table: Mapping[str, Mapping[str, int]]

    def confirmed_errors(self) -> int:
        """확정 판정(positive·negative)끼리 어긋난 건수. 보류는 세지 않습니다."""
        errors = 0
        for gold, row in self.table.items():
            if gold not in CONFIRMED_LABELS:
                continue
            for engine, count in row.items():
                if engine in CONFIRMED_LABELS and engine != gold:
                    errors += int(count)
        return errors


@dataclass(frozen=True)
class PromotionRequest:
    """승격 게이트 실행 입력. 경로는 파일 시스템의 실제 경로입니다."""

    domain: str
    rule_version: str
    base_version: str
    branch: str
    commit: str
    baseline_snapshot: Path
    gold_paths: tuple[Path, ...] = ()
    snapshot_diff: Path | None = None
    base_confusion: ConfusionMatrix | None = None
    candidate_confusion: ConfusionMatrix | None = None
    base_precision_recall: tuple[float, float] | None = None
    candidate_precision_recall: tuple[float, float] | None = None
    gold_regressions: int | None = None
    forced_rejection_reasons: tuple[str, ...] = ()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def gold_regressions(path: Path) -> tuple[int, tuple[str, ...]]:
    """사용자 정답 파일에서 정답과 판정이 어긋난 건수와 키를 셉니다."""
    payload = json.loads(path.read_text(encoding="utf-8"))
    cases = payload.get("cases", payload) if isinstance(payload, dict) else payload
    if not isinstance(cases, list):
        raise ValueError(f"정답 파일 형식을 읽을 수 없습니다: {path}")
    regressed: list[str] = []
    for index, case in enumerate(cases):
        if not isinstance(case, dict) or "expected" not in case or "actual" not in case:
            raise ValueError(f"정답 항목에 expected·actual 이 없습니다: {path} #{index}")
        if case["expected"] != case["actual"]:
            regressed.append(str(case.get("key", index)))
    return len(regressed), tuple(regressed)


def snapshot_changes(path: Path) -> tuple[int, tuple[str, ...], tuple[str, ...]]:
    """`judge_snapshot_diff.py diff --json` 결과의 예상 밖 변경·미발생 변경을 셉니다."""
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError(f"스냅샷 비교 형식을 읽을 수 없습니다: {path}")
    expect = payload.get("expect")
    source: Mapping[str, Any] = expect if isinstance(expect, dict) else payload
    unexpected = tuple(str(item) for item in source.get("unexpected") or ())
    missing = tuple(str(item) for item in source.get("missing") or ())
    return len(unexpected) + len(missing), unexpected, missing


def _check(check_id: str, command: str, count: int, *, limit: int) -> dict[str, Any]:
    return {
        "id": check_id,
        "command": command,
        "result": GATE_OK if count <= limit else GATE_NOT_MET,
        "count": count,
    }


def evaluate(request: PromotionRequest) -> dict[str, Any]:
    """9.3 게이트를 실행하고 9.2 형식의 증거 JSON 을 만듭니다."""
    if request.domain not in DOMAINS:
        raise ValueError(f"알 수 없는 영역입니다: {request.domain}")
    if not request.baseline_snapshot.is_file():
        raise FileNotFoundError(f"기준선 파일이 없습니다: {request.baseline_snapshot}")

    checks: list[dict[str, Any]] = []
    if request.forced_rejection_reasons:
        checks.extend(
            {
                "id": reason,
                "command": "preflight",
                "result": GATE_NOT_MET,
                "count": 1,
            }
            for reason in request.forced_rejection_reasons
        )
    elif request.domain == DOMAIN_METHOD_RECLASS:
        checks.extend(_method_reclass_checks(request))
    else:
        checks.extend(_copilot_risk_checks(request))

    rejection_reasons = [str(check["id"]) for check in checks if check["result"] == GATE_NOT_MET]
    evidence: dict[str, Any] = {
        "schema": EVIDENCE_SCHEMA,
        "version": EVIDENCE_VERSION,
        "domain": request.domain,
        "rule_version": request.rule_version,
        "base_version": request.base_version,
        "branch": request.branch,
        "commit": request.commit,
        "baseline_snapshot_hash": sha256_file(request.baseline_snapshot),
        "gold_files": [
            {"path": path.as_posix(), "sha256": sha256_file(path)} for path in request.gold_paths
        ],
        "checks": checks,
        "result": RESULT_REJECTED if rejection_reasons else RESULT_PROMOTED,
        "rejection_reasons": rejection_reasons,
    }
    return evidence


def _method_reclass_checks(request: PromotionRequest) -> Sequence[dict[str, Any]]:
    if not request.gold_paths:
        raise ValueError("적격심사 게이트에는 사용자 정답 파일이 필요합니다.")
    if request.snapshot_diff is None:
        raise ValueError("적격심사 게이트에는 스냅샷 비교 --json 결과가 필요합니다.")
    if request.base_confusion is None or request.candidate_confusion is None:
        raise ValueError("적격심사 게이트에는 기준·후보 혼동행렬이 필요합니다.")

    regressions = request.gold_regressions
    if regressions is None:
        regressions = 0
        for path in request.gold_paths:
            count, _keys = gold_regressions(path)
            regressions += count
    snapshot_count, _unexpected, _missing = snapshot_changes(request.snapshot_diff)
    error_increase = (
        request.candidate_confusion.confirmed_errors() - request.base_confusion.confirmed_errors()
    )
    return (
        _check(
            CHECK_GOLD,
            "scripts/eval_method_reclass_rules.py",
            regressions,
            limit=GOLD_MAX_REGRESSIONS,
        ),
        _check(
            CHECK_SNAPSHOT,
            "scripts/judge_snapshot_diff.py diff --json --expect",
            snapshot_count,
            limit=SNAPSHOT_MAX_CHANGES,
        ),
        _check(
            CHECK_CONFUSION,
            "scripts/eval_method_reclass_rules.py",
            max(error_increase, 0),
            limit=CONFUSION_MAX_ERROR_INCREASE,
        ),
    )


def _copilot_risk_checks(request: PromotionRequest) -> Sequence[dict[str, Any]]:
    if request.snapshot_diff is None:
        raise ValueError("독소조항 게이트에는 전수 비교 --json 결과가 필요합니다.")
    snapshot_count, _unexpected, _missing = snapshot_changes(request.snapshot_diff)
    checks: list[dict[str, Any]] = [
        _check(
            CHECK_RISK_SNAPSHOT,
            "scripts/copilot_risk_snapshot_diff.py diff --json --expect",
            snapshot_count,
            limit=SNAPSHOT_MAX_CHANGES,
        )
    ]
    if request.base_precision_recall is None or request.candidate_precision_recall is None:
        checks.append(
            {
                "id": CHECK_RISK_PRECISION,
                "command": "scripts/copilot_risk_snapshot_diff.py diff --json --expect",
                "result": RESULT_NOT_APPLICABLE,
                "count": 0,
            }
        )
    else:
        regressed = sum(
            1
            for base, candidate in zip(
                request.base_precision_recall, request.candidate_precision_recall, strict=True
            )
            if candidate + PRECISION_MAX_REGRESSION < base
        )
        checks.append(
            _check(
                CHECK_RISK_PRECISION,
                "scripts/copilot_risk_snapshot_diff.py diff --json --expect",
                regressed,
                limit=0,
            )
        )
    return checks


def write_evidence(path: Path, evidence: Mapping[str, Any]) -> Path:
    """증거 JSON 을 UTF-8 로 쓰고 경로를 돌려줍니다."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(evidence, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path


__all__ = [
    "CHECK_CONFUSION",
    "CHECK_GOLD",
    "CHECK_RISK_PRECISION",
    "CHECK_RISK_SNAPSHOT",
    "CHECK_SNAPSHOT",
    "CONFUSION_MAX_ERROR_INCREASE",
    "DOMAIN_COPILOT_RISK",
    "DOMAIN_METHOD_RECLASS",
    "EVIDENCE_SCHEMA",
    "EVIDENCE_VERSION",
    "GOLD_MAX_REGRESSIONS",
    "PRECISION_MAX_REGRESSION",
    "RESULT_PROMOTED",
    "RESULT_REJECTED",
    "SNAPSHOT_MAX_CHANGES",
    "ConfusionMatrix",
    "PromotionRequest",
    "evaluate",
    "gold_regressions",
    "sha256_file",
    "snapshot_changes",
    "write_evidence",
]
