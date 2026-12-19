"""판정 엔진 승격 게이트를 일괄 실행하는 CLI.

기준 체크아웃과 후보 체크아웃을 받아 하위 게이트를 모두 실행하고, 승격 증거 JSON과
감사 로그를 남긴다. 승격 우회 인자는 제공하지 않으며, 판정 결과가 모호하면 기각한다.
"""

from __future__ import annotations

import argparse
import ast
import csv
import fnmatch
import hashlib
import json
import os
import subprocess  # nosec B404 - 고정된 게이트 명령 목록으로만 외부 도구를 호출합니다
import sys
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from src.app.services.judge.evaluate import (
    PromotionRequest,
    PromotionValidationError,
    evaluate,
    gold_case_count,
    gold_content_hashes,
    write_evidence,
)

PROJECT_ROOT = Path(__file__).resolve().parent.parent
ARTIFACT_DIR = PROJECT_ROOT / "artifacts" / "judge_promotion"
AUDIT_LOG_PATH = PROJECT_ROOT / "data" / "judge_promotion_audit.log"

PROTECTED_PATHS = (
    Path("scripts/judge_promote.py"),
    Path("scripts/eval_method_reclass_rules.py"),
    Path("scripts/judge_snapshot_diff.py"),
    Path("scripts/copilot_risk_snapshot_diff.py"),
    Path("scripts/premerge_judge_promotion_gate.py"),
    Path("src/app/services/judge/evaluate.py"),
    Path("config/judge_autopilot.json"),
)

ALLOWLIST_PATTERNS = (
    "src/app/services/judge/plugins/*.py",
    "src/app/services/method_reclass_rules.py",
    "src/app/services/copilot_risk*.py",
    "src/app/services/copilot/risk_scan.py",
    "src/app/services/judge/rules*.py",
    "tests/test_*.py",
    "artifacts/judge_promotion/*",
    "data/judge_expect/*",
)

REJECTION_PROTECTED_CHANGED = "protected_changed"
REJECTION_DISALLOWED_CHANGE = "disallowed_change"
REJECTION_BASE_NOT_FOUND = "base_not_found"
REJECTION_CANDIDATE_NOT_DESCENDANT = "candidate_not_descendant"
REJECTION_NO_CHANGE = "no_change"
REJECTION_GOLD_OUTSIDE_BASE = "gold_outside_base"


def _git_changed_files(base_repo: Path, candidate_repo: Path) -> list[Path]:
    """기준 체크아웃 대비 후보 체크아웃에서 변경된 파일 목록을 반환합니다.

    비교 기준은 후보 저장소의 로컬 base/upstream 참조가 아니라
    신뢰할 수 있는 기준 저장소(base_repo)의 HEAD 커밋 SHA입니다.
    """
    # 기준 저장소의 HEAD 커밋 SHA 획득
    base_sha = _git_output(base_repo, "rev-parse", "--verify", "HEAD^{commit}")
    # 후보 저장소의 HEAD 커밋 SHA 획득
    cand_sha = _git_output(candidate_repo, "rev-parse", "--verify", "HEAD^{commit}")

    # 후보 저장소에 기준 커밋 객체가 존재하는지 확인
    # cat-file -e 는 객체가 없으면 1 또는 128 을 반환하므로 0 이 아닌 모든 반환 코드를
    # 기준 커밋 부재로 거부한다.
    try:
        _run_subprocess(
            ["git", "cat-file", "-e", f"{base_sha}^{{commit}}"],
            cwd=candidate_repo,
        )
    except SubprocessError as exc:
        raise PromotionInputError(REJECTION_BASE_NOT_FOUND) from exc

    # 기준 커밋이 후보의 조상인지 확인 (후보가 기준의 자손이어야 함)
    result = _run_subprocess(
        ["git", "merge-base", "--is-ancestor", base_sha, cand_sha],
        cwd=candidate_repo,
        accepted_returncodes=(0, 1),
    )
    if result.returncode != 0:
        raise PromotionInputError(REJECTION_CANDIDATE_NOT_DESCENDANT)

    # 변경 없음 확인
    if base_sha == cand_sha:
        raise PromotionInputError(REJECTION_NO_CHANGE)

    # 변경된 파일 목록 획득 (추가·수정·삭제·이름 변경의 양쪽 경로 모두 포함, 필터 없음)
    result = _run_subprocess(
        ["git", "diff", "--name-only", "--no-renames", base_sha, cand_sha],
        cwd=candidate_repo,
        accepted_returncodes=(0, 1),
    )
    changed = [Path(line.strip()) for line in result.stdout.splitlines() if line.strip()]
    return changed


