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

import csv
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
CONFUSION_LABELS = ("positive", "negative", "hold")


class PromotionValidationError(ValueError):
    """승격 게이트 입력이 확정되지 않아 거부 사유를 가진 오류."""

    def __init__(self, reason: str, detail: str) -> None:
        super().__init__(detail)
        self.reason = reason


@dataclass(frozen=True)
class ConfusionMatrix:
    """`scripts/eval_method_reclass_rules.py` 의 혼동표(gold -> engine -> count)."""

    table: Mapping[str, Mapping[str, int]]

    def __post_init__(self) -> None:
        if set(self.table) != set(CONFUSION_LABELS):
            raise ValueError("혼동행렬의 gold 라벨이 정확히 일치하지 않습니다.")
        for gold, row in self.table.items():
            if not isinstance(row, Mapping) or set(row) != set(CONFUSION_LABELS):
                raise ValueError(f"혼동행렬의 engine 라벨이 정확히 일치하지 않습니다: {gold}")
            for count in row.values():
                if isinstance(count, bool) or not isinstance(count, int) or count < 0:
                    raise ValueError(f"혼동행렬의 건수가 올바르지 않습니다: {gold}")
        if self.sample_count <= 0:
            raise ValueError("혼동행렬의 총 표본 수가 0건입니다.")

    @property
    def sample_count(self) -> int:
        """혼동행렬에 포함된 총 표본 수."""
        return sum(sum(row.values()) for row in self.table.values())

    def listed_errors(self) -> int:
        """정답이 확정인 표본 중 엔진 판정이 다른 건수. 엔진 보류도 셉니다."""
        errors = 0
        for gold, row in self.table.items():
            if gold not in CONFIRMED_LABELS:
                continue
            for engine, count in row.items():
                if engine != gold:
                    errors += int(count)
        return errors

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
    eval_report_paths: tuple[tuple[Path, Path], ...] = ()
    gold_comparison_paths: tuple[tuple[Path, Path], ...] = ()
    new_candidate_snapshot: Path | None = None
    forced_rejection_reasons: tuple[str, ...] = ()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _read_json_object(path: Path, label: str) -> Mapping[str, Any]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"{label} JSON을 읽을 수 없습니다: {path}: {exc}") from exc
    if not isinstance(payload, dict):
        raise ValueError(f"{label} JSON 형식이 올바르지 않습니다: {path}")
    return payload


def _required_mapping(payload: Mapping[str, Any], key: str, label: str) -> Mapping[str, Any]:
    value = payload.get(key)
    if not isinstance(value, Mapping):
        raise ValueError(f"{label}에 {key}가 없거나 형식이 올바르지 않습니다.")
    return value


def _required_list(payload: Mapping[str, Any], key: str, label: str) -> list[Any]:
    if key not in payload or not isinstance(payload[key], list):
        raise ValueError(f"{label}에 {key} 목록이 없습니다.")
    return list(payload[key])


def _required_int(payload: Mapping[str, Any], key: str, label: str) -> int:
    value = payload.get(key)
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{label}의 {key} 값이 올바르지 않습니다.")
    return value


def _required_bool(payload: Mapping[str, Any], key: str, label: str) -> bool:
    value = payload.get(key)
    if not isinstance(value, bool):
        raise ValueError(f"{label}의 {key} 값이 올바르지 않습니다.")
    return value


def _read_gold_cases(path: Path) -> list[Any]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"정답 파일 JSON을 읽을 수 없습니다: {path}: {exc}") from exc
    cases = payload.get("cases", payload) if isinstance(payload, dict) else payload
    if not isinstance(cases, list):
        raise ValueError(f"정답 파일의 사례 형식이 올바르지 않습니다: {path}")
    return list(cases)


def gold_case_count(path: Path) -> int:
    """정답 파일의 사례 수를 반환합니다."""
    cases = _read_gold_cases(path)
    if any(not isinstance(case, Mapping) for case in cases):
        raise ValueError(f"정답 파일의 사례 형식이 올바르지 않습니다: {path}")
    return len(cases)


def gold_content_hashes(paths: Sequence[Path]) -> dict[Path, str]:
    """골드 파일 내용의 sha256 을 기록합니다.

    평가 전에 호출해 기록하고, 평가 후에 같은 함수로 다시 계산해 값이 달라지면
    골드 입력이 바뀐 것이므로 승격을 기각합니다.
    """
    return {path: sha256_file(path) for path in paths}


