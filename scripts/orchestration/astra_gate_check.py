"""Astra 승인 판정 읽기와 대조 (게이트 14).

판정 파일은 주 저장소의 data/orchestration/verdicts/<리뷰한 커밋 40hex>.json 이다.
이 모듈은 판정 파일의 형식, 브랜치와 merge-base 대조, 서명 검증, 대상 경로 판정을
담당하고 결과를 orca_level1_gate.GateResult 로 넘길 수 있는 사전 형태로 돌려준다.
"""

from __future__ import annotations

import datetime
import fnmatch
import hashlib
import hmac
import json
import re
from pathlib import Path
from typing import Any

ASTRA_VERDICT_SCHEMA = "ASTRA_GATE_VERDICT_V1"
ASTRA_VERDICT_DIR = Path("data/orchestration/verdicts")
ROLES_YAML_RELPATH = "docs/orchestration/roles.yaml"
ASTRA_NEXT_COMMAND = "uv run python scripts/orchestration/astra_run.py gate"
ASTRA_VERDICT_VALUES = frozenset({"approved", "blocked", "undetermined"})
ASTRA_CONTRACT_FIELDS = frozenset(
    {
        "schema",
        "reviewed_commit",
        "base_commit",
        "task_id",
        "model",
        "effort",
        "verdict",
        "blocking",
        "advisory",
        "unverified",
        "wrong_if",
        "attempt",
        "decided_at",
    }
)
COMMIT_SHA_RE = re.compile(r"^[0-9a-fA-F]{40}$")
DEFAULT_GIT_TIMEOUT = 30


class AstraConfigError(Exception):
    """Astra 설정이나 git 정보를 읽지 못한 경우."""


def _run_git(repo: Path, args: list[str]) -> tuple[int, str, str, bool]:
    try:
        from scripts.orca_level1_gate import run_command_safe
    except Exception:
        return -1, "", "orca_level1_gate 실행기를 불러오지 못함", False
    try:
        return run_command_safe(["git", *args], repo, DEFAULT_GIT_TIMEOUT)
    except Exception as exc:
        return -1, "", str(exc), False


def _git_output(repo: Path, args: list[str]) -> str | None:
    code, stdout, _stderr, timed_out = _run_git(repo, args)
    if timed_out or code != 0:
        return None
    return stdout.strip()


def resolve_main_repo_root(repo: str | Path) -> Path | None:
    """주 저장소 루트를 git rev-parse --git-common-dir 기준으로 찾습니다."""
    repo_path = Path(repo).resolve()
    raw = _git_output(repo_path, ["rev-parse", "--git-common-dir"])
    if not raw:
        return None
    common = Path(raw)
    common = (repo_path / common).resolve() if not common.is_absolute() else common.resolve()
    if common.name == ".git":
        return common.parent
    return common


def resolve_verdict_dir(repo: str | Path) -> Path | None:
    root = resolve_main_repo_root(repo)
    if root is None:
        return None
    return root / ASTRA_VERDICT_DIR


def verdict_path_for(repo: str | Path, reviewed_commit: str) -> Path | None:
    verdict_dir = resolve_verdict_dir(repo)
    if verdict_dir is None:
        return None
    return verdict_dir / f"{reviewed_commit}.json"


def ref_commit(repo: str | Path, ref: str) -> str | None:
    sha = _git_output(Path(repo).resolve(), ["rev-parse", "--verify", f"{ref}^{{commit}}"])
    if sha is None or not COMMIT_SHA_RE.fullmatch(sha):
        return None
    return sha.lower()


def merge_base_commit(repo: str | Path, base: str, branch: str) -> str | None:
    sha = _git_output(Path(repo).resolve(), ["merge-base", base, branch])
    if sha is None or not COMMIT_SHA_RE.fullmatch(sha):
        return None
    return sha.lower()


def _normalize_path(value: str) -> str:
    path = value.strip().replace("\\", "/")
    while path.startswith("./"):
        path = path[2:]
    return path.lstrip("/")


def _parse_pattern_value(value: Any, label: str) -> list[str]:
    if isinstance(value, dict):
        patterns: list[str] = []
        for domain, entries in value.items():
            if not isinstance(domain, str) or not domain.strip():
                raise AstraConfigError(
                    f"{label} path_patterns 분야 이름이 비어 있거나 문자열이 아님"
                )
            patterns.extend(_parse_pattern_value(entries, f"{label} path_patterns.{domain}"))
        return patterns
    if isinstance(value, list):
        patterns = []
        for entry in value:
            if not isinstance(entry, str) or not entry.strip():
                raise AstraConfigError(
                    f"{label} path_patterns 항목은 비어 있지 않은 문자열이어야 함"
                )
            patterns.append(_normalize_path(entry))
        return patterns
    raise AstraConfigError(f"{label} path_patterns 는 목록 또는 분야별 목록 매핑이어야 함")