def _gold_relative_paths(base_repo: Path, gold_paths: Sequence[Path]) -> list[Path] | None:
    """골드 경로와 texts 디렉터리의 신뢰 저장소 기준 상대 경로를 반환합니다.

    심볼릭 링크를 해제한 realpath 기준으로 계산하며, 하나라도 기준 저장소 밖이면
    None 을 반환합니다(fail-closed).
    """
    base_root = Path(os.path.realpath(base_repo))
    relatives: list[Path] = []
    for gold in gold_paths:
        for target in (gold, _texts_dir(gold)):
            try:
                relatives.append(Path(os.path.realpath(target)).relative_to(base_root))
            except ValueError:
                return None
    return relatives


def _validate_gold_location(
    base_repo: Path, candidate_repo: Path, gold_paths: Sequence[Path]
) -> str | None:
    """--gold 와 그 texts 디렉터리가 신뢰 저장소(base_repo) 안에 있는지 확인합니다.

    심볼릭 링크를 해제한 realpath 기준으로 판정하며, 후보 저장소 안이거나 기준
    저장소 밖이면 기각 사유를 반환합니다(fail-closed).
    """
    base_root = Path(os.path.realpath(base_repo))
    candidate_root = Path(os.path.realpath(candidate_repo))
    for gold in gold_paths:
        for target in (gold, _texts_dir(gold)):
            resolved = Path(os.path.realpath(target))
            if not resolved.is_relative_to(base_root):
                return REJECTION_GOLD_OUTSIDE_BASE
            if resolved.is_relative_to(candidate_root):
                return REJECTION_GOLD_OUTSIDE_BASE
    return None


def _is_protected_path(path: Path, gold_relatives: Sequence[Path]) -> bool:
    """경로가 보호 대상인지 확인합니다. path는 레포 루트 기준 상대 경로여야 합니다.

    gold_relatives 는 신뢰 저장소(base_repo) 기준 골드·texts 상대 경로입니다.
    """
    relative = path
    for protected in PROTECTED_PATHS:
        if relative == protected or relative.is_relative_to(protected):
            return True
    for gold_relative in gold_relatives:
        if relative == gold_relative or relative.is_relative_to(gold_relative):
            return True
    return False


def _is_allowlisted(path: Path) -> bool:
    """경로가 허용 목록 패턴에 매칭되는지 확인합니다. path는 레포 루트 기준 상대 경로여야 합니다."""
    relative_str = path.as_posix()
    return any(fnmatch.fnmatch(relative_str, pattern) for pattern in ALLOWLIST_PATTERNS)


def _validate_candidate_changes(
    base_repo: Path, candidate_repo: Path, gold_paths: Sequence[Path]
) -> tuple[str | None, list[Path]]:
    """후보 변경사항이 보호 경로를 건드리지 않고 허용 목록 내에만 있는지 검증합니다.

    Returns:
        tuple: (거부 사유, 위반 파일 목록). 거부 사유가 없으면 (None, []).
    """
    changed_files = _git_changed_files(base_repo, candidate_repo)
    gold_relatives = _gold_relative_paths(base_repo, gold_paths)
    if gold_relatives is None:
        return REJECTION_GOLD_OUTSIDE_BASE, []
    protected_violations: list[Path] = []
    disallowed_violations: list[Path] = []
    for file_path in changed_files:
        if _is_protected_path(file_path, gold_relatives):
            protected_violations.append(file_path)
        elif not _is_allowlisted(file_path):
            disallowed_violations.append(file_path)
    if protected_violations:
        return REJECTION_PROTECTED_CHANGED, protected_violations
    if disallowed_violations:
        return REJECTION_DISALLOWED_CHANGE, disallowed_violations
    return None, []


DOMAIN_METHOD_RECLASS = "method_reclass"
DOMAIN_COPILOT_RISK = "copilot_risk"
RULE_SOURCES = {
    DOMAIN_METHOD_RECLASS: Path("src/app/services/method_reclass_rules.py"),
    DOMAIN_COPILOT_RISK: Path("src/app/services/copilot/risk_scan.py"),
}
AUDIT_SCHEMA = "JUDGE_PROMOTION_AUDIT_V1"


class PromotionInputError(RuntimeError):
    """CLI 입력이나 중간 산출물이 올바르지 않을 때Raised."""