def _gold_case_key(case: Mapping[str, Any], index: int, path: Path) -> str:
    if "key" in case:
        return str(case["key"])
    if all(key in case for key in ("code", "bid_no", "ord")):
        return "|".join(str(case[key]) for key in ("code", "bid_no", "ord"))
    raise ValueError(f"정답 항목의 키를 읽을 수 없습니다: {path} #{index}")


def _gold_case_keys(path: Path) -> tuple[str, ...]:
    cases = _read_gold_cases(path)
    keys = [_gold_case_key(case, index, path) for index, case in enumerate(cases)]
    if len(set(keys)) != len(keys):
        raise PromotionValidationError(
            "sample_mismatch", f"정답 파일의 사례 키가 중복됩니다: {path}"
        )
    return tuple(keys)


def _comparison_cases(path: Path) -> list[Mapping[str, Any]]:
    payload = _read_json_object(path, "정답 비교 결과")
    cases = payload.get("cases")
    if not isinstance(cases, list) or not cases:
        raise PromotionValidationError("empty_gold", f"정답 비교 결과에 사례가 없습니다: {path}")
    validated: list[Mapping[str, Any]] = []
    keys: list[str] = []
    for index, case in enumerate(cases):
        if not isinstance(case, Mapping) or any(
            key not in case for key in ("key", "expected", "actual")
        ):
            raise PromotionValidationError(
                "malformed_eval", f"정답 비교 결과 항목이 올바르지 않습니다: {path} #{index}"
            )
        key = str(case["key"])
        if key in keys:
            raise PromotionValidationError(
                "sample_mismatch", f"정답 비교 결과의 키가 중복됩니다: {path} #{index}"
            )
        keys.append(key)
        validated.append(case)
    return validated


def gold_regression_analysis(
    base_path: Path, candidate_path: Path
) -> tuple[int, int, int, tuple[str, ...], tuple[str, ...], tuple[str, ...]]:
    """기준·후보 정답 비교 결과를 분석해 세 범주로 분류합니다.

    반환값: (regression_count, fixed_count, pre_existing_miss_count,
            regression_keys, fixed_keys, pre_existing_miss_keys)

    - regression (회귀): 기준이 맞혔으나 후보가 틀림 (expected == base_actual != candidate_actual)
    - fixed (수정): 기준이 틀렸으나 후보가 맞힘 (expected != base_actual == candidate_actual)
    - pre_existing_miss (기존 미정답): 둘 다 틀림 (expected != base_actual, expected != candidate_actual)
    """
    base_cases = _comparison_cases(base_path)
    candidate_cases = _comparison_cases(candidate_path)

    base_dict = {
        str(case["key"]): (str(case["expected"]), str(case["actual"])) for case in base_cases
    }
    candidate_dict = {
        str(case["key"]): (str(case["expected"]), str(case["actual"])) for case in candidate_cases
    }

    if set(base_dict.keys()) != set(candidate_dict.keys()):
        raise PromotionValidationError(
            "sample_mismatch",
            "기준·후보 정답 비교 결과의 키 집합이 다릅니다.",
        )

    regression_keys: list[str] = []
    fixed_keys: list[str] = []
    pre_existing_miss_keys: list[str] = []

    for key in base_dict:
        expected, base_actual = base_dict[key]
        _, candidate_actual = candidate_dict[key]

        base_correct = expected == base_actual
        candidate_correct = expected == candidate_actual

        if base_correct and not candidate_correct:
            regression_keys.append(key)
        elif not base_correct and candidate_correct:
            fixed_keys.append(key)
        elif not base_correct and not candidate_correct:
            pre_existing_miss_keys.append(key)
        # both correct: nothing to count

    return (
        len(regression_keys),
        len(fixed_keys),
        len(pre_existing_miss_keys),
        tuple(regression_keys),
        tuple(fixed_keys),
        tuple(pre_existing_miss_keys),
    )


def gold_regressions(path: Path) -> tuple[int, tuple[str, ...]]:
    """정답 비교 결과에서 expected·actual 이 어긋난 건수와 키를 셉니다 (하위 호환용).

    이 함수는 단일 파일만 받아 기존 동작을 유지합니다.
    """
    cases = _comparison_cases(path)
    regressed = [str(case["key"]) for case in cases if str(case["expected"]) != str(case["actual"])]
    return len(regressed), tuple(regressed)


