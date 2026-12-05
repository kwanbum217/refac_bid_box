"""판정 엔진 승격 게이트를 일괄 실행하는 CLI.

기준 체크아웃과 후보 체크아웃을 받아 하위 게이트를 모두 실행하고, 승격 증거 JSON과
감사 로그를 남긴다. 승격 우회 인자는 제공하지 않으며, 판정 결과가 모호하면 기각한다.
"""

from __future__ import annotations

import argparse
import ast
import hashlib
import json
import subprocess  # nosec B404 - 고정된 게이트 명령 목록으로만 외부 도구를 호출합니다
import sys
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from src.app.services.judge.evaluate import (
    ConfusionMatrix,
    PromotionRequest,
    evaluate,
    write_evidence,
)

PROJECT_ROOT = Path(__file__).resolve().parent.parent
ARTIFACT_DIR = PROJECT_ROOT / "artifacts" / "judge_promotion"
AUDIT_LOG_PATH = PROJECT_ROOT / "data" / "judge_promotion_audit.log"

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


def _confusion(report: Mapping[str, Any]) -> ConfusionMatrix:
    try:
        table = report["splits"]["all"]["confusion"]
    except (KeyError, TypeError) as exc:
        raise PromotionInputError("평가 결과에 혼동행렬이 없습니다.") from exc
    if not isinstance(table, dict):
        raise PromotionInputError("평가 결과의 혼동행렬 형식이 올바르지 않습니다.")
    return ConfusionMatrix(table)


def _error_key(entry: Mapping[str, Any]) -> tuple[str, str, str]:
    return (
        str(entry.get("code", "")),
        str(entry.get("bid_no", "")),
        str(entry.get("ord", "")),
    )


def _gold_regressions(
    base_report: Mapping[str, Any],
    candidate_report: Mapping[str, Any],
) -> int:
    base_errors = base_report.get("errors", [])
    candidate_errors = candidate_report.get("errors", [])
    if not isinstance(base_errors, list) or not isinstance(candidate_errors, list):
        raise PromotionInputError("평가 결과의 오답 목록 형식이 올바르지 않습니다.")
    base_keys = {_error_key(entry) for entry in base_errors if isinstance(entry, Mapping)}
    candidate_keys = {_error_key(entry) for entry in candidate_errors if isinstance(entry, Mapping)}
    return len(candidate_keys - base_keys)


def _texts_dir(gold: Path) -> Path:
    return gold.parent / "texts"


def _run_method_gates(
    *,
    base_repo: Path,
    candidate_repo: Path,
    gold_paths: Sequence[Path],
    expect: Path,
    as_of: str | None,
    work_dir: Path,
) -> tuple[Path, Path, ConfusionMatrix, ConfusionMatrix, int]:
    baseline_snapshot = work_dir / "method_baseline.tsv"
    candidate_snapshot = work_dir / "method_candidate.tsv"
    dump_command = ["uv", "run", "python", "scripts/judge_snapshot_diff.py", "dump"]
    if as_of is not None:
        dump_command.extend(["--as-of", as_of])
    for repo, output in (
        (base_repo, baseline_snapshot),
        (candidate_repo, candidate_snapshot),
    ):
        _run_subprocess(
            [*dump_command, "--output", str(output)],
            cwd=repo,
        )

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
    _write_json(snapshot_diff, _parse_json_output(diff_result.stdout, "method snapshot diff"))

    base_reports: list[Mapping[str, Any]] = []
    candidate_reports: list[Mapping[str, Any]] = []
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
        base_reports.append(_read_json(base_out))
        candidate_reports.append(_read_json(candidate_out))

    return (
        baseline_snapshot,
        snapshot_diff,
        _merge_confusions([_confusion(report) for report in base_reports]),
        _merge_confusions([_confusion(report) for report in candidate_reports]),
        sum(
            _gold_regressions(base_report, candidate_report)
            for base_report, candidate_report in zip(base_reports, candidate_reports, strict=True)
        ),
    )


def _merge_confusions(matrices: Sequence[ConfusionMatrix]) -> ConfusionMatrix:
    if not matrices:
        raise PromotionInputError("병합할 혼동행렬이 없습니다.")
    merged: dict[str, dict[str, int]] = {}
    for matrix in matrices:
        for gold, row in matrix.table.items():
            target = merged.setdefault(gold, {})
            for engine, count in row.items():
                target[engine] = target.get(engine, 0) + int(count)
    return ConfusionMatrix(merged)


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
        expect_report = payload.get("expect")
        if not isinstance(expect_report, dict):
            raise PromotionInputError(f"copilot risk {mode} 비교 결과에 expect가 없습니다.")
        items = expect_report.get("unintended")
        if not isinstance(items, list):
            raise PromotionInputError(f"copilot risk {mode} 비교 결과 형식이 올바르지 않습니다.")
        unexpected.extend(item for item in items if isinstance(item, dict))

    snapshot_diff = work_dir / "risk_diff.json"
    _write_json(snapshot_diff, {"expect": {"unexpected": unexpected, "missing": []}})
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
    try:
        if not base_repo.is_dir() or not candidate_repo.is_dir():
            raise PromotionInputError("기준·후보 체크아웃 경로가 존재하지 않습니다.")
        if not expect.is_file():
            raise PromotionInputError(f"--expect 파일이 없습니다: {expect}")
        if args.domain == DOMAIN_METHOD_RECLASS and not gold_paths:
            raise PromotionInputError("적격심사 승격에는 --gold 파일이 필요합니다.")
        rule_version = _read_rule_version(candidate_repo, args.domain)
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

        forced_reasons: list[str] = []
        if base_version == rule_version:
            forced_reasons.append("rule_version_not_bumped")
        if dirty:
            forced_reasons.append("dirty_candidate")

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
            baseline, snapshot_diff, base_confusion, candidate_confusion, regressions = (
                _run_method_gates(
                    base_repo=base_repo,
                    candidate_repo=candidate_repo,
                    gold_paths=gold_paths,
                    expect=expect,
                    as_of=args.as_of,
                    work_dir=work_dir,
                )
            )
            request = PromotionRequest(
                domain=args.domain,
                rule_version=rule_version,
                base_version=base_version,
                branch=branch,
                commit=commit,
                baseline_snapshot=baseline,
                gold_paths=gold_paths,
                snapshot_diff=snapshot_diff,
                base_confusion=base_confusion,
                candidate_confusion=candidate_confusion,
                gold_regressions=regressions,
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
                        "id": "subprocess_failed",
                        "command": "preflight",
                        "result": "not_met",
                        "count": 1,
                    }
                ],
                "result": "rejected",
                "rejection_reasons": ["subprocess_failed"],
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