def _parse_roles_text(text: str, label: str) -> dict[str, Any]:
    import yaml

    try:
        data = yaml.safe_load(text)
    except Exception as exc:
        raise AstraConfigError(f"{label} YAML 파싱 실패: {exc}") from exc
    if data is None:
        data = {}
    if not isinstance(data, dict):
        raise AstraConfigError(f"{label} 최상위가 매핑이 아님")
    astra = data.get("astra")
    if astra is None:
        return {"enabled": None, "has_path_patterns": False, "patterns": []}
    if not isinstance(astra, dict):
        raise AstraConfigError(f"{label} astra 항목이 매핑이 아님")
    review = astra.get("review")
    if review is None:
        return {"enabled": None, "has_path_patterns": False, "patterns": []}
    if not isinstance(review, dict):
        raise AstraConfigError(f"{label} astra.review 항목이 매핑이 아님")

    enabled: bool | None = None
    if "enabled" in review:
        value = review["enabled"]
        if not isinstance(value, bool):
            raise AstraConfigError(f"{label} astra.review.enabled 는 true/false 여야 함")
        enabled = value

    has_path_patterns = "path_patterns" in review
    patterns: list[str] = []
    if has_path_patterns:
        patterns = _parse_pattern_value(review["path_patterns"], label)
    return {
        "enabled": enabled,
        "has_path_patterns": has_path_patterns,
        "patterns": patterns,
    }


def _read_roles_at_commit(repo: Path, commit: str, label: str) -> dict[str, Any]:
    code, stdout, stderr, timed_out = _run_git(
        repo, ["ls-tree", "--name-only", commit, "--", ROLES_YAML_RELPATH]
    )
    if timed_out:
        raise AstraConfigError(f"{label} roles.yaml 존재 확인 시간 초과")
    if code != 0:
        detail = stderr.strip()
        raise AstraConfigError(f"{label} roles.yaml 존재 확인 실패 (종료 코드 {code}): {detail}")
    if not stdout.strip():
        return {
            "exists": False,
            "enabled": None,
            "has_path_patterns": False,
            "patterns": [],
        }

    code, stdout, stderr, timed_out = _run_git(repo, ["show", f"{commit}:{ROLES_YAML_RELPATH}"])
    if timed_out:
        raise AstraConfigError(f"{label} roles.yaml 읽기 시간 초과")
    if code != 0:
        detail = stderr.strip()
        raise AstraConfigError(f"{label} roles.yaml 읽기 실패 (종료 코드 {code}): {detail}")
    parsed = _parse_roles_text(stdout, label)
    parsed["exists"] = True
    return parsed


def load_roles_settings(
    repo: str | Path,
    base_commit: str,
    branch_commit: str,
) -> dict[str, Any]:
    """기준·브랜치 roles.yaml 에서 enabled 와 path_patterns 합집합을 구합니다."""
    repo_path = Path(repo).resolve()
    base_cfg = _read_roles_at_commit(repo_path, base_commit, "기준")
    branch_cfg = _read_roles_at_commit(repo_path, branch_commit, "브랜치")

    base_exists = bool(base_cfg.get("exists"))
    branch_exists = bool(branch_cfg.get("exists"))
    base_enabled = base_cfg.get("enabled")
    enabled = base_enabled if base_enabled is not None else True

    if base_cfg.get("has_path_patterns"):
        patterns = list(base_cfg.get("patterns", [])) + list(branch_cfg.get("patterns", []))
    else:
        patterns = list(branch_cfg.get("patterns", []))

    deduped: list[str] = []
    for pattern in patterns:
        if pattern not in deduped:
            deduped.append(pattern)
    return {
        "enabled": enabled,
        "patterns": deduped,
        "roles_present": base_exists or branch_exists,
    }


def path_matches_pattern(path: str, pattern: str) -> bool:
    normalized_path = _normalize_path(path)
    normalized_pattern = _normalize_path(pattern)
    if not normalized_path or not normalized_pattern:
        return False
    if normalized_pattern.endswith("/"):
        normalized_pattern += "**"
    if fnmatch.fnmatchcase(normalized_path, normalized_pattern):
        return True
    return normalized_pattern.startswith("**/") and fnmatch.fnmatchcase(
        normalized_path, normalized_pattern[3:]
    )