def _eval_report(
    path: Path, gold_path: Path
) -> tuple[ConfusionMatrix, tuple[tuple[str, str, str], ...], int]:
    """평가 결과의 표본 수·혼동행렬·오답 목록을 엄격히 읽습니다."""
    try:
        payload = _read_json_object(path, "평가 결과")
        counts = _required_mapping(payload, "counts", "평가 결과")
        records = _required_int(counts, "records", "평가 결과 counts")
        splits = _required_mapping(payload, "splits", "평가 결과")
        all_split = _required_mapping(splits, "all", "평가 결과 splits")
        split_records = _required_int(all_split, "records", "평가 결과 splits")
        table = _required_mapping(all_split, "confusion", "평가 결과 splits.all")
        errors = _required_list(payload, "errors", "평가 결과")
        confusion = ConfusionMatrix(table)
    except (ValueError, TypeError) as exc:
        raise PromotionValidationError("malformed_eval", str(exc)) from exc
    if records <= 0 or split_records != records or confusion.sample_count != records:
        raise PromotionValidationError(
            "sample_mismatch", f"평가 결과의 표본 수가 일치하지 않습니다: {path}"
        )
    # 골드 키 집합 읽기
    gold_keys = set(_gold_case_keys(gold_path))
    error_keys: list[tuple[str, str, str]] = []
    error_key_strings: list[str] = []
    for index, error in enumerate(errors):
        if not isinstance(error, Mapping):
            raise PromotionValidationError(
                "malformed_eval", f"평가 결과의 오답 항목 형식이 올바르지 않습니다: {path} #{index}"
            )
        values: list[str] = []
        for field in ("code", "bid_no", "ord", "engine_label"):
            value = error.get(field)
            if not isinstance(value, str) or not value.strip():
                raise PromotionValidationError(
                    "malformed_eval",
                    f"평가 결과의 오답 항목 필드가 올바르지 않습니다: {path} #{index} {field}",
                )
            values.append(value)
        code, bid_no, ord_val = values[0], values[1], values[2]
        error_keys.append((code, bid_no, ord_val))
        error_key_strings.append(f"{code}|{bid_no}|{ord_val}")
    # (1) errors 의 모든 키는 골드 키 집합의 원소여야 한다
    outside_keys = [k for k in error_key_strings if k not in gold_keys]
    if outside_keys:
        raise PromotionValidationError(
            "error_key_outside_gold",
            f"평가 결과의 오답 키가 골드 밖에 있습니다: {outside_keys}",
        )
    # (2) errors 의 중복 키 검사
    if len(set(error_key_strings)) != len(error_key_strings):
        raise PromotionValidationError(
            "duplicate_error_key",
            f"평가 결과의 오답 키가 중복됩니다: {error_key_strings}",
        )
    # (3) errors 건수가 혼동행렬의 오답 건수와 같아야 한다. 평가 스크립트는 정답이
    # 확정(positive·negative)인 표본 중 엔진이 보류를 포함해 다르게 낸 것을 모두 적는다.
    expected_error_count = confusion.listed_errors()
    if len(error_keys) != expected_error_count:
        raise PromotionValidationError(
            "error_count_mismatch",
            f"오답 건수({len(error_keys)})가 혼동행렬 오답 수({expected_error_count})와 다릅니다",
        )
    return confusion, tuple(error_keys), records


def _notice_numbers(items: Any, label: str) -> tuple[str, ...]:
    """공고 키 항목 목록에서 공고번호만 꺼냅니다. 목록이 없으면 빈 튜플입니다."""
    if items is None:
        return ()
    if not isinstance(items, list):
        raise ValueError(f"{label} 목록이 올바르지 않습니다.")
    numbers: list[str] = []
    for item in items:
        if isinstance(item, Mapping):
            number = item.get("bid_ntce_no")
            if not isinstance(number, str) or not number.strip():
                raise ValueError(f"{label} 항목에 bid_ntce_no가 없습니다.")
            numbers.append(number)
        elif isinstance(item, str):
            numbers.append(item)
        else:
            raise ValueError(f"{label} 항목 형식이 올바르지 않습니다.")
    return tuple(numbers)