class SubprocessError(RuntimeError):
    """게이트 하위 프로세스가 실행에 실패했을 때Raised."""


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _read_rule_version(repo: Path, domain: str) -> str:
    source = repo / RULE_SOURCES[domain]
    try:
        tree = ast.parse(source.read_text(encoding="utf-8"), filename=str(source))
    except (OSError, SyntaxError) as exc:
        raise PromotionInputError(f"규칙 버전을 읽을 수 없습니다: {source}: {exc}") from exc
    for node in tree.body:
        if not isinstance(node, ast.Assign):
            continue
        if not any(
            isinstance(target, ast.Name) and target.id == "RULE_VERSION" for target in node.targets
        ):
            continue
        if isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
            return node.value.value
    raise PromotionInputError(f"RULE_VERSION 상수를 찾을 수 없습니다: {source}")


def _run_subprocess(
    command: Sequence[str],
    *,
    cwd: Path,
    accepted_returncodes: Sequence[int] = (0,),
) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(  # nosec B603 - shell 없이 고정 토큰 인자 목록으로 호출합니다
        list(command),
        cwd=cwd,
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode not in accepted_returncodes:
        detail = result.stderr.strip() or result.stdout.strip() or "출력 없음"
        raise SubprocessError(
            f"하위 프로세스 실패 ({result.returncode}): {' '.join(command)}: {detail}"
        )
    return result


def _git_output(repo: Path, *args: str) -> str:
    result = _run_subprocess(["git", *args], cwd=repo)
    value = result.stdout.strip()
    if not value:
        raise PromotionInputError(f"git 출력이 비어 있습니다: git {' '.join(args)}")
    return value


def _texts_dir(gold: Path) -> Path:
    return gold.parent / "texts"


def _gold_case_key(case: Mapping[str, Any], index: int, path: Path) -> str:
    if "key" in case:
        return str(case["key"])
    if all(key in case for key in ("code", "bid_no", "ord")):
        return "|".join(str(case[key]) for key in ("code", "bid_no", "ord"))
    raise PromotionInputError(f"정답 항목의 키를 읽을 수 없습니다: {path} #{index}")


def _expected_label(case: Mapping[str, Any]) -> str:
    if "expected" in case:
        return str(case["expected"])
    if "gold_label" in case:
        return str(case["gold_label"])
    verdict = str(case.get("verdict", ""))
    return {
        "positive": "positive",
        "qualification": "positive",
        "partial_reference": "hold",
        "false_positive_candidate": "negative",
        "negative": "negative",
        "negative_explicit": "negative",
        "mention_only": "negative",
    }.get(verdict, "negative")


def _build_gold_comparison(
    gold_path: Path,
    candidate_report: Mapping[str, Any],
    output_path: Path,
) -> None:
    try:
        payload = json.loads(gold_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise PromotionInputError(f"정답 파일 JSON을 읽을 수 없습니다: {gold_path}: {exc}") from exc
    gold_cases = payload.get("cases", payload) if isinstance(payload, dict) else payload
    if not isinstance(gold_cases, list):
        raise PromotionInputError(f"정답 파일의 사례 형식이 올바르지 않습니다: {gold_path}")
    errors = candidate_report.get("errors")
    if not isinstance(errors, list):
        raise PromotionValidationError(
            "malformed_eval",
            f"평가 결과에 오답 목록이 없거나 형식이 올바르지 않습니다: {gold_path}",
        )
    actual_by_key: dict[str, str] = {}
    source_by_key: dict[str, Any] = {}
    for index, error in enumerate(errors):
        if not isinstance(error, Mapping):
            raise PromotionValidationError(
                "malformed_eval",
                f"평가 결과의 오답 항목 형식이 올바르지 않습니다: {gold_path} #{index}",
            )
        values: list[str] = []
        for field in ("code", "bid_no", "ord", "engine_label"):
            value = error.get(field)
            if not isinstance(value, str) or not value.strip():
                raise PromotionValidationError(
                    "malformed_eval",
                    f"평가 결과의 오답 항목 필드가 올바르지 않습니다: {gold_path} #{index} {field}",
                )
            values.append(value)
        key = "|".join(values[:3])
        actual_by_key[key] = values[3]
        if "source" in error:
            source_by_key[key] = error["source"]
    cases: list[dict[str, Any]] = []
    for index, gold_case in enumerate(gold_cases):
        if not isinstance(gold_case, Mapping):
            raise PromotionInputError(f"정답 항목 형식이 올바르지 않습니다: {gold_path} #{index}")
        key = _gold_case_key(gold_case, index, gold_path)
        expected = _expected_label(gold_case)
        comparison_case: dict[str, Any] = {
            "key": key,
            "expected": expected,
            "actual": actual_by_key.get(key, expected),
        }
        if key in source_by_key:
            comparison_case["source"] = source_by_key[key]
        elif "source" in gold_case:
            comparison_case["source"] = gold_case["source"]
        cases.append(comparison_case)
    _write_json(output_path, {"cases": cases})


def _write_empty_snapshot(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    header = [
        "scope",
        "rule_id",
        "block_code",
        "bid_ntce_no",
        "bid_ntce_ord",
        "dminstt_cd",
        "dminstt_nm",
    ]
    path.write_text("\t".join(header) + "\n", encoding="utf-8")


def _snapshot_keys(path: Path) -> list[tuple[str, str]] | None:
    """스냅샷 TSV 에서 공고 키 목록을 읽습니다.

    공고 키 헤더가 없는 파일은 스냅샷 형식이 아니므로 None 을 돌려줍니다.
    """
    try:
        with path.open(newline="", encoding="utf-8") as handle:
            reader = csv.DictReader(handle, delimiter="\t")
            fieldnames = reader.fieldnames or []
            if "bid_ntce_no" not in fieldnames or "bid_ntce_ord" not in fieldnames:
                return None
            keys: list[tuple[str, str]] = []
            for row in reader:
                notice_no = (row.get("bid_ntce_no") or "").strip()
                notice_ord = (row.get("bid_ntce_ord") or "").strip()
                if notice_no:
                    keys.append((notice_no, notice_ord))
    except OSError as exc:
        raise PromotionInputError(f"스냅샷 TSV 를 읽을 수 없습니다: {path}: {exc}") from exc
    return keys


def _write_keys(path: Path, keys: Sequence[tuple[str, str]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle, delimiter="\t", lineterminator="\n")
        writer.writerow(["bid_ntce_no", "bid_ntce_ord"])
        writer.writerows(keys)


def _run_method_gates(
    *,
    base_repo: Path,
    candidate_repo: Path,
    gold_paths: Sequence[Path],
    expect: Path,
    as_of: str | None,
    work_dir: Path,
) -> tuple[
    Path,
    Path,
    tuple[tuple[Path, Path], ...],
    tuple[tuple[Path, Path], ...],
    Path | None,
]:
    baseline_window = work_dir / "method_baseline_window.tsv"
    candidate_window = work_dir / "method_candidate_window.tsv"
    baseline_snapshot = work_dir / "method_baseline.tsv"
    candidate_snapshot = work_dir / "method_candidate.tsv"
    baseline_keys_path = work_dir / "method_baseline_keys.tsv"
    new_keys_path = work_dir / "method_new_candidate_keys.tsv"
    new_candidate_snapshot = work_dir / "method_new_candidate_only.tsv"
    dump_command = ["uv", "run", "python", "scripts/judge_snapshot_diff.py", "dump"]
    if as_of is not None:
        dump_command.extend(["--as-of", as_of])
    # 기준 checkout 은 --keys-input 이 없는 이전 CLI 일 수 있으므로 창 덤프만 실행합니다.
    _run_subprocess(
        [*dump_command, "--output", str(baseline_window)],
        cwd=base_repo,
    )
    _run_subprocess(
        [*dump_command, "--output", str(candidate_window)],
        cwd=candidate_repo,
    )
    base_keys = _snapshot_keys(baseline_window)
    candidate_keys = _snapshot_keys(candidate_window)
    new_candidate_path: Path | None = None
    if base_keys is not None:
        base_key_set = set(base_keys)
        _write_keys(baseline_keys_path, sorted(base_key_set))
        _run_subprocess(
            [
                *dump_command,
                "--keys-input",
                str(baseline_keys_path),
                "--output",
                str(candidate_snapshot),
            ],
            cwd=candidate_repo,
        )
        baseline_window.replace(baseline_snapshot)
        new_keys = sorted(set(candidate_keys) - base_key_set) if candidate_keys is not None else []
        _write_keys(new_keys_path, new_keys)
        if new_keys:
            _run_subprocess(
                [
                    *dump_command,
                    "--keys-input",
                    str(new_keys_path),
                    "--output",
                    str(new_candidate_snapshot),
                ],
                cwd=candidate_repo,
            )
        else:
            _write_empty_snapshot(new_candidate_snapshot)
        new_candidate_path = new_candidate_snapshot
    else:
        baseline_window.replace(baseline_snapshot)
        candidate_window.replace(candidate_snapshot)

    diff_result = _run_subprocess(
        [
            "uv",
            "run",
            "python",
            "scripts/judge_snapshot_diff.py",
            "diff",
            str(baseline_snapshot),
            str(candidate_snapshot),
            "--expect",
            str(expect),
            "--json",
        ],
        cwd=candidate_repo,
        accepted_returncodes=(0, 1),
    )
    snapshot_diff = work_dir / "method_diff.json"
    diff_payload = dict(_parse_json_output(diff_result.stdout, "method snapshot diff"))
    _write_json(snapshot_diff, diff_payload)

    eval_report_paths: list[tuple[Path, Path]] = []
    comparison_paths: list[Path] = []
    for index, gold in enumerate(gold_paths):
        texts = _texts_dir(gold)
        if not texts.is_dir():
            raise PromotionInputError(f"정답 텍스트 디렉터리가 없습니다: {texts}")
        base_out = work_dir / f"method_base_eval_{index}.json"
        candidate_out = work_dir / f"method_candidate_eval_{index}.json"
        for repo, output in ((base_repo, base_out), (candidate_repo, candidate_out)):
            _run_subprocess(
                [
                    "uv",
                    "run",
                    "python",
                    "scripts/eval_method_reclass_rules.py",
                    "--gold",
                    str(gold),
                    "--texts",
                    str(texts),
                    "--out",
                    str(output),
                ],
                cwd=repo,
            )
        eval_report_paths.append((base_out, candidate_out))
        base_comparison_path = work_dir / f"method_base_gold_comparison_{index}.json"
        comparison_path = work_dir / f"method_gold_comparison_{index}.json"
        _build_gold_comparison(gold, _read_json(base_out), base_comparison_path)
        _build_gold_comparison(gold, _read_json(candidate_out), comparison_path)
        comparison_paths.append((base_comparison_path, comparison_path))

    return (
        baseline_snapshot,
        snapshot_diff,
        tuple(eval_report_paths),
        tuple(comparison_paths),
        new_candidate_path,
    )


def _parse_json_output(output: str, label: str) -> Mapping[str, Any]:
    try:
        payload = json.loads(output)
    except json.JSONDecodeError as exc:
        raise PromotionInputError(f"{label} JSON을 해석할 수 없습니다: {exc}") from exc
    if not isinstance(payload, dict):
        raise PromotionInputError(f"{label} JSON 형식이 올바르지 않습니다.")
    return payload


def _read_json(path: Path) -> Mapping[str, Any]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise PromotionInputError(f"JSON을 읽을 수 없습니다: {path}: {exc}") from exc
    if not isinstance(payload, dict):
        raise PromotionInputError(f"JSON 형식이 올바르지 않습니다: {path}")
    return payload


def _write_json(path: Path, payload: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _run_copilot_gates(
    *,
    base_repo: Path,
    candidate_repo: Path,
    expect: Path,
    as_of: str | None,
    work_dir: Path,
) -> tuple[Path, Path]:
    dump_command = ["uv", "run", "python", "scripts/copilot_risk_snapshot_diff.py", "dump"]
    if as_of is not None:
        dump_command.extend(["--as-of", as_of])
    unexpected: list[Mapping[str, Any]] = []
    expected_keys = 0
    intended = 0
    input_before_count = 0
    input_after_count = 0
    only_before: list[str] = []
    only_after: list[str] = []
    for mode in ("on", "off"):
        mode_baseline = work_dir / f"risk_baseline_{mode}.tsv"
        mode_candidate = work_dir / f"risk_candidate_{mode}.tsv"
        mode_base_keys = work_dir / f"risk_baseline_{mode}.keys"
        mode_candidate_keys = work_dir / f"risk_candidate_{mode}.keys"
        for repo, output, keys in (
            (base_repo, mode_baseline, mode_base_keys),
            (candidate_repo, mode_candidate, mode_candidate_keys),
        ):
            _run_subprocess(
                [
                    *dump_command,
                    "--industry-clauses",
                    mode,
                    "--output",
                    str(output),
                    "--keys-output",
                    str(keys),
                ],
                cwd=repo,
            )
        result = _run_subprocess(
            [
                "uv",
                "run",
                "python",
                "scripts/copilot_risk_snapshot_diff.py",
                "diff",
                str(mode_baseline),
                str(mode_candidate),
                "--before-keys",
                str(mode_base_keys),
                "--after-keys",
                str(mode_candidate_keys),
                "--expect",
                str(expect),
                "--json",
            ],
            cwd=candidate_repo,
            accepted_returncodes=(0, 1),
        )
        payload = _parse_json_output(result.stdout, f"copilot risk {mode} snapshot diff")
        input_keys = payload.get("input_keys")
        if not isinstance(input_keys, dict):
            raise PromotionValidationError(
                "malformed_diff", f"copilot risk {mode} 비교 결과에 input_keys가 없습니다."
            )
        expect_report = payload.get("expect")
        if not isinstance(expect_report, dict):
            raise PromotionValidationError(
                "malformed_diff", f"copilot risk {mode} 비교 결과에 expect가 없습니다."
            )
        required_expect = (
            "provided",
            "expected_keys",
            "intended",
            "unintended",
            "unintended_count",
        )
        if any(key not in expect_report for key in required_expect):
            raise PromotionValidationError(
                "malformed_diff", f"copilot risk {mode} 비교 결과 필드가 누락됐습니다."
            )
        items = expect_report["unintended"]
        if not isinstance(items, list) or any(not isinstance(item, dict) for item in items):
            raise PromotionValidationError(
                "malformed_diff", f"copilot risk {mode} 비교 결과 형식이 올바르지 않습니다."
            )
        if expect_report["provided"] is not True:
            raise PromotionValidationError(
                "malformed_diff",
                f"copilot risk {mode} 비교 결과 provided 값이 올바르지 않습니다.",
            )
        expected_key_count = expect_report["expected_keys"]
        intended_count = expect_report["intended"]
        unintended_count = expect_report["unintended_count"]
        if any(
            isinstance(value, bool) or not isinstance(value, int) or value < 0
            for value in (expected_key_count, intended_count, unintended_count)
        ):
            raise PromotionValidationError(
                "malformed_diff",
                f"copilot risk {mode} 비교 결과 변경 건수가 올바르지 않습니다.",
            )
        if unintended_count != len(items):
            raise PromotionValidationError(
                "malformed_diff",
                f"copilot risk {mode} 비교 결과 의도 밖 변경 건수가 일치하지 않습니다.",
            )
        if expected_key_count <= 0:
            raise PromotionValidationError(
                "malformed_diff", f"copilot risk {mode} 비교 결과 예상 표본 수가 0건입니다."
            )
        if not isinstance(input_keys.get("matched"), bool):
            raise PromotionValidationError(
                "malformed_diff",
                f"copilot risk {mode} 비교 결과 matched 값이 올바르지 않습니다.",
            )
        before_count = input_keys.get("before_count")
        after_count = input_keys.get("after_count")
        if (
            isinstance(before_count, bool)
            or not isinstance(before_count, int)
            or before_count < 0
            or isinstance(after_count, bool)
            or not isinstance(after_count, int)
            or after_count < 0
        ):
            raise PromotionValidationError(
                "malformed_diff", f"copilot risk {mode} 비교 결과 표본 수가 올바르지 않습니다."
            )
        if before_count != after_count:
            raise PromotionValidationError(
                "malformed_diff", f"copilot risk {mode} 비교 결과 표본 수가 다릅니다."
            )
        mode_only_before = input_keys.get("only_before")
        mode_only_after = input_keys.get("only_after")
        if not isinstance(mode_only_before, list) or not isinstance(mode_only_after, list):
            raise PromotionValidationError(
                "malformed_diff",
                f"copilot risk {mode} 비교 결과 입력 차이가 올바르지 않습니다.",
            )
        if input_keys["matched"] != (not mode_only_before and not mode_only_after):
            raise PromotionValidationError(
                "malformed_diff",
                f"copilot risk {mode} 비교 결과 matched 값이 입력 차이와 일치하지 않습니다.",
            )
        unexpected.extend(items)
        expected_keys += expected_key_count
        intended += intended_count
        input_before_count += before_count
        input_after_count += after_count
        only_before.extend(str(item) for item in mode_only_before)
        only_after.extend(str(item) for item in mode_only_after)

    snapshot_diff = work_dir / "risk_diff.json"
    _write_json(
        snapshot_diff,
        {
            "input_keys": {
                "matched": not only_before and not only_after,
                "before_count": input_before_count,
                "after_count": input_after_count,
                "only_before": only_before,
                "only_after": only_after,
            },
            "expect": {
                "provided": True,
                "expected_keys": expected_keys,
                "intended": intended,
                "unintended": unexpected,
                "unintended_count": len(unexpected),
            },
        },
    )
    return work_dir / "risk_baseline_on.tsv", snapshot_diff


def _append_audit(
    *,
    domain: str,
    rule_version: str,
    commit: str,
    result: str,
) -> None:
    AUDIT_LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "schema": AUDIT_SCHEMA,
        "domain": domain,
        "rule_version": rule_version,
        "commit": commit,
        "result": result,
        "timestamp": datetime.now(UTC).isoformat(),
    }
    with AUDIT_LOG_PATH.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n")


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="판정 엔진 승격 게이트 일괄 실행 CLI")
    parser.add_argument(
        "--domain",
        required=True,
        choices=(DOMAIN_METHOD_RECLASS, DOMAIN_COPILOT_RISK),
    )
    parser.add_argument("--base-repo", required=True, type=Path)
    parser.add_argument("--candidate-repo", required=True, type=Path)
    parser.add_argument("--expect", required=True, type=Path)
    parser.add_argument("--gold", action="append", type=Path, default=[])
    parser.add_argument("--as-of", default=None)
    parser.add_argument("--work-dir", type=Path, default=None)
    parser.add_argument("--json", action="store_true", dest="as_json")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    base_repo = args.base_repo.resolve()
    candidate_repo = args.candidate_repo.resolve()
    expect = args.expect.resolve()
    gold_paths = tuple(path.resolve() for path in args.gold)

    rule_version = ""
    commit = ""
    branch = ""
    candidate_tree = ""
    gold_case_counts: dict[Path, int] = {}
    gold_location_reason: str | None = None
    try:
        if not base_repo.is_dir() or not candidate_repo.is_dir():
            raise PromotionInputError("기준·후보 체크아웃 경로가 존재하지 않습니다.")
        if not expect.is_file():
            raise PromotionInputError(f"--expect 파일이 없습니다: {expect}")
        rule_version = _read_rule_version(candidate_repo, args.domain)
        try:
            expect_has_entries = any(
                line.strip() for line in expect.read_text(encoding="utf-8").splitlines()
            )
        except OSError as exc:
            raise PromotionInputError(f"--expect 파일을 읽을 수 없습니다: {expect}") from exc
        # 적격심사 게이트의 스냅숏 비교는 낙찰하한율 규칙 판정을 뜨고, 그 판정은 적격심사
        # 재분류 규칙을 읽지 않는다. 그래서 적격심사 승격의 의도한 변경은 0건이고 빈 목록이
        # 정답이다. 독소조항은 의도한 변경 공고가 반드시 있어야 하므로 빈 목록을 거부한다.
        if not expect_has_entries and args.domain != DOMAIN_METHOD_RECLASS:
            raise PromotionInputError(f"--expect 파일이 비어 있습니다: {expect}")
        if args.domain == DOMAIN_METHOD_RECLASS:
            if not gold_paths:
                raise PromotionInputError("적격심사 승격에는 --gold 파일이 필요합니다.")
            for gold_path in gold_paths:
                if not gold_path.is_file():
                    raise PromotionInputError(f"--gold 파일이 없습니다: {gold_path}")
                try:
                    gold_case_counts[gold_path] = gold_case_count(gold_path)
                except ValueError as exc:
                    raise PromotionInputError(str(exc)) from exc
            gold_location_reason = _validate_gold_location(base_repo, candidate_repo, gold_paths)
        base_version = _read_rule_version(base_repo, args.domain)
        branch = _git_output(candidate_repo, "rev-parse", "--abbrev-ref", "HEAD")
        commit = _git_output(candidate_repo, "rev-parse", "HEAD")
        candidate_tree = _git_output(candidate_repo, "rev-parse", f"{commit}^{{tree}}")
        dirty_result = _run_subprocess(
            ["git", "status", "--porcelain"],
            cwd=candidate_repo,
        )
        dirty = dirty_result.stdout.strip()

        work_dir = (
            args.work_dir.resolve()
            if args.work_dir is not None
            else (PROJECT_ROOT / ".cache" / "judge_promote" / f"{args.domain}_{rule_version}")
        )
        work_dir.mkdir(parents=True, exist_ok=True)

        # 후보 변경사항이 보호 경로나 허용 목록 위반인지 사전 검증
        # 골드가 신뢰 저장소 밖이거나 후보 저장소 안이면 변경 목록을 보기 전에 기각한다.
        reject_reason: str | None = gold_location_reason
        if reject_reason is None:
            try:
                reject_reason, _ = _validate_candidate_changes(
                    base_repo, candidate_repo, gold_paths
                )
            except PromotionInputError as exc:
                # _git_changed_files 에서 발생한 새로운 거부 사유 처리
                reject_reason = str(exc)
        if reject_reason:
            forced_reasons = [reject_reason]
            baseline = work_dir / "baseline_unavailable.tsv"
            baseline.touch()
            request = PromotionRequest(
                domain=args.domain,
                rule_version=rule_version,
                base_version=base_version,
                branch=branch,
                commit=commit,
                baseline_snapshot=baseline,
                gold_paths=gold_paths,
                forced_rejection_reasons=tuple(forced_reasons),
            )
            evidence = evaluate(request)
            evidence["candidate_tree"] = candidate_tree
            evidence["expect_file_sha256"] = _sha256(expect)
            evidence_path = ARTIFACT_DIR / f"{args.domain}_{rule_version}.json"
            write_evidence(evidence_path, evidence)
            _append_audit(
                domain=args.domain,
                rule_version=rule_version,
                commit=commit,
                result=str(evidence["result"]),
            )
            if args.as_json:
                print(json.dumps(evidence, ensure_ascii=False, indent=2))
            else:
                print(f"{evidence['result']}: {evidence_path}")
            return 0 if evidence["result"] == "promoted" else 1

        forced_reasons: list[str] = []
        if base_version == rule_version:
            forced_reasons.append("rule_version_not_bumped")
        if dirty:
            forced_reasons.append("dirty_candidate")
        if any(count == 0 for count in gold_case_counts.values()):
            forced_reasons.append("empty_gold")

        if forced_reasons:
            baseline = work_dir / "baseline_unavailable.tsv"
            baseline.touch()
            request = PromotionRequest(
                domain=args.domain,
                rule_version=rule_version,
                base_version=base_version,
                branch=branch,
                commit=commit,
                baseline_snapshot=baseline,
                gold_paths=gold_paths,
                forced_rejection_reasons=tuple(forced_reasons),
            )
            evidence = evaluate(request)
        elif args.domain == DOMAIN_METHOD_RECLASS:
            gold_hashes_before = gold_content_hashes(gold_paths)
            (
                baseline,
                snapshot_diff,
                eval_report_paths,
                comparison_paths,
                new_candidate_snapshot,
            ) = _run_method_gates(
                base_repo=base_repo,
                candidate_repo=candidate_repo,
                gold_paths=gold_paths,
                expect=expect,
                as_of=args.as_of,
                work_dir=work_dir,
            )
            if gold_content_hashes(gold_paths) != gold_hashes_before:
                forced_reasons.append("gold_changed")
            request = PromotionRequest(
                domain=args.domain,
                rule_version=rule_version,
                base_version=base_version,
                branch=branch,
                commit=commit,
                baseline_snapshot=baseline,
                gold_paths=gold_paths,
                snapshot_diff=snapshot_diff,
                eval_report_paths=eval_report_paths,
                gold_comparison_paths=comparison_paths,
                new_candidate_snapshot=new_candidate_snapshot,
                forced_rejection_reasons=tuple(forced_reasons),
            )
            evidence = evaluate(request)
        else:
            baseline, snapshot_diff = _run_copilot_gates(
                base_repo=base_repo,
                candidate_repo=candidate_repo,
                expect=expect,
                as_of=args.as_of,
                work_dir=work_dir,
            )
            request = PromotionRequest(
                domain=args.domain,
                rule_version=rule_version,
                base_version=base_version,
                branch=branch,
                commit=commit,
                baseline_snapshot=baseline,
                snapshot_diff=snapshot_diff,
            )
            evidence = evaluate(request)

        evidence["candidate_tree"] = candidate_tree
        evidence["expect_file_sha256"] = _sha256(expect)
        evidence_path = ARTIFACT_DIR / f"{args.domain}_{rule_version}.json"
        write_evidence(evidence_path, evidence)
        _append_audit(
            domain=args.domain,
            rule_version=rule_version,
            commit=commit,
            result=str(evidence["result"]),
        )
        if args.as_json:
            print(json.dumps(evidence, ensure_ascii=False, indent=2))
        else:
            print(f"{evidence['result']}: {evidence_path}")
        return 0 if evidence["result"] == "promoted" else 1
    except (PromotionInputError, SubprocessError, OSError, ValueError) as exc:
        if rule_version:
            failure_reason = (
                exc.reason if isinstance(exc, PromotionValidationError) else "subprocess_failed"
            )
            evidence = {
                "schema": "JUDGE_PROMOTION_EVIDENCE_V1",
                "version": "1.0.0",
                "domain": args.domain,
                "rule_version": rule_version,
                "base_version": "",
                "branch": branch,
                "commit": commit,
                "baseline_snapshot_hash": "",
                "gold_files": [
                    {"path": path.as_posix(), "sha256": _sha256(path)}
                    for path in gold_paths
                    if path.is_file()
                ],
                "checks": [
                    {
                        "id": failure_reason,
                        "command": "preflight",
                        "result": "not_met",
                        "count": 1,
                    }
                ],
                "result": "rejected",
                "rejection_reasons": [failure_reason],
                "candidate_tree": candidate_tree,
                "expect_file_sha256": _sha256(expect) if expect.is_file() else "",
                "error": str(exc),
            }
            evidence_path = ARTIFACT_DIR / f"{args.domain}_{rule_version}.json"
            write_evidence(evidence_path, evidence)
            _append_audit(
                domain=args.domain,
                rule_version=rule_version,
                commit=commit,
                result="rejected",
            )
        print(f"승격 게이트 실행 오류: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
