#!/usr/bin/env python3
"""판정 규칙 버전 변경의 승격 증거를 병합 전에 검증합니다.

두 규칙 파일의 ``RULE_VERSION``이 HEAD와 병합 결과 인덱스 사이에서 바뀐
경우에만 ``artifacts/judge_promotion/<domain>_<새 버전>.json`` 승격 증거를
요구합니다. 증거와 평가 이후 변경 여부는 인덱스를 기준으로 확인하며, 인덱스의
버전만 MERGE_HEAD와 다르면 충돌 해결로 만들어진 버전으로 차단합니다.
"""

from __future__ import annotations

import ast
import hashlib
import json
import shutil
import subprocess  # nosec B404 - 고정된 인자 목록으로만 git을 호출합니다
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

EVIDENCE_SCHEMA = "JUDGE_PROMOTION_EVIDENCE_V1"
EVIDENCE_DIR = "artifacts/judge_promotion"
PASSING_CHECK_RESULTS = frozenset({"ok", "not_applicable"})
GIT_EXECUTABLE = shutil.which("git") or "/usr/bin/git"


@dataclass(frozen=True)
class RuleTarget:
    domain: str
    path: str


TARGETS = (
    RuleTarget(domain="method_reclass", path="src/app/services/method_reclass_rules.py"),
    RuleTarget(domain="copilot_risk", path="src/app/services/copilot/risk_scan.py"),
)


def run_git(*args: str) -> subprocess.CompletedProcess[str]:
    """셸 없이 고정 토큰 인자 목록으로 git을 호출합니다."""
    return subprocess.run(  # nosec B603 - 호출부가 고정 토큰 목록을 전달합니다
        [GIT_EXECUTABLE, *args],
        capture_output=True,
        text=True,
        check=False,
    )


def read_git_file(revision: str, path: str) -> str | None:
    """Git revision 또는 스테이징 인덱스에 포함된 파일을 읽습니다."""
    if revision == ":":
        spec = f":{path}"
    elif revision.startswith(":"):
        spec = revision
    else:
        spec = f"{revision}:{path}"
    result = run_git("show", spec)
    if result.returncode != 0:
        return None
    return result.stdout