def _method_snapshot_parts(
    payload: Mapping[str, Any], path: Path
) -> tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...]]:
    """방법 비교 결과에서 (missing, unexpected, 데이터 변동) 을 꺼냅니다.

    한쪽 덤프에만 있는 공고(only_before·only_after)는 판정 내용 변경이 아니라
    수집 시점 차이로 생긴 데이터 변동이므로 예상 밖 변경에서 빼고 따로 돌려줍니다.
    content_changed 에 있는 공고는 데이터 변동으로 빼지 않아 내용 변경 판정을
    그대로 엄격히 유지합니다.
    """
    try:
        expect = _required_mapping(payload, "expect", "방법 비교 결과")
        missing = tuple(
            str(item) for item in _required_list(expect, "missing", "방법 비교 결과 expect")
        )
        unexpected = tuple(
            str(item) for item in _required_list(expect, "unexpected", "방법 비교 결과 expect")
        )
        content_changed = set(
            _notice_numbers(payload.get("content_changed"), "방법 비교 결과 content_changed")
        )
        drift_numbers = set(
            _notice_numbers(payload.get("only_before"), "방법 비교 결과 only_before")
        ) | set(_notice_numbers(payload.get("only_after"), "방법 비교 결과 only_after"))
    except (TypeError, ValueError) as exc:
        raise PromotionValidationError("malformed_diff", str(exc)) from exc
    drift = tuple(sorted(drift_numbers - content_changed))
    drift_set = set(drift)
    effective_missing = tuple(item for item in missing if item not in drift_set)
    effective_unexpected = tuple(item for item in unexpected if item not in drift_set)
    return effective_missing, effective_unexpected, drift


def _method_snapshot_changes(
    payload: Mapping[str, Any], path: Path
) -> tuple[int, tuple[str, ...], tuple[str, ...]]:
    missing, unexpected, _drift = _method_snapshot_parts(payload, path)
    return len(missing) + len(unexpected), unexpected, missing


def snapshot_data_drift(path: Path, domain: str = DOMAIN_METHOD_RECLASS) -> tuple[str, ...]:
    """스냅샷 비교에서 데이터 변동으로 분리된 공고번호 목록을 돌려줍니다."""
    if domain != DOMAIN_METHOD_RECLASS:
        return ()
    try:
        payload = _read_json_object(path, "스냅샷 비교")
        _missing, _unexpected, drift = _method_snapshot_parts(payload, path)
    except PromotionValidationError:
        raise
    except (TypeError, ValueError) as exc:
        raise PromotionValidationError("malformed_diff", str(exc)) from exc
    return drift


def _new_candidate_rows(path: Path) -> list[dict[str, str]]:
    source = Path(path)
    if not source.is_file():
        raise PromotionValidationError(
            "malformed_new_candidate_snapshot",
            f"후보 신규 공고 스냅샷 파일이 없습니다: {source}",
        )
    required = ("scope", "rule_id", "block_code", "bid_ntce_no", "bid_ntce_ord")
    try:
        with source.open(newline="", encoding="utf-8") as handle:
            reader = csv.DictReader(handle, delimiter="\t")
            columns = reader.fieldnames or []
            missing = [column for column in required if column not in columns]
            if missing:
                raise PromotionValidationError(
                    "malformed_new_candidate_snapshot",
                    f"후보 신규 공고 스냅샷에 없는 열: {source} {', '.join(missing)}",
                )
            rows: list[dict[str, str]] = []
            for line_no, row in enumerate(reader, start=2):
                notice_no = (row.get("bid_ntce_no") or "").strip()
                if not notice_no:
                    raise PromotionValidationError(
                        "malformed_new_candidate_snapshot",
                        f"후보 신규 공고 스냅샷에 공고번호가 없습니다: {source}:{line_no}",
                    )
                rows.append(
                    {
                        "scope": (row.get("scope") or "").strip(),
                        "rule_id": (row.get("rule_id") or "").strip(),
                        "block_code": (row.get("block_code") or "").strip(),
                        "bid_ntce_no": notice_no,
                        "bid_ntce_ord": (row.get("bid_ntce_ord") or "").strip(),
                    }
                )
    except PromotionValidationError:
        raise
    except OSError as exc:
        raise PromotionValidationError(
            "malformed_new_candidate_snapshot",
            f"후보 신규 공고 스냅샷을 읽을 수 없습니다: {source}: {exc}",
        ) from exc
    return rows


