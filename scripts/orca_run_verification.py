#!/usr/bin/env python3
"""Capsule 의 verification_commands 를 실제로 실행해 worker_done 보고서를 채웁니다.

손으로 적은 검증 결과(기억이나 추정)를 없애는 것이 목적입니다. 이 도구는
Capsule 이 선언한 명령을 순서대로 실행하고, 각 항목의 exit_code 와 출력 요약
줄, 통과/실패/건너뜀 건수를 보고서의 verification 배열에 그대로 기록합니다.
changed_files 도 git diff 로 계산해 채우므로 워커가 목록을 지어낼 여지가
없습니다. gitignore 대상(.orca/evidence 등)은 목록에서 제외합니다.

사용 예:
    python3 scripts/orca_run_verification.py \
        --capsule .orca/capsules/task_x/capsule.yaml \
        --report .orca/reports/task_x.json

기록 형식은 scripts/orca_contract.py 의 verify_verification_truth 가 대조하는
형식과 같습니다. command, result, exit_code, passed, failed, skipped 를 씁니다.
"""

from __future__ import annotations

import argparse
import datetime
import hashlib
import hmac
import json
import os
import re
import secrets
import shlex
import subprocess  # nosec B404 - Capsule 이 선언한 고정 명령만 쉘 없이 실행합니다
import sys
from pathlib import Path, PurePosixPath
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent

try:
    from scripts.orca_contract import (
        load_capsule,
        parse_capsule_list,
        parse_capsule_scalar,
        parse_pytest_summary,
    )
    from scripts.orca_level1_gate import parse_pytest_output, parse_verification_command
    from scripts.orca_process_tree import run_process_tree
except ImportError:
    if str(PROJECT_ROOT) not in sys.path:
        sys.path.insert(0, str(PROJECT_ROOT))
    from scripts.orca_contract import (
        load_capsule,
        parse_capsule_list,
        parse_capsule_scalar,
        parse_pytest_summary,
    )
    from scripts.orca_level1_gate import parse_pytest_output, parse_verification_command
    from scripts.orca_process_tree import run_process_tree