def parse_rule_version(source: str) -> str | None:
    """Python AST에서 문자열 상수 RULE_VERSION을 추출합니다."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return None

    for node in tree.body:
        value: ast.expr | None = None
        if (
            isinstance(node, ast.Assign)
            and any(
                isinstance(target, ast.Name) and target.id == "RULE_VERSION"
                for target in node.targets
            )
        ) or (
            isinstance(node, ast.AnnAssign)
            and isinstance(node.target, ast.Name)
            and node.target.id == "RULE_VERSION"
        ):
            value = node.value
        if value is None:
            continue
        try:
            parsed = ast.literal_eval(value)
        except (ValueError, TypeError):
            return None
        return parsed if isinstance(parsed, str) and parsed else None
    return None


def rule_version(revision: str, path: str) -> str | None:
    """Git revision의 규칙 파일에서 RULE_VERSION을 읽습니다."""
    source = read_git_file(revision, path)
    if source is None:
        return None
    return parse_rule_version(source)


def sha256_file(path: Path) -> str:
    """파일의 SHA-256을 계산합니다."""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def load_evidence(source: str, path: str) -> dict[str, Any] | None:
    """스테이징 인덱스의 승격 증거 JSON을 읽습니다."""
    try:
        payload = json.loads(source)
    except json.JSONDecodeError:
        return None
    if not isinstance(payload, dict):
        return None
    if not isinstance(payload.get("domain"), str):
        payload["domain"] = str(payload.get("domain", ""))
    payload["_path"] = path
    return payload


def git_name_only(revision: str, merge_head: str) -> list[str]:
    """두 커밋 사이에서 변경된 경로를 반환합니다."""
    result = run_git("diff", "--name-only", revision, merge_head)
    if result.returncode != 0:
        return []
    return [line.strip() for line in result.stdout.splitlines() if line.strip()]


def git_cached_name_only(revision: str) -> list[str]:
    """커밋과 스테이징 인덱스 사이에서 변경된 경로를 반환합니다."""
    result = run_git("diff", "--cached", "--name-only", revision)
    if result.returncode != 0:
        return []
    return [line.strip() for line in result.stdout.splitlines() if line.strip()]


def is_ancestor(commit: str, merge_head: str) -> bool:
    """커밋이 병합 대상의 조상인지 확인합니다."""
    result = run_git("merge-base", "--is-ancestor", commit, merge_head)
    return result.returncode == 0


def resolve_commit(revision: str) -> str | None:
    """커밋 해시를 완전한 해시로 해소합니다."""
    result = run_git("rev-parse", "--verify", f"{revision}^{{commit}}")
    if result.returncode != 0:
        return None
    return result.stdout.strip() or None


def resolve_tree(commit: str) -> str | None:
    """커밋이 가리키는 Git tree 해시를 조회합니다."""
    result = run_git("rev-parse", "--verify", f"{commit}^{{tree}}")
    if result.returncode != 0:
        return None
    return result.stdout.strip() or None


def validate_evidence(
    evidence: dict[str, Any],
    *,
    target: RuleTarget,
    old_version: str,
    new_version: str,
    merge_head: str,
) -> list[str]:
    """승격 증거의 스키마와 staleness를 검증합니다."""
    errors: list[str] = []
    path = str(evidence.get("_path", ""))

    if evidence.get("schema") != EVIDENCE_SCHEMA:
        errors.append(f"증거 schema가 '{EVIDENCE_SCHEMA}'가 아닙니다: {evidence.get('schema')!r}")
    if evidence.get("domain") != target.domain:
        errors.append(f"증거 domain이 '{target.domain}'가 아닙니다: {evidence.get('domain')!r}")
    if evidence.get("rule_version") != new_version:
        errors.append(
            f"증거 rule_version이 새 버전 '{new_version}'와 다릅니다: "
            f"{evidence.get('rule_version')!r}"
        )
    if evidence.get("base_version") != old_version:
        errors.append(
            f"증거 base_version이 HEAD 버전 '{old_version}'와 다릅니다: "
            f"{evidence.get('base_version')!r}"
        )
    if evidence.get("result") != "promoted":
        errors.append(f"증거 result가 'promoted'가 아닙니다: {evidence.get('result')!r}")
    rejection_reasons = evidence.get("rejection_reasons")
    if rejection_reasons not in (None, []):
        errors.append(f"증거 rejection_reasons가 비어 있지 않습니다: {rejection_reasons!r}")

    checks = evidence.get("checks")
    if not isinstance(checks, list) or not checks:
        errors.append("증거 checks가 비어 있거나 올바른 목록이 아닙니다.")
    else:
        for index, check in enumerate(checks):
            result = check.get("result") if isinstance(check, dict) else None
            if result not in PASSING_CHECK_RESULTS:
                errors.append(f"증거 checks[{index}]의 result가 통과 상태가 아닙니다: {result!r}")

    commit = str(evidence.get("commit", "")).strip()
    resolved_commit = resolve_commit(commit) if commit else None
    if resolved_commit is None:
        errors.append("증거 commit이 없거나 유효한 커밋이 아닙니다.")
    elif not is_ancestor(resolved_commit, merge_head):
        errors.append(
            f"증거 commit '{resolved_commit}'이 MERGE_HEAD '{merge_head}'의 조상이 아닙니다."
        )
    else:
        candidate_tree = str(evidence.get("candidate_tree", "")).strip()
        expected_tree = resolve_tree(resolved_commit)
        if not candidate_tree:
            errors.append("증거 candidate_tree가 없습니다.")
        elif candidate_tree != expected_tree:
            errors.append(
                f"증거 candidate_tree가 평가 커밋의 tree와 다릅니다: "
                f"{candidate_tree} != {expected_tree}"
            )
        changed_paths = git_cached_name_only(resolved_commit)
        invalid_paths = [item for item in changed_paths if not item.startswith(f"{EVIDENCE_DIR}/")]
        if invalid_paths:
            errors.append("증거 평가 이후 코드가 변경되었습니다: " + ", ".join(invalid_paths))

    gold_files = evidence.get("gold_files")
    if not isinstance(gold_files, list):
        errors.append("증거 gold_files가 올바른 목록이 아닙니다.")
    else:
        for index, gold_file in enumerate(gold_files):
            if not isinstance(gold_file, dict):
                errors.append(f"증거 gold_files[{index}]가 올바른 객체가 아닙니다.")
                continue
            gold_path = Path(str(gold_file.get("path", "")))
            expected_hash = str(gold_file.get("sha256", ""))
            if not gold_path.exists():
                print(
                    f"[경고] 정답 파일이 현재 경로에 없어 SHA-256 비교를 건너뜁니다: {gold_path}",
                    file=sys.stderr,
                )
                continue
            actual_hash = sha256_file(gold_path)
            if actual_hash != expected_hash:
                errors.append(
                    f"정답 파일 SHA-256이 증거와 다릅니다: {gold_path} "
                    f"(증거 {expected_hash}, 현재 {actual_hash})"
                )

    if errors:
        errors.insert(0, f"승격 증거 검증 실패 ({path}):")
    return errors


def verify_merge() -> tuple[int, str]:
    """현재 병합 결과 인덱스의 규칙 버전 변경과 승격 증거를 검증합니다."""
    merge_head_result = run_git("rev-parse", "--verify", "MERGE_HEAD")
    if merge_head_result.returncode != 0 or not merge_head_result.stdout.strip():
        return 0, "[premerge-judge-promotion] MERGE_HEAD가 없어 검사를 건너뜁니다."
    merge_head = merge_head_result.stdout.strip()

    changed_domains: list[tuple[RuleTarget, str, str]] = []
    for target in TARGETS:
        old_version = rule_version("HEAD", target.path)
        new_version = rule_version(":", target.path)
        if old_version == new_version:
            continue
        if old_version is None or new_version is None:
            return 1, (
                f"[premerge-judge-promotion] 규칙 버전 판독 실패: {target.path} "
                f"(HEAD={old_version!r}, INDEX={new_version!r})"
            )
        changed_domains.append((target, old_version, new_version))

    if not changed_domains:
        return 0, "[premerge-judge-promotion] 규칙 버전 변경이 없어 검사를 건너뜁니다."

    all_errors: list[str] = []
    for target, old_version, new_version in changed_domains:
        merge_head_version = rule_version(merge_head, target.path)
        if merge_head_version is None or new_version != merge_head_version:
            all_errors.append(
                "[premerge-judge-promotion] version_introduced_by_conflict_resolution: "
                f"{target.path} (MERGE_HEAD={merge_head_version!r}, INDEX={new_version!r})"
            )
            continue

        evidence_path = f"{EVIDENCE_DIR}/{target.domain}_{new_version}.json"
        evidence_source = read_git_file(":", evidence_path)
        if evidence_source is None:
            all_errors.append(
                f"[premerge-judge-promotion] 승격 증거가 병합 결과 인덱스에 없습니다: {evidence_path}"
            )
            continue
        evidence = load_evidence(evidence_source, evidence_path)
        if evidence is None:
            all_errors.append(
                f"[premerge-judge-promotion] 승격 증거 JSON 형식이 올바르지 않습니다: {evidence_path}"
            )
            continue
        all_errors.extend(
            validate_evidence(
                evidence,
                target=target,
                old_version=old_version,
                new_version=new_version,
                merge_head=merge_head,
            )
        )

    if all_errors:
        return 1, "\n".join(all_errors)

    domains = ", ".join(
        f"{target.domain}({old_version}->{new_version})"
        for target, old_version, new_version in changed_domains
    )
    return 0, f"[premerge-judge-promotion] 승격 증거 검증 통과: {domains}"


def main() -> int:
    """CLI 진입점입니다."""
    code, message = verify_merge()
    print(message, file=sys.stdout if code == 0 else sys.stderr)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