def new_candidate_only_summary(path: Path) -> dict[str, Any]:
    """후보에만 새로 생긴 공고 스냅샷의 건수와 판정 분포를 요약합니다."""
    rows = _new_candidate_rows(path)
    verdicts: dict[str, dict[str, int]] = {}
    for field in ("scope", "rule_id", "block_code"):
        counts: dict[str, int] = {}
        for row in rows:
            key = row[field] or "(none)"
            counts[key] = counts.get(key, 0) + 1
        verdicts[field] = dict(sorted(counts.items()))
    return {"count": len(rows), "path": str(path), "verdicts": verdicts}


def _matches_new_candidate(key: str, new_keys: Sequence[tuple[str, str]]) -> bool:
    if not new_keys:
        return False
    key_set = set(new_keys)
    notice_nos = {notice_no for notice_no, _ in new_keys}
    if key in notice_nos:
        return True
    parts = key.split("|")
    if len(parts) >= 3:
        code, bid_no, notice_ord = parts[0], parts[1], parts[2]
        if (f"{code}{bid_no}", notice_ord) in key_set:
            return True
    return False


def _risk_snapshot_changes(
    payload: Mapping[str, Any], path: Path
) -> tuple[int, tuple[str, ...], tuple[str, ...]]:
    try:
        input_keys = _required_mapping(payload, "input_keys", "위험 비교 결과")
        input_matched = _required_bool(input_keys, "matched", "위험 비교 결과 input_keys")
        before_count = _required_int(input_keys, "before_count", "위험 비교 결과 input_keys")
        after_count = _required_int(input_keys, "after_count", "위험 비교 결과 input_keys")
        only_before = tuple(
            str(item)
            for item in _required_list(input_keys, "only_before", "위험 비교 결과 input_keys")
        )
        only_after = tuple(
            str(item)
            for item in _required_list(input_keys, "only_after", "위험 비교 결과 input_keys")
        )
        expect = _required_mapping(payload, "expect", "위험 비교 결과")
        if not _required_bool(expect, "provided", "위험 비교 결과 expect"):
            raise ValueError(f"위험 비교 결과의 expect가 제공되지 않았습니다: {path}")
        if _required_int(expect, "expected_keys", "위험 비교 결과 expect") <= 0:
            raise ValueError(f"위험 비교 결과의 예상 표본 수가 0건입니다: {path}")
        _required_int(expect, "intended", "위험 비교 결과 expect")
        unintended = tuple(
            str(item) for item in _required_list(expect, "unintended", "위험 비교 결과 expect")
        )
        if _required_int(expect, "unintended_count", "위험 비교 결과 expect") != len(unintended):
            raise ValueError(f"위험 비교 결과의 의도 밖 변경 건수가 일치하지 않습니다: {path}")
    except (TypeError, ValueError) as exc:
        raise PromotionValidationError("malformed_diff", str(exc)) from exc
    if before_count != after_count:
        raise PromotionValidationError(
            "malformed_diff", f"위험 비교 결과의 입력 표본 수가 다릅니다: {path}"
        )
    if input_matched != (not only_before and not only_after):
        raise PromotionValidationError(
            "malformed_diff", f"위험 비교 결과의 입력 matched 값이 목록과 일치하지 않습니다: {path}"
        )
    return len(unintended) + len(only_before) + len(only_after), unintended, only_before


def snapshot_changes(
    path: Path, domain: str = DOMAIN_METHOD_RECLASS
) -> tuple[int, tuple[str, ...], tuple[str, ...]]:
    """스냅샷 비교 JSON의 필수 필드를 검증하고 예상 밖 변경 수를 셉니다."""
    try:
        payload = _read_json_object(path, "스냅샷 비교")
        if domain == DOMAIN_METHOD_RECLASS:
            return _method_snapshot_changes(payload, path)
        if domain == DOMAIN_COPILOT_RISK:
            return _risk_snapshot_changes(payload, path)
    except PromotionValidationError:
        raise
    except (TypeError, ValueError) as exc:
        raise PromotionValidationError("malformed_diff", str(exc)) from exc
    raise ValueError(f"알 수 없는 스냅샷 비교 영역입니다: {domain}")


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
    else:
        try:
            if request.domain == DOMAIN_METHOD_RECLASS:
                checks.extend(_method_reclass_checks(request))
            else:
                checks.extend(_copilot_risk_checks(request))
        except PromotionValidationError as exc:
            checks.append(
                {
                    "id": exc.reason,
                    "command": "preflight",
                    "result": GATE_NOT_MET,
                    "count": 1,
                }
            )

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
    if request.domain == DOMAIN_METHOD_RECLASS and request.new_candidate_snapshot is not None:
        try:
            new_candidate_summary = new_candidate_only_summary(request.new_candidate_snapshot)
        except PromotionValidationError:
            new_candidate_summary = {
                "count": 0,
                "path": str(request.new_candidate_snapshot),
                "verdicts": {"scope": {}, "rule_id": {}, "block_code": {}},
            }
        evidence["data_variation"] = {"new_candidate_only": new_candidate_summary}
    return evidence