SCHEMA_NAME = "ORCA_WORKER_DONE_V2"
SCHEMA_VERSION = "2.1.0"
DEFAULT_TIMEOUT_SECONDS = 1800
# 이 도구도 게이트 3 과 같은 허용 판정을 거칩니다. 허용 밖 명령은 실행하지 않고
# 거부로 기록하며, 보고서에는 exit 126 으로 남깁니다.
REJECTED_EXIT_CODE = 126
RESULT_MAX_CHARS = 300
# parse_pytest_output 이 지우지 못하는 잔여 제어 시퀀스(`ESC ( B` 등)를 한 번 더
# 정리합니다. 보고서에 이상한 바이트가 섞이면 대조와 가독성이 모두 나빠집니다.
RESIDUAL_CONTROL_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]|\x1b\([A-Za-z0-9]|\x1b[=>]")


# 보고서 항목에 그대로 옮기는 건수 범주. 계약(orca_contract.verify_verification_truth)
# 이 대조하는 이름과 같아야 합니다.
COUNT_KEYS = ("passed", "failed", "skipped")

# 실행 기록 재사용의 목적은 우발적 오래된 결과 재사용을 막는 것이며, 같은 OS 계정의
# 악의적 워커 위조 방어는 비목표입니다. 서명(signature)은 손상·우발적 수정 탐지용
# 무결성 검사이며 위조 방어 권한 경계로 주장하지 않습니다. 게이트는 같은 tree/명령/
# 깨끗한 작업 트리/24시간 이내/종료 코드 0 조건과 함께 검증 영향 입력 지문, 출력 요약
# 해시, 서명 무결성이 일치할 때만 주 저장소 git-common-dir 아래 기록을 재사용합니다.
VERIFICATION_RECORDS_SCHEMA = "VERIFICATION_RECORDS_V3"
REUSE_MAX_AGE_SECONDS = 24 * 60 * 60
DEFAULT_RECORDS_DIR = Path(".cache/verification_records")
TREE_SHA_RE = re.compile(r"[0-9a-fA-F]{40,64}")
UTC_TZ = getattr(datetime, "UTC", datetime.timezone.utc)  # noqa: UP017
RECORD_SIGNING_KEY_FILENAME = "orca_verification_records.key"
# pytest 시험 프로세스에서만 기록 위치를 임시 폴더로 돌리는 지정 수단입니다.
# 운영 게이트 실행에는 PYTEST_CURRENT_TEST 가 없으므로 아래 환경변수는 무시됩니다.
TEST_RECORDS_DIR_ENV = "ORCA_TEST_VERIFICATION_RECORDS_DIR"
TEST_RECORDS_REPO_ENV = "ORCA_TEST_VERIFICATION_RECORDS_REPO"
PYTEST_CURRENT_TEST_ENV = "PYTEST_CURRENT_TEST"
SIGNED_RECORD_FIELDS = (
    "tree",
    "command",
    "exit_code",
    "worktree_clean",
    "executed_at",
    "summary",
    "summary_hash",
    "passed",
    "failed",
    "skipped",
    "inputs_fingerprint",
)
REQUIRED_RECORD_FIELDS = (
    "tree",
    "command",
    "exit_code",
    "worktree_clean",
    "executed_at",
    "summary",
    "summary_hash",
    "inputs_fingerprint",
)
IGNORED_INPUT_CONTENT_HASH_LIMIT = 2 * 1024 * 1024
# 검증 영향 입력 지문에서 제외하는 캐시·빌드·런타임 산출물 디렉터리. 이 밖의
# gitignore 대상 파일(예: .env, 로컬 비밀, 색인)은 모두 지문에 포함합니다.
IGNORED_INPUT_EXCLUDED_PARTS = frozenset(
    {
        ".git",
        ".cache",
        ".venv",
        "venv",
        "node_modules",
        "__pycache__",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
        ".hypothesis",
        ".tox",
        ".nox",
        ".orca",
        "catboost_info",
        "htmlcov",
        "logs",
    }
)
IGNORED_INPUT_EXCLUDED_SUFFIXES = (".egg-info", ".dist-info")


def _run(argv: list[str], cwd: Path, timeout: int) -> tuple[int, str, str]:
    """쉘 없이 argv 를 프로세스 묶음으로 실행하고 (exit code, stdout, stderr) 를 돌려줍니다."""
    try:
        result = run_process_tree(argv, cwd=cwd, timeout=timeout)
    except FileNotFoundError:
        return 127, "", f"실행 파일을 찾을 수 없음: {argv[0]}"
    except OSError as exc:
        return 126, "", f"실행 실패: {exc}"
    if result.timed_out:
        return 124, "", f"시간 초과({timeout}초): {' '.join(argv)}"
    return result.returncode, result.stdout, result.stderr


def summarize_result(stdout: str, stderr: str) -> str:
    """출력에서 요약 줄 하나를 뽑습니다. 없으면 마지막 비어 있지 않은 줄입니다."""
    summary_line, _ = parse_pytest_output(stdout, stderr)
    text = RESIDUAL_CONTROL_RE.sub("", summary_line or "").strip()
    if not text:
        return "출력 없음"
    return text[:RESULT_MAX_CHARS]


def extract_counts(stdout: str, stderr: str) -> dict[str, int]:
    """pytest 요약에서 통과/실패/건너뜀 건수를 뽑습니다. 없으면 빈 사전입니다."""
    counts = parse_pytest_summary((stdout or "") + "\n" + (stderr or "")) or {}
    return {key: int(counts.get(key, 0)) for key in COUNT_KEYS}


def build_verification_entry(
    command: str,
    exit_code: int,
    stdout: str,
    stderr: str,
    *,
    tree: str = "",
    worktree_clean: bool | None = None,
    executed_at: str = "",
) -> dict[str, Any]:
    """명령 하나의 실행 기록을 보고서 항목 하나로 만듭니다."""
    entry: dict[str, Any] = {
        "command": command,
        "result": summarize_result(stdout, stderr),
        "exit_code": int(exit_code),
        "passed": 0,
        "failed": 0,
        "skipped": 0,
        "tree": tree,
        "worktree_clean": bool(worktree_clean) if worktree_clean is not None else False,
        "executed_at": executed_at,
    }
    counts = extract_counts(stdout, stderr)
    if counts:
        entry.update(counts)
    return entry


def utc_now_iso() -> str:
    """재사용 판정에 쓰는 실행 시각을 UTC ISO 문자열로 돌려줍니다."""
    return datetime.datetime.now(UTC_TZ).isoformat()


def current_tree_hash(repo: Path) -> str:
    """현재 HEAD 커밋의 tree 해시를 돌려줍니다. git 저장소가 아니면 빈 문자열입니다."""
    code, stdout, _stderr = _run(["git", "rev-parse", "HEAD^{tree}"], repo, 60)
    tree = stdout.strip()
    if code == 0 and TREE_SHA_RE.fullmatch(tree):
        return tree
    return ""


def worktree_is_clean(repo: Path) -> bool:
    """작업 트리에 추적 변경이나 미추적 파일이 없는지 확인합니다."""
    code, stdout, _stderr = _run(["git", "status", "--porcelain"], repo, 60)
    return code == 0 and not stdout.strip()


def _git_common_dir(repo: Path, *, git_common_dir: str = "") -> Path | None:
    """git-common-dir 의 절대 경로를 돌려줍니다. git 저장소가 아니면 None 입니다."""
    raw_common = git_common_dir.strip()
    if not raw_common:
        code, stdout, _stderr = _run(["git", "rev-parse", "--git-common-dir"], repo, 60)
        if code != 0:
            return None
        raw_common = stdout.strip()
    if not raw_common:
        return None
    base = Path(repo).resolve()
    common = Path(raw_common)
    common = (base / common).resolve() if not common.is_absolute() else common.resolve()
    return common


def _test_records_override(repo: Path) -> Path | None:
    """pytest 시험 프로세스에서만 지정한 임시 기록 폴더를 돌려줍니다.

    운영 게이트 실행에는 PYTEST_CURRENT_TEST 가 없으므로 운영 중에는 이 지정
    수단이 무시됩니다. 기록 위치만 바꾸며 서명 검증과 재사용 조건은 그대로
    적용됩니다.
    """
    if not os.environ.get(PYTEST_CURRENT_TEST_ENV):
        return None
    raw_dir = os.environ.get(TEST_RECORDS_DIR_ENV, "").strip()
    raw_repo = os.environ.get(TEST_RECORDS_REPO_ENV, "").strip()
    if not raw_dir or not raw_repo:
        return None
    try:
        if Path(repo).resolve() != Path(raw_repo).resolve():
            return None
        return Path(raw_dir).resolve()
    except OSError:
        return None


def verification_records_dir(repo: Path, *, git_common_dir: str = "") -> Path:
    """주 저장소 공통 위치 .cache/verification_records 를 git-common-dir 기준으로 해소합니다."""
    if not git_common_dir:
        override = _test_records_override(repo)
        if override is not None:
            return override
    base = Path(repo).resolve()
    common = _git_common_dir(repo, git_common_dir=git_common_dir)
    if common is not None:
        repo_root = common.parent if common.name == ".git" else common
        return repo_root / DEFAULT_RECORDS_DIR
    return base / DEFAULT_RECORDS_DIR


def _is_excluded_input_path(relative_path: str) -> bool:
    """지문에서 제외할 캐시·빌드·런타임 산출물 경로인지 판정합니다."""
    for part in PurePosixPath(relative_path).parts:
        if part in IGNORED_INPUT_EXCLUDED_PARTS:
            return True
        if any(part.endswith(suffix) for suffix in IGNORED_INPUT_EXCLUDED_SUFFIXES):
            return True
    return False


def verification_inputs_fingerprint(repo: Path) -> str:
    """gitignore 대상 검증 입력(예: .env)의 내용 지문을 돌려줍니다."""
    fingerprint, _reason = verification_inputs_fingerprint_with_reason(repo)
    return fingerprint


def verification_inputs_fingerprint_with_reason(repo: Path) -> tuple[str, str]:
    """검증 입력 지문과 재사용 거부 사유를 함께 돌려줍니다.

    추적 파일은 tree 해시가 이미 다루므로 여기서는 gitignore 로 숨은 입력만
    지문에 넣습니다. 2MiB 이하 입력은 내용 전체를 해시하지만, 2MiB 초과 입력이
    하나라도 있으면 크기·mtime 지문을 쓰지 않고 빈 지문과 거부 사유를 돌려줍니다.
    git 호출이나 내용 계산이 실패해도 빈 지문으로 fail-closed 합니다.
    """
    code, stdout, _stderr = _run(
        ["git", "ls-files", "--others", "--ignored", "--exclude-standard", "-z"],
        repo,
        120,
    )
    if code != 0:
        return "", "gitignore 대상 입력 목록을 읽지 못했습니다"
    base = Path(repo)
    digest = hashlib.sha256()
    entries = sorted(path for path in stdout.split("\0") if path)
    for relative_path in entries:
        if _is_excluded_input_path(relative_path):
            continue
        full_path = base / relative_path
        try:
            stat = full_path.stat()
        except OSError:
            digest.update(relative_path.encode("utf-8"))
            digest.update(b"\0missing\0")
            continue
        if stat.st_size > IGNORED_INPUT_CONTENT_HASH_LIMIT:
            return (
                "",
                f"2MiB 초과 gitignored 입력은 재사용하지 않음: {relative_path} ({stat.st_size} bytes)",
            )
        try:
            content_digest = hashlib.sha256()
            size = 0
            with full_path.open("rb") as handle:
                while chunk := handle.read(1024 * 1024):
                    content_digest.update(chunk)
                    size += len(chunk)
        except OSError:
            return "", f"gitignored 입력 내용을 읽지 못했습니다: {relative_path}"
        digest.update(relative_path.encode("utf-8"))
        digest.update(b"\0")
        digest.update(f"file:{size}:{content_digest.hexdigest()}".encode())
        digest.update(b"\0")
    return digest.hexdigest(), ""


def _signing_key(repo: Path, *, create: bool) -> bytes | None:
    """기록 서명 키를 주 저장소 git 공통 디렉터리에서 읽습니다.

    서명은 손상·우발적 수정 탐지용 무결성 검사이며 같은 OS 계정 워커의 위조를
    막는 권한 경계로 주장하지 않습니다. 키가 없거나 손상되면 fail-closed 입니다.
    """
    override = _test_records_override(repo)
    if override is not None:
        common = override
        if create:
            try:
                common.mkdir(parents=True, exist_ok=True)
            except OSError:
                return None
        elif not common.is_dir():
            return None
    else:
        common = _git_common_dir(repo)
        if common is None or not common.is_dir():
            return None
    key_path = common / RECORD_SIGNING_KEY_FILENAME
    try:
        if key_path.is_file():
            raw = key_path.read_text(encoding="utf-8").strip()
            return raw.encode("utf-8") if len(raw) >= 32 else None
        if not create:
            return None
        secret = secrets.token_hex(32)
        try:
            fd = os.open(key_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            raw = key_path.read_text(encoding="utf-8").strip()
            return raw.encode("utf-8") if len(raw) >= 32 else None
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(secret + "\n")
        return secret.encode("utf-8")
    except OSError:
        return None


def _record_signature(record: dict[str, Any], key: bytes) -> str:
    """서명 대상 필드의 정규 JSON 에 대한 HMAC-SHA256 hex 를 돌려줍니다."""
    payload = json.dumps(
        {field: record.get(field) for field in SIGNED_RECORD_FIELDS},
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")
    return hmac.new(key, payload, hashlib.sha256).hexdigest()


def record_signature_valid(record: dict[str, Any], key: bytes) -> bool:
    """기록 서명이 저장소 서명 키와 일치하는지 확인합니다."""
    signature = record.get("signature")
    if not isinstance(signature, str) or not signature:
        return False
    return hmac.compare_digest(signature, _record_signature(record, key))


def record_summary_hash(summary: str) -> str:
    """기록에 저장된 출력 요약 문자열의 SHA-256 hex 를 돌려줍니다."""
    return hashlib.sha256(summary.encode("utf-8")).hexdigest()


def record_integrity_valid(record: dict[str, Any]) -> bool:
    """기록이 필수 필드를 갖추고 출력 요약 해시가 실제 요약과 맞는지 확인합니다."""
    if any(field not in record for field in REQUIRED_RECORD_FIELDS):
        return False
    summary = record.get("summary")
    if not isinstance(summary, str):
        return False
    summary_hash = record.get("summary_hash")
    if not isinstance(summary_hash, str) or not summary_hash:
        return False
    return summary_hash == record_summary_hash(summary)


def normalize_command(command: str) -> str:
    """셸 인용 차이만 흡수해 명령 토큰 문자열을 정규화합니다."""
    try:
        return " ".join(shlex.split(command))
    except ValueError:
        return command.strip()


def commands_match(recorded_command: str, expected_command: str) -> bool:
    """기록 명령이 기대 명령과 정확히 같은지 확인합니다(셸 인용 차이만 허용)."""
    if recorded_command.strip() == expected_command.strip():
        return True
    return normalize_command(recorded_command) == normalize_command(expected_command)


def is_full_suite_pytest_command(command: str) -> bool:
    """전체 tests/ 디렉터리를 대상으로 하는 pytest 명령인지 판정합니다."""
    try:
        tokens = shlex.split(command)
    except ValueError:
        return False
    if not any("pytest" in token for token in tokens):
        return False
    if any(token.endswith(".py") or "::" in token for token in tokens):
        return False
    return any(token in {"tests", "tests/", "./tests", "./tests/"} for token in tokens)


def verification_record_path(repo: Path, tree: str, *, records_dir: Path | None = None) -> Path:
    """tree 해시 파일 경로를 돌려줍니다."""
    directory = records_dir if records_dir is not None else verification_records_dir(repo)
    return directory / f"{tree}.json"


def load_tree_records(
    repo: Path, tree: str, *, records_dir: Path | None = None
) -> list[dict[str, Any]]:
    """tree 기록 파일을 fail-closed 로 읽어 기록 목록을 돌려줍니다."""
    if not TREE_SHA_RE.fullmatch(tree):
        return []
    path = verification_record_path(repo, tree, records_dir=records_dir)
    if not path.is_file():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    if not isinstance(data, dict) or data.get("tree") != tree:
        return []
    if data.get("schema") != VERIFICATION_RECORDS_SCHEMA:
        return []
    records = data.get("records")
    if not isinstance(records, list):
        return []
    key = _signing_key(repo, create=False)
    if key is None:
        return []
    return [
        record
        for record in records
        if isinstance(record, dict)
        and record_integrity_valid(record)
        and record_signature_valid(record, key)
    ]


def make_verification_record(
    *,
    tree: str,
    command: str,
    exit_code: int,
    worktree_clean: bool,
    executed_at: str,
    summary: str,
    passed: int = 0,
    failed: int = 0,
    skipped: int = 0,
    inputs_fingerprint: str = "",
) -> dict[str, Any]:
    """공용 실행 기록 파일에 저장할 항목 하나를 만듭니다."""
    stored_summary = summary[:RESULT_MAX_CHARS]
    return {
        "tree": tree,
        "command": command,
        "exit_code": int(exit_code),
        "worktree_clean": bool(worktree_clean),
        "executed_at": executed_at,
        "summary": stored_summary,
        "summary_hash": record_summary_hash(stored_summary),
        "passed": int(passed),
        "failed": int(failed),
        "skipped": int(skipped),
        "inputs_fingerprint": inputs_fingerprint,
    }


def append_verification_record(
    repo: Path,
    record: dict[str, Any],
    *,
    records_dir: Path | None = None,
) -> Path | None:
    """명령 실행 기록을 .cache/verification_records/<tree>.json 에 덧붙입니다."""
    tree = str(record.get("tree", "")).strip()
    if not TREE_SHA_RE.fullmatch(tree):
        return None
    key = _signing_key(repo, create=True)
    if key is None:
        return None
    fingerprint = str(record.get("inputs_fingerprint", "")).strip()
    if not fingerprint:
        fingerprint = verification_inputs_fingerprint(repo)
    if not fingerprint:
        return None
    stored_record = dict(record)
    stored_record["inputs_fingerprint"] = fingerprint
    summary = str(stored_record.get("summary", ""))[:RESULT_MAX_CHARS]
    stored_record["summary"] = summary
    stored_record["summary_hash"] = record_summary_hash(summary)
    if not record_integrity_valid(stored_record):
        return None
    stored_record["signature"] = _record_signature(stored_record, key)
    if not record_signature_valid(stored_record, key):
        return None
    path = verification_record_path(repo, tree, records_dir=records_dir)
    existing = load_tree_records(repo, tree, records_dir=records_dir)
    existing.append(stored_record)
    payload = {
        "schema": VERIFICATION_RECORDS_SCHEMA,
        "tree": tree,
        "records": existing,
    }
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = path.with_name(f"{path.name}.tmp.{os.getpid()}")
        tmp_path.write_text(
            json.dumps(payload, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        os.replace(tmp_path, path)
    except OSError:
        return None
    return path


def parse_executed_at(value: Any) -> datetime.datetime | None:
    """저장된 실행 시각을 시간대 인식 datetime 으로 파싱합니다."""
    if not isinstance(value, str) or not value.strip():
        return None
    raw = value.strip().replace("Z", "+00:00")
    try:
        parsed = datetime.datetime.fromisoformat(raw)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC_TZ)
    return parsed


def record_reuse_verdict(
    record: dict[str, Any],
    *,
    tree: str,
    command: str,
    now: datetime.datetime | None = None,
    max_age_seconds: int = REUSE_MAX_AGE_SECONDS,
    inputs_fingerprint: str = "",
) -> tuple[bool, str]:
    """기록 한 건이 재사용 조건을 모두 만족하는지 판정합니다."""
    if not record_integrity_valid(record):
        return False, "기록 무결성 불일치"
    if str(record.get("tree", "")).strip() != tree:
        return False, "tree 불일치"
    if not commands_match(str(record.get("command", "")), command):
        return False, "명령 불일치"
    if not inputs_fingerprint:
        return False, "검증 입력 지문 없음"
    if str(record.get("inputs_fingerprint", "")).strip() != inputs_fingerprint:
        return False, "검증 입력 지문 불일치"
    if record.get("worktree_clean") is not True:
        return False, "작업 트리가 깨끗하지 않음"
    try:
        exit_code = int(record.get("exit_code"))
    except (TypeError, ValueError):
        return False, "종료 코드 없음"
    if exit_code != 0:
        return False, "종료 코드 0 아님"
    executed_at = parse_executed_at(record.get("executed_at"))
    if executed_at is None:
        return False, "실행 시각 없음"
    current = now if now is not None else datetime.datetime.now(UTC_TZ)
    if current.tzinfo is None:
        current = current.replace(tzinfo=UTC_TZ)
    age = (current - executed_at).total_seconds()
    if age < -300:
        return False, "실행 시각이 미래"
    if age > max_age_seconds:
        return False, "24시간 초과"
    return True, ""


def find_reusable_record(
    repo: Path,
    *,
    tree: str,
    command: str,
    records_dir: Path | None = None,
    now: datetime.datetime | None = None,
) -> dict[str, Any] | None:
    """같은 tree 의 마지막 명령 기록이 재사용 가능할 때만 그 기록을 돌려줍니다."""
    if not TREE_SHA_RE.fullmatch(tree):
        return None
    fingerprint, reason = verification_inputs_fingerprint_with_reason(repo)
    if not fingerprint:
        if reason:
            print(f"런타임 실행 기록 재사용 거부: {reason}", file=sys.stderr)
        return None
    records = load_tree_records(repo, tree, records_dir=records_dir)
    matching = [
        record for record in records if commands_match(str(record.get("command", "")), command)
    ]
    if not matching:
        return None
    latest = matching[-1]
    reusable, _reason = record_reuse_verdict(
        latest,
        tree=tree,
        command=command,
        now=now,
        inputs_fingerprint=fingerprint,
    )
    return latest if reusable else None


def record_command_result(
    repo: Path,
    *,
    tree: str,
    command: str,
    exit_code: int,
    worktree_clean: bool,
    executed_at: str,
    summary: str,
    passed: int = 0,
    failed: int = 0,
    skipped: int = 0,
    records_dir: Path | None = None,
) -> dict[str, Any]:
    """실행 결과를 공용 기록 형식으로 만들어 서명 저장합니다."""
    record = make_verification_record(
        tree=tree,
        command=command,
        exit_code=exit_code,
        worktree_clean=worktree_clean,
        executed_at=executed_at,
        summary=summary,
        passed=passed,
        failed=failed,
        skipped=skipped,
        inputs_fingerprint=verification_inputs_fingerprint(repo),
    )
    append_verification_record(repo, record, records_dir=records_dir)
    return record


def plan_verification_command(command: str, repo: Path) -> dict[str, Any]:
    """게이트 3 과 같은 함수로 이 명령의 실행 여부와 인자 목록을 정합니다.

    parse_verification_command 는 게이트 3 이 쓰는 유일한 허용 판정입니다.
    같은 함수를 쓰지 않으면 이 도구만 셸 명령을 받아 주는 구멍이 됩니다.
    """
    try:
        spec = parse_verification_command(command)
    except ValueError as exc:
        return {"allowed": False, "argv": [], "cwd": repo, "reason": str(exc)}
    argv = list(spec.argv) or shlex.split(command)
    cwd = repo / spec.cwd if spec.cwd else repo
    return {"allowed": bool(argv), "argv": argv, "cwd": cwd, "reason": ""}


def rejected_entry(
    command: str,
    reason: str,
    *,
    tree: str = "",
    worktree_clean: bool | None = None,
    executed_at: str = "",
) -> dict[str, Any]:
    """허용 목록에서 거부되어 실행하지 않은 명령의 기록 항목입니다."""
    return {
        "command": command,
        "result": f"게이트 3 허용 목록 거부 - 실행하지 않음: {reason}",
        "exit_code": REJECTED_EXIT_CODE,
        "passed": 0,
        "failed": 0,
        "skipped": 0,
        "executed": False,
        "tree": tree,
        "worktree_clean": bool(worktree_clean) if worktree_clean is not None else False,
        "executed_at": executed_at,
    }


def run_verification_commands(
    commands: list[str],
    repo: Path,
    timeout: int = DEFAULT_TIMEOUT_SECONDS,
    records_dir: Path | None = None,
) -> list[dict[str, Any]]:
    """Capsule 의 검증 명령을 순서대로 실행하고 항목 목록을 돌려줍니다.

    허용 목록 밖 명령은 실행하지 않고 거부로 기록합니다. 실행 여부는 게이트 3 과
    같은 판정 함수가 정하므로 게이트가 통과시킨 명령만 실행됩니다. 거부든 실패든
    멈추지 않습니다. 보고서에는 실제로 일어난 일을 그대로 남겨야 합니다.
    """
    entries: list[dict[str, Any]] = []
    for command in commands:
        tree = current_tree_hash(repo)
        clean_before = worktree_is_clean(repo) if tree else False
        executed_at = utc_now_iso()
        plan = plan_verification_command(command, repo)
        if not plan["allowed"]:
            entry = rejected_entry(
                command,
                plan["reason"],
                tree=tree,
                worktree_clean=clean_before,
                executed_at=executed_at,
            )
            entries.append(entry)
            continue
        exit_code, stdout, stderr = _run(plan["argv"], plan["cwd"], timeout)
        clean_after = worktree_is_clean(repo) if tree else False
        worktree_clean = bool(clean_before and clean_after)
        entry = build_verification_entry(
            command,
            exit_code,
            stdout,
            stderr,
            tree=tree,
            worktree_clean=worktree_clean,
            executed_at=executed_at,
        )
        entries.append(entry)
        if tree:
            record_command_result(
                repo,
                tree=tree,
                command=command,
                exit_code=exit_code,
                worktree_clean=worktree_clean,
                executed_at=executed_at,
                summary=entry["result"],
                passed=int(entry.get("passed", 0)),
                failed=int(entry.get("failed", 0)),
                skipped=int(entry.get("skipped", 0)),
                records_dir=records_dir,
            )
    return entries


def filter_gitignored(repo: Path, paths: list[str]) -> list[str]:
    """gitignore 대상 경로를 걸러냅니다. 보고서 changed_files 는 커밋 대상만 담습니다.

    `--no-index` 를 줘야 강제로 add 된 무시 대상 파일도 걸러집니다.
    """
    if not paths:
        return []
    try:
        # 저장소 로컬 git 을 고정 인자로만 실행합니다.
        proc = subprocess.run(  # nosec B603 B607
            ["git", "check-ignore", "--no-index", "--stdin"],
            cwd=str(repo),
            input="\n".join(paths) + "\n",
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return list(paths)
    ignored = {line.strip() for line in (proc.stdout or "").splitlines() if line.strip()}
    return [path for path in paths if path not in ignored]


def git_changed_files(repo: Path, base: str = "main", branch: str = "HEAD") -> list[str]:
    """base...branch 사이의 변경 파일 목록을 gitignore 대상 없이 돌려줍니다."""
    argv = ["git", "diff", "--name-only", f"{base}...{branch}"]
    code, stdout, stderr = _run(argv, repo, 120)
    if code != 0:
        raise RuntimeError(f"git diff 실패 ({base}...{branch}): {stderr.strip()}")
    paths = [line.strip() for line in stdout.splitlines() if line.strip()]
    return filter_gitignored(repo, paths)


def skeleton_report(
    capsule_path: Path | None, repo: Path, base: str, branch: str
) -> dict[str, Any]:
    """보고서가 없을 때 계약 필수 항목을 채운 뼈대를 만듭니다."""
    task_id = ""
    if capsule_path is not None and capsule_path.is_file():
        task_id = str(parse_capsule_scalar(load_capsule(capsule_path), "task_id") or "")
    report: dict[str, Any] = {
        "schema": SCHEMA_NAME,
        "version": SCHEMA_VERSION,
        "task_id": task_id,
        "dispatch_id": "",
        "status": "succeeded",
        "branch": branch,
        "commit": "",
        "commit_count": 0,
        "changed_files": [],
        "read_files": [],
        "verification": [],
        "metrics": {"before": None, "after": None},
        "verdict": "candidate",
        "blocking_issues": [],
        "remaining_risks": [],
        "artifacts": [],
        "reproduce": [],
    }
    report.update(git_branch_facts(repo, base=base, branch=branch))
    return report


def git_branch_facts(repo: Path, base: str, branch: str) -> dict[str, Any]:
    """보고서의 branch, commit, commit_count 를 Git 의 실제 값으로 돌려줍니다.

    워커가 뼈대의 기본값(HEAD, 0)을 그대로 두면 게이트 6 이 병합 단계에서야
    거부하므로 검증을 돌릴 때마다 실제 값으로 덮어씁니다. 읽지 못한 값은 빼서
    기존 값을 지우지 않습니다.
    """
    facts: dict[str, Any] = {}
    name = ["git", "rev-parse", "--abbrev-ref", branch]
    code, stdout, _stderr = _run(name, repo, 60)
    if code == 0 and stdout.strip() not in ("", "HEAD"):
        facts["branch"] = stdout.strip()
    code, stdout, _stderr = _run(["git", "rev-parse", branch], repo, 60)
    if code == 0 and stdout.strip():
        facts["commit"] = stdout.strip()
    code, stdout, _stderr = _run(["git", "rev-list", "--count", f"{base}..{branch}"], repo, 60)
    if code == 0 and stdout.strip().isdigit():
        facts["commit_count"] = int(stdout.strip())
    return facts


def fill_report(
    report_path: Path,
    capsule_path: Path | None = None,
    repo: Path = PROJECT_ROOT,
    base: str = "main",
    branch: str = "HEAD",
    timeout: int = DEFAULT_TIMEOUT_SECONDS,
    commands: list[str] | None = None,
) -> dict[str, Any]:
    """검증을 실제로 실행해 보고서 파일을 채우고, 기록한 내용을 돌려줍니다."""
    repo_path = Path(repo).resolve()
    report_file = Path(report_path)

    if commands is None:
        if capsule_path is None:
            raise ValueError("검증 명령을 알 수 없습니다. --capsule 또는 --commands 가 필요합니다.")
        commands = parse_capsule_list(load_capsule(capsule_path), "verification_commands")

    if report_file.is_file():
        try:
            report = json.loads(report_file.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise ValueError(f"기존 보고서를 읽을 수 없습니다: {exc}") from exc
        if not isinstance(report, dict):
            raise ValueError("기존 보고서의 최상위 구조가 객체가 아닙니다.")
    else:
        report = skeleton_report(
            Path(capsule_path) if capsule_path else None, repo_path, base, branch
        )

    entries = run_verification_commands(commands, repo_path, timeout=timeout)
    report["verification"] = entries
    report["changed_files"] = git_changed_files(repo_path, base=base, branch=branch)
    report.update(git_branch_facts(repo_path, base=base, branch=branch))

    report_file.parent.mkdir(parents=True, exist_ok=True)
    report_file.write_text(
        json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    return report


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Capsule 의 verification_commands 를 실행해 worker_done 보고서를 채웁니다.",
    )
    parser.add_argument("--capsule", type=Path, default=None, help="Task Capsule YAML 경로")
    parser.add_argument("--report", type=Path, required=True, help="채울 worker_done 보고서 경로")
    parser.add_argument("--repo", type=Path, default=PROJECT_ROOT, help="저장소 루트")
    parser.add_argument("--base", default="main", help="changed_files 계산 기준 ref")
    parser.add_argument("--branch", default="HEAD", help="changed_files 계산 대상 ref")
    parser.add_argument(
        "--timeout",
        type=int,
        default=DEFAULT_TIMEOUT_SECONDS,
        help="명령 하나의 시간 제한(초)",
    )
    parser.add_argument(
        "--command",
        dest="extra_commands",
        action="append",
        default=None,
        help="Capsule 대신 실행할 명령(반복 지정 가능)",
    )
    parser.add_argument("--json", action="store_true", help="결과를 JSON 으로 출력")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    commands = list(args.extra_commands) if args.extra_commands else None
    try:
        report = fill_report(
            report_path=args.report,
            capsule_path=args.capsule,
            repo=args.repo,
            base=args.base,
            branch=args.branch,
            timeout=args.timeout,
            commands=commands,
        )
    except (ValueError, RuntimeError) as exc:
        sys.stderr.write(f"오류 [run_verification]: {exc}\n")
        return 2

    entries = report.get("verification") or []
    failures = [entry for entry in entries if int(entry.get("exit_code", 0)) != 0]
    if args.json:
        print(
            json.dumps(
                {
                    "schema": "ORCA_VERIFICATION_RECORD",
                    "report_path": str(args.report),
                    "command_count": len(entries),
                    "failed_count": len(failures),
                    "changed_file_count": len(report.get("changed_files") or []),
                    "verification": entries,
                    "changed_files": report.get("changed_files") or [],
                },
                indent=2,
                ensure_ascii=False,
            )
        )
    else:
        print(f"검증 실행 기록: {len(entries)}건 (실패 {len(failures)}건)")
        for entry in entries:
            print(
                f"  exit={entry.get('exit_code')} passed={entry.get('passed')} "
                f"failed={entry.get('failed')} skipped={entry.get('skipped')} "
                f"{entry.get('command')}"
            )
            print(f"    {entry.get('result')}")
        print(f"보고서: {args.report}")
        print(f"changed_files: {len(report.get('changed_files') or [])}건")
    return 0 if not failures else 1


if __name__ == "__main__":
    sys.exit(main())