def match_target_files(changed_files: list[str], patterns: list[str]) -> list[str]:
    normalized: list[str] = []
    seen: set[str] = set()
    for raw in changed_files:
        path = _normalize_path(raw)
        if not path or path in seen:
            continue
        seen.add(path)
        normalized.append(path)
    matched = [
        path
        for path in normalized
        if any(path_matches_pattern(path, pattern) for pattern in patterns)
    ]
    return sorted(matched)


def _failure_result(
    *,
    summary: str,
    reason: str,
    matched_files: list[str],
    extra_details: list[str] | None = None,
    raw_extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    details = [f"사유: {reason}"]
    if matched_files:
        details.append(f"대상 파일: {', '.join(matched_files)}")
    else:
        details.append("대상 파일: (없음)")
    details.append(f"다음 명령: {ASTRA_NEXT_COMMAND}")
    if extra_details:
        details.extend(extra_details)
    raw_data: dict[str, Any] = {
        "reason": reason,
        "targets": matched_files,
        "matched_files": matched_files,
        "next_command": ASTRA_NEXT_COMMAND,
    }
    if raw_extra:
        raw_data.update(raw_extra)
    return {
        "status": "fail",
        "required": True,
        "summary": summary,
        "details": details,
        "raw_data": raw_data,
    }


def _is_valid_issue_item(item: Any) -> bool:
    if not isinstance(item, dict):
        return False
    required = ("file", "line", "claim", "evidence")
    optional = ("remedy", "resolved_when")
    if not set(required).issubset(item) or not set(item).issubset(set(required) | set(optional)):
        return False
    if not isinstance(item["file"], str):
        return False
    line = item["line"]
    if isinstance(line, bool) or not isinstance(line, int) or line < 1:
        return False
    for field in ("claim", "evidence"):
        if not isinstance(item[field], str):
            return False
    return all(isinstance(item[field], str) for field in optional if field in item)


def is_valid_issue_list(value: Any) -> bool:
    if not isinstance(value, list):
        return False
    return all(_is_valid_issue_item(item) for item in value)


def validate_verdict_shape(verdict: Any) -> tuple[bool, str]:
    if not isinstance(verdict, dict):
        return False, "판정 JSON 최상위가 객체가 아님"
    body = {key: value for key, value in verdict.items() if key != "signature"}
    unknown = sorted(set(body) - ASTRA_CONTRACT_FIELDS)
    if unknown:
        return False, f"계약에 없는 필드가 있음: {', '.join(unknown)}"
    missing = sorted(ASTRA_CONTRACT_FIELDS - set(body))
    if missing:
        return False, f"필수 필드가 없음: {', '.join(missing)}"
    if not isinstance(verdict.get("signature"), str) or not verdict.get("signature"):
        return False, "signature 가 비어 있음"
    if verdict.get("schema") != ASTRA_VERDICT_SCHEMA:
        return False, f"schema 불일치: {verdict.get('schema')!r}"
    for field in ("reviewed_commit", "base_commit"):
        value = verdict.get(field)
        if not isinstance(value, str) or not COMMIT_SHA_RE.fullmatch(value):
            return False, f"{field} 가 40자리 커밋 해시가 아님"
    for field in ("task_id", "model", "effort", "decided_at"):
        if not isinstance(verdict.get(field), str):
            return False, f"{field} 가 문자열이 아님"
    verdict_value = verdict.get("verdict")
    if not isinstance(verdict_value, str) or verdict_value not in ASTRA_VERDICT_VALUES:
        return False, f"verdict 값이 허용 목록 밖임: {verdict_value!r}"
    for field in ("blocking", "advisory"):
        if not is_valid_issue_list(verdict.get(field)):
            return False, f"{field} 가 목록이 아님"
    for field in ("unverified", "wrong_if"):
        value = verdict.get(field)
        if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
            return False, f"{field} 가 목록이 아님"
    attempt = verdict.get("attempt")
    if isinstance(attempt, bool) or not isinstance(attempt, int) or attempt < 1:
        return False, f"attempt 가 1 이상의 정수가 아님: {attempt!r}"
    decided_at = verdict.get("decided_at")
    try:
        parsed = datetime.datetime.fromisoformat(
            decided_at[:-1] + "+00:00" if decided_at.endswith("Z") else decided_at
        )
    except (TypeError, ValueError):
        return False, f"decided_at 이 ISO 8601 시각이 아님: {decided_at!r}"
    if parsed.tzinfo is None:
        return False, "decided_at 에 시간대가 없음"
    return True, ""


def verdict_signing_payload(verdict: dict[str, Any]) -> bytes:
    body = {key: value for key, value in verdict.items() if key != "signature"}
    return json.dumps(
        body,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")


def compute_verdict_signature(verdict: dict[str, Any], key: bytes) -> str:
    return hmac.new(key, verdict_signing_payload(verdict), hashlib.sha256).hexdigest()


def verify_verdict_signature(repo: str | Path, verdict: dict[str, Any]) -> tuple[bool, str]:
    try:
        from scripts.orca_run_verification import _signing_key
    except Exception as exc:
        return False, f"서명 도구를 불러오지 못함: {exc}"
    key = _signing_key(Path(repo).resolve(), create=False)
    if key is None:
        return False, "서명 키를 읽을 수 없음"
    signature = verdict.get("signature")
    if not isinstance(signature, str) or not signature:
        return False, "signature 가 비어 있음"
    expected = compute_verdict_signature(verdict, key)
    if not hmac.compare_digest(signature, expected):
        return False, "서명 검증 실패"
    return True, ""


def _skipped_result(
    summary: str, reason: str, raw_extra: dict[str, Any] | None = None
) -> dict[str, Any]:
    raw_data: dict[str, Any] = {"reason": reason, "targets": [], "matched_files": []}
    if raw_extra:
        raw_data.update(raw_extra)
    return {
        "status": "skipped",
        "required": False,
        "summary": summary,
        "details": [f"사유: {reason}"],
        "raw_data": raw_data,
    }


def evaluate_astra_merge_gate(
    repo: str | Path,
    base: str,
    branch: str,
    changed_files: list[str],
    rename_sources: list[str] | None = None,
    waiver: str | None = None,
) -> dict[str, Any]:
    """게이트 14 판정을 계산해 status/required/summary/details/raw_data 로 돌려줍니다."""
    repo_path = Path(repo).resolve()
    candidate_files = list(changed_files) + list(rename_sources or [])

    branch_commit = ref_commit(repo_path, branch)
    base_commit = ref_commit(repo_path, base)
    main_root = resolve_main_repo_root(repo_path)
    if branch_commit is None or base_commit is None or main_root is None:
        return _failure_result(
            summary="Astra 리뷰 대상 여부를 확인할 git 정보를 읽지 못함",
            reason="브랜치·기준 커밋 또는 주 저장소 경로를 해소하지 못함",
            matched_files=[],
        )

    try:
        settings = load_roles_settings(repo_path, base_commit, branch_commit)
    except AstraConfigError as exc:
        return _failure_result(
            summary="Astra 리뷰 설정이 깨져 통과할 수 없음",
            reason=str(exc),
            matched_files=[],
        )

    if not settings["enabled"]:
        return _skipped_result(
            "Astra 리뷰 꺼짐 (roles.yaml astra.review.enabled=false)",
            "기준 브랜치에서 Astra 리뷰가 꺼져 있음",
            {"enabled": False, "roles_path": ROLES_YAML_RELPATH},
        )

    patterns = settings["patterns"]
    if not patterns and settings.get("roles_present"):
        return _failure_result(
            summary="Astra 리뷰 설정이 비어 병합할 수 없음 (self_exempt)",
            reason=(
                "roles.yaml 은 있으나 기준·브랜치 합집합 path_patterns 가 비어 있음 (self_exempt)"
            ),
            matched_files=[],
            raw_extra={"self_exempt": True, "roles_path": ROLES_YAML_RELPATH},
        )
    matched_files = match_target_files(candidate_files, patterns) if patterns else []
    if not matched_files:
        return _skipped_result(
            "Astra 리뷰 대상 파일 변경 없음",
            "Astra 대상 경로(path_patterns)와 겹치는 변경 파일이 없음",
            {"enabled": True, "patterns_count": len(patterns)},
        )

    waiver_reason = waiver.strip() if isinstance(waiver, str) else ""
    if waiver_reason:
        return {
            "status": "pass",
            "required": True,
            "summary": f"Astra 리뷰 게이트를 사용자 승인으로 우회함: {waiver_reason}",
            "details": [
                f"우회 사유: {waiver_reason}",
                f"대상 파일: {', '.join(matched_files)}",
            ],
            "raw_data": {
                "waiver": waiver_reason,
                "enabled": True,
                "targets": matched_files,
                "matched_files": matched_files,
            },
        }

    merge_base = merge_base_commit(repo_path, base, branch)
    if merge_base is None:
        return _failure_result(
            summary="Astra 판정 대조에 필요한 merge-base 를 읽지 못함",
            reason="기준 브랜치와 브랜치의 merge-base 계산 실패",
            matched_files=matched_files,
        )

    verdict_path = main_root / ASTRA_VERDICT_DIR / f"{branch_commit}.json"
    verdict_display = str(verdict_path)
    if not verdict_path.is_file():
        return _failure_result(
            summary=f"Astra 리뷰 승인 판정이 없어 병합할 수 없음 ({matched_files[0]})",
            reason=f"판정 파일이 없음: {verdict_display}",
            matched_files=matched_files,
            raw_extra={"verdict_path": verdict_display, "verdict_file": verdict_display},
        )

    try:
        raw_text = verdict_path.read_text(encoding="utf-8")
        verdict = json.loads(raw_text)
    except (OSError, json.JSONDecodeError) as exc:
        return _failure_result(
            summary=f"Astra 판정 파일이 깨져 병합할 수 없음 ({matched_files[0]})",
            reason=f"판정 파일 읽기·파싱 실패: {exc}",
            matched_files=matched_files,
            raw_extra={"verdict_path": verdict_display},
        )

    shape_ok, shape_reason = validate_verdict_shape(verdict)
    if not shape_ok:
        return _failure_result(
            summary=f"Astra 판정 형식이 깨져 병합할 수 없음 ({matched_files[0]})",
            reason=shape_reason,
            matched_files=matched_files,
            raw_extra={"verdict_path": verdict_display},
        )

    reviewed_commit = str(verdict["reviewed_commit"]).lower()
    if reviewed_commit != branch_commit:
        return _failure_result(
            summary=f"Astra 판정이 현재 브랜치 커밋을 리뷰하지 않아 병합할 수 없음 ({matched_files[0]})",
            reason=(f"reviewed_commit 불일치: 판정 {reviewed_commit}, 브랜치 {branch_commit}"),
            matched_files=matched_files,
            raw_extra={"verdict_path": verdict_display, "reviewed_commit": reviewed_commit},
        )

    verdict_base_commit = str(verdict["base_commit"]).lower()
    if verdict_base_commit != merge_base:
        return _failure_result(
            summary=f"Astra 판정의 기준 커밋이 현재 merge-base 와 달라 병합할 수 없음 ({matched_files[0]})",
            reason=(f"base_commit 불일치: 판정 {verdict_base_commit}, merge-base {merge_base}"),
            matched_files=matched_files,
            raw_extra={
                "verdict_path": verdict_display,
                "base_commit": verdict_base_commit,
                "merge_base": merge_base,
            },
        )

    verdict_value = verdict["verdict"]
    blocking = verdict["blocking"]
    if verdict_value != "approved":
        blocking_note = ""
        if blocking:
            blocking_note = f", blocking {len(blocking)}건"
        return _failure_result(
            summary=f"Astra 판정이 승인이 아님 ({verdict_value}) - {matched_files[0]}",
            reason=f"verdict={verdict_value}{blocking_note}",
            matched_files=matched_files,
            raw_extra={
                "verdict_path": verdict_display,
                "verdict": verdict_value,
                "blocking": blocking,
            },
        )
    if blocking:
        return _failure_result(
            summary=f"Astra 판정에 blocking 항목이 남아 병합할 수 없음 ({matched_files[0]})",
            reason=f"approved 판정인데 blocking 이 {len(blocking)}건 있음",
            matched_files=matched_files,
            raw_extra={
                "verdict_path": verdict_display,
                "verdict": verdict_value,
                "blocking": blocking,
            },
        )

    signature_ok, signature_reason = verify_verdict_signature(repo_path, verdict)
    if not signature_ok:
        return _failure_result(
            summary=f"Astra 판정 서명이 유효하지 않아 병합할 수 없음 ({matched_files[0]})",
            reason=signature_reason,
            matched_files=matched_files,
            raw_extra={"verdict_path": verdict_display},
        )

    return {
        "status": "pass",
        "required": True,
        "summary": f"Astra 리뷰 승인 판정 확인 ({matched_files[0]} 등 {len(matched_files)}개)",
        "details": [
            f"판정 파일: {verdict_display}",
            f"대상 파일: {', '.join(matched_files)}",
        ],
        "raw_data": {
            "enabled": True,
            "targets": matched_files,
            "matched_files": matched_files,
            "verdict_path": verdict_display,
            "verdict_file": verdict_display,
            "reviewed_commit": reviewed_commit,
            "base_commit": verdict_base_commit,
            "merge_base": merge_base,
            "verdict": verdict_value,
            "task_id": verdict["task_id"],
            "model": verdict["model"],
            "effort": verdict["effort"],
            "attempt": verdict["attempt"],
        },
    }