def _merge_confusions(matrices: Sequence[ConfusionMatrix]) -> ConfusionMatrix:
    if not matrices:
        raise ValueError("병합할 혼동행렬이 없습니다.")
    merged: dict[str, dict[str, int]] = {}
    for matrix in matrices:
        for gold, row in matrix.table.items():
            target = merged.setdefault(gold, {})
            for engine, count in row.items():
                target[engine] = target.get(engine, 0) + int(count)
    return ConfusionMatrix(merged)


def _method_reclass_checks(request: PromotionRequest) -> Sequence[dict[str, Any]]:
    if not request.gold_paths:
        raise ValueError("적격심사 게이트에는 사용자 정답 파일이 필요합니다.")
    if request.snapshot_diff is None:
        raise ValueError("적격심사 게이트에는 스냅샷 비교 --json 결과가 필요합니다.")
    if len(request.gold_comparison_paths) != len(request.gold_paths):
        raise PromotionValidationError(
            "sample_mismatch", "정답 파일과 정답 비교 결과 파일의 수가 일치하지 않습니다."
        )
    if request.eval_report_paths and len(request.eval_report_paths) != len(request.gold_paths):
        raise PromotionValidationError(
            "sample_mismatch", "정답 파일과 평가 결과 파일의 수가 일치하지 않습니다."
        )
    if not request.eval_report_paths and (
        request.base_confusion is None or request.candidate_confusion is None
    ):
        raise ValueError("적격심사 게이트에는 기준·후보 혼동행렬이 필요합니다.")

    pair_mode = all(
        isinstance(entry, (tuple, list)) and len(entry) == 2
        for entry in request.gold_comparison_paths
    )
    regressions = 0
    fixed_count = 0
    pre_existing_miss_count = 0
    new_candidate_keys: tuple[tuple[str, str], ...] = ()
    if request.new_candidate_snapshot is not None:
        new_candidate_keys = tuple(
            (row["bid_ntce_no"], row["bid_ntce_ord"])
            for row in _new_candidate_rows(request.new_candidate_snapshot)
        )
    new_candidate_regressions = 0
    base_confusions: list[ConfusionMatrix] = []
    candidate_confusions: list[ConfusionMatrix] = []
    for index, gold_path in enumerate(request.gold_paths):
        gold_count = gold_case_count(gold_path)
        if gold_count == 0:
            raise PromotionValidationError(
                "empty_gold", f"정답 파일에 사례가 없습니다: {gold_path}"
            )
        gold_keys = _gold_case_keys(gold_path)
        entry = request.gold_comparison_paths[index]
        if isinstance(entry, (tuple, list)) and len(entry) == 2:
            base_comparison_path = Path(entry[0])
            candidate_comparison_path = Path(entry[1])
            for label, path in (
                ("기준", base_comparison_path),
                ("후보", candidate_comparison_path),
            ):
                comparison_keys = tuple(str(case["key"]) for case in _comparison_cases(path))
                if len(gold_keys) != len(comparison_keys) or set(gold_keys) != set(comparison_keys):
                    raise PromotionValidationError(
                        "sample_mismatch",
                        f"정답 파일과 {label} 정답 비교 결과의 키 집합이 다릅니다: {gold_path}",
                    )
            reg_count, fix_count, pre_count, _, _, _ = gold_regression_analysis(
                base_comparison_path, candidate_comparison_path
            )
            regressions += reg_count
            fixed_count += fix_count
            pre_existing_miss_count += pre_count
            for case in _comparison_cases(candidate_comparison_path):
                if str(case.get("expected", "")) == str(case.get("actual", "")):
                    continue
                if _matches_new_candidate(str(case["key"]), new_candidate_keys):
                    new_candidate_regressions += 1
        else:
            comparison_path = Path(entry)
            comparison_keys = tuple(str(case["key"]) for case in _comparison_cases(comparison_path))
            if len(gold_keys) != len(comparison_keys) or set(gold_keys) != set(comparison_keys):
                raise PromotionValidationError(
                    "sample_mismatch",
                    f"정답 파일과 정답 비교 결과의 키 집합이 다릅니다: {gold_path}",
                )
            legacy_count, _legacy_keys = gold_regressions(comparison_path)
            regressions += legacy_count
            for case in _comparison_cases(comparison_path):
                if str(case.get("expected", "")) == str(case.get("actual", "")):
                    continue
                if _matches_new_candidate(str(case["key"]), new_candidate_keys):
                    new_candidate_regressions += 1

        if request.eval_report_paths:
            base_path, candidate_path = request.eval_report_paths[index]
            base_confusion, _base_errors, base_count = _eval_report(base_path, gold_path)
            candidate_confusion, _candidate_errors, candidate_count = _eval_report(
                candidate_path, gold_path
            )
            if base_count != gold_count or candidate_count != gold_count:
                raise PromotionValidationError(
                    "sample_mismatch",
                    f"정답 파일과 평가 결과의 표본 수가 일치하지 않습니다: {gold_path}",
                )
            base_confusions.append(base_confusion)
            candidate_confusions.append(candidate_confusion)
    if request.eval_report_paths:
        base_matrix = _merge_confusions(base_confusions)
        candidate_matrix = _merge_confusions(candidate_confusions)
    else:
        base_input = request.base_confusion
        candidate_input = request.candidate_confusion
        if base_input is None or candidate_input is None:
            raise ValueError("적격심사 게이트에는 기준·후보 혼동행렬이 필요합니다.")
        base_matrix = base_input
        candidate_matrix = candidate_input
    snapshot_count, _unexpected, _missing = snapshot_changes(
        request.snapshot_diff, DOMAIN_METHOD_RECLASS
    )
    drift = snapshot_data_drift(request.snapshot_diff, DOMAIN_METHOD_RECLASS)
    error_increase = candidate_matrix.confirmed_errors() - base_matrix.confirmed_errors()
    checks: list[dict[str, Any]] = [
        _check(
            CHECK_GOLD,
            "scripts/eval_method_reclass_rules.py",
            regressions,
            limit=GOLD_MAX_REGRESSIONS,
        )
    ]
    if pair_mode:
        checks.extend(
            [
                {
                    "id": "gold_fixed",
                    "command": "scripts/eval_method_reclass_rules.py",
                    "result": GATE_OK,
                    "count": fixed_count,
                },
                {
                    "id": "pre_existing_gold_miss",
                    "command": "scripts/eval_method_reclass_rules.py",
                    "result": GATE_OK,
                    "count": pre_existing_miss_count,
                },
            ]
        )
    checks.append(
        _check(
            CHECK_SNAPSHOT,
            "scripts/judge_snapshot_diff.py diff --json --expect",
            snapshot_count,
            limit=SNAPSHOT_MAX_CHANGES,
        )
    )
    if pair_mode or drift:
        checks.append(
            {
                "id": "snapshot_data_drift",
                "command": "scripts/judge_snapshot_diff.py diff --json",
                "result": GATE_OK,
                "count": len(drift),
            }
        )
    if request.new_candidate_snapshot is not None:
        checks.append(
            _check(
                "new_candidate_gold_regression",
                "scripts/eval_method_reclass_rules.py",
                new_candidate_regressions,
                limit=GOLD_MAX_REGRESSIONS,
            )
        )
    checks.append(
        _check(
            CHECK_CONFUSION,
            "scripts/eval_method_reclass_rules.py",
            max(error_increase, 0),
            limit=CONFUSION_MAX_ERROR_INCREASE,
        )
    )
    return tuple(checks)


def _copilot_risk_checks(request: PromotionRequest) -> Sequence[dict[str, Any]]:
    if request.snapshot_diff is None:
        raise ValueError("독소조항 게이트에는 전수 비교 --json 결과가 필요합니다.")
    snapshot_count, _unexpected, _missing = snapshot_changes(
        request.snapshot_diff, DOMAIN_COPILOT_RISK
    )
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
    "PromotionValidationError",
    "evaluate",
    "gold_case_count",
    "gold_content_hashes",
    "gold_regression_analysis",
    "gold_regressions",
    "new_candidate_only_summary",
    "sha256_file",
    "snapshot_changes",
    "snapshot_data_drift",
    "write_evidence",
]
